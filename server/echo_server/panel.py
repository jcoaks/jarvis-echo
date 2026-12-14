"""Panel web de configuración (aiohttp, mismo proceso que el servidor de voz).

Solo responde a IPs de la red local (o Tailscale) y pide contraseña. Sesión en cookie HttpOnly
SameSite=Strict; las escrituras exigen JSON, así que un sitio ajeno no puede forjarlas con un form.
"""

import asyncio
import io
import ipaddress
import logging
import os
import secrets
import time
import wave
from pathlib import Path

from aiohttp import web

from . import config, runtime, settings, skills

log = logging.getLogger("echo")
STATIC = Path(__file__).parent / "static"
COOKIE = "echo_panel"
SESSION_S = 30 * 86400
_sessions: dict[str, float] = {}  # token → vence (epoch). En memoria: tras reiniciar, otra vez login.
_health: dict[str, dict] = {}  # id de skill → {ok, detail}
_adb_open: dict[str, bool] = {}
_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
PUBLIC = {"/", "/api/me", "/api/login", "/api/setup"}


def _local(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a in _TAILSCALE


def _authed(request) -> bool:
    exp = _sessions.get(request.cookies.get(COOKIE, ""))
    return bool(exp and exp > time.time())


@web.middleware
async def guard(request, handler):
    if not _local(request.remote or ""):
        return web.Response(status=403, text="El panel solo responde en la red de casa.")
    if request.method not in ("GET", "HEAD") and request.content_type != "application/json":
        return web.json_response({"error": "se esperaba JSON"}, status=415)
    if request.path not in PUBLIC and not _authed(request):
        return web.json_response({"error": "sin sesión"}, status=401)
    try:
        return await handler(request)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)


