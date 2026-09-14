"""授权链路演示数据种子（幂等，可重跑）。

覆盖：多角色用户 / 演示项目（含目录+接口+模板）/ 系统预设+授权 /
项目队列（跟随+快照+默认源）/ 数据源（预设+自建+默认）/ 助手多源会话。

用法（项目根）：
    MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi \\
    MOCKAPI_JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(16))') \\
    backend/.venv/bin/python backend/scripts/seed_grant_demo.py

注意：JWT_SECRET 必须与后端启动用的一致，否则密码哈希盐不同导致登录失败。
生产库禁用：REFUSE_PROD=1 时拒绝在非 test/dev 库执行（默认开）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base
from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_provider import AIProvider
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.preset_grant import AIProviderGrant, DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import hash_password
from app.services.secret_box import encrypt_secret

DB_URL = os.environ["MOCKAPI_DB_URL"]
if os.environ.get("REFUSE_PROD", "1") == "1" and not any(
    k in DB_URL for k in ("mockapi_test", "mockapi\"", "mockapi/", "127.0.0.1", "localhost")
):
    print("拒绝执行：DB_URL 疑似生产库（REFUSE_PROD=1）。测试库/开发库才可 seed。")
    sys.exit(2)


async def get_or_create(session, model, defaults=None, **kw):
    row = (await session.execute(select(model).filter_by(**kw))).scalar_one_or_none()
    if row is not None:
        return row, False
    row = model(**kw, **(defaults or {}))
    session.add(row)
    await session.flush()
    return row, True


async def main() -> None:
    engine = create_async_engine(DB_URL)
    mk = async_sessionmaker(engine, expire_on_commit=False)
    async with mk() as s:
        # ---- 1. 多角色用户 ----
        admin, _ = await get_or_create(
            s, User, {"password_hash": hash_password("admin123"), "is_admin": True},
            username="admin",
        )
        zxw, c1 = await get_or_create(
            s, User,
            {"password_hash": hash_password("zxw123456"), "display_name": "测试负责人"},
            username="zxw",
        )
        member, c2 = await get_or_create(
            s, User,
            {"password_hash": hash_password("member123"), "display_name": "普通成员"},
            username="member1",
        )
        viewer, c3 = await get_or_create(
            s, User,
            {"password_hash": hash_password("viewer123"), "display_name": "只读访客"},
            username="viewer1",
        )
        print(f"用户: admin(有) zxw({'新建' if c1 else '有'}) "
              f"member1({'新建' if c2 else '有'}) viewer1({'新建' if c3 else '有'})")
        print("  密码: zxw/zxw123456 member1/member123 viewer1/viewer123（登录后请改）")

        # ---- 2. 演示项目 ----
        proj, pc = await get_or_create(
            s, Project,
            {"name": "授权演示", "base_path": "/demo",
             "description": "授权链路演示：预设授权/跟随/默认源/多源切换",
             "owner_id": zxw.id},
            code="grant-demo",
        )
        await get_or_create(s, ProjectMember, {"role": "member"},
                            project_id=proj.id, user_id=member.id)
        await get_or_create(s, ProjectMember, {"role": "viewer"},
                            project_id=proj.id, user_id=viewer.id)
        print(f"项目 grant-demo: {'新建' if pc else '有'}（负责人 zxw）")

        # ---- 3. 目录+接口+模板 ----
        d, _ = await get_or_create(
            s, Directory, {"parent_id": 0, "sort_order": 0},
            project_id=proj.id, name="用户",
        )
        api, ac = await get_or_create(
            s, Api,
            {"directory_id": d.id, "method": "GET", "path": "/users",
             "description": "用户列表"},
            project_id=proj.id,
        )
        if ac:
            s.add(ApiExample(
                api_id=api.id, name="默认成功",
                status_code=200,
                response_body=json.dumps({"code": 0, "data": [{"id": 1, "name": "张三"}]}),
                is_default=True,
            ))
            print("接口 GET /demo/users + 默认模板: 新建")
        await s.flush()

        # ---- 4. 系统预设 + 授权 ----
        prov, _ = await get_or_create(
            s, AIProvider,
            {"api_format": "openai_chat", "base_url": "https://api.deepseek.com/v1",
             "model": "deepseek-chat", "default_timeout_s": 60,
             "remark": "演示预设（无 Key，项目实例化时填）"},
            name="DeepSeek 演示预设",
        )
        await get_or_create(s, AIProviderGrant, {"is_enabled": True, "granted_by": admin.id},
                            provider_id=prov.id, project_id=proj.id)
        dsp, _ = await get_or_create(
            s, DataSourcePreset,
            {"db_type": "mysql", "host": "127.0.0.1", "port": 3306,
             "database_name": "demo", "username": "readonly",
             "remark": "演示预设（无密码，项目填只读账号）"},
            name="演示库预设",
        )
        await get_or_create(s, DataSourcePresetGrant,
                            {"is_enabled": True, "granted_by": admin.id},
                            preset_id=dsp.id, project_id=proj.id)
        print("系统预设+授权: ok")

        # ---- 5. 项目队列（跟随行 + 快照行 + 默认源） ----
        b_follow, bf = await get_or_create(
            s, AIConfig,
            {"scope": "project", "base_url": prov.base_url,
             "api_key_enc": encrypt_secret("sk-demo-would-be-real-key"),
             "model": prov.model, "timeout_s": 60, "provider_id": prov.id,
             "priority": 0, "is_enabled": True, "follow_preset": True,
             "remark": "跟随行（地址/模型跟预设）"},
            project_id=proj.id, name="主力（跟随）",
        )
        await get_or_create(
            s, AIConfig,
            {"scope": "project", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
             "api_key_enc": encrypt_secret("sk-demo-snapshot"),
             "model": "doubao-seed-1-6", "timeout_s": 60,
             "priority": 10, "is_enabled": True, "follow_preset": False,
             "remark": "快照行（独立配置）"},
            project_id=proj.id, name="备用（快照）",
        )
        proj = await s.get(Project, proj.id)
        proj.default_ai_binding_id = b_follow.id
        print(f"AI 队列: 跟随行({'新建' if bf else '有'}) + 快照行 + 默认源=跟随行")

        # ---- 6. 数据源（预设实例化 + 自建 + 默认） ----
        ds1, d1 = await get_or_create(
            s, DataSource,
            {"db_type": "mysql", "host": "127.0.0.1", "port": 3306,
             "database_name": "demo", "username": "readonly",
             "password_enc": encrypt_secret("readonly-pw"),
             "preset_id": dsp.id, "follow_preset": True, "is_enabled": True,
             "description": "从演示预设实例化（跟随）"},
            project_id=proj.id, name="演示库（跟随）",
        )
        await get_or_create(
            s, DataSource,
            {"db_type": "sqlite", "host": "localhost", "port": None,
             "database_name": ":memory:", "username": "-",
             "password_enc": encrypt_secret(""),
             "is_enabled": True, "description": "自建内存库（SQL 试运行可用）"},
            project_id=proj.id, name="本地内存库",
        )
        proj.default_datasource_id = ds1.id
        print(f"数据源: 跟随({'新建' if d1 else '有'}) + 自建sqlite + 默认=跟随")

        # ---- 7. 助手多源会话（template 一轮通过态 + sql 一轮） ----
        conv, cc = await get_or_create(
            s, AIConversation,
            {"kind": "template", "title": "生成用户列表模板"},
            project_id=proj.id,
        )
        if cc:
            tpl = json.dumps({"template": '{"code": 0, "data": []}',
                              "explain": "演示会话", "syntax_notes": [],
                              "render_ok": True}, ensure_ascii=False)
            s.add(AIMessage(conversation_id=conv.id, role="user",
                            content="给用户列表生成个模板"))
            s.add(AIMessage(conversation_id=conv.id, role="assistant",
                            content=tpl,
                            meta={"render_ok": True, "attempts": 1}))
            print("演示会话: 新建（template 一轮通过）")

        await s.commit()
        print("seed 完成（幂等，可重跑）")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
