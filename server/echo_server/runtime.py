"""Estado compartido entre el servidor de voz y el panel: modelos cargados, satélites conectados,
puntaje de la palabra en vivo y actividad."""

import asyncio
import collections
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config

log = logging.getLogger("echo")
POOL = ThreadPoolExecutor(max_workers=4)

stt = None                      # Transcriber en uso
tts = None                      # Speaker en uso
sessions: dict = {}             # id → Session conectada
started = time.time()
last_ttft: float | None = None  # última 1.ª palabra de DeepSeek (s)

# --- modelos ------------------------------------------------------------------------------------
_speakers: dict = {}
_lock = threading.Lock()


def speaker(name: str):
    """Speaker por nombre de voz, cargado una vez (también para probar voces sin guardarlas)."""
    from .tts import Speaker
    with _lock:
        if name not in _speakers:
            _speakers[name] = Speaker(name)
        return _speakers[name]


def use_voice(name: str):
    global tts
    tts = speaker(name)


def use_whisper(name: str):
    global stt
    from .stt import Transcriber
    if stt is None or stt.name != name:
        stt = Transcriber(name)


async def reload_models(changed: list[str]):
    loop = asyncio.get_running_loop()
    if "voice" in changed:
        await loop.run_in_executor(POOL, use_voice, config.PIPER_VOICE)
        log.info("voz cambiada a %s", config.PIPER_VOICE)
    if "whisper_model" in changed:
        await loop.run_in_executor(POOL, use_whisper, config.WHISPER_MODEL)
        log.info("whisper cambiado a %s", config.WHISPER_MODEL)


# --- palabra de activación en vivo ---------------------------------------------------------------
BUCKET_S = 0.75
wake_scores = collections.deque([0.0] * 40, maxlen=40)  # máximo por tramo de 0.75 s, todos los satélites
wake_seq = 0
_wake_max = 0.0
detections = collections.deque(maxlen=40)               # {t, score, hit}


def wake_feed(score: float):
    global _wake_max
    _wake_max = max(_wake_max, float(score))  # numpy float32 no es serializable a JSON


def detection(score: float, hit: bool):
    detections.appendleft({"t": time.time(), "score": round(float(score), 2), "hit": hit})


async def wake_ticker():
    global _wake_max, wake_seq
    while True:
        await asyncio.sleep(BUCKET_S)
        wake_scores.append(round(_wake_max, 3))
        wake_seq += 1
        _wake_max = 0.0


# --- actividad ----------------------------------------------------------------------------------
ACTIVITY_FILE = config.DATA_DIR / "activity.jsonl"
KEEP_S = 7 * 86400
activity = collections.deque(maxlen=2000)


def load_activity():
    try:
        lines = ACTIVITY_FILE.read_text().splitlines()
    except FileNotFoundError:
        return
    cutoff = time.time() - KEEP_S
    for line in lines:
        try:
            turn = json.loads(line)
        except ValueError:
            continue
        if turn.get("t", 0) >= cutoff:
            activity.append(turn)
    # Reescribe sin lo viejo.
    ACTIVITY_FILE.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in activity))


def record_turn(turn: dict):
    activity.append(turn)
    if config.KEEP_HISTORY:
        try:
            ACTIVITY_FILE.parent.mkdir(parents=True, exist_ok=True)
            with ACTIVITY_FILE.open("a") as f:
                f.write(json.dumps(turn, ensure_ascii=False, default=float) + "\n")
        except (OSError, TypeError, ValueError) as e:
            log.warning("no pude guardar la actividad: %r", e)
