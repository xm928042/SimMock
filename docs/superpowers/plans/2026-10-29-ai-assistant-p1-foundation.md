# AI 助手统一入口 —— P1 地基与只读能力实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付一个全局悬浮的 AI 助手：能回答手册问题并给锚点链接、直接跳转页面、查询项目与接口；会话跟着人走；没有项目的页面也能用。

**Architecture:** 新增 `/ai/assistant/*` 全局路由与 `app/services/ai_assistant/` 服务包；会话从「项目下」改为「人的全局会话 + 消息带上下文」；`resolve_ai_settings` 增加「无项目 → 个人可用的系统配置」分支；前端在 `App.vue` 挂全局 dock，用 Pinia 管开关与上下文。

**Tech Stack:** FastAPI + SQLAlchemy async + Alembic + MySQL 8；Vue 3 + Pinia + Element Plus + vue-i18n；pytest / `node --experimental-strip-types` 守卫 / Playwright。

**Spec:** `docs/superpowers/specs/2026-10-29-ai-assistant-unified-entry-design.md`

## 范围说明

本计划只覆盖 spec §11 的 **P1**：C1 手册解答、C2 入口跳转、C3 项目/接口查询 + 全局面板 + 会话模型改造 + AI 配置解析与个人设置。P2（生成、diff、授权、票据、审计）与 P3（创建、删除、影响范围、对账）在 P1 落地后另写计划——它们依赖 P1 的真实接口。

## Global Constraints

- 用户可见文案全部走 i18n：`frontend/src/locales/zh-CN/*.ts` + `frontend/src/locales/en/*.ts`；缺键由 `vue-tsc` 与 `scripts/locales-parity.test.mts` 抓。
- 表结构变更同步三处：`backend/app/models/*.py`、`backend/alembic/versions/NNNN_*.py`、`mockapi_schema.sql`；迁移在临时库试跑 upgrade/downgrade，绝不碰开发库。
- 后端测试：`cd backend && .venv/bin/pytest <file> -q`（MySQL 8，默认 `mockapi_test@127.0.0.1:13306`）。
- 前端改动必须跑 `cd frontend && npm run build`（`vue-tsc` 不编译模板）。
- P1 只读：不新增业务写接口；查询走现有 ORM/service 并带 RBAC 过滤。
- 数据边界：不把变量值、连接串、密钥发给模型；P1 只发名称 / 路径 / 结构摘要。
- 会话按用户隔离：任何按 id 读取会话/消息的路径都必须带 `user_id` 过滤，越权返回 404。
- 手册锚点必须与前端 `ManualDrawer.slugify()` 同规则：优先取标题括号内的 ASCII slug。
- 每个任务独立 commit；提交前跑本任务的全部测试。

## Review Focus

1. 未登录 / 没有个人可用 AI 配置时打开 dock —— 应给出明确提示与设置入口，不是白屏、不是 500。
2. 跨用户会话 id 访问 —— 应 404，不泄露会话是否存在。
3. 手册锚点不存在 / 英文手册缺失 —— 链接应降级到手册顶部或中文手册，不报错。
4. 查询关键词含 `%` `_` `'` 或超长 —— 应返回空列表或正常结果，不 500、不注入。
5. 消息超长 / 上下文含大段未保存编辑内容 —— 应截断后继续，不崩溃；上下文只作文本，不执行。

---

### Task 1: 数据库与模型扩展

**Files:**
- Create: `backend/alembic/versions/0069_ai_assistant_global.py`
- Modify: `backend/app/models/ai_conversation.py`
- Modify: `backend/app/models/user.py`
- Modify: `backend/app/models/ai_config.py`
- Modify: `backend/app/models/ai_usage.py`
- Modify: `backend/app/routers/users.py`（`_purge_user_references`）
- Modify: `mockapi_schema.sql`
- Test: `backend/tests/test_ai_assistant_schema.py`

**Interfaces:**
- Consumes: 现有 `AIConversation` / `AIMessage` / `User` / `AIConfig` / `AIUsage` 模型。
- Produces:
  - `AIConversation.project_id: int | None`
  - `AIConversation.user_id: int | None`
  - `AIConversation.scope: str`（`'project' | 'global'`，默认 `'project'`）
  - `AIMessage.context: dict | None`
  - `AIMessage.ai_config_id: int | None`
  - `User.default_ai_config_id: int | None`
  - `AIConfig.allow_personal_use: bool`
  - `AIUsage.project_id: int | None`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_schema.py
"""全局会话与个人配置字段的模型级测试（不依赖 HTTP）。"""
from __future__ import annotations

from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_usage import AIUsage
from app.models.user import User


async def test_global_conversation_allows_null_project(session):
    user = User(username="alice", password_hash="x")
    session.add(user)
    await session.flush()
    conv = AIConversation(
        project_id=None, user_id=user.id, scope="global",
        kind="assistant", title="hello",
    )
    session.add(conv)
    await session.flush()
    assert conv.id is not None
    assert conv.project_id is None
    assert conv.user_id == user.id
    assert conv.scope == "global"


async def test_message_carries_context_and_config(session):
    conv = AIConversation(project_id=None, user_id=1, scope="global",
                          kind="assistant", title="t")
    session.add(conv)
    await session.flush()
    msg = AIMessage(conversation_id=conv.id, role="user", content="hi",
                    context={"route": "/projects", "project_id": 3},
                    ai_config_id=7)
    session.add(msg)
    await session.flush()
    assert msg.context == {"route": "/projects", "project_id": 3}
    assert msg.ai_config_id == 7


async def test_usage_allows_null_project(session):
    row = AIUsage(project_id=None, user_id=1, ai_config_id=None,
                  model="m", prompt_tokens=1, completion_tokens=1, total_tokens=2)
    session.add(row)
    await session.flush()
    assert row.id is not None


