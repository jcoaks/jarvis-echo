import numpy as np
from faster_whisper import WhisperModel

from . import config


class Transcriber:
    def __init__(self, name: str):
        self.name = name
        self.model = WhisperModel(
            name,
            device="cpu",
            compute_type="int8",
            cpu_threads=config.WHISPER_THREADS,
            download_root=str(config.MODELS_DIR / "whisper"),
        )

    def transcribe(self, pcm: np.ndarray) -> str:
        audio = pcm.astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(
            audio,
            language="es",
            beam_size=1,
            # Sin reintentos a temperaturas mayores: con audio confuso whisper reintentaba y una
            # frase de 3.4 s tardó 16 s. En voz, mejor el primer resultado (o nada) que esperar.
            temperature=0.0,
            without_timestamps=True,
            initial_prompt=config.WHISPER_PROMPT,
            condition_on_previous_text=False,
            vad_filter=False,
        )
        # Whisper inventa texto sobre ruido o silencio: descartar segmentos dudosos.
        kept = [s.text for s in segments if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)]
        text = "".join(kept).strip()
        if any(h in text.lower() for h in _HALLUCINATIONS):
            return ""
        return text


# Frases típicas que whisper alucina en español con audio vacío o ruido.
_HALLUCINATIONS = (
    "amara.org",
    "subtítulos realizados",
    "subtitulado por",
    "gracias por ver",
    "suscríbete",
)
