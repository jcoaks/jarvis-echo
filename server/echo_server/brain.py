"""Cerebro: DeepSeek (API compatible con OpenAI), en streaming.

SDK de OpenAI con base_url de DeepSeek, en streaming para que Piper empiece a hablar con la
primera frase, y con el razonamiento apagado para que la primera palabra llegue en ~0.6 s.
"""

import json
import re
import unicodedata
import time
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import openai
from openai import AsyncOpenAI

from . import config, search

_LENGTH = {
    "corta": "una sola frase corta (dos solo si de verdad hace falta)",
    "normal": "una o dos frases cortas (hasta cuatro solo si te piden detalle o una historia)",
    "detallada": "hasta cinco frases si el tema lo pide, sin rodeos",
}


def system_prompt() -> str:
    """Se arma en cada turno con los ajustes vigentes (el panel puede cambiarlos)."""
    largo = _LENGTH.get(config.REPLY_LENGTH, _LENGTH["normal"])
    busca = (" Para datos actuales (noticias, resultados, precios, clima, eventos) usa la herramienta "
             "buscar_web y responde con lo encontrado, sin leer direcciones web ni nombres de páginas; "
             "si no encuentras el dato, dilo.") if _search_on() else ""
    return config.ASSISTANT_CONTEXT + f""" Te puede hablar cualquier persona de la casa y no sabes \
quién es: no la llames por su nombre ni des por hecho quién te habla. Te escuchan por un parlante, \
así que respondes en español, hablado y natural: {largo}, sin listas, sin markdown, \
sin emojis y sin símbolos que no se puedan leer en voz alta. Escribe los números y las horas como se \
dicen. Si no entendiste o falta información, pregunta en una frase. Si te piden algo que todavía no \
puedes hacer (abrir la reja, controlar aparatos), dilo con sencillez. Si se despiden o dan las \
gracias para terminar, despídete en pocas palabras, sin preguntar si necesitan algo más.""" + busca


# Despedidas: tras responder, el servidor vuelve a espera en vez de abrir el modo conversación.
_FAREWELL = re.compile(
    r"(adios|chao|chau|hasta luego|hasta manana|hasta pronto|hasta la proxima|nos vemos|"
    r"buenas noches|eso es todo|eso seria todo|es todo|nada mas|ya no necesito|ya termine|"
    r"puedes descansar|ya puedes parar|deja de escuchar)"
)
# Solo cuenta al principio o al final de la frase ("eso es todo, gracias", "bueno, chao"), no en medio.
_FAREWELL_EDGE = re.compile(rf"^{_FAREWELL.pattern}\b|\b{_FAREWELL.pattern}( (jarvis|vega))?$")
_THANKS_ONLY = re.compile(r"^((ok|okey|listo|vale|bueno|perfecto|excelente|genial)\s+)*(muchas\s+)?gracias"
                          r"(\s+(jarvis|vega|amigo|por todo|por la ayuda))*$")


def is_farewell(text: str) -> bool:
    if "?" in text:  # una pregunta pide respuesta y quizá seguir hablando
        return False
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")  # sin tildes
    t = re.sub(r"[^a-z\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(hey|oye|ey) (jarvis|vega) ", "", t)
    return bool(_FAREWELL_EDGE.search(t) or _THANKS_ONLY.match(t))


def _search_on() -> bool:
    return bool(config.SEARCH_ENABLED and config.SEARXNG_URL)


# Corta el texto en frases para que Piper empiece a hablar con la primera.
_SENTENCE_END = re.compile(r"(?<=[.!?…:;])\s+")
# Solo para el primer trozo: si ya hay una coma tras ≥ 40 caracteres, se habla sin esperar el punto.
_FIRST_CLAUSE = re.compile(r"^(.{40,}?,)\s+(.*)$", re.S)


_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]


def _now() -> str:
    n = datetime.now(timezone(timedelta(hours=config.UTC_OFFSET_HOURS)))
    h12 = n.hour % 12 or 12
    franja = "de la mañana" if n.hour < 12 else "de la tarde" if n.hour < 19 else "de la noche"
    lugar = f" en {config.LOCATION_NAME}" if config.LOCATION_NAME else ""
    return (f"Ahora es {_DIAS[n.weekday()]} {n.day} de {_MESES[n.month - 1]} de {n.year}, "
            f"las {h12}:{n.minute:02d} {franja}{lugar}.")