async def test_user_default_config_and_flag(session):
    user = User(username="bob", password_hash="x", default_ai_config_id=9)
    cfg = AIConfig(name="sys", scope="system", base_url="http://x",
                   model="m", allow_personal_use=True)
    session.add_all([user, cfg])
    await session.flush()
    assert user.default_ai_config_id == 9
    assert cfg.allow_personal_use is True
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_schema.py -q`
Expected: FAIL —— `TypeError: 'user_id' is an invalid keyword argument` 或 `AIConversation` 无 `scope`。

- [ ] **Step 3: 改模型**

- `AIConversation.project_id`：`nullable=True`。
- `AIConversation` 新增：
  - `user_id = Column(Integer, ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=True, index=True)`
  - `scope = Column(String(20), nullable=False, default="project", server_default=text("'project'"))`
- `AIConversation.kind` 的注释补一档 `assistant`（列本身是 `String(20)`，无需迁移；现有分支只判 `== "sql"`，全局会话走独立路由，不受影响）。
- `AIMessage` 新增：
  - `context = Column(JSON, nullable=True)`
  - `ai_config_id = Column(Integer, ForeignKey("mockplat_ai_configs.id", ondelete="SET NULL"), nullable=True)`
- `User` 新增：
  - `default_ai_config_id = Column(Integer, ForeignKey("mockplat_ai_configs.id", ondelete="SET NULL"), nullable=True)`
- `AIConfig` 新增：
  - `allow_personal_use = Column(Boolean, nullable=False, default=False, server_default=text("0"))`
- `AIUsage.project_id`：`nullable=True`。

- [ ] **Step 4: 写迁移**

```python
# backend/alembic/versions/0069_ai_assistant_global.py
"""AI 助手统一入口 P1：全局会话、消息上下文、个人可用 AI 配置、用量项目可空。

Revision ID: 0069
Revises: 0068
Create Date: 2026-10-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "mockplat_ai_conversations", "project_id",
        existing_type=sa.Integer(), nullable=True,
    )
    op.add_column(
        "mockplat_ai_conversations",
        sa.Column("user_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_mockplat_ai_conversations_user_id",
        "mockplat_ai_conversations", ["user_id"],
    )
    op.add_column(
        "mockplat_ai_conversations",
        sa.Column("scope", sa.String(20), nullable=False,
                  server_default=sa.text("'project'")),
    )
    op.add_column("mockplat_ai_messages", sa.Column("context", sa.JSON(), nullable=True))
    op.add_column("mockplat_ai_messages", sa.Column("ai_config_id", sa.Integer(), nullable=True))
    op.add_column("mockplat_users", sa.Column("default_ai_config_id", sa.Integer(), nullable=True))
    op.add_column(
        "mockplat_ai_configs",
        sa.Column("allow_personal_use", sa.Boolean(), nullable=False,
                  server_default=sa.text("0")),
    )
    op.alter_column(
        "mockplat_ai_usage", "project_id",
        existing_type=sa.Integer(), nullable=True,
    )


def downgrade() -> None:
    # 降级会丢全局会话与无项目用量——这是删除功能本身的代价，先清再收紧。
    op.execute(
        "DELETE FROM mockplat_ai_messages WHERE conversation_id IN "
        "(SELECT id FROM mockplat_ai_conversations WHERE scope = 'global')"
    )
    op.execute("DELETE FROM mockplat_ai_conversations WHERE scope = 'global'")
    op.execute("DELETE FROM mockplat_ai_usage WHERE project_id IS NULL")
    op.alter_column(
        "mockplat_ai_usage", "project_id",
        existing_type=sa.Integer(), nullable=False,
    )
    op.drop_column("mockplat_ai_configs", "allow_personal_use")
    op.drop_column("mockplat_users", "default_ai_config_id")
    op.drop_column("mockplat_ai_messages", "ai_config_id")
    op.drop_column("mockplat_ai_messages", "context")
    op.drop_column("mockplat_ai_conversations", "scope")
    op.drop_index(
        "ix_mockplat_ai_conversations_user_id",
        table_name="mockplat_ai_conversations",
    )
    op.drop_column("mockplat_ai_conversations", "user_id")
    op.alter_column(
        "mockplat_ai_conversations", "project_id",
        existing_type=sa.Integer(), nullable=False,
    )
```

- [ ] **Step 5: 临时库试跑迁移**

```bash
mysql -h127.0.0.1 -P13306 -uroot -proot -e "DROP DATABASE IF EXISTS mockapi_mig_0069; CREATE DATABASE mockapi_mig_0069 CHARACTER SET utf8mb4"
cd backend && MOCKAPI_DB_URL='mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_mig_0069' .venv/bin/alembic upgrade head
cd backend && MOCKAPI_DB_URL='mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_mig_0069' .venv/bin/alembic downgrade 0068
```
Expected: 两条命令退出码 0；第二条后 `SHOW COLUMNS` 里没有新列。

- [ ] **Step 6: 同步 `mockapi_schema.sql`**

在 `mockplat_ai_conversations` / `mockplat_ai_messages` / `mockplat_users` / `mockplat_ai_configs` / `mockplat_ai_usage` 的 CREATE TABLE 中补上同名列、类型、默认值；`project_id` 去掉 NOT NULL。

- [ ] **Step 7: 用户删除级联**

在 `backend/app/routers/users.py` 的 `_purge_user_references` 中，删除用户前先删其全局会话与消息：

```python
conv_ids = select(AIConversation.id).where(AIConversation.user_id == user_id)
await session.execute(delete(AIMessage).where(AIMessage.conversation_id.in_(conv_ids)))
await session.execute(delete(AIConversation).where(AIConversation.user_id == user_id))
```

- [ ] **Step 8: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_schema.py -q`
Expected: PASS（4 passed）。

- [ ] **Step 9: Commit**

```bash
git add backend/app/models/ai_conversation.py backend/app/models/user.py \
  backend/app/models/ai_config.py backend/app/models/ai_usage.py \
  backend/alembic/versions/0069_ai_assistant_global.py \
  backend/app/routers/users.py mockapi_schema.sql \
  backend/tests/test_ai_assistant_schema.py
git commit -m "feat(ai): 全局会话与个人可用 AI 配置的表结构"
```

---

### Task 2: 个人可用 AI 配置解析 + 用量项目可空

**Files:**
- Modify: `backend/app/services/ai_assist.py`（`resolve_ai_settings`）
- Modify: `backend/app/services/ai_usage.py`（`record_usage`）
- Test: `backend/tests/test_ai_config_personal.py`

**Interfaces:**
- Consumes: Task 1 的 `AIConfig.allow_personal_use`、`User.default_ai_config_id`、`AIUsage.project_id` 可空。
- Produces:
  - `resolve_ai_settings(session, project_id=None, user=...)`：`project_id is None` 时按「用户默认 → 第一份个人可用系统配置 → 环境变量」解析，`AISettings.source == "personal"`。
  - `record_usage(session, project_id=None, ...)`：写入 `project_id=NULL` 的用量行。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_config_personal.py
"""无项目上下文的 AI 配置解析（个人可用系统配置）。"""
from __future__ import annotations

import pytest

from app.config import get_settings
from app.models.ai_config import AIConfig
from app.models.user import User
from app.services.ai_assist import resolve_ai_settings
from app.services.ai_usage import record_usage
from app.services.secret_box import encrypt_secret


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("MOCKAPI_AI_BASE_URL", raising=False)
    monkeypatch.delenv("MOCKAPI_AI_API_KEY", raising=False)
    monkeypatch.delenv("MOCKAPI_AI_MODEL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _user(session, username="alice", **kw):
    u = User(username=username, password_hash="x", **kw)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


def _cfg(name, model="m1", priority=None, allow=True, enabled=True):
    return AIConfig(
        name=name, scope="system", base_url="http://ai.local/v1", model=model,
        api_key_enc=encrypt_secret("sk-test"), priority=priority,
        allow_personal_use=allow, is_enabled=enabled,
    )


async def test_personal_config_used_without_project(session):
    u = await _user(session)
    session.add(_cfg("sys-personal", model="m1", priority=1))
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s is not None
    assert s.source == "personal"
    assert s.model == "m1"


async def test_user_default_wins(session):
    u = await _user(session)
    first = _cfg("first", model="m1", priority=1)
    second = _cfg("second", model="m2", priority=2)
    session.add_all([first, second])
    await session.commit()
    await session.refresh(second)
    u.default_ai_config_id = second.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m2"
    assert s.source == "personal"


async def test_default_not_personal_falls_back(session):
    u = await _user(session)
    normal = _cfg("normal", model="m-normal", priority=1, allow=False)
    personal = _cfg("personal", model="m-personal", priority=2, allow=True)
    session.add_all([normal, personal])
    await session.commit()
    await session.refresh(normal)
    u.default_ai_config_id = normal.id
    await session.commit()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.model == "m-personal"


async def test_no_personal_config_falls_back_to_env(session, monkeypatch):
    u = await _user(session)
    session.add(_cfg("normal", allow=False))
    await session.commit()
    monkeypatch.setenv("MOCKAPI_AI_BASE_URL", "http://env.local/v1")
    monkeypatch.setenv("MOCKAPI_AI_API_KEY", "env-key")
    monkeypatch.setenv("MOCKAPI_AI_MODEL", "env-model")
    get_settings.cache_clear()

    s = await resolve_ai_settings(session, None, user=u)
    assert s.source == "env"
    assert s.model == "env-model"


async def test_record_usage_allows_null_project(session):
    u = await _user(session)
    row = await record_usage(
        session, project_id=None, user_id=u.id, model="m1",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    )
    assert row is not None
    assert row.project_id is None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_config_personal.py -q`
Expected: FAIL —— `resolve_ai_settings` 返回 `None`（无项目只走 env），或 `record_usage` 拒绝 `None`。

- [ ] **Step 3: 实现个人配置解析**

在 `resolve_ai_settings` 的项目分支之后、环境变量之前加入：

```python
if project_id is None and user is not None:
    # user 就是 ORM User（deps.get_current_user 返回），直接读属性即可
    default_id = getattr(user, "default_ai_config_id", None)
    if default_id is not None:
        candidate = (await session.execute(
            select(AIConfig).where(AIConfig.id == default_id)
        )).scalar_one_or_none()
        if (candidate is not None and candidate.scope == "system"
                and candidate.allow_personal_use and candidate.is_enabled):
            key = _row_key(candidate)
            if key is not None:
                return await _row_settings(session, candidate, key, "personal")

    rows = (await session.execute(
        select(AIConfig).where(
            AIConfig.scope == "system",
            AIConfig.allow_personal_use.is_(True),
            AIConfig.is_enabled.is_(True),
        ).order_by(AIConfig.priority.is_(None), AIConfig.priority.asc(), AIConfig.id)
    )).scalars().all()
    for row in rows:
        key = _row_key(row)
        if key is not None:
            return await _row_settings(session, row, key, "personal")
```

注意：`AISettings.source` 是自由字符串，无需改 dataclass。

- [ ] **Step 4: 放宽 `record_usage`**

签名改为 `project_id: int | None`。函数体里「写入前确认父行存在」那段必须按 `project_id` 分支——现状是 `select(Project.id).where(Project.id == None)` 必然取不到，会把全局用量**静默丢弃**：

```python
if row.project_id is not None:
    alive = (await usage_session.execute(
        select(Project.id).where(Project.id == row.project_id)
    )).scalar_one_or_none()
    if alive is None:
        logger.info("AI 用量丢弃：项目 %s 已不存在（生成期间被删）", row.project_id)
        return None
# 用户 / 配置的置空逻辑保持原样，不依赖 project_id
```

- [ ] **Step 5: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_config_personal.py -q`
Expected: PASS（5 passed）。

- [ ] **Step 6: Commit**

```bash
git add backend/app/services/ai_assist.py backend/app/services/ai_usage.py \
  backend/tests/test_ai_config_personal.py
git commit -m "feat(ai): 无项目上下文时解析个人可用的系统配置"
```

---

### Task 3: 全局会话服务与 API

**Files:**
- Create: `backend/app/services/ai_assistant/__init__.py`
- Create: `backend/app/services/ai_assistant/conversations.py`
- Create: `backend/app/routers/ai_assistant.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_ai_assistant_conversations.py`

**Interfaces:**
- Consumes: Task 1 的模型字段；`app.deps.get_current_user`；`AppError` / `ErrorCode.NOT_FOUND`。
- Produces:
  - `async def create_global_conversation(session, *, user_id: int, title: str) -> AIConversation`
  - `async def list_global_conversations(session, *, user_id: int) -> list[AIConversation]`
  - `async def get_owned_conversation(session, *, conversation_id: int, user_id: int) -> AIConversation`
  - `async def delete_global_conversation(session, *, conversation_id: int, user_id: int) -> None`
  - HTTP：`POST/GET /api/v1/ai/assistant/conversations`、`GET/DELETE /api/v1/ai/assistant/conversations/{conversation_id}`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_conversations.py
"""全局会话的归属隔离。"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session, username: str):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def test_create_list_delete_own_conversation(session):
    await _seed(session, "alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "hello"}, headers=_bearer("alice"))
        assert r.status_code == 201
        cid = r.json()["id"]

        r = await c.get("/api/v1/ai/assistant/conversations", headers=_bearer("alice"))
        assert [x["id"] for x in r.json()] == [cid]

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("alice"))
        assert r.status_code == 204


