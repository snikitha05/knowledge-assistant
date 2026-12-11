"""A small Ollama chat client: `chat` (whole reply) and `stream_chat` (reply piece by piece).

Ollama runs natively on the Mac (GPU). qwen3's "thinking" is switched off: rewrites and
answers must be quick, and the reasoning text must never leak into the output.
"""

import asyncio
import json
import re
from collections.abc import AsyncIterator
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


def fill_usage(usage: dict | None, data: dict) -> None:
    """Copy Ollama's token counts (`prompt_eval_count`, `eval_count`) into `usage`."""
    if usage is None:
        return
    usage["prompt"] = int(data.get("prompt_eval_count") or 0)
    usage["completion"] = int(data.get("eval_count") or 0)


class OllamaClient:
    def __init__(
        self, settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.settings = settings or get_settings()
        self._transport = transport

    def _body(self, messages, model, temperature, stream: bool) -> dict:
        s = self.settings
        return {
            "model": model or s.llm_model,
            "messages": messages,
            "stream": stream,
            "think": False,
            "keep_alive": s.llm_keep_alive,
            "options": {
                "temperature": s.llm_temperature if temperature is None else temperature,
                "num_predict": s.llm_max_tokens,
            },
        }

    def _client(self) -> httpx.AsyncClient:
        s = self.settings
        return httpx.AsyncClient(base_url=s.ollama_base_url, timeout=s.llm_timeout_seconds,
                                 transport=self._transport)  # fmt: skip

    async def stream_chat(self, messages: list[dict[str, str]], *, model: str | None = None,
                          temperature: float | None = None,
                          usage: dict | None = None) -> AsyncIterator[str]:  # fmt: skip
        """Yield the reply in the small pieces Ollama sends (about one word each).

        Retries only while nothing has been yielded yet: a reply cut off half-way raises
        `LLMError` instead of starting again (the caller has already shown part of it).
        `<think>…</think>` text is never yielded. If `usage` is given, it is filled with the
        token counts Ollama reports at the end (`prompt`, `completion`).
        """
        s = self.settings
        body = self._body(messages, model, temperature, stream=True)
        last: Exception | None = None
        for attempt in range(1, s.llm_retries + 2):
            started = False
            in_think = False
            try:
                async with (
                    self._client() as client,
                    client.stream("POST", "/api/chat", json=body) as resp,
                ):
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        data = json.loads(line)
                        if data.get("error"):
                            raise LLMError(f"Ollama error: {data['error']}")
                        piece = (data.get("message") or {}).get("content", "")
                        if "<think>" in piece:
                            in_think = True
                        if in_think:
                            if "</think>" in piece:
                                in_think = False
                                piece = piece.split("</think>", 1)[1]
                            else:
                                continue
                        if piece:
                            started = True
                            yield piece
                        if data.get("done"):
                            fill_usage(usage, data)
                            return
                return
            except (httpx.HTTPError, ValueError, LLMError) as exc:
                if started:
                    raise LLMError(f"Ollama stream broke off: {exc}") from exc
                last = exc
                log.warning(
                    "llm_stream_failed", attempt=attempt, error=f"{type(exc).__name__}: {exc}"
                )
                if attempt <= s.llm_retries:
                    await asyncio.sleep(0.5 * attempt)
        raise LLMError(f"Ollama stream failed: {last}")

    async def chat(self, messages: list[dict[str, str]], *, model: str | None = None,
                   temperature: float | None = None, usage: dict | None = None) -> str:  # fmt: skip
        s = self.settings
        body = self._body(messages, model, temperature, stream=False)
        last: Exception | None = None
        for attempt in range(1, s.llm_retries + 2):
            try:
                async with self._client() as client:
                    resp = await client.post("/api/chat", json=body)
                    resp.raise_for_status()
                    data = resp.json()
                    fill_usage(usage, data)
                    return strip_thinking(data["message"]["content"])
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
