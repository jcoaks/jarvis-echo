import numpy as np
import soxr
from piper import PiperVoice

from . import config


class Speaker:
    """Piper → PCM16 mono 16 kHz (lo que reproduce el Echo)."""

    def __init__(self):
        self.voice = PiperVoice.load(str(config.PIPER_VOICE))
        self.rate = self.voice.config.sample_rate

    def synthesize(self, text: str) -> bytes:
        parts = [chunk.audio_int16_array for chunk in self.voice.synthesize(text)]
        if not parts:
            return b""
        audio = np.concatenate(parts).astype(np.float32) / 32768.0
        if self.rate != config.SAMPLE_RATE:
            audio = soxr.resample(audio, self.rate, config.SAMPLE_RATE)
        return (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
