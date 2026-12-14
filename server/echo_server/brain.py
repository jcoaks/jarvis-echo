"""Cerebro: DeepSeek (API compatible con OpenAI), en streaming.

SDK de OpenAI con base_url de DeepSeek, en streaming para que Piper empiece a hablar con la
primera frase, y con el razonamiento apagado para que la primera palabra llegue en ~0.6 s.
"""

import asyncio
import re
import unicodedata
import time
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import openai
from openai import AsyncOpenAI

from . import config, skills

_LENGTH = {
    "corta": "una sola frase corta (dos solo si de verdad hace falta)",
    "normal": "una o dos frases cortas (hasta cuatro solo si te piden detalle o una historia)",
    "detallada": "hasta cinco frases si el tema lo pide, sin rodeos",
}


def system_prompt() -> str:
    """Se arma en cada turno con los ajustes vigentes (el panel puede cambiarlos)."""
    largo = _LENGTH.get(config.REPLY_LENGTH, _LENGTH["normal"])
    return config.ASSISTANT_CONTEXT + f""" Te puede hablar cualquier persona de la casa y no sabes \
quién es: no la llames por su nombre ni des por hecho quién te habla. Te escuchan por un parlante, \
así que respondes en español, hablado y natural: {largo}, sin listas, sin markdown, \
sin emojis y sin símbolos que no se puedan leer en voz alta. Escribe los números y las horas como se \
dicen. Si no entendiste o falta información, pregunta en una frase. Si te piden algo que todavía no \
puedes hacer (abrir la reja, controlar aparatos), dilo con sencillez. Si se despiden o dan las \
gracias para terminar, despídete en pocas palabras, sin preguntar si necesitan algo más. \
Trata a la gente de tú. Lo que te devuelvan las herramientas cuéntalo hablado y breve, sin leer \
identificadores ni inventar causas o datos que no estén. Si vas a consultar algo, llama la herramienta: \
nunca digas que lo revisaste sin hacerlo.""" + \
        (" " + skills.prompt() if skills.prompt() else "")


# Modo conversación: tras responder se escucha unos segundos sin palabra de activación, y ahí entra
# cualquier cosa (gente hablando entre sí, la tele). El modelo decide si era para él; si no, el
# servidor calla y vuelve a espera. Va en el system del final para no romper la caché del prefijo.
_FOLLOWUP = (" Esta frase llegó sin la palabra de activación, justo después de tu respuesta: puede ser "
             "la continuación de la charla contigo o gente hablando entre sí, la tele o ruido mal "
             "transcrito. Si no parece dirigida a ti o no tiene sentido como continuación, responde "
             "exactamente [ignorar] y nada más. Si es una respuesta o pregunta para ti, contesta normal.")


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
        self.used_tools: list[str] = []
        self.notes = ""  # resultados de herramientas del último turno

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
            self.notes = ""
        self.history = self.history[-2 * config.HISTORY_TURNS:]

    async def reply(self, user_text: str, followup: bool = False) -> AsyncIterator[str]:
        """Genera la respuesta frase por frase, en streaming.

        Si el modelo pide herramientas (skills), se dice la frase de espera del skill si aún no habló,
        se ejecutan en paralelo y se vuelve a pedir la respuesta, hasta MAX_TOOL_ROUNDS rondas
        (buscar y luego descargar son dos). La última ronda va sin herramientas para forzar respuesta.
        """
        self._trim()
        self.t_first_token = None
        self.used_tools = []
        self._first = True
        # Fecha y hora van en un system aparte al final: el prefijo (SYSTEM + historial) no cambia.
        # Los resultados de herramientas del turno anterior van como nota para poder seguir el hilo
        # ("la segunda", "sí, descárgala") sin volver a buscar.
        notes = [{"role": "system", "content": "Datos que consultaste en el turno anterior (internos; si te dicen «la primera» o «esa», se refiere al orden en que tú lo dijiste en voz alta, no a esta lista): " + self.notes}] if self.notes else []
        convo = ([{"role": "system", "content": system_prompt()}] + self.history + notes
                 + [{"role": "system", "content": _now() + (_FOLLOWUP if followup else "")},
                    {"role": "user", "content": user_text}])
        full, new_notes = "", []
        tools = skills.tools()

        for round_ in range(config.MAX_TOOL_ROUNDS + 1):
            calls: dict[int, dict] = {}
            said = ""
            use = tools if round_ < config.MAX_TOOL_ROUNDS else None
            async for kind, value in self._stream(convo, use, calls):
                said += value + " "
                yield value
            full += said
            if not calls:
                break
            owners = [skills.owner(c["name"]) for c in calls.values()]
            for o in owners:
                if o and o.id not in self.used_tools:
                    self.used_tools.append(o.id)
            if not full.strip():
                filler = next((o.filler for o in owners if o), "Déjame ver.")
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
            results = await asyncio.gather(*(skills.run(c["name"], c["args"]) for c in calls.values()))
            for c, res in zip(calls.values(), results):
                convo.append({"role": "tool", "tool_call_id": c["id"], "content": res})
                new_notes.append(f"{c['name']}({c['args']}) → {res[:900]}")

        self.notes = " | ".join(new_notes)[:3000]
        self.history = self.history + [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": full.strip() or "…"},
        ]
        self.last_turn = time.monotonic()

    @property
    def used_search(self) -> bool:
        return "web" in self.used_tools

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
