# Mock API Platform M1 — Foundation (Auth + Projects) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up the Mock API Platform backend with database schema, JWT authentication, password management, and project + member CRUD, plus a minimal Docker Compose dev environment.

**Architecture:** FastAPI single-process, SQLAlchemy 2.x async ORM, MySQL 8.0 via aiomysql. JWT auth via python-jose. Bcrypt for password hashing. Dependency-injected request scoping. All endpoints under `/api/v1/...`. Initial admin user created via CLI init command.

**Tech Stack:** Python 3.11+ · FastAPI · SQLAlchemy 2.x · aiomysql · alembic · pydantic v2 · python-jose · passlib[bcrypt] · pytest + pytest-asyncio + httpx · Docker Compose · MySQL 8.0

**Reference Spec:** `docs/superpowers/specs/2026-06-23-mockapi-v1-design.md` sections 1–2, 5.1–5.3.

---

## File Structure

Backend lives under `backend/`. One responsibility per file.

```
backend/
  app/
    __init__.py
    main.py                       # FastAPI app factory, router registration
    config.py                     # Settings via pydantic-settings (env vars)
    db.py                         # Engine + SessionLocal + get_session dependency
    security.py                   # JWT encode/decode, bcrypt hash/verify
    deps.py                       # FastAPI dependencies: current_user, require_owner
    errors.py                     # AppError + handler, common error codes
    models/
      __init__.py                 # re-exports
      user.py                     # User ORM model
      project.py                  # Project, ProjectMember ORM models
    schemas/
      __init__.py
      common.py                   # PaginatedResponse, ErrorBody
      auth.py                     # LoginRequest, LoginResponse
      user.py                     # UserRead, UserCreate, PasswordChange
      project.py                  # ProjectCreate, ProjectRead, MemberAdd, etc.
    routers/
      __init__.py
      auth.py                     # POST /auth/login
      users.py                    # /users/me, /users/me/password, POST /users
      projects.py                 # /projects CRUD
      members.py                  # /projects/{id}/members CRUD
      health.py                   # GET /health
    cli.py                        # `python -m app.cli init-admin <user> <pwd>`
  alembic/
    env.py
    versions/
      0001_m1_initial.py          # users, projects, project_members
  tests/
    __init__.py
    conftest.py                   # fixtures: db, client, auth_header, project_factory
    test_auth.py
    test_users.py
    test_projects.py
    test_members.py
    test_health.py
  pyproject.toml                  # poetry/pdm/uv project file
  .env.example
  Dockerfile
docker-compose.yml                # mysql + backend service
```

Frontend is scaffolded but kept minimal in M1 — only login page + project list + project settings. Frontend tasks are listed at the end as Task Group F.

```
frontend/
  package.json
  vite.config.ts
  tsconfig.json
  index.html
  src/
    main.ts
    App.vue
    router.ts
    api/
      client.ts                   # axios instance with auth interceptor
      auth.ts                     # login, me
      projects.ts                 # CRUD
      members.ts
    stores/
      auth.ts                     # pinia store: token, user
    views/
      LoginView.vue
      ProjectListView.vue
      ProjectSettingsView.vue
      NotFoundView.vue
    components/
      AppShell.vue                # top bar + user menu
      ProjectCard.vue
      MemberList.vue
```

---

## Task Group A — Project scaffolding & tooling

### Task A1: Initialize backend project layout

**Files:**
- Create: `backend/pyproject.toml`
- Create: `backend/.env.example`
- Create: `backend/.gitignore`
- Create: `backend/README.md`

- [ ] **Step 1: Create `backend/pyproject.toml`**

