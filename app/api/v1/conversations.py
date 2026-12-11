"""Conversation history and feedback. People only ever see and rate their own conversations;
someone else's conversation or answer is reported as "not found"."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, get_current_user, get_question_tracer
from app.api.v1.chat import owned_conversation
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.logging import get_logger
from app.core.models import Conversation, Feedback, Message
from app.observability import metrics

router = APIRouter(tags=["conversations"])
log = get_logger(__name__)


def iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def message_out(m: Message, rating: str | None = None) -> dict:
    out = {"id": str(m.id), "role": m.role, "content": m.content, "created_at": iso(m.created_at)}
    if m.role == "assistant":
        out |= {"sources": m.sources or [], "refused": m.refused, "reason": m.reason,
                "standalone_question": m.standalone_question, "feedback": rating}  # fmt: skip
    return out


@router.get("/conversations", summary="My conversations, most recent first")
async def list_conversations(
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> list[dict]:
    counts = (
        select(Message.conversation_id, func.count().label("n"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = await session.execute(
        select(Conversation, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(settings.conversation_list_limit)
    )
    return [{"id": str(c.id), "title": c.title, "messages": n, "created_at": iso(c.created_at),
             "updated_at": iso(c.updated_at)} for c, n in rows]  # fmt: skip


@router.get("/conversations/{conversation_id}", summary="One of my conversations, all messages")
async def get_conversation(
    conversation_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    conv = await owned_conversation(session, conversation_id, user)
    msgs = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at, Message.id)
        )
    ).scalars()
    ratings = dict(
        (
            await session.execute(
                select(Feedback.message_id, Feedback.rating)
                .join(Message, Message.id == Feedback.message_id)
                .where(Message.conversation_id == conv.id, Feedback.user_id == user.id)
            )
        ).all()
    )
    return {"id": str(conv.id), "title": conv.title, "created_at": iso(conv.created_at),
            "updated_at": iso(conv.updated_at),
            "messages": [message_out(m, ratings.get(m.id)) for m in msgs]}  # fmt: skip


@router.delete("/conversations/{conversation_id}", status_code=204,
               summary="Delete one of my conversations")  # fmt: skip
async def delete_conversation(
    conversation_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> None:
    conv = await owned_conversation(session, conversation_id, user)
    await session.delete(conv)
    await session.commit()


class FeedbackIn(BaseModel):
    message_id: uuid.UUID = Field(..., description="The answer's `message_id` from /chat")
    rating: Literal["up", "down"]
    comment: str | None = Field(None, description="Optional: what was wrong or good")


@router.post("/feedback", summary="Thumbs up or down on an answer (clicking again updates it)")
async def give_feedback(
    body: FeedbackIn,
    user: CurrentUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    tracer=Depends(get_question_tracer),
) -> dict:
    comment = (body.comment or "").strip() or None
    if comment and len(comment) > settings.feedback_comment_max_chars:
        limit = settings.feedback_comment_max_chars
        raise HTTPException(422, f"The comment is too long (at most {limit} characters)")
    row = (
        await session.execute(
            select(Message, Conversation)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Message.id == body.message_id)
        )
    ).first()
    if row is None or row[1].user_id != user.id or row[0].role != "assistant":
        raise HTTPException(404, "Answer not found")
    fb = (
        await session.execute(
            select(Feedback).where(
                Feedback.message_id == body.message_id, Feedback.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    created = fb is None
    if created:
        fb = Feedback(id=uuid.uuid4(), message_id=body.message_id, user_id=user.id,
                      rating=body.rating, comment=comment)  # fmt: skip
        session.add(fb)
    else:
        fb.rating = body.rating
        if comment is not None:
            fb.comment = comment
    await session.commit()
    metrics.FEEDBACK.labels(fb.rating).inc()
    # Step 7: the rating becomes a score on the answer's Langfuse trace.
    scored = tracer.score_feedback(row[0].trace_id, fb.rating, fb.comment)
    log.info("feedback_saved", scored=scored, user=user.username, message=str(body.message_id),
             rating=body.rating, has_comment=bool(fb.comment), created=created)  # fmt: skip
    return {"id": str(fb.id), "message_id": str(body.message_id), "rating": fb.rating,
            "comment": fb.comment, "saved": True, "updated": not created}  # fmt: skip
