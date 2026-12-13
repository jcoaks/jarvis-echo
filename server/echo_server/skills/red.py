"""Luz e internet de la casa, a partir del historial que escribe wan-monitor (solo lectura).

wan-monitor detecta los cortes de luz (dos aparatos sin batería dejan de responder al ping) y el
estado de cada WAN del router, y deja:
  events.jsonl  un evento por cambio: {"ts", "tipo": "luz", "con_luz"} o {"ts", "tipo": "wan", "nombre", "estado"}
                ("inicio": true = estado visto al arrancar el monitor, no un cambio)
  state.json    último chequeo: {"ts", "con_luz", "wan": {nombre: "up"|"down"}, ...}
Echo nunca consulta el router: el ER605 solo admite una sesión de administrador a la vez.
"""

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import config
from .base import Skill, local_date, tool

_PERIODO = {"type": "string", "enum": ["hoy", "ayer", "semana", "mes"],
            "description": "hoy, ayer, últimos 7 días o últimos 30 días."}


def _dur(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 1:
        return "menos de un minuto"
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} días {h} h"


def _tz():
    return timezone(timedelta(hours=config.UTC_OFFSET_HOURS))


def _hora(ts: float) -> str:
    d = datetime.fromtimestamp(ts, _tz())
    return f"{local_date(ts)} a las {d.hour}:{d.minute:02d}"


def _range(periodo: str) -> tuple[float, float]:
    now = datetime.now(_tz())
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if periodo == "ayer":
        return (midnight - timedelta(days=1)).timestamp(), midnight.timestamp()
    if periodo == "semana":
        return (now - timedelta(days=7)).timestamp(), now.timestamp()
    if periodo == "mes":
        return (now - timedelta(days=30)).timestamp(), now.timestamp()
    return midnight.timestamp(), now.timestamp()