async def test_cross_user_conversation_is_404(session):
    await _seed(session, "alice")
    await _seed(session, "bob")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/v1/ai/assistant/conversations",
                         json={"title": "alice-only"}, headers=_bearer("alice"))
        cid = r.json()["id"]

        r = await c.get(f"/api/v1/ai/assistant/conversations/{cid}/messages",
                        headers=_bearer("bob"))
        assert r.status_code == 404

        r = await c.delete(f"/api/v1/ai/assistant/conversations/{cid}",
                           headers=_bearer("bob"))
        assert r.status_code == 404
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_conversations.py -q`
Expected: FAIL —— 404（路由不存在）。

- [ ] **Step 3: 实现服务**

`conversations.py`：四个函数，全部按 `user_id` 过滤；`get_owned_conversation` 找不到时 `raise AppError(ErrorCode.NOT_FOUND, "会话不存在")`。

- [ ] **Step 4: 实现路由并注册**

`ai_assistant.py` 定义 `router = APIRouter(prefix="/ai/assistant", tags=["ai-assistant"])`；`main.py` 增加 `app.include_router(ai_assistant.router, prefix="/api/v1")`。

响应模型：`{id, title, created_at, updated_at}`；消息列表返回 `{id, role, content, meta, created_at}`。

- [ ] **Step 5: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_conversations.py -q`
Expected: PASS（2 passed）。

