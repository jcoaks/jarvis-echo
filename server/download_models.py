"""Descarga los modelos al construir la imagen (openWakeWord, whisper, voz de Piper)."""

import os
import urllib.request
from pathlib import Path

MODELS = Path(os.environ.get("MODELS_DIR", "/models"))

# openWakeWord: modelos base (melspectrogram + embedding) y los preentrenados en inglés.
import openwakeword.utils

openwakeword.utils.download_models()

# faster-whisper small (CTranslate2).
from faster_whisper import WhisperModel

WhisperModel("small", device="cpu", compute_type="int8", download_root=str(MODELS / "whisper"))

# Piper: voz en español de España "davefx" (calidad media, 22.05 kHz).
voice_dir = MODELS / "piper"
voice_dir.mkdir(parents=True, exist_ok=True)
base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/es/es_ES/davefx/medium/"
for name in ("es_ES-davefx-medium.onnx", "es_ES-davefx-medium.onnx.json"):
    dest = voice_dir / name
    if not dest.exists():
        print("descargando", name)
        urllib.request.urlretrieve(base + name, dest)

print("modelos listos en", MODELS)
