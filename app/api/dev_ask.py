"""Development-only page to watch an answer stream in a browser:

    http://localhost:8000/dev/ask?q=How+many+days+of+annual+leave&user=hr_manager

There is no login yet (Step 5 adds `/api/v1/chat` with JWT), so this route exists only when
`app_env` is "development" and `dev_ask_enabled` is on, and the API listens on 127.0.0.1.
"""

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.core.access import AccessDenied, load_scope
from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.generation.answer import Answerer, get_answerer

router = APIRouter(tags=["development"])


def format_sources(answer: dict, base_url: str = "") -> str:
    if answer["refused"]:
        return ""
    lines = ["", "", "Sources:"]
    for s in answer["sources"]:
        where = " › ".join(s["heading_path"][1:]) or s["title"]
        page = f", page {s['page']}" if s.get("page") else ""
        lines.append(f"[{s['id']}] {s['source']} — {where}{page}  →  {base_url}{s['url']}")
        lines.append(f'      "{s["snippet"]}"')
    return "\n".join(lines) + "\n"


async def plain_stream(
    answerer: Answerer, question: str, scope, base_url: str = ""
) -> AsyncIterator[str]:
    async for event in answerer.stream(question, scope):
        if event["type"] == "token":
            yield event["text"]
        elif event["type"] == "done":
            yield format_sources(event["answer"], base_url)


async def sse_stream(answerer: Answerer, question: str, scope) -> AsyncIterator[str]:
    async for event in answerer.stream(question, scope):
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.get("/dev/ask")
async def dev_ask(
    request: Request,
    q: str = Query(..., min_length=1, max_length=1000),
    user: str = Query("hr_manager"),
    format: str = Query("text", pattern="^(text|sse)$"),
):
    s = get_settings()
    if not (s.dev_ask_enabled and s.app_env == "development"):
        raise HTTPException(404, "Not Found")
    try:
        scope = await load_scope(get_sessionmaker(), user)
    except AccessDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    answerer = get_answerer()
    if format == "sse":
        return StreamingResponse(sse_stream(answerer, q, scope), media_type="text/event-stream")
    return StreamingResponse(
        plain_stream(answerer, q, scope, str(request.base_url).rstrip("/")),
        media_type="text/plain; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"},
    )
