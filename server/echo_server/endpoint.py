import webrtcvad
import numpy as np

from . import config

FRAME = 320  # 20 ms


class Endpointer:
    """Decide cuándo terminó la frase: voz detectada seguida de END_SILENCE_MS de silencio."""

    def __init__(self):
        self.vad = webrtcvad.Vad(config.VAD_MODE)
        self.reset()

    def reset(self, no_speech_timeout_ms: int | None = None, min_speech_ms: int = 200):
        self.no_speech_timeout_ms = no_speech_timeout_ms or config.NO_SPEECH_TIMEOUT_MS
        self.min_speech_ms = min_speech_ms
        self.audio: list[np.ndarray] = []
        self.pending = np.zeros(0, dtype=np.int16)
        self.elapsed_ms = 0
        self.speech_ms = 0
        self.silence_ms = 0

    def feed(self, pcm: np.ndarray) -> str | None:
        """Devuelve None (sigue), "end" (frase completa) o "timeout" (nadie habló)."""
        self.audio.append(pcm)
        self.pending = np.concatenate([self.pending, pcm])
        while self.pending.size >= FRAME:
            frame, self.pending = self.pending[:FRAME], self.pending[FRAME:]
            self.elapsed_ms += 20
            if self.vad.is_speech(frame.tobytes(), config.SAMPLE_RATE):
                self.speech_ms += 20
                self.silence_ms = 0
            else:
                self.silence_ms += 20

            if self.speech_ms >= self.min_speech_ms and self.silence_ms >= config.END_SILENCE_MS:
                return "end"
            if self.speech_ms < self.min_speech_ms and self.elapsed_ms >= self.no_speech_timeout_ms:
                return "timeout"
            if self.elapsed_ms >= config.MAX_UTTERANCE_MS:
                return "end"
        return None

    def summary(self) -> str:
        return f"voz {self.speech_ms} ms, total {self.elapsed_ms} ms"

    def utterance(self) -> np.ndarray:
        return np.concatenate(self.audio) if self.audio else np.zeros(0, dtype=np.int16)
