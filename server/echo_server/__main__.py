"""Servidor de voz de Echo.

Por conexión (un satélite):
  idle       → openWakeWord sobre el audio (con ganancia)
  listening  → webrtcvad decide el fin de frase
  thinking   → whisper transcribe; DeepSeek responde en streaming
  speaking   → Piper sintetiza frase a frase y se envía al Echo
Tras cada respuesta sigue escuchando FOLLOWUP_WINDOW_MS sin palabra de activación (modo conversación).

Protocolo: ver CLAUDE.md (hello / state / config + PCM16 LE 16 kHz en binario).
"""

import asyncio
import hmac
import itertools
import json
import logging
import re
import time
from collections import deque
from urllib.parse import parse_qs, urlparse

import numpy as np
import websockets

from . import config, panel, runtime, settings
from .audio import apply_gain, dbfs, earcon
from .brain import Brain, describe_error, is_farewell
from .endpoint import Endpointer
from .runtime import POOL
from .wake import WakeWord, strip_wake

EARCON = earcon()
log = logging.getLogger("echo")
_ids = itertools.count(1)
# En modo conversación el modelo contesta esto cuando la frase no parece dirigida al asistente.
_IGNORE = re.compile(r"^\W*\[?\s*ignorar\s*\]?\W*$", re.I)


def state_msg(state: str, user: str = "", reply: str = "", hint: str = "") -> str:
    return json.dumps({"type": "state", "state": state, "user": user, "reply": reply, "hint": hint})


