"""Plex: qué hay en la biblioteca, qué ver, qué se está viendo. Solo lectura."""

import json
import random
import unicodedata

import httpx

from .. import config
from .base import Skill, local_date, minutes, timed_get, tool

# Géneros de Plex (vienen en inglés) ← cómo se dicen en español.
GENEROS = {
    "accion": "Action", "aventura": "Adventure", "animacion": "Animation", "animada": "Animation",
    "dibujos": "Animation", "biografia": "Biography", "comedia": "Comedy", "crimen": "Crime",
    "policial": "Crime", "documental": "Documentary", "drama": "Drama", "familia": "Family",
    "familiar": "Family", "infantil": "Family", "fantasia": "Fantasy", "historia": "History",
    "historica": "History", "terror": "Horror", "miedo": "Horror", "horror": "Horror", "musical": "Music",
    "musica": "Music", "misterio": "Mystery", "romance": "Romance", "romantica": "Romance",
    "ciencia ficcion": "Science Fiction", "ficcion": "Science Fiction", "suspenso": "Thriller",
    "suspense": "Thriller", "thriller": "Thriller", "guerra": "War", "belica": "War", "western": "Western",
    "vaqueros": "Western", "deporte": "Sport", "deportes": "Sport",
}

_TIPO = {"type": "string", "enum": ["pelicula", "serie"], "description": "Película o serie."}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip()


def _out(data) -> str:
    return json.dumps(data, ensure_ascii=False)[:2500]


