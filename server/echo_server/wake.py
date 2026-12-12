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
