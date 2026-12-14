"""Ajustes que el panel web cambia en caliente, y los secretos del panel.

Arranque: valores de .env (config.py). Lo que se guarda desde el panel va a DATA_DIR/config.json y
manda sobre .env. Aplicar un ajuste = reasignar el atributo en `config`: el código lee `config.X` en
cada uso, así que vale desde el siguiente turno. Voz y modelo de whisper además recargan el modelo.

Los secretos (clave de DeepSeek puesta desde el panel, hash de la contraseña, token de satélites) van
aparte en DATA_DIR/secrets.json (permisos 600) y la API nunca los devuelve.
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
import time

from . import config

log = logging.getLogger("echo")
CONFIG_FILE = config.DATA_DIR / "config.json"
SECRETS_FILE = config.DATA_DIR / "secrets.json"

# clave del panel → (atributo de config, tipo, rango | opciones | largo máximo)
FIELDS: dict[str, tuple[str, type, object]] = {
    "wake_threshold": ("WAKE_THRESHOLD", float, (0.05, 0.9)),
    "wake_verify": ("WAKE_VERIFY", bool, None),
    "mic_gain_db": ("MIC_GAIN_DB", float, (0, 36)),
    "end_silence_ms": ("END_SILENCE_MS", int, (300, 1500)),
    "followup_window_ms": ("FOLLOWUP_WINDOW_MS", int, (0, 20000)),
    "earcon": ("EARCON", bool, None),
    "whisper_model": ("WHISPER_MODEL", str, ("base", "small")),
    "whisper_prompt": ("WHISPER_PROMPT", str, 600),
    "voice": ("PIPER_VOICE", str, "voice"),
    "voice_speed": ("VOICE_SPEED", float, (0.7, 1.4)),
    "deepseek_model": ("DEEPSEEK_MODEL", str, 60),
    "thinking": ("DEEPSEEK_THINKING", str, ("disabled", "enabled")),
    "assistant_context": ("ASSISTANT_CONTEXT", str, 1500),
    "reply_length": ("REPLY_LENGTH", str, ("corta", "normal", "detallada")),
    "location": ("LOCATION_NAME", str, 80),
    "utc_offset": ("UTC_OFFSET_HOURS", float, (-12, 14)),
    "web_search": ("SEARCH_ENABLED", bool, None),
    "skill_plex": ("SKILL_PLEX", bool, None),
    "skill_descargas": ("SKILL_DESCARGAS", bool, None),
    "skill_red": ("SKILL_RED", bool, None),
    "require_token": ("REQUIRE_TOKEN", bool, None),
    "debug_raw": ("DEBUG_RAW", bool, None),
    "keep_history": ("KEEP_HISTORY", bool, None),
}

last_change: float | None = None  # epoch del último guardado desde el panel
_secrets: dict = {}


def installed_voices() -> list[str]:
    return sorted(p.stem for p in (config.MODELS_DIR / "piper").glob("*.onnx"))


def current() -> dict:
    return {k: getattr(config, attr) for k, (attr, _, _) in FIELDS.items()}


def _coerce(key: str, value):
    attr, typ, rule = FIELDS[key]
    if typ is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{key}: se esperaba sí/no")
        return value
    if typ in (int, float):
        v = typ(value)
        lo, hi = rule
        if not lo <= v <= hi:
            raise ValueError(f"{key}: fuera de rango ({lo}–{hi})")
        return v
    v = str(value).strip()
    if rule == "voice":
        if v not in installed_voices():
            raise ValueError(f"voz no instalada: {v}")
    elif isinstance(rule, tuple):
        if v not in rule:
            raise ValueError(f"{key}: opción no válida")
    elif len(v) > rule:
        raise ValueError(f"{key}: texto demasiado largo")
    return v


def apply(changes: dict) -> list[str]:
    """Valida todo, aplica y guarda. Devuelve las claves que cambiaron de verdad."""
    global last_change
    clean = {}
    for k, v in changes.items():
        if k not in FIELDS:
            raise ValueError(f"ajuste desconocido: {k}")
        clean[k] = _coerce(k, v)
    changed = [k for k, v in clean.items() if getattr(config, FIELDS[k][0]) != v]
    for k in changed:
        setattr(config, FIELDS[k][0], clean[k])
        log.info("ajuste desde el panel: %s = %r", k, clean[k] if k != "assistant_context" else "…")
    if changed:
        saved = _read(CONFIG_FILE)
        saved.update({k: clean[k] for k in changed})
        last_change = time.time()
        saved["_last_change"] = last_change
        _write(CONFIG_FILE, saved)
    return changed


def load():
    """Al arrancar: aplica config.json sobre .env y carga (o crea) los secretos."""
    global last_change, _secrets
    saved = _read(CONFIG_FILE)
    last_change = saved.pop("_last_change", None)
    for k, v in saved.items():
        try:
            if k in FIELDS:
                setattr(config, FIELDS[k][0], _coerce(k, v))
        except ValueError as e:
            log.warning("config.json: se ignora %s (%s)", k, e)
    _secrets = _read(SECRETS_FILE)
    if not _secrets.get("satellite_token"):
        _secrets["satellite_token"] = "ech_" + secrets.token_hex(12)
        _write(SECRETS_FILE, _secrets, private=True)
    if _secrets.get("deepseek_api_key"):
        config.DEEPSEEK_API_KEY = _secrets["deepseek_api_key"]
    if saved:
        log.info("ajustes del panel aplicados: %s", ", ".join(sorted(saved)))


# --- secretos -----------------------------------------------------------------------------------

def satellite_token() -> str:
    return _secrets["satellite_token"]


def regenerate_token() -> str:
    _secrets["satellite_token"] = "ech_" + secrets.token_hex(12)
    _write(SECRETS_FILE, _secrets, private=True)
    return _secrets["satellite_token"]


def set_deepseek_key(key: str):
    key = key.strip()
    if not key or len(key) > 200:
        raise ValueError("clave vacía o demasiado larga")
    _secrets["deepseek_api_key"] = key
    _write(SECRETS_FILE, _secrets, private=True)
    config.DEEPSEEK_API_KEY = key


def has_password() -> bool:
    return bool(_secrets.get("password_hash") or config.PANEL_PASSWORD)


def check_password(pw: str) -> bool:
    h = _secrets.get("password_hash")
    if h:
        salt, digest = h.split("$")
        return hmac.compare_digest(_hash(pw, bytes.fromhex(salt)), digest)
    return bool(config.PANEL_PASSWORD) and hmac.compare_digest(pw.encode(), config.PANEL_PASSWORD.encode())


def set_password(pw: str):
    if len(pw) < 8:
        raise ValueError("la contraseña debe tener al menos 8 caracteres")
    salt = os.urandom(16)
    _secrets["password_hash"] = f"{salt.hex()}${_hash(pw, salt)}"
    _write(SECRETS_FILE, _secrets, private=True)


def _hash(pw: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000).hex()


# --- archivos -----------------------------------------------------------------------------------

def _read(path) -> dict:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        log.warning("%s no es JSON válido: se ignora", path)
        return {}


def _write(path, data: dict, private: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)