- [ ] **Step 6: Commit**

```bash
git add backend/app/services/ai_assistant backend/app/routers/ai_assistant.py \
  backend/app/main.py backend/tests/test_ai_assistant_conversations.py
git commit -m "feat(ai): 全局会话的创建/列表/删除 API"
```

---

### Task 4: 手册分节索引与检索

**Files:**
- Create: `backend/app/services/ai_assistant/manual_index.py`
- Test: `backend/tests/test_manual_index.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ManualSection: anchor: str; title: str; body: str; level: int`
  - `def manual_path(locale: str) -> Path`
  - `def parse_sections(markdown: str) -> list[ManualSection]`
  - `def search_manual(query: str, locale: str = "zh-CN", limit: int = 3) -> list[ManualSection]`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_manual_index.py
from __future__ import annotations

from app.services.ai_assistant.manual_index import (
    manual_path, parse_sections, search_manual,
)


def test_anchor_matches_frontend_rule():
    md = "## 5. 匹配条件（match-conditions）\n正文\n### 5.1 接口级（match-types）\n内容"
    assert [s.anchor for s in parse_sections(md)] == ["match-conditions", "match-types"]


def test_heading_without_parenthesized_slug_falls_back():
    md = "## 详细示例\n正文"
    assert parse_sections(md)[0].anchor == "详细示例"


def test_search_finds_manual_section():
    hits = search_manual("前置步骤", "zh-CN")
    assert hits
    assert any("step" in h.anchor or "前置" in h.title for h in hits)


def test_english_manual_is_indexed():
    hits = search_manual("pre-step", "en")
    assert hits


def test_empty_query_returns_empty():
    assert search_manual("", "zh-CN") == []
    assert search_manual("   ", "zh-CN") == []


