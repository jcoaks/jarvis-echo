"""Búsqueda web con SearXNG (antes vivía directo en brain.py)."""

from .. import config, search
from .base import Skill, timed_get

import httpx


class WebSkill(Skill):
    id = "web"
    name = "Búsqueda web"
    description = "SearXNG propio: noticias, resultados, precios, clima."
    filler = "Déjame buscarlo."
    flag = "SEARCH_ENABLED"
    prompt = ("Para datos actuales (noticias, resultados, precios, clima, eventos) usa la herramienta "
              "buscar_web y responde con lo encontrado, sin leer direcciones web ni nombres de páginas; "
              "si no encuentras el dato, dilo.")
    tools = [search.TOOL]

    def configured(self) -> bool:
        return bool(config.SEARXNG_URL)

    async def run(self, name: str, args: dict) -> str:
        consulta = str(args.get("consulta", "")).strip()
        return await search.buscar_web(consulta) if consulta else "Falta la consulta."

    async def health(self):
        async with httpx.AsyncClient() as c:
            return await timed_get(c, f"{config.SEARXNG_URL}/healthz")
