"""A small client for the REST API, used by the Chainlit chat screen.

The chat screen never touches the database or the models directly: everything goes through
`/api/v1` with the user's own login token, so the API's login and access rules always apply.
"""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class LoginExpired(ApiError):
    """The API no longer accepts this user's token (401)."""


def error_message(resp: httpx.Response) -> str:
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, list):  # pydantic validation errors
        detail = "; ".join(str(d.get("msg", d)) for d in detail)
    return str(detail or resp.text or f"HTTP {resp.status_code}")[:500]


def check(resp: httpx.Response) -> httpx.Response:
    if resp.status_code == 401:
        raise LoginExpired(401, error_message(resp))
    if resp.status_code >= 400:
        raise ApiError(resp.status_code, error_message(resp))
    return resp


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[dict]:
    """Server-sent events → dicts. Each event is one `data: {...}` line, then a blank line."""
    data: list[str] = []
    async for line in lines:
        line = line.rstrip("\r")
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif line == "" and data:
            yield json.loads("\n".join(data))
            data = []
    if data:
        yield json.loads("\n".join(data))


async def login(base_url: str, username: str, password: str, timeout: float = 30.0) -> dict:
    """Returns {"access_token", "user", ...}. Raises ApiError (401) for a wrong login."""
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout) as client:
        resp = await client.post(
            "/api/v1/auth/login", data={"username": username, "password": password}
        )
    if resp.status_code == 401:
        raise ApiError(401, error_message(resp))
    return check(resp).json()


async def signup(base_url: str, username: str, password: str, invite_code: str,
                 display_name: str | None = None, timeout: float = 30.0) -> dict:  # fmt: skip
    """Create a demo account. Returns {"access_token", "user", ...}; raises ApiError."""
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout) as client:
        resp = await client.post("/api/v1/auth/signup", json={
            "username": username, "password": password, "invite_code": invite_code,
            "display_name": display_name,
        })  # fmt: skip
    if resp.status_code >= 400:
        raise ApiError(resp.status_code, error_message(resp))
    return resp.json()


async def signup_info(base_url: str, timeout: float = 10.0) -> dict:
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout) as client:
        return check(await client.get("/api/v1/auth/signup")).json()


@dataclass
class Api:
    base_url: str
    token: str
    timeout: float = 180.0

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout,
            headers={"Authorization": f"Bearer {self.token}"},
        )

    async def _get(self, path: str) -> dict | list:
        async with self._client() as c:
            return check(await c.get(path)).json()

    async def me(self) -> dict:
        return await self._get("/api/v1/auth/me")

    async def chat(self, question: str, conversation_id: str | None) -> AsyncIterator[dict]:
        body = {"question": question, "conversation_id": conversation_id, "stream": True}
        async with (
            self._client() as c,
            c.stream("POST", "/api/v1/chat", json=body) as resp,
        ):
            if resp.status_code >= 400:
                await resp.aread()
                check(resp)
            async for event in parse_sse(resp.aiter_lines()):
                yield event

    async def feedback(self, message_id: str, rating: str, comment: str | None = None) -> dict:
        async with self._client() as c:
            resp = await c.post("/api/v1/feedback", json={
                "message_id": message_id, "rating": rating, "comment": comment,
            })  # fmt: skip
        return check(resp).json()

    async def upload(self, path: Path, filename: str, department: str, roles: str,
                     content_type: str | None = None) -> dict:  # fmt: skip
        async with self._client() as c:
            with open(path, "rb") as fh:
                resp = await c.post(
                    "/api/v1/documents/upload",
                    files={"file": (filename, fh, content_type or "application/octet-stream")},
                    data={"department": department, "allowed_roles": roles},
                )
        return check(resp).json()

    async def job(self, job_id: str) -> dict:
        return await self._get(f"/api/v1/jobs/{job_id}")

    async def documents(self) -> list[dict]:
        return await self._get("/api/v1/documents")  # type: ignore[return-value]

    # ---------- My documents (Step 9b) ----------

    async def my_upload(self, path: Path, filename: str, content_type: str | None = None) -> dict:
        async with self._client() as c:
            with open(path, "rb") as fh:
                resp = await c.post(
                    "/api/v1/my/documents",
                    files={"file": (filename, fh, content_type or "application/octet-stream")},
                )
        return check(resp).json()

    async def my_documents(self) -> dict:
        return await self._get("/api/v1/my/documents")  # type: ignore[return-value]

    async def my_delete(self, document_id: str) -> dict:
        async with self._client() as c:
            return check(await c.delete(f"/api/v1/my/documents/{document_id}")).json()