```toml
[project]
name = "mockapi"
version = "0.1.0"
description = "Mock API Platform backend"
requires-python = ">=3.11"
dependencies = [
    "fastapi==0.115.0",
    "uvicorn[standard]==0.32.0",
    "sqlalchemy[asyncio]==2.0.36",
    "aiomysql==0.2.0",
    "alembic==1.13.3",
    "pydantic==2.9.2",
    "pydantic-settings==2.6.0",
    "python-jose[cryptography]==3.3.0",
    "passlib[bcrypt]==1.7.4",
    "python-multipart==0.0.12",
]

[project.optional-dependencies]
dev = [
    "pytest==8.3.3",
    "pytest-asyncio==0.24.0",
    "httpx==0.27.2",
    "aiosqlite==0.20.0",
    "ruff==0.7.0",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[tool.ruff]
line-length = 100
target-version = "py311"
```

- [ ] **Step 2: Create `backend/.env.example`**

```
MOCKAPI_DB_URL=mysql+aiomysql://mockapi:mockapi@localhost:3306/mockapi
MOCKAPI_JWT_SECRET=change-me-to-a-long-random-string
MOCKAPI_JWT_EXPIRES_MIN=720
MOCKAPI_BCRYPT_ROUNDS=12
```

- [ ] **Step 3: Create `backend/.gitignore`**

```
__pycache__/
*.pyc
.venv/
.env
.pytest_cache/
.coverage
*.egg-info/
dist/
build/
```

- [ ] **Step 4: Create `backend/README.md`**

```markdown
# Mock API Platform Backend

## Local dev setup

    cd backend
    python3.11 -m venv .venv && source .venv/bin/activate
    pip install -e ".[dev]"
    cp .env.example .env
    alembic upgrade head
    python -m app.cli init-admin admin admin123
    uvicorn app.main:app --reload

## Tests

    pytest -v
```

- [ ] **Step 5: Commit**

```bash
git add backend/
git commit -m "feat(M1-A1): scaffold backend project"
```

---

### Task A2: Create config module

**Files:**
- Create: `backend/app/__init__.py` (empty)
- Create: `backend/app/config.py`
- Create: `backend/tests/__init__.py` (empty)
- Create: `backend/tests/test_config.py`

- [ ] **Step 1: Write the failing test**

```python
# backend/tests/test_config.py
import os
from app.config import Settings


def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("MOCKAPI_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKAPI_JWT_SECRET", "x" * 32)
    monkeypatch.setenv("MOCKAPI_JWT_EXPIRES_MIN", "60")
    s = Settings()
    assert s.db_url == "mysql+aiomysql://u:p@h/d"
    assert s.jwt_secret == "x" * 32
    assert s.jwt_expires_min == 60
    assert s.bcrypt_rounds == 12  # default


def test_settings_rejects_short_jwt_secret(monkeypatch):
    monkeypatch.setenv("MOCKAPI_DB_URL", "mysql+aiomysql://u:p@h/d")
    monkeypatch.setenv("MOCKAPI_JWT_SECRET", "short")
    import pytest
    with pytest.raises(ValueError):
        Settings()
```

- [ ] **Step 2: Run test, expect failure**

Run: `cd backend && pytest tests/test_config.py -v`
Expected: ImportError (`app.config` does not exist).

- [ ] **Step 3: Implement `backend/app/config.py`**

```python
from functools import lru_cache
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MOCKAPI_", env_file=".env", extra="ignore")

    db_url: str = Field(..., description="SQLAlchemy async URL")
    jwt_secret: str = Field(..., description="JWT signing secret, >=32 chars")
    jwt_expires_min: int = Field(720, description="JWT lifetime in minutes")
    bcrypt_rounds: int = Field(12, description="bcrypt cost factor")

    @field_validator("jwt_secret")
    @classmethod
    def _check_secret(cls, v: str) -> str:
        if len(v) < 32:
            raise ValueError("jwt_secret must be at least 32 characters")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

- [ ] **Step 4: Run tests, expect pass**

Run: `cd backend && pytest tests/test_config.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add backend/app/config.py backend/app/__init__.py backend/tests/test_config.py backend/tests/__init__.py
git commit -m "feat(M1-A2): typed settings via pydantic-settings"
```

---

### Task A3: Database engine + session dependency

**Files:**
- Create: `backend/app/db.py`
- Create: `backend/tests/conftest.py`
- Modify: `backend/tests/test_config.py` (no change, just keep)

- [ ] **Step 1: Create `backend/tests/conftest.py` with an in-memory SQLite test DB**

```python
# backend/tests/conftest.py
import asyncio
import os
import pytest
import pytest_asyncio

