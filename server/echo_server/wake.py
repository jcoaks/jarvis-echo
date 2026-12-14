import re
import unicodedata
from difflib import SequenceMatcher

import numpy as np
from openwakeword.model import Model

from . import config

CHUNK = 1280  # 80 ms a 16 kHz: lo que espera openWakeWord


class WakeWord:
    """Detector por conexión: acumula audio y evalúa en bloques de 80 ms."""

    def __init__(self):
        self.model = Model(wakeword_models=[config.WAKE_MODEL], inference_framework="onnx")
        self.buf = np.zeros(0, dtype=np.int16)

    def feed(self, pcm: np.ndarray) -> float:
        """Devuelve la puntuación máxima vista en este bloque (0 si aún no hay 80 ms)."""
        self.buf = np.concatenate([self.buf, pcm])
        best = 0.0
        while self.buf.size >= CHUNK:
            chunk, self.buf = self.buf[:CHUNK], self.buf[CHUNK:]
            scores = self.model.predict(chunk)
            best = max(best, max(scores.values(), default=0.0))
        return best

    def reset(self):
        self.model.reset()
        self.buf = np.zeros(0, dtype=np.int16)


# --- verificación con whisper ---------------------------------------------------------------------
# openWakeWord con "Hey Jarvis" (entrenado en inglés) puntúa casi igual la voz de la casa que una
# conversación cualquiera. Por eso cada activación se confirma con la transcripción: whisper oye
# también los WAKE_PREROLL_MS previos y la palabra tiene que aparecer al principio.

_WORD = re.compile(r"[a-zñ]+")
_HEY = {"hey", "hei", "jey"}


def _norm(s: str) -> str:
    """Minúsculas sin tildes, letra por letra: mismo largo que el original para poder cortarlo."""
    return "".join(unicodedata.normalize("NFD", c)[0] for c in s.lower())


def _like(word: str, target: str) -> bool:
    return SequenceMatcher(None, word, target).ratio() >= 0.6


def strip_wake(text: str, phrase: str | None = None) -> str | None:
    """Quita la palabra de activación del principio. None si no aparece (activación falsa).

    Tolera cómo la escribe whisper ("Hey, Jardis", "Harvis", "Javi"). Lo anterior a la palabra
    (restos de otra conversación en el pre-roll) también se descarta.
    """
    key = max(_WORD.findall(_norm(phrase or config.WAKE_PHRASE)), key=len)  # "jarvis"
    words = list(_WORD.finditer(_norm(text)))
    for m in words[:8]:
        w = m.group()
        if w in _HEY or (len(w) >= 3 and _like(w, key)):
            end = m.end()
            # "hey" suelto: si la siguiente palabra es la clave mal escrita, quitarla también
            nxt = next((n for n in words if n.start() >= end), None)
            if w in _HEY and nxt and _like(nxt.group(), key):
                end = nxt.end()
            return text[end:].lstrip(" ,.!?:;-").strip()
    return None
