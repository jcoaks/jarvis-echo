import logging
import re

import numpy as np
from faster_whisper import WhisperModel

from . import config

log = logging.getLogger("echo")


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

    def transcribe(self, pcm: np.ndarray, expect_wake: bool = False) -> str:
        audio = pcm.astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(
            audio,
            language="es",
            beam_size=1,
            # Sin reintentos a temperaturas mayores: con audio confuso whisper reintentaba y una
            # frase de 3.4 s tardó 16 s. En voz, mejor el primer resultado (o nada) que esperar.
            temperature=0.0,
            without_timestamps=True,
            # Si viene de la palabra de activación, avisarle a whisper que la frase empieza con ella:
            # sin esto escribe "Echaris" o "Carmis"; con esto, "Hey Jarvis" (medido con voces Piper).
            initial_prompt=f"{config.WAKE_PHRASE}. {config.WHISPER_PROMPT}" if expect_wake else config.WHISPER_PROMPT,
            condition_on_previous_text=False,
            vad_filter=False,
            # Con ruido de fondo whisper entra en bucle ("la casa de la casa de la casa…") y tarda
            # segundos generándolo: una frase de 12 s nunca pasa de ~100 tokens.
            max_new_tokens=120,
        )
        # Whisper inventa texto sobre ruido o silencio: descartar segmentos dudosos.
        segments = list(segments)
        kept = [s.text for s in segments
                if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0)
                and s.compression_ratio <= 2.4]  # muy comprimible = texto en bucle (umbral de OpenAI)
        text = "".join(kept).strip()
        if any(h in text.lower() for h in _HALLUCINATIONS) or _looping(text):
            text = ""
        if not text and segments:  # diagnóstico: qué oyó whisper y por qué se descartó
            for s in segments:
                log.info("whisper descartó: «%.80s» (sin voz %.2f, logprob %.2f, compresión %.2f)",
                         s.text.strip(), s.no_speech_prob, s.avg_logprob, s.compression_ratio)
        return text


def _looping(text: str) -> bool:
    """Texto repetitivo: pocas palabras distintas para su largo, o un trigrama repetido muchas veces."""
    words = re.findall(r"\w+", text.lower())
    if len(words) < 8:
        return False
    if len(set(words)) / len(words) < 0.3:
        return True
    trigrams = [" ".join(words[i:i + 3]) for i in range(len(words) - 2)]
    return max(trigrams.count(t) for t in set(trigrams)) >= 4


# Frases típicas que whisper alucina en español con audio vacío o ruido.
_HALLUCINATIONS = (
    "amara.org",
    "subtítulos realizados",
    "subtitulado por",
    "gracias por ver",
    "suscríbete",
)