def test_unknown_locale_falls_back_to_chinese():
    assert manual_path("fr-FR").name == "user-manual.md"
    assert manual_path("en").name == "user-manual.en.md"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_manual_index.py -q`
Expected: FAIL —— `ModuleNotFoundError`。

- [ ] **Step 3: 实现索引**

- 文件路径：`docs/user-manual.md` / `docs/user-manual.en.md`。仓库根 = `Path(__file__).resolve().parents[4]`（`ai_assistant` → `services` → `app` → `backend` → 仓库根）；`locale.startswith("en")` 取英文，其余一律中文。
- 标题正则：`^(#{2,4})\s+(.+)$`。
- 锚点：`re.search(r"[\(（]([a-zA-Z0-9_-]+)[\)）]", title)`；命中取 group(1).lower()；否则按前端规则 slugify（小写、空白转 `-`、去掉非 `\w一-龥-`、合并 `-`）。
- 正文：到下一个同级或更高级标题为止。
- 检索：查询按空白/标点切词；得分 = 标题命中数 × 3 + 正文命中数；得分 0 丢弃；按分数降序、同分按文档顺序。
- 缓存：模块级 `_cache: dict[tuple[str, float], list[ManualSection]]`，键为 `(path, mtime)`。

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_manual_index.py -q`
Expected: PASS（6 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/ai_assistant/manual_index.py backend/tests/test_manual_index.py
git commit -m "feat(ai): 手册分节索引与关键词检索"
```

---

### Task 5: 能力路由（确定性）

**Files:**
- Create: `backend/app/services/ai_assistant/capabilities.py`
- Test: `backend/tests/test_ai_assistant_plan.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Capability: name: str; action: str; description: str`
  - `CAPABILITIES: dict[str, Capability]`（P1 四项：`manual_answer` / `navigate` / `query_projects` / `query_apis`）
  - `@dataclass(frozen=True) class Plan: capability: str; args: dict[str, Any]`
  - `def plan_capability(message: str, context: dict[str, Any]) -> Plan`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_plan.py
from __future__ import annotations

import pytest

from app.services.ai_assistant.capabilities import plan_capability


@pytest.mark.parametrize("msg,expected", [
    ("打开项目列表", "navigate"),
    ("带我去设置页", "navigate"),
    ("跳转到审计", "navigate"),
    ("我有哪些项目", "query_projects"),
    ("查一下订单中心的接口", "query_apis"),
    ("前置步骤怎么配", "manual_answer"),
    ("响应模板里怎么取 body", "manual_answer"),
])
def test_plan_capability(msg, expected):
    assert plan_capability(msg, {}).capability == expected


def test_navigate_route_name():
    plan = plan_capability("打开项目列表", {})
    assert plan.args["route"] == "projects"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_plan.py -q`
Expected: FAIL —— `ModuleNotFoundError`。

- [ ] **Step 3: 实现规则**

```python
_NAV = {
    "项目列表": "projects",
    "设置": "settings",
    "审计": "audit",
    "用户管理": "users",
    "手册": "manual",
}
_NAV_VERBS = ("打开", "跳到", "跳转", "去", "看看", "进入")

def plan_capability(message, context):
    text = (message or "").strip()
    if any(v in text for v in _NAV_VERBS):
        for alias, route in _NAV.items():
            if alias in text:
                return Plan("navigate", {"route": route})
    low = text.lower()
    if ("项目" in text and any(k in text for k in ("哪些", "列表", "我的", "查"))):
        return Plan("query_projects", {"keyword": text})
    if (("接口" in text or "api" in low)
            and any(k in text for k in ("哪些", "列表", "查"))):
        return Plan("query_apis", {"keyword": text, "project_id": context.get("project_id")})
    return Plan("manual_answer", {"query": text})
```

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_plan.py -q`
Expected: PASS（8 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/ai_assistant/capabilities.py backend/tests/test_ai_assistant_plan.py
git commit -m "feat(ai): 只读能力的确定性路由"
```

---

### Task 6: 项目/接口查询能力

**Files:**
- Create: `backend/app/services/ai_assistant/query.py`
- Test: `backend/tests/test_ai_assistant_query.py`

**Interfaces:**
- Produces:
  - `async def query_projects(session, user, keyword: str, limit: int = 20) -> list[dict]`
  - `async def query_apis(session, user, project_id: int | None, keyword: str, limit: int = 20) -> list[dict]`
  - 返回项：项目 `{id, code, name}`；接口 `{id, project_id, method, path, name}`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_query.py
from __future__ import annotations

from app.models.api import Api
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.services.ai_assistant.query import query_apis, query_projects


async def _seed(session):
    alice = User(username="alice", password_hash="x")
    bob = User(username="bob", password_hash="x")
    session.add_all([alice, bob])
    await session.flush()
    p1 = Project(code="orders", name="订单中心", owner_id=alice.id)
    p2 = Project(code="joined", name="参与的项目", owner_id=bob.id)
    p3 = Project(code="hidden", name="看不见的项目", owner_id=bob.id)
    session.add_all([p1, p2, p3])
    await session.flush()
    session.add(ProjectMember(project_id=p2.id, user_id=alice.id, role="member"))
    session.add(Api(project_id=p1.id, method="GET", path="/orders", name="订单列表"))
    session.add(Api(project_id=p2.id, method="GET", path="/joined", name="参与的接口"))
    session.add(Api(project_id=p3.id, method="GET", path="/hidden", name="看不见的接口"))
    await session.commit()
    return alice, p1, p2, p3


async def test_query_projects_only_visible(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_projects(session, alice, "项目")
    assert {r["code"] for r in rows} == {"orders", "joined"}   # hidden 被 RBAC 挡掉


async def test_query_apis_hides_non_member_project(session):
    alice, p1, p2, p3 = await _seed(session)
    assert await query_apis(session, alice, p3.id, "接口") == []


async def test_query_projects_keyword(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_projects(session, alice, "订单")
    assert [r["code"] for r in rows] == ["orders"]


async def test_query_apis_requires_membership(session):
    alice, p1, p2, p3 = await _seed(session)
    rows = await query_apis(session, alice, p2.id, "接口")
    assert [r["path"] for r in rows] == ["/joined"]


async def test_wildcard_is_escaped(session):
    alice, p1, p2, p3 = await _seed(session)
    assert await query_projects(session, alice, "%") == []
    assert await query_apis(session, alice, p1.id, "%") == []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_query.py -q`
Expected: FAIL —— `ModuleNotFoundError`。

- [ ] **Step 3: 实现查询**

- 项目可见性：`Project.owner_id == user.id` OR `ProjectMember.user_id == user.id` OR `Project.is_public.is_(True)`（与现有项目列表口径一致）。
- 关键词：仓库里**没有**现成的 `escape_like`，在 `query.py` 内自建：

```python
def _like_pattern(keyword: str) -> str:
    escaped = (keyword or "").strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
```

  条件写 `or_(Project.name.like(pat, escape="\\"), Project.code.like(pat, escape="\\"))`；关键词为空串时直接返回 `[]`（不返回全量）。
- 接口：先校验 `project_id` 可见（同上三种），不可见返回 `[]`；再按 `name` / `path` 过滤。
- 查询用 `select(...).where(...).limit(limit)`，不做裸 SQL。

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_query.py -q`
Expected: PASS（5 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/ai_assistant/query.py backend/tests/test_ai_assistant_query.py
git commit -m "feat(ai): 项目与接口的只读查询能力"
```

---

### Task 7: 助手回合执行与提示词

**Files:**
- Create: `backend/app/services/ai_assistant/prompt.py`
- Create: `backend/app/services/ai_assistant/runner.py`
- Test: `backend/tests/test_ai_assistant_runner.py`

**Interfaces:**
- Consumes: Task 2 `resolve_ai_settings`、Task 3 会话服务、Task 4 手册检索、Task 5 路由、Task 6 查询、`app.services.ai_assist._call_llm` / `get_last_usage` / `resolve_config_for_model`。
- Produces:
  - `@dataclass class AssistantTurn: conversation_id: int; answer: str; citations: list[dict]; navigate: dict | None; ai_config_id: int | None; model: str; error: str | None`
  - `def build_messages(*, message: str, locale: str, context: dict, sections: list, query_result: list[dict] | None) -> list[dict[str, str]]`
  - `async def run_assistant_turn(session, user, *, conversation_id: int | None, message: str, locale: str, context: dict) -> AssistantTurn`

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_runner.py
"""助手回合：路由 → 检索/查询 → LLM（mock）→ 落库 → 用量。"""
from __future__ import annotations

import pytest
from sqlalchemy import select

import app.services.ai_assistant.runner as runner_mod
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.user import User
from app.services.ai_assistant.runner import run_assistant_turn
from app.services.secret_box import encrypt_secret


async def _seed(session, username="alice"):
    u = User(username=username, password_hash="x")
    session.add(u)
    session.add(AIConfig(name="sys", scope="system", base_url="http://ai.local/v1",
                         model="m1", api_key_enc=encrypt_secret("sk"),
                         allow_personal_use=True, priority=1))
    await session.commit()
    await session.refresh(u)
    return u


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        fake_call.messages = messages
        return "这是答案"
    fake_call.messages = []
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)
    yield fake_call


async def test_manual_turn_persists_and_cites(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="前置步骤怎么配",
        locale="zh-CN", context={"route": "/projects"},
    )
    assert turn.answer == "这是答案"
    assert turn.citations
    conv = (await session.execute(
        select(AIConversation).where(AIConversation.id == turn.conversation_id)
    )).scalar_one()
    msgs = (await session.execute(
        select(AIMessage).where(AIMessage.conversation_id == conv.id)
    )).scalars().all()
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert msgs[0].context == {"route": "/projects"}


async def test_navigate_turn_returns_route(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="打开项目列表",
        locale="zh-CN", context={},
    )
    assert turn.navigate == {"route": "projects"}


