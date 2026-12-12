"""Búsqueda web con SearXNG propio (contenedor `searxng`, sin claves ni cuotas)."""

import logging

import httpx

from . import config

log = logging.getLogger("echo")

TOOL = {
    "type": "function",
    "function": {
        "name": "buscar_web",
        "description": (
            "Busca en internet información actual o que no sabes: noticias, resultados deportivos, "
            "precios, horarios, clima, eventos recientes, datos de personas o lugares. No la uses "
            "para conversación ni para conocimiento general que ya tienes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "consulta": {"type": "string", "description": "Búsqueda corta, como la escribirías en Google."}
            },
            "required": ["consulta"],
        },
    },
}


async def buscar_web(consulta: str) -> str:
    """Devuelve los mejores resultados en texto compacto para el modelo."""
    try:
        async with httpx.AsyncClient(timeout=config.SEARCH_TIMEOUT_S) as client:
            r = await client.get(
                f"{config.SEARXNG_URL}/search",
                params={"q": consulta, "format": "json", "language": config.SEARCH_LANGUAGE},
            )
            r.raise_for_status()
            data = r.json()
    except Exception as e:  # la búsqueda no debe tumbar la respuesta
        log.warning("búsqueda falló (%r): %r", consulta, e)
        return "La búsqueda no funcionó en este momento."

    lines = [f"Respuesta directa: {a}" for a in data.get("answers", [])[:2]]
    for box in data.get("infoboxes", [])[:1]:
        lines.append(f"{box.get('infobox', '')}: {box.get('content', '')}"[:500])
    for res in data.get("results", [])[: config.SEARCH_RESULTS]:
        fecha = f" ({res['publishedDate'][:10]})" if res.get("publishedDate") else ""
        lines.append(f"- {res.get('title', '')}{fecha}: {res.get('content', '')}")
    text = "\n".join(lines)[:2500]
    log.info("búsqueda «%s»: %d resultados", consulta, len(data.get("results", [])))
    return text or "No encontré resultados."
