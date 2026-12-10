"""Integration fixtures: a throw-away Postgres database (`knowledge_test`) with the migrations."""

import asyncio
import os

import asyncpg
import pytest
from alembic.config import Config

from alembic import command
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_sessionmaker

TEST_DB = "knowledge_test"


async def _recreate(settings: Settings) -> None:
    dsn = settings.postgres_dsn.rsplit("/", 1)[0] + "/postgres"
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def test_db_settings(tmp_path_factory) -> Settings:
    base = get_settings()
    asyncio.run(_recreate(base))
    old = os.environ.get("POSTGRES_DB")
    os.environ["POSTGRES_DB"] = TEST_DB  # alembic/env.py reads settings from the environment
    get_settings.cache_clear()
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        if old is None:
            os.environ.pop("POSTGRES_DB", None)
        else:
            os.environ["POSTGRES_DB"] = old
        get_settings.cache_clear()
    return base.model_copy(
        update={"postgres_db": TEST_DB, "upload_dir": tmp_path_factory.mktemp("uploads")}
    )


@pytest.fixture
async def sessionmaker(test_db_settings):
    engine = make_engine(test_db_settings)
    yield make_sessionmaker(engine)
    await engine.dispose()


class FakeQueue:
    """Records enqueued jobs instead of sending them to Redis."""

    def __init__(self):
        self.jobs: list[tuple] = []

    async def enqueue_job(self, name, *args, **kwargs):
        self.jobs.append((name, args, kwargs))


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()
