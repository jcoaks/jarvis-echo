"""Registro de skills. Para agregar uno: un módulo con una subclase de Skill y sumarla a ALL."""

import json
import logging

from .base import Skill
from .descargas import DescargasSkill
from .plex import PlexSkill
from .red import RedSkill
from .web import WebSkill

log = logging.getLogger("echo")
ALL: list[Skill] = [WebSkill(), PlexSkill(), DescargasSkill(), RedSkill()]


def active() -> list[Skill]:
    return [s for s in ALL if s.enabled()]


def tools() -> list[dict] | None:
    t = [tool for s in active() for tool in s.tools]
    return t or None


def prompt() -> str:
    return " ".join(s.prompt for s in active() if s.prompt)


def owner(tool_name: str) -> Skill | None:
    return next((s for s in active() if tool_name in s.tool_names()), None)


async def run(tool_name: str, raw_args: str) -> str:
    skill = owner(tool_name)
    if not skill:
        return f"Herramienta no disponible: {tool_name}"
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            raise ValueError
    except ValueError:
        return "Argumentos inválidos."
    try:
        result = await skill.run(tool_name, args)
    except TypeError as e:  # argumentos que la herramienta no acepta
        log.warning("skill %s: argumentos inválidos para %s: %r", skill.id, tool_name, e)
        return "Argumentos inválidos para la herramienta."
    except Exception as e:  # un servicio caído no debe tumbar la respuesta
        log.warning("skill %s: %s falló: %r", skill.id, tool_name, e)
        return f"El servicio de {skill.name} no respondió. Dilo con sencillez."
    log.info("skill %s: %s(%s) → %d caracteres", skill.id, tool_name, raw_args, len(result))
    return result
