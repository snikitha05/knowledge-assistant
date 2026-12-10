"""A small Ollama chat client (non-streaming). Step 4 adds streaming for answers.

Ollama runs natively on the Mac (GPU). qwen3's "thinking" is switched off: rewrites and
answers must be quick, and the reasoning text must never leak into the output.
"""

import asyncio
import re
from functools import lru_cache

import httpx

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger(__name__)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    pass


def strip_thinking(text: str) -> str:
    return _THINK.sub("", text).strip()


class OllamaClient:
    def __init__(
        self, settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.settings = settings or get_settings()
        self._transport = transport

    async def chat(self, messages: list[dict[str, str]], *, model: str | None = None,
                   temperature: float | None = None) -> str:  # fmt: skip
        s = self.settings
        body = {
            "model": model or s.llm_model,
            "messages": messages,
            "stream": False,
            "think": False,
            "keep_alive": s.llm_keep_alive,
            "options": {"temperature": s.llm_temperature if temperature is None else temperature},
        }
        last: Exception | None = None
        for attempt in range(1, s.llm_retries + 2):
            try:
                async with httpx.AsyncClient(
                    base_url=s.ollama_base_url, timeout=s.llm_timeout_seconds,
                    transport=self._transport,
                ) as client:  # fmt: skip
                    resp = await client.post("/api/chat", json=body)
                    resp.raise_for_status()
                    return strip_thinking(resp.json()["message"]["content"])
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                last = exc
                log.warning(
                    "llm_call_failed", attempt=attempt, error=f"{type(exc).__name__}: {exc}"
                )
                if attempt <= s.llm_retries:
                    await asyncio.sleep(0.5 * attempt)
        raise LLMError(f"Ollama chat failed: {last}")


@lru_cache
def get_llm() -> OllamaClient:
    return OllamaClient()
