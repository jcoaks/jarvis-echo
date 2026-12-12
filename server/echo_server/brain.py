"""Cerebro: DeepSeek (API compatible con OpenAI), en streaming.

SDK de OpenAI con base_url de DeepSeek, en streaming para que Piper empiece a hablar con la
primera frase, y con el razonamiento apagado para que la primera palabra llegue en ~0.6 s.
"""

import re
import time
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import openai
from openai import AsyncOpenAI

from . import config

SYSTEM = config.ASSISTANT_CONTEXT + """ Te escuchan por un parlante, \
así que respondes en español, hablado y natural: una o dos frases cortas (hasta cuatro solo si te \
piden detalle o una historia), sin listas, sin markdown, \
sin emojis y sin símbolos que no se puedan leer en voz alta. Escribe los números y las horas como se \
dicen. Si no entendiste o falta información, pregunta en una frase. Si te piden algo que todavía no \
puedes hacer (abrir la reja, controlar aparatos), dilo con sencillez."""

# Corta el texto en frases para que Piper empiece a hablar con la primera.
_SENTENCE_END = re.compile(r"(?<=[.!?…:;])\s+")
# Solo para el primer trozo: si ya hay una coma tras ≥ 40 caracteres, se habla sin esperar el punto.
_FIRST_CLAUSE = re.compile(r"^(.{40,}?,)\s+(.*)$", re.S)


_TZ = timezone(timedelta(hours=config.UTC_OFFSET_HOURS))
_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]


def _now() -> str:
    n = datetime.now(_TZ)
    h12 = n.hour % 12 or 12
    franja = "de la mañana" if n.hour < 12 else "de la tarde" if n.hour < 19 else "de la noche"
    lugar = f" en {config.LOCATION_NAME}" if config.LOCATION_NAME else ""
    return (f"Ahora es {_DIAS[n.weekday()]} {n.day} de {_MESES[n.month - 1]} de {n.year}, "
            f"las {h12}:{n.minute:02d} {franja}{lugar}.")


class Brain:
    def __init__(self):
        # Timeout corto: en voz, mejor decir que falló que dejar un silencio largo.
        self.client = AsyncOpenAI(
            api_key=config.DEEPSEEK_API_KEY or "sin-clave",
            base_url=config.DEEPSEEK_BASE_URL,
            timeout=openai.Timeout(20.0, connect=5.0),
            max_retries=1,
        )
        self.history: list[dict] = []
        self.last_turn = 0.0
        self.t_first_token: float | None = None

    def _trim(self):
        if time.monotonic() - self.last_turn > config.HISTORY_TTL_S:
            self.history = []
        self.history = self.history[-2 * config.HISTORY_TURNS:]

    async def reply(self, user_text: str) -> AsyncIterator[str]:
        """Genera la respuesta frase por frase, en streaming."""
        self._trim()
        messages = self.history + [{"role": "user", "content": user_text}]
        full, pending, first = "", "", True
        self.t_first_token = None
        if config.DEEPSEEK_THINKING == "disabled":
            extra = {"extra_body": {"thinking": {"type": "disabled"}}}
        else:
            extra = {"reasoning_effort": config.DEEPSEEK_EFFORT}
        # Fecha y hora van en un system aparte al final: el prefijo (SYSTEM + historial) no cambia.
        stream = await self.client.chat.completions.create(
            model=config.DEEPSEEK_MODEL,
            max_tokens=1024,
            messages=[{"role": "system", "content": SYSTEM}] + self.history
            + [{"role": "system", "content": _now()}, {"role": "user", "content": user_text}],
            stream=True,
            **extra,
        )
        async for chunk in stream:
            if not chunk.choices:
                continue
            text = chunk.choices[0].delta.content or ""  # el razonamiento llega aparte y se ignora
            if not text:
                continue
            if self.t_first_token is None:
                self.t_first_token = time.monotonic()
            full += text
            pending += text
            parts = _SENTENCE_END.split(pending)
            if first and len(parts) == 1 and (m := _FIRST_CLAUSE.match(pending)):
                parts = [m.group(1), m.group(2)]
            for sentence in parts[:-1]:
                if sentence.strip():
                    first = False
                    yield sentence.strip()
            pending = parts[-1]
        if pending.strip():
            yield pending.strip()

        self.history = messages + [{"role": "assistant", "content": full or "…"}]
        self.last_turn = time.monotonic()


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
