"""The chat screen (Chainlit), at http://localhost:8001. Run with `make ui`.

Log in with a username and password (checked by the API), ask questions and watch the answer
stream in, click a citation (S1, S2 …) to see the exact passage and open the file, rate answers
with 👍 / 👎, and (admins) upload documents. Everything goes through the REST API with the
user's own login token, so the same access rules apply as for any other API client.
"""

import asyncio
import mimetypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import chainlit as cl  # noqa: E402
import httpx  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.logging import configure_logging, get_logger  # noqa: E402
from ui.api_client import Api, ApiError, LoginExpired, login  # noqa: E402
from ui.render import (  # noqa: E402
    accept_types,
    documents_table,
    greeting,
    job_finished,
    job_text,
    role_choices,
    source_panel,
    sources_footer,
)

settings = get_settings()
configure_logging(settings.log_level)
log = get_logger("ui")

LOGIN_EXPIRED = "Your login has expired. Please log out (top right) and log in again."
API_DOWN = "The assistant's server is not responding right now. Please try again in a minute."
FEEDBACK_FAILED = "Sorry, your feedback could not be saved. Please try again."


# ---------- login ----------


@cl.password_auth_callback
async def auth(username: str, password: str) -> cl.User | None:
    try:
        data = await login(settings.ui_api_url, username.strip(), password)
    except ApiError:
        log.info("ui_login_failed", username=username[:128])
        return None
    except httpx.HTTPError as exc:
        log.error("ui_login_api_unreachable", error=str(exc))
        return None
    user = data["user"]
    return cl.User(
        identifier=user["username"],
        display_name=user.get("display_name"),
        metadata={**user, "token": data["access_token"]},
    )


def api() -> Api:
    user = cl.user_session.get("user")
    return Api(settings.ui_api_url, user.metadata["token"], settings.ui_request_timeout_seconds)


def me() -> dict:
    return cl.user_session.get("user").metadata


def can_read_department(user: dict, department: str) -> bool:
    deps = {d.lower() for d in user.get("departments") or []}
    return settings.all_departments.lower() in deps or department.lower() in deps


# ---------- start ----------


@cl.on_chat_start
async def start() -> None:
    user = me()
    cl.user_session.set("conversation_id", None)
    cl.user_session.set("feedback_actions", {})
    examples = [e["question"] for e in settings.ui_example_questions
                if can_read_department(user, e["department"])]  # fmt: skip
    actions = [
        cl.Action(name="example", payload={"question": q}, label=f"💬 {q}", tooltip="Ask this")
        for q in examples[: settings.ui_example_questions_shown]
    ]
    actions.append(cl.Action(name="list_documents", payload={}, label="📚 Documents I can read"))
    if user.get("can_manage_documents"):
        actions.append(cl.Action(name="upload", payload={}, label="📄 Upload a document"))
    await cl.Message(content=greeting(user), actions=actions).send()


# ---------- questions and answers ----------


@cl.on_message
async def on_message(message: cl.Message) -> None:
    await answer(message.content)


@cl.action_callback("example")
async def on_example(action: cl.Action) -> None:
    question = action.payload["question"]
    await cl.Message(content=question, type="user_message", author=me()["username"]).send()
    await answer(question)


async def answer(question: str) -> None:
    msg = cl.Message(content="")
    final: dict | None = None
    message_id: str | None = None
    problem: str | None = None
    try:
        async for event in api().chat(question, cl.user_session.get("conversation_id")):
            kind = event.get("type")
            if kind == "conversation":
                cl.user_session.set("conversation_id", event["conversation_id"])
            elif kind == "token":
                await msg.stream_token(event["text"])
            elif kind == "done":
                final, message_id = event["answer"], event["message_id"]
            elif kind == "error":
                problem = event.get("message")
    except LoginExpired:
        problem = LOGIN_EXPIRED
    except ApiError as exc:
        # "Please slow down" (429) and "too long" (422) are already written for the user.
        written = exc.status in (422, 429)
        problem = exc.message if written else f"Sorry, that didn't work: {exc.message}"
    except httpx.HTTPError as exc:
        log.error("ui_chat_failed", error=f"{type(exc).__name__}: {exc}")
        problem = API_DOWN

    if final is None:
        msg.content = (msg.content + "\n\n" if msg.content else "") + (problem or API_DOWN)
        await msg.send()
        return

    sources = final.get("sources") or []
    msg.content = final["answer"] + sources_footer(sources)
    msg.elements = [cl.Text(name=s["id"], content=source_panel(s), display="side")
                    for s in sources]  # fmt: skip
    up = cl.Action(name="feedback", payload={"message_id": message_id, "rating": "up"},
                   label="👍", tooltip="This answer helped")  # fmt: skip
    down = cl.Action(name="feedback", payload={"message_id": message_id, "rating": "down"},
                     label="👎", tooltip="This answer was wrong or not helpful")  # fmt: skip
    msg.actions = [up, down]
    cl.user_session.get("feedback_actions")[message_id] = [up, down]
    await msg.send()