class Session:
    def __init__(self, ws, name: str):
        self.ws = ws
        self.name = name
        self.id = next(_ids)
        self.device = "Satélite"
        self.since = time.time()
        self.dbfs = None
        self.wake = WakeWord()
        self.endpoint = Endpointer()
        self.brain = Brain()
        self.state = "idle"
        self.turn: asyncio.Task | None = None
        self.ignore_until = 0.0  # no escuchar la palabra mientras suena nuestra propia voz
        self.played = asyncio.Event()  # el Echo avisa {"type":"played"} cuando vacía su cola de audio
        self.level_acc: list[np.ndarray] = []
        self.wake_peak = 0.0
        self.wake_peak_t = time.monotonic()
        self.preroll: deque[np.ndarray] = deque()  # últimos WAKE_PREROLL_MS en espera
        self.preroll_n = 0
        self.wake_audio: np.ndarray | None = None  # pre-roll de la activación, para verificarla
        self.wake_score: float | None = None
        self.followup = False
        self.wake_id = 0  # cambia con cada activación: invalida verificaciones viejas
        self.confirmed = True  # la palabra ya se confirmó (o no hacía falta): el Echo muestra el estado

    async def run(self):
        # Al reconectar, el Echo a veces manda audio antes del hello: se ignora hasta que llegue.
        first = await self.ws.recv()
        while isinstance(first, (bytes, bytearray)):
            first = await asyncio.wait_for(self.ws.recv(), timeout=5)
        hello = json.loads(first)
        token = hello.pop("token", None) or _query_token(self.ws)
        if config.REQUIRE_TOKEN and not (token and hmac.compare_digest(str(token), settings.satellite_token())):
            log.warning("[%s] rechazado (%s): token de satélite inválido o ausente", self.name, hello.get("device"))
            await self.ws.close(4001, "token inválido")
            return
        log.info("[%s] conectado: %s", self.name, hello)
        dev = str(hello.get("device") or "satélite")
        self.device = {"echo-show-5": "Echo Show 5"}.get(dev, dev)
        runtime.sessions[self.id] = self
        await self.ws.send(json.dumps({"type": "config", "wake_word": config.WAKE_PHRASE}))
        await self.ws.send(state_msg("idle"))
        raw = self._open_raw()
        try:
            async for msg in self.ws:
                if isinstance(msg, (bytes, bytearray)):
                    if raw:
                        raw.writeframes(msg)
                    await self.on_audio(apply_gain(np.frombuffer(msg, dtype=np.int16), config.MIC_GAIN_DB))
                else:
                    self._on_text(msg)
        finally:
            if raw:
                raw.close()

    def _open_raw(self):
        if not config.DEBUG_RAW:
            return None
        import wave
        from pathlib import Path
        path = Path(config.DEBUG_RAW_DIR or config.DATA_DIR) / f"raw_{time.strftime('%Y%m%d_%H%M%S')}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        w = wave.open(str(path), "wb")
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(config.SAMPLE_RATE)
        log.info("[%s] grabando audio crudo en %s", self.name, path)
        return w

    def _on_text(self, msg: str):
        try:
            if json.loads(msg).get("type") == "played":
                self.played.set()
        except (ValueError, AttributeError):
            log.warning("[%s] mensaje no válido: %.80r", self.name, msg)

    async def on_audio(self, pcm: np.ndarray):
        self._log_level(pcm)
        if self.state == "idle":
            if time.monotonic() < self.ignore_until:
                return
            self._keep_preroll(pcm)
            score = self.wake.feed(pcm)
            runtime.wake_feed(score)
            self._log_wake(score)
            if score >= config.WAKE_THRESHOLD:
                log.info("[%s] palabra de activación (%.2f)", self.name, score)
                runtime.detection(score, True)
                pre = np.concatenate(self.preroll) if self.preroll else None
                verify = config.WAKE_VERIFY and pre is not None
                # Con verificación se escucha en silencio: el Echo no cambia de pantalla ni suena hasta
                # que whisper confirme la palabra. Así una activación falsa ni se nota.
                await self.start_listening(wake_score=float(score), notify=not verify)
                if verify:
                    self.wake_audio = pre
                    self.confirmed = False
                    asyncio.create_task(self._early_verify(self.wake_id))
        elif self.state == "listening":
            result = self.endpoint.feed(pcm)
            if result:
                log.info("[%s] fin de escucha: %s (%s)", self.name, result, self.endpoint.summary())
            if result == "timeout":
                await self.go_idle(notify=self.confirmed)
            elif result == "end":
                audio = self.endpoint.utterance()
                verify = self.wake_audio is not None
                if verify:  # whisper oye también la palabra para confirmarla
                    audio = np.concatenate([self.wake_audio, audio])
                self.state = "thinking"
                self.turn = asyncio.create_task(self.answer(audio, time.monotonic(), verify, self.wake_score))
        # thinking / speaking: el audio se descarta

    def _keep_preroll(self, pcm: np.ndarray):
        self.preroll.append(pcm)
        self.preroll_n += pcm.size
        limit = config.WAKE_PREROLL_MS * config.SAMPLE_RATE // 1000
        while self.preroll and self.preroll_n - self.preroll[0].size >= limit:
            self.preroll_n -= self.preroll.popleft().size

    async def _early_verify(self, wid: int):
        """Transcribe la palabra + el primer segundo de la orden mientras se sigue escuchando."""
        await asyncio.sleep(1.0)
        if wid != self.wake_id or self.state != "listening":
            return  # la frase ya terminó: answer() verifica con la transcripción completa
        audio = np.concatenate([self.wake_audio, self.endpoint.utterance()])
        text = await asyncio.get_running_loop().run_in_executor(POOL, runtime.stt.transcribe, audio, True)
        if wid != self.wake_id or self.state != "listening":
            return
        if strip_wake(text) is None:
            log.info("[%s] activación descartada en silencio (%.2f): «%s»", self.name, self.wake_score or 0, text)
            runtime.record_turn({"t": time.time(), "user": text, "reply": "", "wake": self.wake_score,
                                 "discarded": "wake"})
            await self.go_idle(notify=False)
            return
        log.info("[%s] palabra confirmada: «%s»", self.name, text)
        self.confirmed = True
        await self.ws.send(state_msg("listening"))

    async def start_listening(self, followup: bool = False, reply: str = "", wake_score: float | None = None,
                              notify: bool = True):
        """wake_score: viene de la palabra de activación. followup: modo conversación (nadie la dijo).
        Ninguno de los dos: la palabra ya se confirmó y se espera la orden."""
        if followup and config.FOLLOWUP_WINDOW_MS <= 0:  # modo conversación apagado
            await self.go_idle()
            return
        self.followup = followup
        self.wake_score = wake_score
        self.wake_id += 1
        self.confirmed = True
        self.wake_audio = None
        self.preroll.clear()
        self.preroll_n = 0
        self.wake.reset()
        self.wake_peak, self.wake_peak_t = 0.0, time.monotonic()
        # En modo conversación nadie dijo la palabra: pedir más voz real para no tomar ruido por una frase.
        self.endpoint.reset(config.FOLLOWUP_WINDOW_MS, 400) if followup else self.endpoint.reset()
        self.state = "listening"
        if notify:
            await self.ws.send(state_msg("listening", reply=reply))

    async def go_idle(self, notify: bool = True):
        self.wake.reset()
        self.wake_id += 1
        self.state = "idle"
        if notify or self.confirmed:
            await self.ws.send(state_msg("idle"))

    async def answer(self, audio: np.ndarray, t_end: float, verify: bool = False, wake_score: float | None = None):
        loop = asyncio.get_running_loop()
        followup = self.followup
        quiet = verify and not self.confirmed  # aún sin confirmar: no mostrar nada hasta verificar
        try:
            if not quiet:
                await self.ws.send(state_msg("thinking"))
                if config.EARCON:
                    await self.ws.send(EARCON)  # "te escuché", mientras whisper trabaja
            text = await loop.run_in_executor(POOL, runtime.stt.transcribe, audio, verify)
            t_stt = time.monotonic()
            log.info("[%s] «%s» (%.1fs de audio, stt %.2fs)", self.name, text, audio.size / 16000, t_stt - t_end)
            if t_stt - t_end > 4:
                log.warning("[%s] whisper lento: %.1fs", self.name, t_stt - t_end)
            if verify:
                said = text
                text = strip_wake(text)
                if text is None:  # la palabra no está: era conversación o tele
                    log.info("[%s] activación descartada (%.2f): no se oyó «%s»", self.name, wake_score or 0, config.WAKE_PHRASE)
                    runtime.record_turn({"t": time.time(), "user": said, "reply": "", "wake": wake_score,
                                         "discarded": "wake"})
                    await self.go_idle(notify=not quiet)
                    return
                if not text:  # dijo solo la palabra: esperar la orden
                    await self.start_listening()
                    return
            if not text:
                await self.go_idle()
                return
            if quiet and config.EARCON:
                await self.ws.send(EARCON)
            await self.ws.send(state_msg("thinking", user=text))

            reply, t_first, timing = "", None, None
            play_end = 0.0  # estimación de cuándo termina de sonar, por si el Echo no avisa

            async def send_audio(pcm: bytes, sentence: str):
                nonlocal play_end
                # Marca de texto en orden con el audio: el Echo la muestra cuando esa frase empieza a sonar.
                await self.ws.send(json.dumps({"type": "say", "text": sentence}))
                for i in range(0, len(pcm), 3200):  # bloques de 100 ms
                    await self.ws.send(pcm[i:i + 3200])
                play_end = max(play_end, time.monotonic()) + len(pcm) / 2 / 16000

            ignored = False
            try:
                async for sentence in self.brain.reply(text, followup=followup):
                    if not reply and followup and _IGNORE.match(sentence):
                        ignored = True  # no iba dirigido al asistente: callar y volver a espera
                        break
                    reply = f"{reply} {sentence}".strip()
                    t_sentence = time.monotonic()
                    pcm = await loop.run_in_executor(POOL, runtime.tts.synthesize, sentence)
                    if t_first is None:
                        t_first = time.monotonic()
                        self.state = "speaking"
                        ttft = (self.brain.t_first_token or t_sentence) - t_stt
                        runtime.last_ttft = ttft
                        timing = {"sil": config.END_SILENCE_MS / 1000, "stt": round(t_stt - t_end, 2),
                                  "llm": round(t_sentence - t_stt, 2), "tts": round(t_first - t_sentence, 2)}
                        log.info("[%s] latencia fin de frase → primera voz: %.2fs (silencio %.1f + stt %.2f + "
                                 "1.ª palabra %.2f + 1.ª frase %.2f + tts %.2f) [%d letras]",
                                 self.name, t_first - t_end + config.END_SILENCE_MS / 1000,
                                 config.END_SILENCE_MS / 1000, t_stt - t_end, ttft,
                                 t_sentence - t_stt - ttft, t_first - t_sentence, len(sentence))
                    await self.ws.send(state_msg("speaking", user=text, reply=reply))
                    await send_audio(pcm, sentence)
            except Exception as e:  # el cerebro falló: lo decimos en voz alta
                log.warning("[%s] error del cerebro: %r", self.name, e)
                reply = describe_error(e)
                pcm = await loop.run_in_executor(POOL, runtime.tts.synthesize, reply)
                self.state = "speaking"
                await self.ws.send(state_msg("speaking", user=text, reply=reply))
                await send_audio(pcm, reply)

            if ignored:
                log.info("[%s] en modo conversación, no era para mí: vuelve a espera", self.name)
                runtime.record_turn({"t": time.time(), "user": text, "reply": "", "followup": True,
                                     "discarded": "followup"})
                await self.go_idle()
                return

            # Esperar a que el Echo termine de reproducir antes de volver a escuchar. Se limpia justo
            # después del último envío: un "played" de una pausa entre frases ya no cuenta.
            self.played.clear()
            try:
                await asyncio.wait_for(self.played.wait(), timeout=max(play_end - time.monotonic(), 0) + 3.0)
            except asyncio.TimeoutError:
                log.warning("[%s] el Echo no confirmó fin de reproducción; uso la estimación", self.name)
            await asyncio.sleep(0.5)
            self.ignore_until = time.monotonic() + 1.0
            log.info("[%s] respuesta: «%s»", self.name, reply)
            runtime.record_turn({"t": time.time(), "user": text, "reply": reply, "search": self.brain.used_search, "tools": self.brain.used_tools,
                                 "error": timing is None, "wake": wake_score, "followup": followup, **(timing or {})})

            # Modo conversación: tras cada respuesta, escuchar sin palabra de activación.
            # Si nadie habla en FOLLOWUP_WINDOW_MS, el endpointer da "timeout" y vuelve a idle.
            # Si se despidieron, a espera directo.
            if is_farewell(text):
                log.info("[%s] despedida: vuelve a espera", self.name)
                await self.go_idle()
            else:
                await self.start_listening(followup=True, reply=reply)
        except websockets.ConnectionClosed:
            pass
        except Exception:  # nunca dejar la sesión trabada en "pensando"/"respondiendo"
            log.exception("[%s] error en el turno; vuelve a espera", self.name)
            try:
                await self.go_idle()
            except websockets.ConnectionClosed:
                pass

    def _log_level(self, pcm: np.ndarray):
        self.level_acc.append(pcm)
        if sum(p.size for p in self.level_acc) >= 16000 * 60:
            self.dbfs = float(dbfs(np.concatenate(self.level_acc)))
            log.info("[%s] nivel último minuto (con ganancia): %.1f dBFS", self.name, self.dbfs)
            self.level_acc = []

    def _log_wake(self, score: float):
        """Puntaje máximo por segundo si pasa de 0.1: sirve para ajustar umbral y ganancia."""
        self.wake_peak = max(self.wake_peak, score)
        if time.monotonic() - self.wake_peak_t >= 1.0:
            if self.wake_peak >= 0.1:
                log.info("[%s] puntaje palabra: %.2f", self.name, self.wake_peak)
                if self.wake_peak < config.WAKE_THRESHOLD:
                    runtime.detection(self.wake_peak, False)
            self.wake_peak, self.wake_peak_t = 0.0, time.monotonic()

    async def play(self, pcm: bytes, text: str) -> bool:
        """Reproduce audio suelto (prueba de voz desde el panel), solo si el satélite está en espera."""
        if self.state != "idle":
            return False
        self.ignore_until = time.monotonic() + len(pcm) / 2 / 16000 + 1.5
        await self.ws.send(json.dumps({"type": "say", "text": text}))
        for i in range(0, len(pcm), 3200):
            await self.ws.send(pcm[i:i + 3200])
        return True

    def close(self):
        runtime.sessions.pop(self.id, None)
        if self.turn:
            self.turn.cancel()