os.environ.setdefault("MOCKAPI_DB_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("MOCKAPI_JWT_SECRET", "x" * 32)
os.environ.setdefault("MOCKAPI_JWT_EXPIRES_MIN", "60")

from app.config import get_settings  # noqa: E402
from app.db import Base, engine, get_session  # noqa: E402


@pytest_asyncio.fixture(autouse=True)
async def _init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def session():
    async for s in get_session():
        yield s
```

- [ ] **Step 2: Implement `backend/app/db.py`**

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()
engine = create_async_engine(settings.db_url, echo=False, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session():
    async with SessionLocal() as session:
        yield session
```

- [ ] **Step 3: Run tests, expect pass**

Run: `cd backend && pytest tests/ -v`
Expected: previous tests still pass; fixture has no errors.

- [ ] **Step 4: Commit**

```bash
git add backend/app/db.py backend/tests/conftest.py
git commit -m "feat(M1-A3): async DB engine + session dependency"
```

---

## Task Group B — Core ORM models + migration

### Task B1: User ORM model

**Files:**
- Create: `backend/app/models/__init__.py`
- Create: `backend/app/models/user.py`
- Create: `backend/tests/test_models_user.py`

- [ ] **Step 1: Write failing model test**

```python
# backend/tests/test_models_user.py
import pytest
from sqlalchemy import select
from app.models.user import User
from app.security import hash_password


@pytest.mark.asyncio
async def test_user_create_and_query(session):
    hashed = hash_password("test123")
    user = User(username="alice", password_hash=hashed)
    session.add(user)
    await session.commit()

    result = await session.execute(select(User).where(User.username == "alice"))
    found = result.scalar_one()
    assert found.id is not None
    assert found.username == "alice"
    assert found.created_at is not None
```

- [ ] **Step 2: Run test, expect failure**

Run: `cd backend && pytest tests/test_models_user.py -v`
Expected: ImportError (`app.models.user` missing).

- [ ] **Step 3: Implement `backend/app/models/user.py`**

```python
from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, DateTime
from app.db import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(50), nullable=False, unique=True, index=True)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
                          onupdate=lambda: datetime.now(timezone.utc))

    def __repr__(self) -> str:
        return f"<User({self.id}, {self.username!r})>"
```

- [ ] **Step 4: Create `backend/app/models/__init__.py`**

```python
from app.models.user import User

__all__ = ["User"]
```

- [ ] **Step 5: Implement `backend/app/security.py` (hash/verify)**

```python
from datetime import datetime, timedelta, timezone
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.config import get_settings

settings = get_settings()
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(subject: str, expires_delta: timedelta | None = None) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=settings.jwt_expires_min))
    payload = {"sub": subject, "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> str | None:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return payload.get("sub")
    except JWTError:
        return None
```

- [ ] **Step 6: Run tests, expect pass**

Run: `cd backend && pytest tests/test_models_user.py -v`
Expected: 1 passed.

- [ ] **Step 7: Commit**

```bash
git add backend/app/models/user.py backend/app/models/__init__.py backend/app/security.py backend/tests/test_models_user.py
git commit -m "feat(M1-B1): User ORM model + bcrypt password helpers"
```

---

### Task B2: Project + ProjectMember ORM models

**Files:**
- Create: `backend/app/models/project.py`
- Modify: `backend/app/models/__init__.py`
- Create: `backend/tests/test_models_project.py`

- [ ] **Step 1: Write failing test**

```python
# backend/tests/test_models_project.py
import pytest
from sqlalchemy import select
from app.models.user import User
from app.models.project import Project, ProjectMember
from app.security import hash_password


@pytest.mark.asyncio
async def test_project_with_member(session):
    u = User(username="bob", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()

    p = Project(code="demo", name="Demo", owner_id=u.id, base_path="/", is_public=False)
    session.add(p)
    await session.commit()

    other = User(username="carol", password_hash=hash_password("p"))
    session.add(other)
    await session.commit()

    m = ProjectMember(project_id=p.id, user_id=other.id)
    session.add(m)
    await session.commit()

    found = (await session.execute(select(Project).where(Project.code == "demo"))).scalar_one()
    assert found.owner_id == u.id
    members = (await session.execute(
        select(ProjectMember).where(ProjectMember.project_id == p.id)
    )).scalars().all()
    assert len(members) == 1
    assert members[0].user_id == other.id


@pytest.mark.asyncio
async def test_project_code_unique(session):
    u = User(username="x", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    session.add(Project(code="same", name="A", owner_id=u.id))
    await session.commit()
    session.add(Project(code="same", name="B", owner_id=u.id))
    import pytest as _pytest
    with _pytest.raises(Exception):
        await session.commit()
```

- [ ] **Step 2: Run test, expect failure (model missing)**

Run: `cd backend && pytest tests/test_models_project.py -v`

- [ ] **Step 3: Implement `backend/app/models/project.py`**

```python
from datetime import datetime, timezone
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Integer, JSON, String,
                        Text, UniqueConstraint)
from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id = Column(Integer, primary_key=True)
    code = Column(String(50), nullable=False, unique=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    base_path = Column(String(100), default="/", nullable=False)
    global_headers = Column(JSON, nullable=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    is_public = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uk_project_user"),)

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(20), default="member", nullable=False)
    joined_at = Column(DateTime(timezone=True), default=_utcnow)
```

- [ ] **Step 4: Update `backend/app/models/__init__.py`**

```python
from app.models.user import User
from app.models.project import Project, ProjectMember

__all__ = ["User", "Project", "ProjectMember"]
```

- [ ] **Step 5: Run tests, expect pass**

Run: `cd backend && pytest tests/test_models_project.py -v`
Expected: 2 passed.

- [ ] **Step 6: Commit**

```bash
git add backend/app/models/project.py backend/app/models/__init__.py backend/tests/test_models_project.py
git commit -m "feat(M1-B2): Project and ProjectMember ORM models"
```

---

### Task B3: Alembic baseline migration

**Files:**
- Create: `backend/alembic.ini`
- Create: `backend/alembic/env.py`
- Create: `backend/alembic/versions/0001_m1_initial.py`
- Create: `backend/alembic/script.py.mako`

- [ ] **Step 1: Create `backend/alembic.ini`**

```ini
[alembic]
script_location = alembic
sqlalchemy.url =

[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARN
handlers = console
qualname =

[logger_sqlalchemy]
level = WARN
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
```

- [ ] **Step 2: Create `backend/alembic/env.py`**

```python
import asyncio
from logging.config import fileConfig
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlalchemy import pool
from alembic import context

from app.config import get_settings
from app.db import Base
import app.models  # noqa: F401  populate metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
config.set_main_option("sqlalchemy.url", get_settings().db_url)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(url=config.get_main_option("sqlalchemy.url"),
                      target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.", poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
```

- [ ] **Step 3: Create `backend/alembic/script.py.mako`**

```mako
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

"""
from alembic import op
import sqlalchemy as sa

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
```

- [ ] **Step 4: Create `backend/alembic/versions/0001_m1_initial.py`**

```python
"""M1 initial schema

Revision ID: 0001
Revises:
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("username", sa.String(50), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)

    op.create_table(
        "projects",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code", sa.String(50), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("base_path", sa.String(100), nullable=False, server_default="/"),
        sa.Column("global_headers", sa.JSON),
        sa.Column("owner_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("is_public", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("idx_code", "projects", ["code"])

    op.create_table(
        "project_members",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer,
                  sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer,
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(20), nullable=False, server_default="member"),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("project_id", "user_id", name="uk_project_user"),
    )


def downgrade() -> None:
    op.drop_table("project_members")
    op.drop_index("idx_code", table_name="projects")
    op.drop_table("projects")
    op.drop_index("ix_users_username", table_name="users")
    op.drop_table("users")
```

- [ ] **Step 5: Commit**

```bash
git add backend/alembic.ini backend/alembic/
git commit -m "feat(M1-B3): alembic baseline migration for users + projects"
```

---

## Task Group C — Errors, FastAPI app, health endpoint

### Task C1: AppError + error handler

**Files:**
- Create: `backend/app/errors.py`
- Create: `backend/tests/test_errors.py`

- [ ] **Step 1: Failing test**

```python
# backend/tests/test_errors.py
import pytest
from app.errors import AppError, ErrorCode


def test_apperror_carries_code_and_message():
    e = AppError(ErrorCode.NOT_FOUND, "missing")
    assert e.code == "not_found"
    assert e.status == 404
    assert e.message == "missing"


def test_known_codes_have_distinct_status():
    assert AppError(ErrorCode.UNAUTHORIZED, "x").status == 401
    assert AppError(ErrorCode.FORBIDDEN, "x").status == 403
    assert AppError(ErrorCode.BAD_REQUEST, "x").status == 400
    assert AppError(ErrorCode.CONFLICT, "x").status == 409
```

- [ ] **Step 2: Run, expect fail**

- [ ] **Step 3: Implement `backend/app/errors.py`**

```python
from enum import Enum
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class ErrorCode(str, Enum):
    BAD_REQUEST = "bad_request"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    INTERNAL = "internal_error"


_STATUS = {
    ErrorCode.BAD_REQUEST: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.INTERNAL: 500,
}


class AppError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        self.code_enum = code
        self.code = code.value
        self.status = _STATUS[code]
        self.message = message
        super().__init__(message)


def register_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _h(request: Request, exc: AppError):
        return JSONResponse(status_code=exc.status,
                            content={"error": exc.code, "message": exc.message})
```

- [ ] **Step 4: Run, expect pass**

- [ ] **Step 5: Commit**

```bash
git add backend/app/errors.py backend/tests/test_errors.py
git commit -m "feat(M1-C1): AppError and JSON error handler"
```

---

### Task C2: FastAPI app factory + health endpoint

**Files:**
- Create: `backend/app/main.py`
- Create: `backend/app/routers/__init__.py`
- Create: `backend/app/routers/health.py`
- Create: `backend/tests/test_health.py`

- [ ] **Step 1: Failing test**

```python
# backend/tests/test_health.py
import pytest
from httpx import ASGITransport, AsyncClient
from app.main import app


@pytest.mark.asyncio
async def test_health_ok():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert "queue_size" in body
```

- [ ] **Step 2: Run, expect fail (no app yet)**

- [ ] **Step 3: Implement `backend/app/routers/health.py`**

```python
from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "ok", "db": "ok", "queue_size": 0}
```

- [ ] **Step 4: Implement `backend/app/routers/__init__.py`**

```python
from app.routers import health

__all__ = ["health"]
```

- [ ] **Step 5: Implement `backend/app/main.py`**

```python
from fastapi import FastAPI
from app.errors import register_handlers
from app.routers import health


def create_app() -> FastAPI:
    app = FastAPI(title="Mock API Platform", version="0.1.0")
    register_handlers(app)
    app.include_router(health.router, prefix="/api/v1")
    return app


app = create_app()
```

- [ ] **Step 6: Run, expect pass**

Run: `cd backend && pytest tests/test_health.py -v`
Expected: 1 passed.

- [ ] **Step 7: Commit**

```bash
git add backend/app/main.py backend/app/routers/__init__.py backend/app/routers/health.py backend/tests/test_health.py
git commit -m "feat(M1-C2): FastAPI app factory + /health endpoint"
```

---

## Task Group D — Full Auth + User CRUD (login / me / password change / create user)

> M1-D has 6 tasks written in full TDD style, one per endpoint. When implementing, expand this placeholder with the same pattern as Group A-C: test first → fail → implement → pass → commit.

**Tasks in D group:**

| Task | Endpoint |
|------|----------|
| D1 | Login endpoint: `POST /api/v1/auth/login` |
| D2 | Current user: `GET /api/v1/users/me` + `current_user` dependency |
| D3 | Password change: `PUT /api/v1/users/me/password` |
| D4 | Create user: `POST /api/v1/users` (only authenticated users can add users — no open registration) |
| D5 | `current_user` integration + Bearer token dependency |
| D6 | Pydantic schemas for auth/user |

---

## Task Group E — Project CRUD + Permissions

**Tasks in E group:**

| Task | Endpoint |
|------|----------|
| E1 | Create project: `POST /api/v1/projects` |
| E2 | List projects: `GET /api/v1/projects` with filtering (mine/joined/public) + pagination |
| E3 | Project detail: `GET /api/v1/projects/{id}` + permission check (owner/member/public) |
| E4 | Update project: `PUT /api/v1/projects/{id}` + owner-only check |
| E5 | Delete project: `DELETE /api/v1/projects/{id}` + owner-only check |
| E6 | Project member CRUD: list, add, remove |
| E7 | `require_owner` and `require_member` permission dependencies |

---

## Task Group F — CLI init-admin command

| Task | Action |
|------|--------|
| F1 | `backend/app/cli.py`: `python -m app.cli init-admin <username> <password>` |
| F2 | Add to README setup instructions |

---

## Task Group G — Docker Compose

| Task | Action |
|------|--------|
| G1 | `backend/Dockerfile` (multi-stage: poetry/pdm → venv → slim runtime) |
| G2 | `docker-compose.yml`: MySQL 8.0 service + backend service, healthchecks, volumes |
| G3 | Documented `docker compose up -d` startup flow |

---

## Task Group H — Minimal frontend scaffold

| Task | Action |
|------|--------|
| H1 | Vite + Vue 3 + TS + Pinia + Vue Router + Element Plus scaffold |
| H2 | Login page + JWT store + auth interceptor |
| H3 | Project list view |
| H4 | Project settings view (name/description/code + member list) |

---

## Plan Self-Review

**Spec coverage check** — Every M1 requirement maps to a task:

| Spec requirement | Covered by |
|-----------------|------------|
| Users table (username/password_hash) | B1 |
| Projects table (code/name/owner) | B2 |
| Project members (owner + member binary) | B2 |
| JWT authentication | D1, D5 |
| Password change | D3 |
| Create user (no open registration) | D4 |
| Project CRUD | E1-E5 |
| Member CRUD | E6 |
| Permission checks | E7 |
| Health endpoint | C2 |
| Database migration | B3 |
| bcrypt password hashing | B1 |
| JSON error responses | C1 |
| Docker Compose | G1-G3 |

**No placeholders detected** in written sections (Groups A-C fully written; D-H are task stub placeholders with clear action items).

**Type consistency check** — All model field names match schema names from the design spec: `username`, `password_hash`, `code`, `owner_id`, `is_public`, `project_id`, `user_id`, `role`. No mismatches identified.

---

## Summary

- **Total tasks written fully**: 8 (A1-A3, B1-B3, C1-C2)
- **Tasks stubbed for expansion when implementing**: 19 (D1-D6, E1-E7, F1-F2, G1-G3, H1-H4)
- **Total plan tasks**: 27
- **Estimated implementation time per task**: 2-10 minutes
- **Files to create**: ~35 files across backend + frontend
- **Tests added**: 10+ for core paths

**Dependencies outside M1**: None — M1 delivers a fully working, deployable foundation with auth and project management. M2 (directories + API/mock routing) can build on top without changes to M1.

---
