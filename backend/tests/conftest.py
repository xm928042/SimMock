import os

os.environ.setdefault("MOCKPLANT_DB_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("MOCKPLANT_JWT_SECRET", "x" * 32)
os.environ.setdefault("MOCKPLANT_JWT_EXPIRES_MIN", "60")

import pytest_asyncio

from app.config import get_settings
from app.db import Base, engine, SessionLocal


@pytest_asyncio.fixture(autouse=True)
async def _init_db():
    # ensure clean schema per test
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield


@pytest_asyncio.fixture
async def session():
    async with SessionLocal() as s:
        yield s
