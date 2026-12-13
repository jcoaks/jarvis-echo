"""Contrato de un skill: instrucciones para el modelo, herramientas y cómo ejecutarlas."""

import time
from datetime import datetime, timedelta, timezone

import httpx

from .. import config


class Skill:
    id: str = ""              # también la clave del panel: skill_<id> (salvo "web")
    name: str = ""            # nombre para el panel
    description: str = ""     # una línea para el panel
    filler: str = "Déjame ver."  # se dice si el modelo llama una herramienta sin haber hablado
    prompt: str = ""          # se agrega al system prompt si está activo
    tools: list[dict] = []    # esquemas de function calling (formato OpenAI)
    flag: str = ""            # atributo de config que lo enciende

    def configured(self) -> bool:
        """Tiene lo que necesita (claves, URLs)."""
        return True

    def enabled(self) -> bool:
        return bool(getattr(config, self.flag, True)) and self.configured()

    def tool_names(self) -> set[str]:
        return {t["function"]["name"] for t in self.tools}

    async def run(self, name: str, args: dict) -> str:
        raise NotImplementedError

    async def health(self) -> tuple[bool | None, str]:
        """(ok, detalle) para el panel. None = no aplica."""
        return None, ""


def tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
    }}


async def timed_get(client: httpx.AsyncClient, url: str, **kw) -> tuple[bool, str]:
    t = time.monotonic()
    try:
        r = await client.get(url, timeout=4, **kw)
        ms = round((time.monotonic() - t) * 1000)
        return (r.status_code == 200, f"{ms} ms" if r.status_code == 200 else f"error {r.status_code}")
    except Exception:
        return False, "no responde"


_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]


def local_date(iso_or_epoch) -> str:
    """Fecha en palabras en la zona de la casa: 'sábado 20 de diciembre'."""
    tz = timezone(timedelta(hours=config.UTC_OFFSET_HOURS))
    if isinstance(iso_or_epoch, (int, float)):
        d = datetime.fromtimestamp(iso_or_epoch, tz)
    else:
        d = datetime.fromisoformat(str(iso_or_epoch).replace("Z", "+00:00")).astimezone(tz)
    return f"{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month - 1]}"


def minutes(ms) -> int | None:
    return round(ms / 60000) if ms else None