async def _body(request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        raise ValueError("JSON no válido")
    if not isinstance(data, dict):
        raise ValueError("JSON no válido")
    return data


def _login_response(data: dict) -> web.Response:
    token = secrets.token_urlsafe(32)
    _sessions[token] = time.time() + SESSION_S
    r = web.json_response(data)
    r.set_cookie(COOKIE, token, max_age=SESSION_S, httponly=True, samesite="Strict", path="/")
    return r


# --- sesión ---------------------------------------------------------------------------------------

async def index(request):
    return web.FileResponse(STATIC / "panel.html", headers={"Cache-Control": "no-cache"})


async def me(request):
    return web.json_response({"auth": _authed(request), "setup": not settings.has_password()})


async def login(request):
    data = await _body(request)
    if not settings.has_password() or not settings.check_password(str(data.get("password", ""))):
        await asyncio.sleep(1.0)  # frena intentos a ciegas
        return web.json_response({"error": "Contraseña incorrecta"}, status=403)
    return _login_response({"ok": True})


async def setup(request):
    if settings.has_password():
        return web.json_response({"error": "ya hay contraseña"}, status=409)
    settings.set_password(str((await _body(request)).get("password", "")))
    log.info("panel: contraseña creada")
    return _login_response({"ok": True})


async def logout(request):
    _sessions.pop(request.cookies.get(COOKIE, ""), None)
    r = web.json_response({"ok": True})
    r.del_cookie(COOKIE, path="/")
    return r


async def change_password(request):
    data = await _body(request)
    if not settings.check_password(str(data.get("current", ""))):
        await asyncio.sleep(1.0)
        return web.json_response({"error": "La contraseña actual no coincide"}, status=403)
    settings.set_password(str(data.get("new", "")))
    keep = request.cookies.get(COOKIE, "")
    for t in [t for t in _sessions if t != keep]:  # cierra las demás sesiones
        _sessions.pop(t)
    return web.json_response({"ok": True})


# --- estado ---------------------------------------------------------------------------------------

def _satellites() -> list[dict]:
    return [{"id": s.id, "name": s.device, "ip": s.name, "state": s.state, "since": s.since,
             "dbfs": None if s.dbfs is None else round(s.dbfs, 1), "adb_open": _adb_open.get(s.name, False)}
            for s in runtime.sessions.values()]


def _turns(since: float = 0) -> list[dict]:
    return [t for t in runtime.activity if t["t"] >= since]


def _today_start() -> float:
    offset = config.UTC_OFFSET_HOURS * 3600
    now = time.time() + offset
    return now - now % 86400 - offset


def _averages(turns: list[dict]) -> dict:
    ok = [t for t in turns if not t.get("error") and "stt" in t]
    if not ok:
        return {}
    avg = {k: round(sum(t[k] for t in ok) / len(ok), 2) for k in ("sil", "stt", "llm", "tts")}
    avg["total"] = round(sum(avg.values()), 2)
    s = [t for t in ok if t.get("search")]
    avg["llm_search"] = round(sum(t["llm"] for t in s) / len(s), 2) if s else None
    avg["count"] = len(ok)
    return avg


async def status(request):
    today = _today_start()
    hits = [d for d in runtime.detections if d["hit"] and d["t"] >= today]
    turns_today = [t for t in _turns(today) if not t.get("discarded")]
    return web.json_response({
        "uptime_s": round(time.time() - runtime.started),
        "last_change": settings.last_change,
        "wake_phrase": config.WAKE_PHRASE,
        "wake_threshold": config.WAKE_THRESHOLD,
        "satellites": _satellites(),
        "activations_today": len(hits),
        "turns_today": len(turns_today),
        "avg_today": _averages(turns_today),
        "services": {
            "deepseek": {"ok": bool(config.DEEPSEEK_API_KEY), "model": config.DEEPSEEK_MODEL,
                         "ttft": None if runtime.last_ttft is None else round(runtime.last_ttft, 2)},
            "whisper": {"ok": runtime.stt is not None, "model": getattr(runtime.stt, "name", None),
                        "threads": config.WHISPER_THREADS},
            "piper": {"ok": runtime.tts is not None, "voice": getattr(runtime.tts, "name", None)},
        },
        "skills": _skills_info(),
        "recent": list(reversed(_turns()))[:3],
    })


async def live(request):
    return web.json_response({
        "seq": runtime.wake_seq,
        "scores": list(runtime.wake_scores),
        "threshold": config.WAKE_THRESHOLD,
        "detections": list(runtime.detections)[:12],
        "satellites": [{"id": s.id, "state": s.state} for s in runtime.sessions.values()],
    })


async def activity(request):
    rng = request.query.get("range", "today")
    since = _today_start() if rng == "today" else time.time() - 7 * 86400 if rng == "7d" else 0
    turns = _turns(since)
    return web.json_response({"turns": list(reversed(turns))[:300], "avg": _averages(turns)})


# --- configuración --------------------------------------------------------------------------------

def _skill_key(s) -> str:
    return "web_search" if s.id == "web" else f"skill_{s.id}"


def _skills_info() -> list[dict]:
    return [{"id": s.id, "key": _skill_key(s), "name": s.name, "description": s.description,
             "configured": s.configured(), "enabled": s.enabled(), **_health.get(s.id, {"ok": None, "detail": ""})}
            for s in skills.ALL]


def _config_payload() -> dict:
    tok = settings.satellite_token()
    return {
        "values": settings.current(),
        "voices": settings.installed_voices(),
        "whisper_models": ["base", "small"],
        "wake_phrase": config.WAKE_PHRASE,
        "deepseek_key_set": bool(config.DEEPSEEK_API_KEY),
        "token_hint": tok[:4] + "…" + tok[-4:],
        "last_change": settings.last_change,
        "skills": _skills_info(),
    }


async def get_config(request):
    return web.json_response(_config_payload())


async def put_config(request):
    changed = settings.apply(await _body(request))
    await runtime.reload_models(changed)
    return web.json_response({**_config_payload(), "changed": changed})


async def set_key(request):
    settings.set_deepseek_key(str((await _body(request)).get("key", "")))
    log.info("panel: clave de DeepSeek reemplazada")
    return web.json_response({"ok": True})


async def get_token(request):
    return web.json_response({"token": settings.satellite_token()})


async def regen_token(request):
    tok = settings.regenerate_token()
    log.info("panel: token de satélite regenerado")
    return web.json_response({"token": tok, "token_hint": tok[:4] + "…" + tok[-4:]})


async def disconnect(request):
    s = runtime.sessions.get(int(request.match_info["sid"]))
    if not s:
        return web.json_response({"error": "no conectado"}, status=404)
    await s.ws.close(4000, "desconectado desde el panel")
    return web.json_response({"ok": True})


async def voice_test(request):
    data = await _body(request)
    text = str(data.get("text", "")).strip()[:300] or "Hola, ¿en qué te ayudo?"
    voice = str(data.get("voice") or config.PIPER_VOICE)
    if voice not in settings.installed_voices():
        raise ValueError("voz no instalada")
    speed = float(data.get("speed") or config.VOICE_SPEED)
    if not 0.7 <= speed <= 1.4:
        raise ValueError("velocidad fuera de rango")
    loop = asyncio.get_running_loop()
    spk = await loop.run_in_executor(runtime.POOL, runtime.speaker, voice)
    pcm = await loop.run_in_executor(runtime.POOL, spk.synthesize, text, speed)
    if data.get("target") == "echo":
        played = [await s.play(pcm, text) for s in list(runtime.sessions.values())]
        if not played:
            return web.json_response({"error": "No hay ningún Echo conectado"}, status=409)
        if not any(played):
            return web.json_response({"error": "El Echo está ocupado; prueba en unos segundos"}, status=409)
        return web.json_response({"ok": True})
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(config.SAMPLE_RATE); w.writeframes(pcm)
    return web.Response(body=buf.getvalue(), content_type="audio/wav")


async def restart(request):
    log.info("panel: reinicio pedido")
    asyncio.get_running_loop().call_later(0.5, os._exit, 0)  # Docker (restart: unless-stopped) lo levanta
    return web.json_response({"ok": True})


# --- tareas de fondo ------------------------------------------------------------------------------

async def _watch():
    """Cada 30 s: salud de cada skill configurado y si el ADB por red (5555) de cada satélite está abierto."""
    while True:
        for s in skills.ALL:
            if not s.configured():
                _health[s.id] = {"ok": None, "detail": "sin configurar"}
                continue
            try:
                ok, detail = await s.health()
            except Exception:
                ok, detail = False, "no responde"
            _health[s.id] = {"ok": ok, "detail": detail}
        for ip in {s.name for s in runtime.sessions.values()}:
            try:
                _, w = await asyncio.wait_for(asyncio.open_connection(ip, 5555), 1.5)
                w.close()
                _adb_open[ip] = True
            except Exception:
                _adb_open[ip] = False
        await asyncio.sleep(30)


async def start():
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes([
        web.get("/", index),
        web.get("/api/me", me), web.post("/api/login", login), web.post("/api/setup", setup),
        web.post("/api/logout", logout), web.post("/api/password", change_password),
        web.get("/api/status", status), web.get("/api/live", live), web.get("/api/activity", activity),
        web.get("/api/config", get_config), web.put("/api/config", put_config),
        web.post("/api/deepseek-key", set_key),
        web.get("/api/token", get_token), web.post("/api/token/regenerate", regen_token),
        web.post("/api/satellites/{sid:\\d+}/disconnect", disconnect),
        web.post("/api/voice/test", voice_test), web.post("/api/restart", restart),
    ])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", config.PANEL_PORT).start()
    asyncio.create_task(_watch())
    log.info("panel web en http://0.0.0.0:%d%s", config.PANEL_PORT,
             "" if settings.has_password() else " (sin contraseña: créala al abrirlo)")
