"""命令行工具入口。

调用方式：
    python -m app.cli init-admin <username> <password>

V1 阶段提供一个最小 CLI：初始化管理员账号。
因为 Mock API Platform 关闭了开放注册，必须由 CLI 先建一个种子用户，
之后所有用户都由已登录用户通过 POST /api/v1/users 添加。

设计要点：
- 异步入口走 asyncio.run，避免 click/typer 等额外依赖
- 用户名重复时返回非 0 退出码，方便脚本判断
- 不直接打印密码，输出里只显示 username
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Sequence

from sqlalchemy import select

from app.db import SessionLocal
from app.models.user import User
from app.security import hash_password


async def init_admin(username: str, password: str) -> int:
    """创建初始管理员账号。

    返回值用作进程退出码：
        0  创建成功
        1  username 已存在（防止覆盖现有账号）
        2  参数非法（用户名/密码为空等）

    注意：本函数刻意不带交互式提示，方便 CI 与 Docker Compose 直接调用。
    """
    # 基础参数校验：避免 sqlalchemy 收到空字符串后再报错，信息不够友好
    username = (username or "").strip()
    if not username:
        print("error: username must not be empty", file=sys.stderr)
        return 2
    if not password:
        print("error: password must not be empty", file=sys.stderr)
        return 2

    async with SessionLocal() as session:
        # 先查重，避免命中数据库唯一索引时报出难懂的 IntegrityError
        existing = await session.execute(
            select(User).where(User.username == username)
        )
        if existing.scalar_one_or_none() is not None:
            print(f"error: user {username!r} already exists", file=sys.stderr)
            return 1

        # bcrypt 哈希在 hash_password 内部完成，这里只关心数据落库
        user = User(username=username, password_hash=hash_password(password), is_admin=True)
        session.add(user)
        await session.commit()
        await session.refresh(user)

        print(f"created admin user: id={user.id} username={user.username}")
        return 0


def build_parser() -> argparse.ArgumentParser:
    """构造子命令解析器。

    目前只有 init-admin 一个子命令，未来如新增 reset-password、
    rotate-jwt 等运维命令，按照同样模式 add_parser 即可。
    """
    parser = argparse.ArgumentParser(
        prog="mockapi-cli",
        description="Mock API Platform 后端运维 CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_admin_parser = sub.add_parser(
        "init-admin",
        help="创建初始管理员账号（仅当数据库内尚无该用户时生效）",
    )
    init_admin_parser.add_argument("username", help="管理员用户名")
    init_admin_parser.add_argument("password", help="管理员明文密码")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口，返回进程退出码。

    抽出成函数，方便在 pytest 中直接调用而不必 fork 子进程。
    """
    args = build_parser().parse_args(argv)

    if args.command == "init-admin":
        return asyncio.run(init_admin(args.username, args.password))

    # argparse 在 required=True 时已经处理过缺失子命令的情况，
    # 这里兜底返回 2，与 POSIX 习惯保持一致
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