@cl.action_callback("feedback")
async def on_feedback(action: cl.Action) -> None:
    message_id, rating = action.payload["message_id"], action.payload["rating"]
    for a in cl.user_session.get("feedback_actions", {}).pop(message_id, [action]):
        await a.remove()
    comment = None
    if rating == "down":
        reply = await cl.AskUserMessage(
            content="Sorry it didn't help. What was wrong? Type a short comment, or **skip**.",
            timeout=settings.ui_feedback_comment_timeout_seconds,
        ).send()
        text = (reply or {}).get("output", "").strip()
        if text and text.lower() not in {"skip", "no", "-"}:
            comment = text
    try:
        await api().feedback(message_id, rating, comment)
    except LoginExpired:
        await cl.Message(content=LOGIN_EXPIRED).send()
        return
    except (ApiError, httpx.HTTPError) as exc:
        log.error("ui_feedback_failed", error=str(exc))
        await cl.Message(content=FEEDBACK_FAILED).send()
        return
    thanks = "👍 Thanks, glad it helped!" if rating == "up" else "👎 Thanks, it was saved."
    await cl.Message(content=thanks).send()


# ---------- documents ----------


@cl.action_callback("list_documents")
async def on_list_documents(_action: cl.Action) -> None:
    try:
        docs = await api().documents()
    except LoginExpired:
        await cl.Message(content=LOGIN_EXPIRED).send()
        return
    except (ApiError, httpx.HTTPError):
        await cl.Message(content=API_DOWN).send()
        return
    await cl.Message(content=documents_table(docs)).send()


async def choose(question: str, options: list[tuple[str, str]]) -> str | None:
    actions = [cl.Action(name="choice", payload={"value": value}, label=label)
               for label, value in options]  # fmt: skip
    res = await cl.AskActionMessage(
        content=question, actions=actions, timeout=settings.ui_upload_ask_timeout_seconds
    ).send()
    return res["payload"]["value"] if res else None


@cl.action_callback("upload")
async def on_upload(_action: cl.Action) -> None:
    # Chainlit links an uploaded file to its question through the question's parent step; a
    # button callback has none (messages in on_message do), so the dialogue runs inside one.
    async with cl.Step(name="Upload a document", type="run"):
        await upload_dialogue()


async def upload_dialogue() -> None:
    if not me().get("can_manage_documents"):
        await cl.Message(content="Only admins can upload documents.").send()
        return
    files = await cl.AskFileMessage(
        content="Choose a document to add (PDF, Word, PowerPoint, web page, image, CSV or Excel).",
        accept=accept_types(settings),
        max_size_mb=settings.max_upload_mb,
        timeout=settings.ui_upload_ask_timeout_seconds,
    ).send()
    if not files:
        await cl.Message(content="No file was chosen, so nothing was uploaded.").send()
        return
    file = files[0]
    department = await choose("Which department does it belong to?",
                              [(d, d) for d in settings.departments])  # fmt: skip
    if not department:
        return
    roles = await choose(f"Who in **{department}** may read it?", role_choices(settings))
    if not roles:
        return
    status = cl.Message(content=f"⏳ Uploading **{file.name}**…")
    await status.send()
    try:
        content_type = file.type or mimetypes.guess_type(file.name)[0]
        job = await api().upload(Path(file.path), file.name, department, roles, content_type)
        status.content = job_text(job)
        await status.update()
        waited = 0.0
        while not job_finished(job) and waited < settings.ui_upload_wait_seconds:
            await asyncio.sleep(settings.ui_upload_poll_seconds)
            waited += settings.ui_upload_poll_seconds
            job = await api().job(job["job_id"])
            text = job_text(job)
            if text != status.content:
                status.content = text
                await status.update()
        if not job_finished(job):
            status.content = (
                f"⏳ **{file.name}** is still being processed. It will become searchable by "
                "itself; check **📚 Documents I can read** later."
            )
            await status.update()
    except LoginExpired:
        status.content = LOGIN_EXPIRED
        await status.update()
    except ApiError as exc:
        status.content = f"❌ The upload was refused: {exc.message}"
        await status.update()
    except httpx.HTTPError:
        status.content = API_DOWN
        await status.update()
