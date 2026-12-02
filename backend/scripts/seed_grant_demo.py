"""授权链路演示数据种子（幂等，可重跑）。

覆盖：多角色用户 / 演示项目（含目录+接口+模板）/ 系统配置与用户授权 /
数据源（预设+自建+默认）/ 助手多源会话。

用法（项目根）：
    SIMMOCK_DB_URL=mysql+aiomysql://<user>:<pwd>@127.0.0.1:13306/simmock \\
    SIMMOCK_JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(16))') \\
    backend/.venv/bin/python backend/scripts/seed_grant_demo.py

注意：JWT_SECRET 必须与后端启动用的一致，否则密码哈希盐不同导致登录失败。
生产库禁用：脚本顶层恒用 dev_db_url 精确校验本机 /simmock，无环境变量旁路。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.dev_seed_guard import dev_db_url

DB_URL = dev_db_url()  # 硬护栏：解析 URL 后只认本机 /simmock
# app.db 在 import 时读取环境变量建引擎；硬护栏必须先于任何 app.models，
# 否则非法 URL 会在护栏执行前抛 SQLAlchemy 异常。

from app.models.ai_config import AIConfig
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.api import Api
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.directory import Directory
from app.models.example import ApiExample
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.preset_grant import DataSourcePresetGrant
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import hash_password
from app.services.secret_box import encrypt_secret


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
        # 演示账号统一明文密码 admin123（开发库专用，不用于任何生产环境）。
        demo_pw = hash_password("admin123")
        admin, _ = await get_or_create(
            s, User, {"password_hash": demo_pw, "is_admin": True},
            username="admin",
        )
        zxw, c1 = await get_or_create(
            s, User,
            {"password_hash": demo_pw, "display_name": "测试负责人"},
            username="zxw",
        )
        member, c2 = await get_or_create(
            s, User,
            {"password_hash": demo_pw, "display_name": "普通成员"},
            username="member1",
        )
        viewer, c3 = await get_or_create(
            s, User,
            {"password_hash": demo_pw, "display_name": "只读访客"},
            username="viewer1",
        )
        print(f"用户: admin(有) zxw({'新建' if c1 else '有'}) "
              f"member1({'新建' if c2 else '有'}) viewer1({'新建' if c3 else '有'})")
        print("  演示账号统一使用收口脚本约定的口令（仅限开发库）")

        # ---- 2. 演示项目 ----
        proj, pc = await get_or_create(
            s, Project,
            {"name": "授权演示", "base_path": "/demo",
             "description": "授权链路演示：系统配置授权/默认源/多源切换",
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

        # ---- 4. 系统配置 + 授权 ----
        # 两级化后 AIConfig 只收 system | personal，不再有 project_id / priority。
        syscfg, _ = await get_or_create(
            s, AIConfig,
            {"scope": "system", "api_format": "openai_chat",
             "base_url": "https://api.deepseek.com/v1",
             "model": "deepseek-chat", "timeout_s": 60, "api_key_enc": None,
             "is_enabled": True,
             "remark": "演示系统配置（按用户授权）"},
            name="DeepSeek 演示系统配置",
        )
        # 两级化后系统配置授权对象是用户（不再是项目），且表里没有 is_enabled。
        await get_or_create(s, AIConfigUserGrant,
                            {"granted_by": admin.id},
                            system_config_id=syscfg.id, user_id=zxw.id)
        dsp, _ = await get_or_create(
            s, DataSourcePreset,
            {"db_type": "mysql", "host": "127.0.0.1", "port": 3306,
             "database_name": "demo", "username": "readonly",
             "password_enc": encrypt_secret("readonly-pw"),
             "remark": "演示预设（系统托管只读账号密码）"},
            name="演示库预设",
        )
        if not dsp.password_enc:  # 幂等重跑：老库补上托管密码
            dsp.password_enc = encrypt_secret("readonly-pw")
        await get_or_create(s, DataSourcePresetGrant,
                            {"is_enabled": True, "granted_by": admin.id},
                            preset_id=dsp.id, project_id=proj.id)
        print("系统配置+授权: ok")

        # 项目级 AI 配置已随两级化移除：系统配置靠 AIConfigUserGrant 按用户授权，
        # 不再写 simmock_ai_configs.scope='project' 或 default_ai_binding_id。
        # ---- 5. 数据源（预设实例化 + 自建 + 默认） ----
        ds1, d1 = await get_or_create(
            s, DataSource,
            {"db_type": "mysql", "host": "127.0.0.1", "port": 3306,
             "database_name": "demo", "username": "readonly",
             "password_enc": encrypt_secret(""),
             "preset_id": dsp.id, "is_enabled": True,
             "description": "从演示预设物化（系统托管）"},
            project_id=proj.id, name="演示库（系统）",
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
        print(f"数据源: 系统({'新建' if d1 else '有'}) + 自建sqlite + 默认=系统")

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
