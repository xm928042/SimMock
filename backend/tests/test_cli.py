"""CLI 入口测试 - python -m app.cli init-admin。

这里直接调用 app.cli.init_admin / app.cli.main，避免起子进程提速。
测试覆盖：
- 正常创建初始管理员
- 同名用户重复创建被拒绝（返回码 1）
- 用户名/密码为空被拒绝（返回码 2）
- 通过 main(argv) 走 argparse 路径，验证命令行解析正确
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cli import init_admin, main
from app.models.user import User
from app.security import verify_password


@pytest.mark.asyncio
async def test_init_admin_creates_user(session):
    """正常路径：用户名未占用，应创建用户并返回 0。"""
    rc = await init_admin("root", "rootpwd")
    assert rc == 0

    found = (
        await session.execute(select(User).where(User.username == "root"))
    ).scalar_one()
    # 密码不能直接以明文形式落库
    assert found.password_hash != "rootpwd"
    # 但 verify_password 必须能验证通过，保证哈希函数链路完整
    assert verify_password("rootpwd", found.password_hash) is True


@pytest.mark.asyncio
async def test_init_admin_rejects_duplicate(session):
    """同名用户已存在时，应返回 1 而不是抛 IntegrityError。"""
    rc1 = await init_admin("dup", "p")
    assert rc1 == 0

    rc2 = await init_admin("dup", "p")
    assert rc2 == 1

    # 数据库里仍然只有 1 条记录
    count = (
        await session.execute(select(User).where(User.username == "dup"))
    ).scalars().all()
    assert len(count) == 1


@pytest.mark.asyncio
async def test_init_admin_rejects_empty_username():
    """用户名为空/全空白应返回 2。"""
    assert await init_admin("   ", "p") == 2
    assert await init_admin("", "p") == 2


@pytest.mark.asyncio
async def test_init_admin_rejects_empty_password():
    """密码为空应返回 2。"""
    assert await init_admin("ok", "") == 2


def test_main_parses_argv(monkeypatch):
    """main(argv) 应能正确解析子命令并把参数转交到 init_admin。

    用 monkeypatch 把 init_admin 替换成桩函数，避免触碰数据库。
    """
    captured: dict[str, object] = {}

    async def fake(username: str, password: str) -> int:
        captured["username"] = username
        captured["password"] = password
        return 0

    monkeypatch.setattr("app.cli.init_admin", fake)
    rc = main(["init-admin", "alice", "alice-pwd"])
    assert rc == 0
    assert captured == {"username": "alice", "password": "alice-pwd"}
