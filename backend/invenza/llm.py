"""Talks to Qwen on Groq, and checks that the AI never makes up a number."""

from __future__ import annotations

import logging
import re
from decimal import Decimal, InvalidOperation

log = logging.getLogger(__name__)


def model_label(model: str) -> str:
    """'qwen/qwen3.8-27b' -> 'Qwen': the short name shown on the badge."""
    if model.startswith("qwen/"):
        return "Qwen"
    return model.split("/")[-1]


class LLM:
    def __init__(self, settings):
        self.enabled = bool(settings.groq_api_key)
        self.model = settings.groq_model
        self.client = None
        if self.enabled:
            from groq import AsyncGroq

            # One retry only: on Groq's free tier a rate limit (429) can mean a 20 s wait,
            # and in a live demo a quick built-in answer beats a long pause.
            self.client = AsyncGroq(api_key=settings.groq_api_key, base_url=settings.groq_base_url,
                                    timeout=40, max_retries=1)
        # Bill photos need a model that reads images. Groq's Qwen 3.8 does; set GROQ_VISION_MODEL
        # when the chat model can't.
        self.vision_model = getattr(settings, "groq_vision_model", None) or self.model
        self._no_extra: set[str] = set()  # models that refused the extra thinking settings

    @staticmethod
    def _extra_for(model: str) -> dict | None:
        """Qwen thinks before it answers: keep that out of the reply."""
        if model.startswith("qwen/"):
            return {"reasoning_format": "hidden"}
        return None

    def status(self) -> dict:
        if self.enabled:
            return {"mode": "groq", "model": self.model, "label": model_label(self.model),
                    "vision_model": self.vision_model}
        return {"mode": "offline", "model": None,
                "detail": "No GROQ_API_KEY: answers use built-in templates."}

    async def complete(self, messages: list[dict], tools: list[dict] | None = None,
                       temperature: float = 0.2, json_mode: bool = False, max_tokens: int = 3000,
                       model: str | None = None):
        """One chat completion. `model` overrides the chat model (bill photos use the vision model)."""
        model = model or self.model
        # The cap stops a reply that gets stuck repeating itself from running on (and using up tokens).
        kwargs: dict = {"model": model, "messages": messages, "temperature": temperature,
                        "max_tokens": max_tokens}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        extra = None if model in self._no_extra else self._extra_for(model)
        if extra:
            kwargs["extra_body"] = extra
        try:
            resp = await self.client.chat.completions.create(**kwargs)
        except Exception as err:  # noqa: BLE001
            if extra and "reasoning" in str(err).lower():
                log.info("Model %s rejected %s; sending without it", model, extra)
                self._no_extra.add(model)
                kwargs.pop("extra_body", None)
                resp = await self.client.chat.completions.create(**kwargs)
            else:
                raise
        msg = resp.choices[0].message
        if msg.content and "<think>" in msg.content:
            # Some models put their thinking in the reply; never show it (or check its numbers).
            msg.content = _THINK.sub("", msg.content).strip()
        return msg


_THINK = re.compile(r"<think>.*?(</think>|$)", re.S)


_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _norm(token: str) -> str | None:
    t = token.replace(",", "")
    try:
        d = Decimal(t).normalize()
    except InvalidOperation:
        return None
    return format(d, "f")


def numbers_in(text: str) -> set[str]:
    out = set()
    for m in _NUM.finditer(text):
        n = _norm(m.group())
        if n is not None:
            out.add(n)
    return out


# "15-20 orders": a range made up from two real numbers. Times (8:25-9:05) and dates (2026-05-17) are not ranges.
_RANGE = re.compile(r"(?<![\d:.\-‑–])(\d+(?:\.\d+)?)\s*[-‑–]\s*(\d+(?:\.\d+)?)(?![\d:.\-‑–])")


def _ranges(text: str) -> set[str]:
    return {f"{_norm(a)}-{_norm(b)}" for a, b in _RANGE.findall(text)}


def looks_broken(text: str, max_chars: int = 1500) -> bool:
    """True when a reply is stuck in a loop (the same 8 words 3+ times) or far too long to be a chat answer."""
    if len(text) > max_chars:
        return True
    words = re.findall(r"\w+", text.lower())
    seen: dict[tuple, int] = {}
    for i in range(len(words) - 7):
        key = tuple(words[i:i + 8])
        seen[key] = seen.get(key, 0) + 1
        if seen[key] >= 3:
            return True
    return False


def invented_numbers(output: str, allowed_text: str) -> set[str]:
    """Numbers (or number ranges) in `output` that never appear in `allowed_text`."""
    allowed = numbers_in(allowed_text)
    bad = {n for n in numbers_in(output) if n not in allowed}
    bad |= _ranges(output) - _ranges(allowed_text)
    return bad