class PlexSkill(Skill):
    id = "plex"
    name = "Plex"
    description = "Qué hay en la biblioteca, qué ver, de qué trata, qué se está viendo."
    flag = "SKILL_PLEX"
    prompt = ("Tienes acceso a la biblioteca de Plex de la casa (herramientas plex_*). Úsalas cuando "
              "pregunten si tienen algo, qué hay nuevo, qué ver, de qué trata algo o qué se está viendo. "
              "Para recomendar usa plex_sugerir y elige solo entre lo que devuelve (dos o tres opciones con "
              "su duración). Los resúmenes vienen en inglés: cuéntalos en español con tus palabras y breve. "
              "Lo visto y lo no visto corresponde a la cuenta de Plex de la casa. Di los títulos como están; "
              "no leas años ni datos que no aporten. No puedes reproducir nada en la tele: no ofrezcas ponerlo.")
    tools = [
        tool("plex_buscar", "Busca en Plex si una película o serie está disponible para ver. Con temporada y "
             "episodio dice si ese episodio está.", {
                 "nombre": {"type": "string"},
                 "temporada": {"type": "integer"}, "episodio": {"type": "integer"},
             }, ["nombre"]),
        tool("plex_recientes", "Lo último que se agregó a Plex.", {
            "tipo": {"type": "string", "enum": ["pelicula", "serie", "todo"]},
        }),
        tool("plex_sugerir", "Lista de candidatos de la biblioteca para recomendar qué ver, filtrados.", {
            "tipo": _TIPO,
            "genero": {"type": "string", "description": "En español, p. ej. 'terror', 'comedia'. Opcional."},
            "sin_ver": {"type": "boolean", "description": "Solo lo que no se ha visto. Por defecto true."},
            "max_minutos": {"type": "integer", "description": "Duración máxima, para 'algo corto'."},
        }, ["tipo"]),
        tool("plex_info", "Detalles de un título de la biblioteca: de qué trata, duración, director, actores, "
             "calificación y si ya se vio.", {"nombre": {"type": "string"}}, ["nombre"]),
        tool("plex_seguir_viendo", "Para «en qué capítulo voy de…», «qué estaba viendo» o «qué me falta ver»: "
             "lo que quedó a medias y el próximo episodio por ver de cada serie en curso."),
        tool("plex_reproduciendo", "Qué se está reproduciendo ahora mismo en Plex, en qué equipo y cuánto va."),
    ]

    def configured(self) -> bool:
        return bool(config.PLEX_TOKEN)

    async def _get(self, path: str, **params) -> dict:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"{config.PLEX_URL}{path}", params=params,
                            headers={"X-Plex-Token": config.PLEX_TOKEN, "Accept": "application/json"})
            r.raise_for_status()
            return r.json().get("MediaContainer", {})

    async def health(self):
        async with httpx.AsyncClient() as c:
            return await timed_get(c, f"{config.PLEX_URL}/identity", headers={"X-Plex-Token": config.PLEX_TOKEN})

    async def run(self, name: str, args: dict) -> str:
        return _out(await getattr(self, "_" + name)(**args))

    # --- herramientas -----------------------------------------------------------------------------

    async def _search(self, nombre: str) -> list[dict]:
        c = await self._get("/hubs/search", query=nombre, limit=8)
        return [i for h in c.get("Hub", []) for i in h.get("Metadata", []) if i.get("type") in ("movie", "show")]

    async def _plex_buscar(self, nombre: str, temporada: int | None = None, episodio: int | None = None):
        out = []
        for i in await self._search(nombre):
            item = {"titulo": i["title"], "año": i.get("year"), "tipo": "película" if i["type"] == "movie" else "serie"}
            if i["type"] == "movie":
                item["minutos"] = minutes(i.get("duration"))
                item["vista"] = bool(i.get("viewCount"))
            else:
                item["temporadas"] = i.get("childCount")
                item["episodios"] = i.get("leafCount")
                item["episodios_vistos"] = i.get("viewedLeafCount")
                if temporada is not None and episodio is not None:
                    leaves = await self._get(f"/library/metadata/{i['ratingKey']}/allLeaves")
                    item["episodio_pedido_disponible"] = any(
                        e.get("parentIndex") == temporada and e.get("index") == episodio
                        for e in leaves.get("Metadata", []))
            out.append(item)
        return {"resultados": out} if out else {"resultados": [], "nota": "No está en Plex."}

    async def _plex_recientes(self, tipo: str = "todo"):
        c = await self._get("/library/recentlyAdded", **{"X-Plex-Container-Size": 25})
        out = []
        for i in c.get("Metadata", []):
            t = i.get("type")
            if t == "movie" and tipo in ("pelicula", "todo"):
                out.append({"pelicula": i["title"], "agregada": local_date(i.get("addedAt", 0))})
            elif t in ("season", "episode", "show") and tipo in ("serie", "todo"):
                serie = i.get("parentTitle") if t == "season" else i.get("grandparentTitle") if t == "episode" else i["title"]
                out.append({"serie": serie, "que": i.get("title"), "agregada": local_date(i.get("addedAt", 0))})
            if len(out) >= 8:
                break
        return {"recientes": out}

    async def _sections(self, kind: str) -> list[str]:
        c = await self._get("/library/sections")
        return [d["key"] for d in c.get("Directory", []) if d.get("type") == kind]

    async def _plex_sugerir(self, tipo: str, genero: str | None = None, sin_ver: bool = True,
                            max_minutos: int | None = None):
        kind = "movie" if tipo == "pelicula" else "show"
        items = []
        for key in await self._sections(kind):
            items += (await self._get(f"/library/sections/{key}/all")).get("Metadata", [])
        wanted = None
        if genero:
            g = _norm(genero)
            wanted = GENEROS.get(g) or next((v for k, v in GENEROS.items() if k in g), None) or genero.title()
            items = [i for i in items if any(x["tag"].lower() == wanted.lower() for x in i.get("Genre", []))]
        if sin_ver:
            items = [i for i in items if (not i.get("viewCount") if kind == "movie"
                                          else (i.get("viewedLeafCount") or 0) < (i.get("leafCount") or 1))]
        if max_minutos and kind == "movie":
            items = [i for i in items if (minutes(i.get("duration")) or 999) <= max_minutos]
        random.shuffle(items)
        items.sort(key=lambda i: -(i.get("audienceRating") or 0))
        out = [{"titulo": i["title"], "año": i.get("year"), "minutos": minutes(i.get("duration")) if kind == "movie" else None,
                "temporadas": i.get("childCount") if kind == "show" else None,
                "generos": [x["tag"] for x in i.get("Genre", [])][:3], "puntaje": i.get("audienceRating"),
                "resumen": (i.get("summary") or "")[:140]} for i in items[:12]]
        return {"candidatos": out, "genero_usado": wanted} if out else {"candidatos": [], "nota": "No hay títulos con ese filtro."}

    async def _plex_info(self, nombre: str):
        found = await self._search(nombre)
        if not found:
            return {"nota": "No está en Plex."}
        m = (await self._get(f"/library/metadata/{found[0]['ratingKey']}")).get("Metadata", [{}])[0]
        info = {"titulo": m.get("title"), "año": m.get("year"), "resumen": (m.get("summary") or "")[:500],
                "generos": [x["tag"] for x in m.get("Genre", [])], "puntaje": m.get("audienceRating"),
                "clasificacion": m.get("contentRating")}
        if m.get("type") == "movie":
            info |= {"minutos": minutes(m.get("duration")), "vista": bool(m.get("viewCount")),
                     "director": [x["tag"] for x in m.get("Director", [])][:2],
                     "actores": [x["tag"] for x in m.get("Role", [])][:4]}
        else:
            info |= {"temporadas": m.get("childCount"), "episodios": m.get("leafCount"),
                     "episodios_vistos": m.get("viewedLeafCount"), "actores": [x["tag"] for x in m.get("Role", [])][:4]}
        return info

    async def _plex_seguir_viendo(self):
        c = await self._get("/library/onDeck")
        out = []
        for i in c.get("Metadata", [])[:6]:
            if i.get("type") == "episode":
                out.append({"serie": i.get("grandparentTitle"), "temporada": i.get("parentIndex"),
                            "episodio": i.get("index"), "titulo": i.get("title"),
                            "a_medias": bool(i.get("viewOffset"))})
            else:
                out.append({"pelicula": i.get("title"), "a_medias": bool(i.get("viewOffset")),
                            "minutos_restantes": minutes((i.get("duration") or 0) - (i.get("viewOffset") or 0))})
        return {"seguir_viendo": out}

    async def _plex_reproduciendo(self):
        c = await self._get("/status/sessions")
        out = []
        for i in c.get("Metadata", []):
            title = (f"{i.get('grandparentTitle')} T{i.get('parentIndex')}E{i.get('index')}"
                     if i.get("type") == "episode" else i.get("title"))
            pct = round(100 * (i.get("viewOffset") or 0) / i["duration"]) if i.get("duration") else None
            out.append({"que": title, "equipo": (i.get("Player") or {}).get("title"),
                        "estado": (i.get("Player") or {}).get("state"), "porcentaje": pct})
        return {"reproduciendo": out} if out else {"reproduciendo": [], "nota": "Nadie está viendo nada."}
