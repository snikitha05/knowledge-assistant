"""Ask a question: `POST /api/v1/chat`. The answer is streamed (server-sent events) or returned
as one JSON object, and both the question and the answer are saved in the user's conversation.

Server-sent events (`stream: true`, the default), one JSON object per `data:` line:

    {"type": "conversation", "conversation_id": "...", "question_id": "..."}
    {"type": "retrieval", "standalone_question": "...", "rewritten": false, "passages": 5}
    {"type": "token", "text": "Employees "}      ← many, one per word
    {"type": "done", "conversation_id": "...", "message_id": "...", "answer": {...}}
    {"type": "error", "message": "..."}           ← only if something broke

`message_id` is what `POST /api/v1/feedback` needs. Every source in `answer.sources` has the
whole passage (`text`) and `url`, a signed link to the original file valid for
`file_link_expire_minutes`.
"""

import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import (
    CurrentUser,
    base_url,
    get_answer_pipeline,
    get_current_user,
    get_db_sessionmaker,
)
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.models import Conversation, Message
from app.core.security import create_file_token

router = APIRouter(tags=["chat"])
log = get_logger(__name__)

CHAT_FAILED = "Sorry, something went wrong while answering. Please try again."
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class ChatIn(BaseModel):
    question: str = Field(..., min_length=1, description="The question, in plain words")
    conversation_id: uuid.UUID | None = Field(
        None, description="Continue this conversation (follow-up questions). Omit to start one."
    )
    stream: bool = Field(True, description="true = server-sent events; false = one JSON reply")


def sign_sources(answer: dict, user: CurrentUser, root: str, settings: Settings) -> dict:
    """Make every source link absolute and signed for this user (opens in a browser tab)."""
    for s in answer.get("sources", []):
        if s.get("doc_id") and s.get("url"):
            token = create_file_token(user.username, s["doc_id"], settings)
            s["url"] = f"{root}{s['url'].split('?')[0]}?sig={token}"
    return answer


async def owned_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, user: CurrentUser
) -> Conversation:
    conv = await session.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user.id:  # someone else's: same answer as missing
        raise HTTPException(404, "Conversation not found")
    return conv


async def history_of(session: AsyncSession, conversation_id: uuid.UUID, limit: int) -> list[dict]:
    if limit <= 0:
        return []
    rows = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
    ).scalars()
    return [{"role": m.role, "content": m.content} for m in reversed(list(rows))]


async def start_turn(
    sm: async_sessionmaker[AsyncSession], user: CurrentUser, body: ChatIn, question: str,
    settings: Settings,
) -> tuple[uuid.UUID, uuid.UUID, list[dict]]:  # fmt: skip
    """Find or create the conversation, read its history, save the question."""
    async with sm() as session:
        if body.conversation_id:
            conv = await owned_conversation(session, body.conversation_id, user)
            history = await history_of(session, conv.id, settings.chat_history_messages)
        else:
            title = " ".join(question.split())[: settings.conversation_title_chars]
            conv = Conversation(id=uuid.uuid4(), user_id=user.id, title=title)
            session.add(conv)
            history = []
        msg = Message(id=uuid.uuid4(), conversation_id=conv.id, role="user", content=question)
        session.add(msg)
        conv.updated_at = func.now()  # recent conversations are listed first
        await session.commit()
        return conv.id, msg.id, history


async def save_answer(
    sm: async_sessionmaker[AsyncSession], conversation_id: uuid.UUID, answer: dict
) -> uuid.UUID:
    async with sm() as session:
        msg = Message(
            id=uuid.uuid4(), conversation_id=conversation_id, role="assistant",
            content=answer["answer"], standalone_question=answer.get("standalone_question"),
            sources=answer.get("sources", []), refused=bool(answer.get("refused")),
            reason=answer.get("reason") or None, prompt=answer.get("prompt") or None,
            timings_ms=answer.get("timings_ms"),
        )  # fmt: skip
        session.add(msg)
        conv = await session.get(Conversation, conversation_id)
        if conv is not None:
            conv.updated_at = func.now()
        await session.commit()
        return msg.id


async def chat_events(
    answerer, sm, user: CurrentUser, question: str, conv_id: uuid.UUID, question_id: uuid.UUID,
    history: list[dict], root: str, settings: Settings,
) -> AsyncIterator[dict]:  # fmt: skip
    yield {"type": "conversation", "conversation_id": str(conv_id), "question_id": str(question_id)}
    try:
        async for event in answerer.stream(question, user.scope, history):
            if event["type"] != "done":
                yield event
                continue
            answer = sign_sources(event["answer"], user, root, settings)
            message_id = await save_answer(sm, conv_id, answer)
            yield {"type": "done", "conversation_id": str(conv_id), "message_id": str(message_id),
                   "answer": answer}  # fmt: skip
    except Exception as exc:  # the stream has started: report it as an event, not a 500
        log.exception("chat_failed", user=user.username, error=str(exc))
        yield {"type": "error", "message": CHAT_FAILED}


def sse(events: AsyncIterator[dict]) -> AsyncIterator[str]:
    async def gen():
        async for event in events:
            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"

    return gen()


@router.post("/chat", summary="Ask a question (streamed or JSON), saved in a conversation")
async def chat(
    body: ChatIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    sm: async_sessionmaker[AsyncSession] = Depends(get_db_sessionmaker),
    answerer=Depends(get_answer_pipeline),
    settings: Settings = Depends(get_settings),
):
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "The question is empty")
    if len(question) > settings.chat_question_max_chars:
        raise HTTPException(
            422, f"The question is too long (at most {settings.chat_question_max_chars} characters)"
        )
    conv_id, question_id, history = await start_turn(sm, user, body, question, settings)
    log.info("chat_question", user=user.username, conversation=str(conv_id),
             history=len(history), stream=body.stream)  # fmt: skip
    events = chat_events(answerer, sm, user, question, conv_id, question_id, history,
                         base_url(request, settings), settings)  # fmt: skip
    if body.stream:
        return StreamingResponse(sse(events), media_type="text/event-stream", headers=SSE_HEADERS)

    final: dict | None = None
    async for event in events:
        if event["type"] in ("done", "error"):
            final = event
    if final is None or final["type"] == "error":
        raise HTTPException(500, (final or {}).get("message", "No answer was produced"))
    return {"conversation_id": final["conversation_id"], "message_id": final["message_id"],
            **final["answer"]}  # fmt: skip