def _query_token(ws) -> str | None:
    try:
        return parse_qs(urlparse(ws.request.path).query).get("token", [None])[0]
    except AttributeError:
        return None


async def handler(ws):
    name = ws.remote_address[0]
    session = Session(ws, name)
    try:
        await session.run()
    except websockets.ConnectionClosed:
        pass
    finally:
        session.close()
        log.info("[%s] desconectado", name)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # el chequeo de SearXNG cada 30 s ensuciaba el log
    settings.load()
    runtime.load_activity()
    log.info("cargando modelos (whisper %s, voz %s, palabra %s)…",
             config.WHISPER_MODEL, config.PIPER_VOICE, config.WAKE_MODEL)
    runtime.use_whisper(config.WHISPER_MODEL)
    runtime.use_voice(config.PIPER_VOICE)
    WakeWord()  # valida que el modelo de la palabra cargue antes de aceptar conexiones
    asyncio.create_task(runtime.wake_ticker())
    await panel.start()
    async with websockets.serve(handler, "0.0.0.0", config.PORT, max_size=None):
        log.info("escuchando en ws://0.0.0.0:%d · palabra «%s» · ganancia %+.0f dB · cerebro %s%s",
                 config.PORT, config.WAKE_PHRASE, config.MIC_GAIN_DB, config.DEEPSEEK_MODEL,
                 "" if config.DEEPSEEK_API_KEY else " (¡falta DEEPSEEK_API_KEY!)")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
