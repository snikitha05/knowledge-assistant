"""Version 1 of the REST API, mounted at `/api/v1`. Every route needs a login token except
`POST /auth/login` and `POST /auth/signup`."""

from fastapi import APIRouter

from app.api.v1 import auth, chat, conversations, documents, my_documents

router = APIRouter()
for module in (auth, chat, conversations, documents, my_documents):
    router.include_router(module.router)