async def test_long_message_is_truncated(session, _mock_llm):
    u = await _seed(session)
    turn = await run_assistant_turn(
        session, u, conversation_id=None, message="问" * 5000,
        locale="zh-CN", context={},
    )
    assert turn.error is None
    assert len(_mock_llm.messages[-1]["content"]) <= 4000
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_runner.py -q`
Expected: FAIL —— `ModuleNotFoundError` / 无 `run_assistant_turn`。

- [ ] **Step 3: 实现提示词与回合**

- `build_messages`：system 提示（按 locale 指定回答语言；禁止编造手册内容；给出检索到的小节时引用 anchor）+ 上下文 + 检索结果 + 用户消息。
- `run_assistant_turn`：
  1. 取/建会话（`create_global_conversation`）。
  2. 落 user 消息（`context` 存 JSON，`ai_config_id=None`）。
  3. `plan_capability` → 执行。
  4. `resolve_ai_settings(session, project_id=context.get("project_id"), user=user)`；`None` → 返回 `AssistantTurn(error="未配置 AI", ...)`，不抛 500。
  5. `_call_llm(settings, messages)`。
  6. 落 assistant 消息，`meta={"citations": [...], "navigate": ..., "ai_config_id": ..., "model": ...}`。
  7. `record_usage(project_id=context.get("project_id"), user_id=user.id, ...)`。
- 截断：用户消息 4000 字符；每个手册小节正文 1200 字符；上下文 JSON 序列化后 8000 字符。

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_runner.py -q`
Expected: PASS（3 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/ai_assistant/prompt.py backend/app/services/ai_assistant/runner.py \
  backend/tests/test_ai_assistant_runner.py
git commit -m "feat(ai): 助手回合执行、提示词与用量记账"
```

---

### Task 8: SSE 流式端点与配置查询

**Files:**
- Modify: `backend/app/routers/ai_assistant.py`
- Test: `backend/tests/test_ai_assistant_stream.py`

**Interfaces:**
- Consumes: Task 7 `run_assistant_turn`；Task 2 `resolve_ai_settings`。
- Produces:
  - `POST /api/v1/ai/assistant/stream`：body `{conversation_id?: int, message: str, locale: str, context: dict}`；SSE 事件 `open` / `delta` / `done`。
  - `GET /api/v1/ai/assistant/config`：`{configured: bool, name: str | null, model: str | null, source: str | null}`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_assistant_stream.py
from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import app.services.ai_assistant.runner as runner_mod
from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


@pytest.fixture(autouse=True)
def _mock_llm(monkeypatch):
    async def fake_call(settings, messages):
        return "流式答案"
    monkeypatch.setattr(runner_mod, "_call_llm", fake_call)


async def _seed(session, username="alice", personal=True):
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    if personal:
        session.add(AIConfig(name="sys", scope="system", base_url="http://ai.local/v1",
                             model="m1", api_key_enc=encrypt_secret("sk"),
                             allow_personal_use=True, priority=1))
    await session.commit()
    await session.refresh(u)
    return u


async def test_stream_events(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        async with c.stream(
            "POST", "/api/v1/ai/assistant/stream",
            json={"message": "前置步骤怎么配", "locale": "zh-CN",
                  "context": {"route": "/projects"}},
            headers=_bearer("alice"),
        ) as r:
            body = (await r.aread()).decode()
    assert "event: open" in body
    assert "event: delta" in body
    assert "event: done" in body
    done = [line for line in body.splitlines() if line.startswith("data: ") and '"conversation_id"' in line][-1]
    payload = json.loads(done.removeprefix("data: "))
    assert payload["answer"] == "流式答案"
    assert payload["conversation_id"] > 0


async def test_config_reports_not_configured(session):
    await _seed(session, personal=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/ai/assistant/config", headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["configured"] is False
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_stream.py -q`
Expected: FAIL —— 404（端点不存在）。

- [ ] **Step 3: 实现 SSE**

复用 `template_assist_stream` 的分块写法：先 `event: open`，把 `turn.answer` 按 80 字符切 `event: delta`，最后 `event: done` 发完整 JSON（含 `conversation_id` / `citations` / `navigate` / `error`）。`get_assistant_config` 用 `resolve_ai_settings(session, None, user=user)` 返回摘要。

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_assistant_stream.py -q`
Expected: PASS（2 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/ai_assistant.py backend/tests/test_ai_assistant_stream.py
git commit -m "feat(ai): 助手 SSE 流式端点与配置查询"
```

---

### Task 9: 个人配置 API + 管理员「允许个人使用」

**Files:**
- Modify: `backend/app/routers/ai_providers.py`
- Modify: `backend/app/routers/users.py`
- Test: `backend/tests/test_ai_personal_config_api.py`

**Interfaces:**
- Produces:
  - `GET /api/v1/users/me/ai-configs` → `[{id, name, model, is_default}]`（仅 `scope=system` + `allow_personal_use` + `is_enabled`）。
  - `PUT /api/v1/users/me/ai-config` body `{config_id: int | null}` → 204；不可用配置 400。
  - `AIProviderRead.allow_personal_use: bool`；`AIProviderUpdate.allow_personal_use: bool | None`；`PUT /ai-providers/{id}` 持久化。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_ai_personal_config_api.py
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.ai_config import AIConfig
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed(session):
    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    session.add_all([
        AIConfig(name="personal", scope="system", base_url="http://x", model="m1",
                 api_key_enc="x", allow_personal_use=True, is_enabled=True),
        AIConfig(name="project-only", scope="system", base_url="http://x", model="m2",
                 api_key_enc="x", allow_personal_use=False, is_enabled=True),
    ])
    await session.commit()
    await session.refresh(u)
    return u


