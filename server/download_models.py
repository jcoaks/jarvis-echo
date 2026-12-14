"""Descarga los modelos al construir la imagen (openWakeWord, whisper, voz de Piper)."""

import os
import urllib.request
from pathlib import Path

MODELS = Path(os.environ.get("MODELS_DIR", "/models"))

# openWakeWord: modelos base (melspectrogram + embedding) y los preentrenados en inglés.
import openwakeword.utils

openwakeword.utils.download_models()

# faster-whisper (CTranslate2): small por defecto; base como opción rápida en el panel.
from faster_whisper import WhisperModel

for size in ("small", "base"):
    WhisperModel(size, device="cpu", compute_type="int8", download_root=str(MODELS / "whisper"))

# Piper: voces en español incluidas en la imagen (se elige con PIPER_VOICE).
# Catálogo completo: https://huggingface.co/rhasspy/piper-voices (voices.json)
VOICES = {
    "es_AR-daniela-high": "es/es_AR/daniela/high/",   # por defecto: Argentina, alta calidad
    "es_ES-davefx-medium": "es/es_ES/davefx/medium/",  # España, calidad media
    "es_MX-claude-high": "es/es_MX/claude/high/",      # México, alta calidad
    "es_MX-ald-medium": "es/es_MX/ald/medium/",        # México, calidad media
    "es_ES-sharvard-medium": "es/es_ES/sharvard/medium/",  # España, calidad media
    "es_ES-carlfm-x_low": "es/es_ES/carlfm/x_low/",    # España, calidad baja (la más liviana)
}
voice_dir = MODELS / "piper"
voice_dir.mkdir(parents=True, exist_ok=True)
for voice, path in VOICES.items():
    for ext in (".onnx", ".onnx.json"):
        dest = voice_dir / (voice + ext)
        if not dest.exists():
            print("descargando", dest.name)
            urllib.request.urlretrieve(
                f"https://huggingface.co/rhasspy/piper-voices/resolve/main/{path}{voice}{ext}", dest
            )

print("modelos listos en", MODELS)
