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
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import websockets

from . import config
from .audio import apply_gain, dbfs, earcon

EARCON = earcon()
from .brain import Brain, describe_error
from .endpoint import Endpointer
from .stt import Transcriber
from .tts import Speaker
from .wake import WakeWord

log = logging.getLogger("echo")
POOL = ThreadPoolExecutor(max_workers=4)
STT: Transcriber
TTS: Speaker


def state_msg(state: str, user: str = "", reply: str = "", hint: str = "") -> str:
    return json.dumps({"type": "state", "state": state, "user": user, "reply": reply, "hint": hint})


class Session:
    def __init__(self, ws, name: str):
        self.ws = ws
        self.name = name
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

    async def run(self):
        hello = json.loads(await self.ws.recv())
        log.info("[%s] conectado: %s", self.name, hello)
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
        if not config.DEBUG_RAW_DIR:
            return None
        import wave
        from pathlib import Path
        path = Path(config.DEBUG_RAW_DIR) / f"raw_{time.strftime('%Y%m%d_%H%M%S')}.wav"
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
            score = self.wake.feed(pcm)
            self._log_wake(score)
            if score >= config.WAKE_THRESHOLD:
                log.info("[%s] palabra de activación (%.2f)", self.name, score)
                await self.start_listening()
        elif self.state == "listening":
            result = self.endpoint.feed(pcm)
            if result:
                log.info("[%s] fin de escucha: %s (%s)", self.name, result, self.endpoint.summary())
            if result == "timeout":
                await self.go_idle()
            elif result == "end":
                audio = self.endpoint.utterance()
                self.state = "thinking"
                self.turn = asyncio.create_task(self.answer(audio, time.monotonic()))
        # thinking / speaking: el audio se descarta

    async def start_listening(self, followup: bool = False, reply: str = ""):
        self.wake.reset()
        self.endpoint.reset(config.FOLLOWUP_WINDOW_MS if followup else None)
        self.state = "listening"
        await self.ws.send(state_msg("listening", reply=reply))

    async def go_idle(self):
        self.wake.reset()
        self.state = "idle"
        await self.ws.send(state_msg("idle"))

    async def answer(self, audio: np.ndarray, t_end: float):
        loop = asyncio.get_running_loop()
        try:
            await self.ws.send(state_msg("thinking"))
            await self.ws.send(EARCON)  # "te escuché", mientras whisper trabaja
            text = await loop.run_in_executor(POOL, STT.transcribe, audio)
            t_stt = time.monotonic()
            log.info("[%s] «%s» (%.1fs de audio, stt %.2fs)", self.name, text, audio.size / 16000, t_stt - t_end)
            if t_stt - t_end > 4:
                log.warning("[%s] whisper lento: %.1fs", self.name, t_stt - t_end)
            if not text:
                await self.go_idle()
                return
            await self.ws.send(state_msg("thinking", user=text))

            reply, t_first = "", None
            play_end = 0.0  # estimación de cuándo termina de sonar, por si el Echo no avisa

            async def send_audio(pcm: bytes, sentence: str):
                nonlocal play_end
                # Marca de texto en orden con el audio: el Echo la muestra cuando esa frase empieza a sonar.
                await self.ws.send(json.dumps({"type": "say", "text": sentence}))
                for i in range(0, len(pcm), 3200):  # bloques de 100 ms
                    await self.ws.send(pcm[i:i + 3200])
                play_end = max(play_end, time.monotonic()) + len(pcm) / 2 / 16000

            try:
                async for sentence in self.brain.reply(text):
                    reply = f"{reply} {sentence}".strip()
                    t_sentence = time.monotonic()
                    pcm = await loop.run_in_executor(POOL, TTS.synthesize, sentence)
                    if t_first is None:
                        t_first = time.monotonic()
                        self.state = "speaking"
                        ttft = (self.brain.t_first_token or t_sentence) - t_stt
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
                pcm = await loop.run_in_executor(POOL, TTS.synthesize, reply)
                self.state = "speaking"
                await self.ws.send(state_msg("speaking", user=text, reply=reply))
                await send_audio(pcm, reply)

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

            # Modo conversación: tras cada respuesta, escuchar sin palabra de activación.
            # Si nadie habla en FOLLOWUP_WINDOW_MS, el endpointer da "timeout" y vuelve a idle.
            await self.start_listening(followup=True, reply=reply)
        except websockets.ConnectionClosed:
            pass

    def _log_level(self, pcm: np.ndarray):
        self.level_acc.append(pcm)
        if sum(p.size for p in self.level_acc) >= 16000 * 60:
            log.info("[%s] nivel último minuto (con ganancia): %.1f dBFS", self.name, dbfs(np.concatenate(self.level_acc)))
            self.level_acc = []

    def _log_wake(self, score: float):
        """Puntaje máximo por segundo si pasa de 0.1: sirve para ajustar umbral y ganancia."""
        self.wake_peak = max(self.wake_peak, score)
        if time.monotonic() - self.wake_peak_t >= 1.0:
            if self.wake_peak >= 0.1:
                log.info("[%s] puntaje palabra: %.2f", self.name, self.wake_peak)
            self.wake_peak, self.wake_peak_t = 0.0, time.monotonic()

    def close(self):
        if self.turn:
            self.turn.cancel()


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
    global STT, TTS
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("cargando modelos (whisper %s, voz %s, palabra %s)…",
             config.WHISPER_MODEL, config.PIPER_VOICE.name, config.WAKE_MODEL)
    STT = Transcriber()
    TTS = Speaker()
    WakeWord()  # valida que el modelo de la palabra cargue antes de aceptar conexiones
    async with websockets.serve(handler, "0.0.0.0", config.PORT, max_size=None):
        log.info("escuchando en ws://0.0.0.0:%d · palabra «%s» · ganancia %+.0f dB · cerebro %s%s",
                 config.PORT, config.WAKE_PHRASE, config.MIC_GAIN_DB, config.DEEPSEEK_MODEL,
                 "" if config.DEEPSEEK_API_KEY else " (¡falta DEEPSEEK_API_KEY!)")
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
