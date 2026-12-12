import os
from pathlib import Path


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


PORT = int(os.environ.get("PORT", 8765))
SAMPLE_RATE = 16000
MODELS_DIR = Path(os.environ.get("MODELS_DIR", "/models"))

# El micrófono del Echo llega muy bajo (~-65 dBFS en silencio, ~-45 hablando): se sube antes de todo.
MIC_GAIN_DB = _f("MIC_GAIN_DB", 24)

# Palabra de activación. WAKE_MODEL es un modelo preentrenado de openWakeWord o la ruta a un .onnx propio.
WAKE_MODEL = os.environ.get("WAKE_MODEL", "hey_jarvis")
WAKE_PHRASE = os.environ.get("WAKE_PHRASE", "Hey Jarvis")
# Valor bajo a propósito: con hablantes de español "Hey Jarvis" (modelo entrenado en inglés) puntúa
# entre 0.2 y 0.5 según el intento, y el ruido doméstico medido quedó en ≤0.14.
WAKE_THRESHOLD = _f("WAKE_THRESHOLD", 0.18)

# Diagnóstico: si se define, guarda el audio crudo (sin ganancia) de cada conexión en esa carpeta.
DEBUG_RAW_DIR = os.environ.get("DEBUG_RAW_DIR")

# Fin de frase.
VAD_MODE = int(os.environ.get("VAD_MODE", 2))            # 0-3, más alto = más estricto
END_SILENCE_MS = int(os.environ.get("END_SILENCE_MS", 600))
NO_SPEECH_TIMEOUT_MS = int(os.environ.get("NO_SPEECH_TIMEOUT_MS", 5000))
# Tras cada respuesta sigue escuchando sin palabra de activación (modo conversación).
FOLLOWUP_WINDOW_MS = int(os.environ.get("FOLLOWUP_WINDOW_MS", 7000))
MAX_UTTERANCE_MS = int(os.environ.get("MAX_UTTERANCE_MS", 12000))

# Voz → texto.
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
WHISPER_THREADS = int(os.environ.get("WHISPER_THREADS", 8))
# Vocabulario de la casa para whisper: nombres propios que debe escribir bien (equipos, ciudades,
# servicios). Con esto `small` acierta nombres que sin prompt confunde. `base` sería ~1.3 s más
# rápido pero confunde frases enteras ("A ilus en la casa José fue la…").
WHISPER_PROMPT = os.environ.get(
    "WHISPER_PROMPT",
    "Conversación en español con el asistente de la casa. Plex, la reja, la luz, el internet.",
)

# Contexto del asistente (quién vive, dónde): se agrega al system prompt.
ASSISTANT_CONTEXT = os.environ.get("ASSISTANT_CONTEXT", "Eres el asistente de voz de una casa.")
# Zona horaria para decirle al modelo la fecha y hora (horas respecto de UTC, sin horario de verano).
UTC_OFFSET_HOURS = _f("UTC_OFFSET_HOURS", -4)
LOCATION_NAME = os.environ.get("LOCATION_NAME", "")  # p. ej. "Caracas"; vacío = no se menciona

# Cerebro: DeepSeek directo (API compatible con OpenAI).
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
# Razonamiento apagado: con effort "low" igual pensaba en silencio (1.ª palabra 0.9–3.2 s, y a veces
# gastaba todo max_tokens sin responder). Apagado: 0.5–0.7 s (medido dic 2026).
DEEPSEEK_THINKING = os.environ.get("DEEPSEEK_THINKING", "disabled")  # "disabled" | "enabled"
DEEPSEEK_EFFORT = os.environ.get("DEEPSEEK_EFFORT", "low")  # solo aplica con razonamiento encendido
HISTORY_TURNS = int(os.environ.get("HISTORY_TURNS", 6))
HISTORY_TTL_S = int(os.environ.get("HISTORY_TTL_S", 300))

# Búsqueda web (SearXNG en el mismo compose). Vacío = sin búsqueda.
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://searxng:8080")
SEARCH_LANGUAGE = os.environ.get("SEARCH_LANGUAGE", "es")
SEARCH_RESULTS = int(os.environ.get("SEARCH_RESULTS", 5))
SEARCH_TIMEOUT_S = _f("SEARCH_TIMEOUT_S", 5)

# Texto → voz.
# Voces incluidas en la imagen: ver VOICES en download_models.py.
PIPER_VOICE = MODELS_DIR / "piper" / os.environ.get("PIPER_VOICE", "es_AR-daniela-high.onnx")
