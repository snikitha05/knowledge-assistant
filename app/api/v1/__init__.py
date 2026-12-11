"""Version 1 of the REST API, mounted at `/api/v1`. Every route needs a login token except
`POST /auth/login`."""

from fastapi import APIRouter

from app.api.v1 import auth, chat, conversations, documents

router = APIRouter()
for module in (auth, chat, conversations, documents):
    router.include_router(module.router)
