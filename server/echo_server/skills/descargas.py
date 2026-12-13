"""Descargas: películas (Radarr) y series (Sonarr). Misma lógica que el bot de Telegram de starr-server,
adaptada a voz y asíncrona. No toca la configuración de Radarr/Sonarr: solo agrega y busca."""

import asyncio
import math
import json
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import httpx

from .. import config
from .base import Skill, local_date, timed_get, tool


def _out(data) -> str:
    return json.dumps(data, ensure_ascii=False)[:2500]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if c.isalnum() or c == " ").strip()


class DescargasSkill(Skill):
    id = "descargas"
    name = "Descargas"
    description = "Pedir películas y series (Radarr y Sonarr), ver cómo van y cuándo sale lo próximo."
    flag = "SKILL_DESCARGAS"
    prompt = ("Puedes descargar películas y series para Plex. Antes de descargar usa buscar_para_descargar. "
              "Si hay un resultado claramente correcto, descárgalo sin preguntar y di qué agregaste. Si hay "
              "varios posibles (remakes, años distintos, nombres parecidos), pregunta cuál en una frase con "
              "las opciones y sus años. Si ya está en la biblioteca, dilo. Las series se descargan completas "
              "salvo que pidan solo lo nuevo; para un episodio puntual usa descargar_episodio. Para saber "
              "cómo va una descarga usa estado_descargas; para cuándo sale un capítulo, proximos_episodios.")
    tools = [
        tool("buscar_para_descargar", "Busca una película o serie para descargar. Devuelve opciones con año, "
             "id y si ya está en la biblioteca.", {
                 "nombre": {"type": "string"},
                 "tipo": {"type": "string", "enum": ["pelicula", "serie"]},
             }, ["nombre", "tipo"]),
        tool("descargar_pelicula", "Agrega una película a Radarr y empieza a descargarla.",
             {"tmdb_id": {"type": "integer"}}, ["tmdb_id"]),
        tool("descargar_serie", "Agrega una serie a Sonarr y empieza a descargarla.", {
            "tvdb_id": {"type": "integer"},
            "solo_nuevos": {"type": "boolean", "description": "true = solo los episodios que vayan saliendo."},
        }, ["tvdb_id"]),
        tool("descargar_episodio", "Descarga un episodio puntual de una serie (la agrega si hace falta, "
             "sin bajar el resto).", {
                 "tvdb_id": {"type": "integer"}, "temporada": {"type": "integer"}, "episodio": {"type": "integer"},
             }, ["tvdb_id", "temporada", "episodio"]),
        tool("estado_descargas", "Qué se está descargando, cuánto va y cuánto falta."),
        tool("proximos_episodios", "Próximos episodios de las series que se siguen, o de una en particular.",
             {"serie": {"type": "string", "description": "Opcional."}}),
    ]

    def configured(self) -> bool:
        return bool(config.RADARR_API_KEY and config.SONARR_API_KEY)

    async def _req(self, app: str, method: str, path: str, **kw):
        url, key = ((config.RADARR_URL, config.RADARR_API_KEY) if app == "radarr"
                    else (config.SONARR_URL, config.SONARR_API_KEY))
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.request(method, f"{url}/api/v3{path}", headers={"X-Api-Key": key}, **kw)
        return r

    async def _get(self, app: str, path: str, **params):
        r = await self._req(app, "GET", path, params=params)
        r.raise_for_status()
        return r.json()

    async def health(self):
        async with httpx.AsyncClient() as c:
            ok_r, d_r = await timed_get(c, f"{config.RADARR_URL}/api/v3/system/status",
                                        headers={"X-Api-Key": config.RADARR_API_KEY})
            ok_s, d_s = await timed_get(c, f"{config.SONARR_URL}/api/v3/system/status",
                                        headers={"X-Api-Key": config.SONARR_API_KEY})
        return ok_r and ok_s, f"Radarr {d_r} · Sonarr {d_s}"

    async def run(self, name: str, args: dict) -> str:
        return _out(await getattr(self, "_" + name)(**args))

    # --- herramientas -----------------------------------------------------------------------------

    async def _buscar_para_descargar(self, nombre: str, tipo: str):
        if tipo == "pelicula":
            res = await self._get("radarr", "/movie/lookup", term=nombre)
            return {"opciones": [{"titulo": m["title"], "año": m.get("year"), "tmdb_id": m["tmdbId"],
                                  "en_biblioteca": bool(m.get("id")), "descargada": bool(m.get("hasFile")),
                                  "resumen": (m.get("overview") or "")[:120]} for m in res[:4]]}
        res = await self._get("sonarr", "/series/lookup", term=nombre)
        return {"opciones": [{"titulo": s["title"], "año": s.get("year"), "tvdb_id": s["tvdbId"],
                              "temporadas": len([x for x in s.get("seasons", []) if x.get("seasonNumber")]),
                              "en_biblioteca": bool(s.get("id")), "estado": s.get("status"),
                              "resumen": (s.get("overview") or "")[:120]} for s in res[:4]]}

    async def _root(self, app: str) -> str:
        return (await self._get(app, "/rootfolder"))[0]["path"]

    async def _descargar_pelicula(self, tmdb_id: int):
        m = await self._get("radarr", "/movie/lookup/tmdb", tmdbId=tmdb_id)
        if m.get("id"):
            return {"resultado": f"{m['title']} ya está en la biblioteca" + (" y descargada." if m.get("hasFile") else "; se está buscando.")}
        r = await self._req("radarr", "POST", "/movie", json={
            "title": m["title"], "tmdbId": tmdb_id, "year": m.get("year"),
            "qualityProfileId": config.QUALITY_PROFILE_ID, "rootFolderPath": await self._root("radarr"),
            "monitored": True, "addOptions": {"searchForMovie": True},
        })
        if r.status_code == 400 and "already" in r.text.lower():
            return {"resultado": f"{m['title']} ya estaba en la biblioteca."}
        r.raise_for_status()
        return {"resultado": f"{m['title']} ({m.get('year')}) agregada; empieza a descargarse."}

    async def _series_lookup(self, tvdb_id: int) -> dict:
        return (await self._get("sonarr", "/series/lookup", term=f"tvdb:{tvdb_id}"))[0]

    async def _add_series(self, s: dict, solo_nuevos: bool):
        r = await self._req("sonarr", "POST", "/series", json={
            "title": s["title"], "tvdbId": s["tvdbId"], "qualityProfileId": config.QUALITY_PROFILE_ID,
            "rootFolderPath": await self._root("sonarr"), "monitored": True, "seasonFolder": True,
            "addOptions": {"monitor": "future" if solo_nuevos else "all", "searchForMissingEpisodes": not solo_nuevos},
        })
        if r.status_code == 400 and "already" in r.text.lower():
            return None
        r.raise_for_status()
        return r.json()

    async def _descargar_serie(self, tvdb_id: int, solo_nuevos: bool = False):
        s = await self._series_lookup(tvdb_id)
        if s.get("id"):
            return {"resultado": f"{s['title']} ya está en la biblioteca."}
        await self._add_series(s, solo_nuevos)
        return {"resultado": f"{s['title']} agregada; " + ("se bajarán los episodios nuevos que salgan."
                                                          if solo_nuevos else "empieza a descargarse completa.")}

    async def _descargar_episodio(self, tvdb_id: int, temporada: int, episodio: int):
        s = await self._series_lookup(tvdb_id)
        series_id = s.get("id")
        if not series_id:
            added = await self._add_series(s, solo_nuevos=True)  # sin bajar lo anterior
            series_id = added["id"] if added else None
        if not series_id:
            return {"error": "No pude agregar la serie."}
        ep = None
        for _ in range(8):  # Sonarr carga los episodios en segundo plano al agregar la serie
            eps = await self._get("sonarr", "/episode", seriesId=series_id)
            ep = next((e for e in eps if e["seasonNumber"] == temporada and e["episodeNumber"] == episodio), None)
            if ep or eps:
                break
            await asyncio.sleep(1)
        if not ep:
            return {"error": f"{s['title']} no tiene temporada {temporada} episodio {episodio}."}
        if ep.get("hasFile"):
            return {"resultado": f"Ese episodio de {s['title']} ya está descargado."}
        ep["monitored"] = True
        await self._req("sonarr", "PUT", f"/episode/{ep['id']}", json=ep)
        r = await self._req("sonarr", "POST", "/command", json={"name": "EpisodeSearch", "episodeIds": [ep["id"]]})
        r.raise_for_status()
        return {"resultado": f"Buscando {s['title']}, temporada {temporada} episodio {episodio}: «{ep.get('title', '')}»."}

    async def _estado_descargas(self):
        out = []
        q = await self._get("radarr", "/queue", includeMovie="true", pageSize=20)
        for i in q.get("records", []):
            out.append(self._queue_item((i.get("movie") or {}).get("title") or i.get("title"), i))
        q = await self._get("sonarr", "/queue", includeSeries="true", includeEpisode="true", pageSize=20)
        for i in q.get("records", []):
            s, e = i.get("series") or {}, i.get("episode") or {}
            name = f"{s.get('title', i.get('title'))} T{e.get('seasonNumber')}E{e.get('episodeNumber')}" if e else i.get("title")
            out.append(self._queue_item(name, i))
        return {"descargando": out[:8], "total": len(out)} if out else {"descargando": [], "nota": "No hay nada descargándose."}

    @staticmethod
    def _queue_item(name, i):
        size, left = i.get("size") or 0, i.get("sizeleft") or 0
        item = {"que": name, "estado": i.get("trackedDownloadState") or i.get("status"),
                "porcentaje": math.floor(1000 * (1 - left / size)) / 10 if size else None}  # 99.8, no "100" si falta algo
        if i.get("timeleft"):
            item["falta"] = i["timeleft"]  # "hh:mm:ss"
        if i.get("errorMessage") or i.get("trackedDownloadStatus") == "warning":
            item["problema"] = (i.get("errorMessage") or "advertencia")[:100]
        return item

    async def _proximos_episodios(self, serie: str | None = None):
        if serie:
            want = _norm(serie)
            series = await self._get("sonarr", "/series")
            match = [s for s in series if want in _norm(s["title"]) or _norm(s["title"]) in want]
            if not match:
                return {"nota": f"No sigo ninguna serie llamada {serie}."}
            s = match[0]
            out = {"serie": s["title"], "estado": s.get("status")}
            if s.get("nextAiring"):
                out["proximo"] = local_date(s["nextAiring"])
            if s.get("previousAiring"):
                out["ultimo_emitido"] = local_date(s["previousAiring"])
            return out
        now = datetime.now(timezone.utc)
        cal = await self._get("sonarr", "/calendar", start=now.date().isoformat(),
                              end=(now + timedelta(days=14)).date().isoformat(), includeSeries="true")
        return {"proximos": [{"serie": (e.get("series") or {}).get("title"), "temporada": e.get("seasonNumber"),
                              "episodio": e.get("episodeNumber"), "fecha": local_date(e["airDateUtc"])}
                             for e in cal[:10] if e.get("airDateUtc")]}