class Brain:
    def __init__(self):
        self._client: AsyncOpenAI | None = None
        self._client_key = None
        self.history: list[dict] = []
        self.last_turn = 0.0
        self.t_first_token: float | None = None
        self.used_search = False

    @property
    def client(self) -> AsyncOpenAI:
        # Se recrea si la clave cambió desde el panel.
        if self._client is None or self._client_key != config.DEEPSEEK_API_KEY:
            self._client_key = config.DEEPSEEK_API_KEY
            # Timeout corto: en voz, mejor decir que falló que dejar un silencio largo.
            self._client = AsyncOpenAI(
                api_key=config.DEEPSEEK_API_KEY or "sin-clave",
                base_url=config.DEEPSEEK_BASE_URL,
                timeout=openai.Timeout(20.0, connect=5.0),
                max_retries=1,
            )
        return self._client

    def _trim(self):
        if time.monotonic() - self.last_turn > config.HISTORY_TTL_S:
            self.history = []
        self.history = self.history[-2 * config.HISTORY_TURNS:]

    async def reply(self, user_text: str) -> AsyncIterator[str]:
        """Genera la respuesta frase por frase, en streaming.

        Si el modelo pide `buscar_web`, se dice una frase de espera, se busca y se pide la respuesta
        con los resultados (una sola ronda de herramientas: simple y con latencia acotada).
        """
        self._trim()
        self.t_first_token = None
        self.used_search = False
        self._first = True
        # Fecha y hora van en un system aparte al final: el prefijo (SYSTEM + historial) no cambia.
        convo = ([{"role": "system", "content": system_prompt()}] + self.history
                 + [{"role": "system", "content": _now()}, {"role": "user", "content": user_text}])
        full = ""
        tools = [search.TOOL] if _search_on() else None

        for round_ in range(2):
            calls: dict[int, dict] = {}
            said = ""
            async for kind, value in self._stream(convo, tools if round_ == 0 else None, calls):
                said += value + " "
                yield value
            full += said
            if not calls:
                break
            self.used_search = True

            if not full.strip():
                filler = "Déjame buscarlo."
                full += filler + " "
                yield filler
            convo.append({
                "role": "assistant",
                "content": said.strip() or None,
                "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["args"]}}
                    for c in calls.values()
                ],
            })
            for c in calls.values():
                convo.append({"role": "tool", "tool_call_id": c["id"], "content": await _run_tool(c)})

        self.history = self.history + [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": full.strip() or "…"},
        ]
        self.last_turn = time.monotonic()

    async def _stream(self, convo: list[dict], tools: list | None, calls: dict[int, dict]):
        """Una llamada en streaming: va entregando frases y acumula en `calls` las herramientas pedidas."""
        if config.DEEPSEEK_THINKING == "disabled":
            extra = {"extra_body": {"thinking": {"type": "disabled"}}}
        else:
            extra = {"reasoning_effort": config.DEEPSEEK_EFFORT}
        if tools:
            extra["tools"] = tools
        stream = await self.client.chat.completions.create(
            model=config.DEEPSEEK_MODEL, max_tokens=1024, messages=convo, stream=True, **extra,
        )
        pending = ""
        async for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if self.t_first_token is None and (delta.content or delta.tool_calls):
                self.t_first_token = time.monotonic()
            for tc in delta.tool_calls or []:
                c = calls.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                c["id"] = tc.id or c["id"]
                if tc.function:
                    c["name"] += tc.function.name or ""
                    c["args"] += tc.function.arguments or ""
            text = delta.content or ""  # el razonamiento llega aparte y se ignora
            if not text:
                continue
            pending += text
            parts = _SENTENCE_END.split(pending)
            if self._first and len(parts) == 1 and (m := _FIRST_CLAUSE.match(pending)):
                parts = [m.group(1), m.group(2)]
            for sentence in parts[:-1]:
                if sentence.strip():
                    self._first = False
                    yield "sentence", sentence.strip()
            pending = parts[-1]
        if pending.strip():
            yield "sentence", pending.strip()


async def _run_tool(call: dict) -> str:
    if call["name"] != "buscar_web":
        return f"Herramienta desconocida: {call['name']}"
    try:
        consulta = json.loads(call["args"] or "{}").get("consulta", "")
    except ValueError:
        return "Argumentos inválidos."
    if not consulta:
        return "Falta la consulta."
    return await search.buscar_web(consulta)


def describe_error(e: Exception) -> str:
    """Mensaje hablado para fallos del cerebro."""
    if isinstance(e, openai.AuthenticationError):
        return "No tengo una clave válida para conectarme con DeepSeek."
    if isinstance(e, openai.RateLimitError):
        return "Estoy recibiendo demasiadas consultas. Intenta en un momento."
    if isinstance(e, (openai.APIConnectionError, openai.APITimeoutError)):
        return "No pude conectarme con DeepSeek. Revisa el internet."
    if isinstance(e, openai.APIStatusError):
        return "DeepSeek respondió con un error. Intenta de nuevo."
    return "Tuve un problema pensando la respuesta."