async def test_list_only_personal_configs(session):
    await _seed(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/users/me/ai-configs", headers=_bearer("alice"))
    names = [x["name"] for x in r.json()]
    assert names == ["personal"]


async def test_set_default_rejects_non_personal(session):
    await _seed(session)
    # 不写死自增 id：测试库每次清行但不重置 AUTO_INCREMENT
    from sqlalchemy import select
    blocked = (await session.execute(
        select(AIConfig.id).where(AIConfig.name == "project-only")
    )).scalar_one()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.put("/api/v1/users/me/ai-config", json={"config_id": blocked},
                        headers=_bearer("alice"))
    assert r.status_code == 400
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && .venv/bin/pytest tests/test_ai_personal_config_api.py -q`
Expected: FAIL —— 404。

- [ ] **Step 3: 实现**

- 在 `users.py` 加两个路由；`PUT` 校验目标行 `scope=system`、`allow_personal_use=True`、`is_enabled=True`，否则 `AppError(ErrorCode.BAD_REQUEST, key="errors.ai.configNotPersonal")`。
- 在 `ai_providers.py` 的读/写 schema 与 `PUT` 处理里加 `allow_personal_use`。

- [ ] **Step 4: 跑测试**

Run: `cd backend && .venv/bin/pytest tests/test_ai_personal_config_api.py -q`
Expected: PASS（2 passed）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/routers/users.py backend/app/routers/ai_providers.py \
  backend/tests/test_ai_personal_config_api.py
git commit -m "feat(ai): 个人可用配置的选择 API 与管理员开关"
```

---

### Task 10: 前端 API 客户端与 Pinia store

**Files:**
- Create: `frontend/src/api/aiAssistant.ts`
- Create: `frontend/src/stores/assistant.ts`
- Test: `cd frontend && ./node_modules/.bin/vue-tsc --noEmit`

**Interfaces:**
- Produces（`aiAssistant.ts`）：
  - `interface AssistantContext { route: string; project_id?: number | null; api_id?: number | null }`
  - `interface AssistantConversation { id: number; title: string; updated_at: string }`
  - `interface AssistantConfig { configured: boolean; name: string | null; model: string | null; source: string | null }`
  - `listAssistantConversations(): Promise<AssistantConversation[]>`
  - `createAssistantConversation(title?: string): Promise<AssistantConversation>`
  - `deleteAssistantConversation(id: number): Promise<void>`
  - `fetchAssistantMessages(id: number): Promise<AssistantMessage[]>`
  - `getAssistantConfig(): Promise<AssistantConfig>`
  - `streamAssistant(payload, handlers: { onDelta; onDone; onError }): Promise<void>`
- Produces（`stores/assistant.ts`）：`open` / `context` / `conversationId` / `messages` / `config` / `openAssistant(context?)` / `closeAssistant()` / `send(text)`。

- [ ] **Step 1: 写客户端与 store**

按现有 `api/client.ts` 的 axios 实例写普通请求；流式用 `fetch` + `ReadableStream` 解析 `event:` / `data:` 行。store 用 `defineStore('assistant', ...)`，与 `stores/auth.ts` 同风格。

- [ ] **Step 2: 类型检查**

Run: `cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
Expected: 退出码 0。

- [ ] **Step 3: Commit**

```bash
git add frontend/src/api/aiAssistant.ts frontend/src/stores/assistant.ts
git commit -m "feat(ai): 助手前端 API 客户端与状态"
```

---

### Task 11: 全局悬浮 dock 与 i18n

**Files:**
- Create: `frontend/src/components/assistant/AiAssistantDock.vue`
- Create: `frontend/src/components/assistant/AssistantMessage.vue`
- Create: `frontend/src/locales/zh-CN/aiAssistant.ts`
- Create: `frontend/src/locales/en/aiAssistant.ts`
- Modify: `frontend/src/locales/zh-CN.ts`
- Modify: `frontend/src/locales/en.ts`
- Modify: `frontend/src/App.vue`
- Test: `frontend/scripts/ai-assistant-dock.test.mts`

**Interfaces:**
- Consumes: Task 10 的 store / API；Task 12 的 `openManual`（`inject('openManual')`）。
- Produces: `<AiAssistantDock />` 挂载在 `App.vue`；登录后且非 `/login` 显示；悬浮球 + 面板。

- [ ] **Step 1: 写 i18n 文案**

`zh-CN/aiAssistant.ts` 至少包含：`button` / `title` / `placeholder` / `send` / `stop` / `newChat` / `history` / `config` / `notConfigured` / `citations` / `openManual` / `navigate` / `empty` / `error`。英文同键。

- [ ] **Step 2: 写组件**

- 悬浮球固定在右下角，`aria-label` 用 `t('aiAssistant.button')`。
- 面板：头部（标题 + 当前配置 + 关闭）、消息区、输入区。
- 消息：用户/助手两种；助手消息渲染 `citations` chips（点击 `openManual(anchor)`）与 `navigate` 按钮（`router.push({ name })`）。
- 上下文：`useRoute()` → `{ route: route.path, project_id: Number(route.params.id) || null, api_id: Number(route.params.apiId) || null }`。
- 未配置：显示 `notConfigured` + 跳转个人设置。
- 登录判断：`useAuthStore().token`（`stores/auth.ts` 只暴露 `token` 等 ref，**没有** `isAuthenticated`）。

- [ ] **Step 3: 挂载**

`App.vue` 增加 `<AiAssistantDock v-if="showDock" />`；`showDock = route.name !== 'login' && !!authStore.token`。

- [ ] **Step 4: 静态守卫**

`scripts/ai-assistant-dock.test.mts` 断言：
- `App.vue` 引入并挂载 `AiAssistantDock`；
- `zh-CN/aiAssistant.ts` 与 `en/aiAssistant.ts` 的键集合相同；
- 组件里没有硬编码中文（`/[一-龥]/` 只允许出现在注释外的地方？按仓库 `.cjk-audit.mjs` 口径）。

- [ ] **Step 5: 构建**

Run: `cd frontend && npm run build`
Expected: 退出码 0。

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/assistant frontend/src/locales \
  frontend/src/App.vue frontend/scripts/ai-assistant-dock.test.mts
git commit -m "feat(ai): 全局悬浮助手面板与双语文案"
```

---

### Task 12: 手册抽屉提升到全局

**Files:**
- Create: `frontend/src/stores/manual.ts`
- Modify: `frontend/src/App.vue`
- Modify: `frontend/src/components/AppShell.vue`
- Test: `frontend/scripts/manual-provider.test.mts`

**Interfaces:**
- Produces: `useManualStore()`：`visible` / `anchor` / `open(anchor?: string)` / `close()`。
- `App.vue` 渲染 `<ManualDrawer v-if="manual.visible" v-model:visible="manual.visible" :anchor="manual.anchor" />` 并 `provide('openManual', manual.open)`。
- `AppShell` 的导航按钮与 `manualVisible` 改用 store；删除本地 `manual-drawer`。

- [ ] **Step 1: 写 store 与守卫测试**

守卫断言：`App.vue` 提供 `openManual` 且渲染 `ManualDrawer`；`AppShell.vue` 不再渲染 `ManualDrawer`，改用 `useManualStore`。

- [ ] **Step 2: 改 App.vue / AppShell.vue**

按上面的接口迁移；保持现有 `inject('openManual')` 调用点（`HelpIcon.vue` / `ExampleEditor.vue`）不变。

- [ ] **Step 3: 构建 + 守卫**

Run: `cd frontend && npm run build && node --experimental-strip-types scripts/manual-provider.test.mts`
Expected: 退出码 0，末行「全部通过」。

- [ ] **Step 4: Commit**

```bash
git add frontend/src/stores/manual.ts frontend/src/App.vue \
  frontend/src/components/AppShell.vue frontend/scripts/manual-provider.test.mts
git commit -m "refactor(ui): 手册抽屉提升到全局，供助手引用"
```

---

### Task 13: 个人 AI 设置对话框

**Files:**
- Create: `frontend/src/components/assistant/PersonalAiSettings.vue`
- Modify: `frontend/src/components/AppShell.vue`
- Modify: `frontend/src/api/aiProviders.ts`（类型）
- Test: `frontend/scripts/ai-assistant-settings.test.mts`

**Interfaces:**
- Consumes: Task 9 的 `GET /users/me/ai-configs`、`PUT /users/me/ai-config`。
- Produces: 用户菜单新增 `ai` 命令 → 打开对话框；下拉选择默认配置并保存。

- [ ] **Step 1: 写组件与菜单项**

`AppShell.vue` 的 `el-dropdown-menu` 加一项（`command="ai"`，图标 `MagicStick`），`handleMenuCmd` 打开 `PersonalAiSettings`。对话框显示当前配置、可选列表、保存按钮；空列表时显示“联系管理员”提示。

- [ ] **Step 2: 静态守卫**

断言 `AppShell.vue` 有 `command="ai"` 与 `PersonalAiSettings` 引入；`PersonalAiSettings.vue` 调用了两个 API 函数。

- [ ] **Step 3: 构建 + 守卫**

Run: `cd frontend && npm run build && node --experimental-strip-types scripts/ai-assistant-settings.test.mts`
Expected: 退出码 0。

- [ ] **Step 4: Commit**

```bash
git add frontend/src/components/assistant/PersonalAiSettings.vue \
  frontend/src/components/AppShell.vue frontend/src/api/aiProviders.ts \
  frontend/scripts/ai-assistant-settings.test.mts
git commit -m "feat(ui): 个人 AI 助手配置对话框"
```

---

### Task 14: 管理端「允许个人使用」开关

**Files:**
- Modify: `frontend/src/views/SystemSettingsView.vue`
- Modify: `frontend/src/api/aiProviders.ts`
- Test: `frontend/scripts/ai-personal-flag.test.mts`

**Interfaces:**
- Consumes: Task 9 的 `allow_personal_use` 字段。
- Produces: AI 配置表格新增一列开关；切换时 `PUT /ai-providers/{id}`。

- [ ] **Step 1: 加列与开关**

在 AI 配置 tab 的表格里加「个人可用」列，`el-switch` 绑定行数据，`change` 调更新接口；失败回滚并 `ElMessage.error`。

- [ ] **Step 2: 静态守卫**

断言表格列存在、接口调用存在、文案走 i18n。

- [ ] **Step 3: 构建 + 守卫**

Run: `cd frontend && npm run build && node --experimental-strip-types scripts/ai-personal-flag.test.mts`
Expected: 退出码 0。

- [ ] **Step 4: Commit**

```bash
git add frontend/src/views/SystemSettingsView.vue frontend/src/api/aiProviders.ts \
  frontend/scripts/ai-personal-flag.test.mts
git commit -m "feat(ui): 管理员可标记系统 AI 配置为个人可用"
```

---

### Task 15: 用户手册同步与最终验证

**Files:**
- Modify: `docs/user-manual.md`
- Modify: `docs/user-manual.en.md`
- Modify: `backend/app/services/ai_knowledge.py`（如新增知识条目）
- Test: 全量 P1 测试

**Interfaces:**
- Consumes: 全部 P1 代码。
- Produces: 手册新增「AI 助手」章节（带 ASCII 锚点 `ai-assistant`），中英各一份。

- [ ] **Step 1: 写手册章节**

中文：`## 12. AI 助手（ai-assistant）`，说明悬浮入口、能做什么、授权边界（P1 只读）、个人配置在哪选、手册链接怎么用。
英文：同结构，锚点一致。

- [ ] **Step 2: 跑 P1 全部后端测试**

Run:
```bash
cd backend && .venv/bin/pytest \
  tests/test_ai_assistant_schema.py \
  tests/test_ai_config_personal.py \
  tests/test_ai_assistant_conversations.py \
  tests/test_manual_index.py \
  tests/test_ai_assistant_plan.py \
  tests/test_ai_assistant_query.py \
  tests/test_ai_assistant_runner.py \
  tests/test_ai_assistant_stream.py \
  tests/test_ai_personal_config_api.py -q
```
Expected: 全部 PASS。

- [ ] **Step 3: 跑前端构建与全部守卫**

Run:
```bash
cd frontend && npm run build
cd frontend && for f in scripts/ai-assistant-dock.test.mts scripts/manual-provider.test.mts \
  scripts/ai-assistant-settings.test.mts scripts/ai-personal-flag.test.mts \
  scripts/locales-parity.test.mts; do node --experimental-strip-types "$f" || exit 1; done
```
Expected: 构建 0；每个守卫末行「全部通过」。

- [ ] **Step 4: 迁移可逆性复核**

Run: `cd backend && MOCKAPI_DB_URL='mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_mig_0069' .venv/bin/alembic downgrade 0068 && MOCKAPI_DB_URL='...' .venv/bin/alembic upgrade head`
Expected: 两条命令退出码 0。

- [ ] **Step 5: Commit**

```bash
git add docs/user-manual.md docs/user-manual.en.md backend/app/services/ai_knowledge.py
git commit -m "docs(ai): 手册补充 AI 助手章节"
```

---

## 自审记录（写计划后执行）

- 覆盖：spec §11 P1 的 C1/C2/C3、全局面板、会话改造、AI 配置与个人设置均有对应任务（Task 1–14）；手册同步在 Task 15。
- 类型一致性：`AssistantTurn` 字段在 Task 7 定义、Task 8 消费；`AssistantContext` 在 Task 10 定义、Task 11 使用；`allow_personal_use` 在 Task 1/9/14 同名。
- **已对照真实代码核对签名**：`AISettings.source`、`_row_settings(session, row, key, source)`、`resolve_ai_settings(session, project_id, override, user)`、`record_usage(session, *, project_id, user_id, model, usage, cfg)`、`create_access_token(subject, ...)`、`hash_password(plain)`、`main.py` 的 `include_router(x.router, prefix="/api/v1")`、`ManualDrawer` 的 `visible`/`anchor` props、`AppShell.handleMenuCmd`、`authStore.token`（无 `isAuthenticated`）、conftest 用 `Base.metadata.create_all` 建表——均与计划一致。
- **核对后修正的三处**：仓库没有 `escape_like`（改为在 `query.py` 自建 `_like_pattern` 并显式 `escape="\\"`）；`record_usage` 现状会因 `Project.id == None` 静默丢弃全局用量（改为 `project_id is not None` 才做存在性检查）；`manual_index.py` 的仓库根是 `parents[4]` 而非 `[3]`。
- Review Focus 对应：跨用户 404 → Task 3；无配置提示 → Task 8/11；锚点降级 → Task 4/12；通配符转义与 RBAC 过滤 → Task 6；超长截断 → Task 7。
- 未覆盖（留给 P2/P3）：生成、diff、接受/撤销、授权记录、确认票据、审计、创建/删除、影响范围、执行后对账。
