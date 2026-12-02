"""开发库演示数据收口：补齐空模块 + 统一用户密码（幂等，可重跑）。

用途
----
用户要求「还原数据，或至少每个模块增加一些测试数据和用户，用户密码统一
admin123」。现有 ``seed_dev_dataset.py`` / ``seed_grant_demo.py`` 覆盖旧模块，
但 0077/0078 之后的统一存储、AI 图片、工作流、系统设置等表仍为空，且不同
种子脚本给演示用户设置了不同密码。本脚本做最后一层收口：

1. 给仍为空的模块写入少量真实关联数据（每张 1-3 行，带 ``demo-`` 或
   ``seed-`` 稳定标记）；按标记查询，重复执行不累积。
2. 把 ``simmock_users`` **所有**用户的 bcrypt 哈希统一为 ``admin123``，
   并清掉 ``must_change_password``，保证开发库里任何账号都能直接登录。
3. 只写开发库 ``simmock``；测试库与生产库一律拒绝。

用法（backend 目录）::

    set -a; . ./.env; set +a
    .venv/bin/python scripts/seed_dev_restore.py

前置：先跑 ``seed_grant_demo.py`` 与 ``seed_dev_dataset.py`` 灌基础数据；
没有项目时本脚本会自建一个 ``demo-restore`` 项目作宿主。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.dev_seed_guard import dev_db_url  # noqa: E402

DB_URL = dev_db_url()  # 硬护栏：解析 URL 后只认本机 /simmock
# app.db 在 import 时读取环境变量建引擎；硬护栏必须先于任何 app.models，
# 否则非法 URL 会在护栏执行前抛 SQLAlchemy 异常。

from app.models.ai_action import AIAction  # noqa: E402
from app.models.ai_capability_grant import AICapabilityGrant  # noqa: E402
from app.models.ai_conversation import AIConversation, AIMessage  # noqa: E402
from app.models.ai_image import AIImage  # noqa: E402
from app.models.ai_usage import AIUsage  # noqa: E402
from app.models.ai_workflow import AIWorkflowStep, AIWorkflowTask  # noqa: E402
from app.models.api import Api  # noqa: E402
from app.models.comment import Comment  # noqa: E402
from app.models.confirm_token_use import ConfirmTokenUse  # noqa: E402
from app.models.datasource_user_grant import DataSourceUserGrant  # noqa: E402
from app.models.example import ApiExample  # noqa: E402
from app.models.example_version import ExampleVersion  # noqa: E402
from app.models.project import Project  # noqa: E402
from app.models.project_token import ProjectApiToken  # noqa: E402
from app.models.storage_object import StorageObject  # noqa: E402
from app.models.system_setting import SystemSetting  # noqa: E402
from app.models.upstream_snapshot import UpstreamSnapshot  # noqa: E402
from app.models.user import User  # noqa: E402
from app.security import hash_password  # noqa: E402

DEMO_PASSWORD = "admin123"
MARK = "seed-restore"
NOW = datetime.now(timezone.utc)
# 1x1 transparent PNG（与旧种子同款），用于演示 db 后端对象字节。
PNG_1PX = base64.b64encode(
    bytes.fromhex("89504e470d0a1a0a0000000d494844520000000100000001080600000"
                  "01f15c4890000000a49444154789c6360000002000100ffff03000006000557bfabd40000000049454e44ae426082")
).decode()


async def _one(session, entity, **kw):
    return (await session.execute(select(entity).filter_by(**kw))).scalar_one_or_none()


async def _add_if_missing(session, model, *, marker: dict, defaults: dict, counts: dict) -> object:
    """按 marker 精确查重；存在则复用，不存在则新建。"""
    row = await _one(session, model, **marker)
    if row is None:
        row = model(**marker, **defaults)
        session.add(row)
        await session.flush()
        counts[model.__tablename__] = counts.get(model.__tablename__, 0) + 1
    return row


async def main() -> int:
    engine = create_async_engine(DB_URL)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    counts: dict[str, int] = {}
    async with Session() as s:
        # ---- 用户：统一密码 + 保证有一个宿主管理员 ----
        users = (await s.execute(select(User).order_by(User.id))).scalars().all()
        admin = next((u for u in users if u.username == "admin"), None)
        if admin is None:
            admin = User(username="admin", password_hash=hash_password(DEMO_PASSWORD), is_admin=True)
            s.add(admin)
            await s.flush()
            counts["simmock_users"] = counts.get("simmock_users", 0) + 1
            users.append(admin)
        shared_hash = hash_password(DEMO_PASSWORD)
        for u in users:
            u.password_hash = shared_hash
            u.must_change_password = False
            # 不动 is_disabled：统一口令不等于重新启用被管理员停用的账号。
        await s.commit()
        print(f"用户：{len(users)} 个，密码已统一（仅限开发库）")

        # ---- 宿主项目 / 接口 / 模板 / 会话 ----
        proj = await _one(s, Project, code="demo-restore")
        if proj is None:
            proj = Project(code="demo-restore", name="演示数据收口", description=MARK,
                           base_path="/demo-restore", owner_id=admin.id, is_public=False)
            s.add(proj)
            await s.flush()
            counts["simmock_projects"] = counts.get("simmock_projects", 0) + 1
        api = await _one(s, Api, project_id=proj.id, path="/restore")
        if api is None:
            api = Api(project_id=proj.id, method="GET", path="/restore", match_type="exact",
                      name="收口演示接口", priority=0, sort_order=0)
            s.add(api)
            await s.flush()
            counts["simmock_apis"] = counts.get("simmock_apis", 0) + 1
        example = await _one(s, ApiExample, api_id=api.id, name="收口默认响应")
        if example is None:
            example = ApiExample(api_id=api.id, name="收口默认响应", status_code=200,
                                 response_body=json.dumps({"code": 0, "seed": MARK}, ensure_ascii=False),
                                 is_default=True)
            s.add(example)
            await s.flush()
            counts["simmock_api_examples"] = counts.get("simmock_api_examples", 0) + 1
        conv = await _one(s, AIConversation, title="收口演示会话")
        if conv is None:
            conv = AIConversation(project_id=proj.id, user_id=admin.id, scope="project",
                                  kind="assistant", title="收口演示会话")
            s.add(conv)
            await s.flush()
            counts["simmock_ai_conversations"] = counts.get("simmock_ai_conversations", 0) + 1
        # 全局助手会话：列表接口只取 scope='global' AND user_id=当前登录用户，
        # 所以给 admin 单独建一条，否则历史会话页为空（写入表 ≠ 页面可见）。
        global_conv = await _one(s, AIConversation, title="收口演示全局会话")
        if global_conv is None:
            global_conv = AIConversation(project_id=None, user_id=admin.id, scope="global",
                                         kind="assistant", title="收口演示全局会话")
            s.add(global_conv)
            await s.flush()
            counts["simmock_ai_conversations"] = counts.get("simmock_ai_conversations", 0) + 1
        if not await _one(s, AIMessage, conversation_id=global_conv.id, content="收口演示全局提问"):
            s.add(AIMessage(conversation_id=global_conv.id, role="user", content="收口演示全局提问"))
            await s.flush()
            counts["simmock_ai_messages"] = counts.get("simmock_ai_messages", 0) + 1
        if not await _one(s, AIMessage, conversation_id=conv.id, content="收口演示提问"):
            s.add(AIMessage(conversation_id=conv.id, role="user", content="收口演示提问"))
            await s.flush()
            counts["simmock_ai_messages"] = counts.get("simmock_ai_messages", 0) + 1

        # ---- 统一存储层 + AI 图片 ----
        sha = hashlib.sha256(PNG_1PX.encode()).hexdigest()
        obj = await _one(s, StorageObject, sha256=sha, source="db")
        if obj is None:
            obj = StorageObject(source="db", storage_key=None, content_b64=PNG_1PX,
                                mime="image/png", size_bytes=len(PNG_1PX), sha256=sha,
                                width=1, height=1, created_by=admin.id)
            s.add(obj)
            await s.flush()
            counts["simmock_storage_objects"] = counts.get("simmock_storage_objects", 0) + 1
        img = await _one(s, AIImage, user_id=admin.id, object_id=obj.id)
        if img is None:
            img = AIImage(user_id=admin.id, conversation_id=conv.id, object_id=obj.id,
                          thumb_object_id=obj.id, expires_at=NOW + timedelta(days=30))
            s.add(img)
            await s.flush()
            counts["simmock_ai_images"] = counts.get("simmock_ai_images", 0) + 1

        # ---- 系统设置（用 SETTING_DEFS 的合法键，只挑两条演示） ----
        for key, value in (("asset_storage_backend", "db"), ("ai_image_enabled", "1")):
            row = await s.get(SystemSetting, key)
            if row is None:
                s.add(SystemSetting(key=key, value=value, updated_by=admin.id))
                counts["simmock_system_settings"] = counts.get("simmock_system_settings", 0) + 1

        # ---- 项目令牌 / 评论 / 模板版本 / 上游快照 ----
        token = await _one(s, ProjectApiToken, project_id=proj.id, name=f"{MARK}-token")
        if token is None:
            s.add(ProjectApiToken(project_id=proj.id, name=f"{MARK}-token",
                               token_hash=hashlib.sha256(f"{MARK}-token".encode()).hexdigest(),
                               scopes="read"))
            counts["simmock_project_tokens"] = counts.get("simmock_project_tokens", 0) + 1
        if not await _one(s, Comment, project_id=proj.id, body=f"{MARK} 评论"):
            s.add(Comment(project_id=proj.id, api_id=api.id, example_id=example.id,
                          user_id=admin.id, body=f"{MARK} 评论"))
            counts["simmock_comments"] = counts.get("simmock_comments", 0) + 1
        if not await _one(s, ExampleVersion, example_id=example.id, version_no=1):
            s.add(ExampleVersion(example_id=example.id, version_no=1,
                                    snapshot={"status_code": 200, "response_body": example.response_body},
                                    source="manual", created_by=admin.id))
            counts["simmock_example_versions"] = counts.get("simmock_example_versions", 0) + 1
        # 行级版本号是 ETag/If-Match 的唯一真源；已有 v1 版本行而计数器
        # 仍为 0 的旧数据也要修复，所以同步不能放进上面的新建分支。
        highest = (await s.execute(
            select(func.max(ExampleVersion.version_no)).where(
                ExampleVersion.example_id == example.id,
            )
        )).scalar_one_or_none() or 0
        example.latest_version_no = max(example.latest_version_no or 0, highest, 1)
        if not await _one(s, UpstreamSnapshot, project_id=proj.id, session_key=f"{MARK}-session"):
            s.add(UpstreamSnapshot(project_id=proj.id, session_key=f"{MARK}-session",
                                   api_id=api.id, example_id=example.id, status_code=200,
                                   body=json.dumps({"seed": MARK}, ensure_ascii=False)))
            counts["simmock_upstream_snapshots"] = counts.get("simmock_upstream_snapshots", 0) + 1
        if not await _one(s, ConfirmTokenUse, token=f"{MARK}-used-token"):
            s.add(ConfirmTokenUse(token=f"{MARK}-used-token", consumed_at=int(NOW.timestamp())))
            counts["simmock_confirm_token_uses"] = counts.get("simmock_confirm_token_uses", 0) + 1

        # ---- AI 用量 / 动作 / 能力授权 / 工作流 ----
        if not await _one(s, AIUsage, model=f"{MARK}-model"):
            s.add(AIUsage(project_id=proj.id, user_id=admin.id, model=f"{MARK}-model",
                          prompt_tokens=120, completion_tokens=30, total_tokens=150))
            counts["simmock_ai_usage"] = counts.get("simmock_ai_usage", 0) + 1
        if not await _one(s, AIAction, capability="generate_template", payload_digest=f"{MARK}-digest"):
            s.add(AIAction(user_id=admin.id, conversation_id=conv.id, project_id=proj.id,
                           capability="generate_template", action_type="proposal", status="applied",
                           target_type="example", target_id=example.id,
                           payload_digest=f"{MARK}-digest", payload={"seed": MARK}))
            counts["simmock_ai_actions"] = counts.get("simmock_ai_actions", 0) + 1
        if not await _one(s, AICapabilityGrant, user_id=admin.id, conversation_id=conv.id,
                          capability="generate_template", action="create"):
            s.add(AICapabilityGrant(user_id=admin.id, conversation_id=conv.id,
                                    project_id=proj.id, capability="generate_template", action="create"))
            counts["simmock_ai_capability_grants"] = counts.get("simmock_ai_capability_grants", 0) + 1
        task = await _one(s, AIWorkflowTask, request_text=f"{MARK} 请求")
        if task is None:
            task = AIWorkflowTask(user_id=admin.id, conversation_id=conv.id, project_id=proj.id,
                                  request_text=f"{MARK} 请求", goal=f"{MARK} 目标",
                                  plan_json={"steps": [{"key": "seed-step", "tool": "noop"}]},
                                  status="draft")
            s.add(task)
            await s.flush()
            counts["simmock_ai_workflow_tasks"] = counts.get("simmock_ai_workflow_tasks", 0) + 1
        if not await _one(s, AIWorkflowStep, idempotency_key=f"{MARK}-step"):
            s.add(AIWorkflowStep(task_id=task.id, step_key="seed-step", tool_name="noop",
                                 input_json={"seed": MARK}, dependency_keys=[],
                                 idempotency_key=f"{MARK}-step"))
            counts["simmock_ai_workflow_steps"] = counts.get("simmock_ai_workflow_steps", 0) + 1

        # ---- 数据源用户授权（需要已有 preset/project 三元组） ----
        from app.models.datasource_preset import DataSourcePreset  # noqa: E402
        preset = (await s.execute(select(DataSourcePreset).limit(1))).scalars().first()
        if preset is not None and not await _one(s, DataSourceUserGrant, preset_id=preset.id,
                                                 project_id=proj.id, user_id=admin.id):
            s.add(DataSourceUserGrant(preset_id=preset.id, project_id=proj.id, user_id=admin.id))
            counts["simmock_datasource_user_grants"] = counts.get("simmock_datasource_user_grants", 0) + 1

        await s.commit()
    await engine.dispose()

    print("新增行数：")
    for table, n in sorted(counts.items()):
        print(f"  {table}: {n}")
    print(f"TOTAL_NEW={sum(counts.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
