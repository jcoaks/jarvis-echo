import numpy as np
import soxr
from piper_tts import PiperVoice, SynthesisConfig

from . import config


class Speaker:
    """Piper → PCM16 mono 16 kHz (lo que reproduce el Echo)."""

    def __init__(self, name: str):
        self.name = name
        self.voice = PiperVoice.load(str(config.MODELS_DIR / "piper" / f"{name}.onnx"))
        self.rate = self.voice.config.sample_rate

    def synthesize(self, text: str, speed: float | None = None) -> bytes:
        syn = SynthesisConfig(length_scale=1.0 / (speed or config.VOICE_SPEED))
        parts = [chunk.audio_int16_array for chunk in self.voice.synthesize(text, syn_config=syn)]
        if not parts:
            return b""
        audio = np.concatenate(parts).astype(np.float32) / 32768.0
        if self.rate != config.SAMPLE_RATE:
            audio = soxr.resample(audio, self.rate, config.SAMPLE_RATE)
        return (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