class RedSkill(Skill):
    id = "red"
    name = "Luz e internet"
    description = "Cortes de luz y caídas de internet, desde wan-monitor."
    flag = "SKILL_RED"
    prompt = ("Sabes el estado de la luz y del internet de la casa y su historial (herramientas "
              "estado_luz_internet, cortes_de_luz y caidas_internet), medido por wan-monitor. Úsalas para "
              "preguntas como si hay luz, desde cuándo no hay o desde cuándo volvió, cuántas veces se fue "
              "la luz hoy o cuánto duró. Di las horas y duraciones como se hablan. El internet tiene dos "
              "proveedores (WAN); si uno cae, la casa sigue con el otro. Si un dato viene marcado como "
              "aproximado, dilo así.")
    tools = [
        tool("estado_luz_internet", "Si ahora hay luz e internet, desde cuándo, y cuánto lleva así."),
        tool("cortes_de_luz", "Cortes de luz de un periodo: cuántos, a qué hora, cuánto duró cada uno y el "
             "total sin luz.", {"periodo": _PERIODO}, ["periodo"]),
        tool("caidas_internet", "Caídas de cada proveedor de internet (WAN) en un periodo.",
             {"periodo": _PERIODO}, ["periodo"]),
    ]

    @property
    def dir(self) -> Path:
        return Path(config.WAN_DATA_DIR)

    def configured(self) -> bool:
        return (self.dir / "events.jsonl").exists()

    def _events(self) -> list[dict]:
        out = []
        for line in (self.dir / "events.jsonl").read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return sorted(out, key=lambda e: e.get("ts", 0))

    def _state(self) -> dict:
        try:
            return json.loads((self.dir / "state.json").read_text())
        except (OSError, ValueError):
            return {}

    async def health(self):
        st = self._state()
        if not st:
            return False, "sin datos de wan-monitor"
        age = time.time() - st.get("ts", 0)
        return (age < 180, f"chequeo hace {int(age)} s" if age < 180 else f"sin datos hace {_dur(age)}")

    async def run(self, name: str, args: dict) -> str:
        return json.dumps(await getattr(self, "_" + name)(**args), ensure_ascii=False)[:2500]

    # --- intervalos -------------------------------------------------------------------------------

    def _outages(self, events: list[dict], kind: str, name: str | None = None) -> list[dict]:
        """Intervalos caídos: [{inicio, fin|None, aprox}] para la luz o para una WAN."""
        out, cur = [], None
        for e in events:
            if e.get("tipo") != kind or (name and e.get("nombre") != name):
                continue
            down = (not e.get("con_luz")) if kind == "luz" else e.get("estado") != "up"
            if down and cur is None:
                cur = {"inicio": e["ts"], "fin": None, "aprox": bool(e.get("inicio"))}
            elif not down and cur is not None:
                cur["fin"] = e["ts"]
                cur["aprox"] = cur["aprox"] or bool(e.get("inicio"))  # volvió mientras el monitor estaba apagado
                out.append(cur)
                cur = None
        if cur:
            out.append(cur)
        return out

    def _describe(self, outages: list[dict], periodo: str) -> dict:
        start, end = _range(periodo)
        now = time.time()
        sel = [o for o in outages if start <= o["inicio"] < end]
        items, total = [], 0.0
        for o in sel:
            dur = (o["fin"] or now) - o["inicio"]
            total += dur
            item = {"empezo": _hora(o["inicio"]), "duro": _dur(dur)}
            if o["fin"]:
                item["volvio"] = _hora(o["fin"])
            else:
                item["sigue"] = True
            if o["aprox"]:
                item["aproximado"] = True
            items.append(item)
        res = {"periodo": periodo, "cantidad": len(sel), "total": _dur(total) if sel else "0"}
        if len(items) > 8:
            longest = max(range(len(sel)), key=lambda i: (sel[i]["fin"] or now) - sel[i]["inicio"])
            res["mas_largo"] = items[longest]
            res["ultimos"] = items[-5:]
        else:
            res["cortes"] = items
        events = self._events()
        if events and events[0]["ts"] > start:
            res["historial_desde"] = local_date(events[0]["ts"])
        return res

    # --- herramientas -----------------------------------------------------------------------------

    async def _estado_luz_internet(self):
        st, events, now = self._state(), self._events(), time.time()
        res = {}
        if st and now - st.get("ts", 0) > 180:
            res["advertencia"] = f"wan-monitor no reporta desde hace {_dur(now - st['ts'])}; el dato puede estar viejo."
        luz = self._outages(events, "luz")
        con_luz = st.get("con_luz") if st else (luz[-1]["fin"] is not None if luz else True)
        res["hay_luz"] = con_luz
        if con_luz:
            last = next((o for o in reversed(luz) if o["fin"]), None)
            if last:
                res["con_luz_desde"] = _hora(last["fin"])
                res["lleva_con_luz"] = _dur(now - last["fin"])
                res["el_ultimo_corte_duro"] = _dur(last["fin"] - last["inicio"])
                if last["aprox"]:
                    res["aproximado"] = True
        else:
            cur = luz[-1] if luz and luz[-1]["fin"] is None else None
            if cur:
                res["sin_luz_desde"] = _hora(cur["inicio"])
                res["lleva_sin_luz"] = _dur(now - cur["inicio"])
        hoy_start, _ = _range("hoy")
        res["cortes_de_luz_hoy"] = sum(1 for o in luz if o["inicio"] >= hoy_start)
        wans = {}
        for name, state in (st.get("wan") or {}).items():
            w = {"funciona": state == "up"}
            outs = self._outages(events, "wan", name)
            if outs and state != "up" and outs[-1]["fin"] is None:
                w["caido_desde"] = _hora(outs[-1]["inicio"])
            wans[name] = w
        if wans:
            res["internet"] = wans
            res["hay_internet"] = any(w["funciona"] for w in wans.values())
        return res

    async def _cortes_de_luz(self, periodo: str = "hoy"):
        return self._describe(self._outages(self._events(), "luz"), periodo)

    async def _caidas_internet(self, periodo: str = "hoy"):
        events = self._events()
        names = sorted({e["nombre"] for e in events if e.get("tipo") == "wan"} | set((self._state().get("wan") or {})))
        return {"periodo": periodo, "proveedores": {n: self._describe(self._outages(events, "wan", n), periodo) for n in names}}
