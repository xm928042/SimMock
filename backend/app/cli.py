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
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

import httpx

from sqlalchemy import select

from app.db import SessionLocal
from app.models.user import User
from app.security import hash_password

_HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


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


def _read_json(path: str) -> Any:
    """读 JSON 文件；`-` 表示 stdin。"""
    if path == "-":
        return json.load(sys.stdin)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: str, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path == "-":
        sys.stdout.write(text)
    else:
        Path(path).write_text(text, encoding="utf-8")


def openapi_lint(spec: Any) -> list[str]:
    """最小 OpenAPI 3 静态检查；返回问题列表（空=通过）。"""
    problems: list[str] = []
    if not isinstance(spec, dict):
        return ["文档根必须是 JSON 对象"]
    version = str(spec.get("openapi") or "")
    if not version.startswith("3."):
        problems.append(f"openapi 版本必须是 3.x，当前 {version!r}")
    info = spec.get("info")
    if not isinstance(info, dict) or not str(info.get("title") or "").strip():
        problems.append("info.title 不能为空")
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not paths:
        problems.append("paths 不能为空")
        return problems
    seen_ids: dict[str, str] = {}
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            problems.append(f"路径必须以 / 开头：{path!r}")
            continue
        if not isinstance(item, dict):
            problems.append(f"{path}: Path Item 必须是对象")
            continue
        for method, op in item.items():
            if method.startswith("x-") or method == "parameters":
                continue
            if method.lower() not in _HTTP_METHODS:
                problems.append(f"{path}: 未知方法 {method!r}")
                continue
            if not isinstance(op, dict):
                problems.append(f"{method.upper()} {path}: Operation 必须是对象")
                continue
            op_id = op.get("operationId")
            if op_id:
                if op_id in seen_ids:
                    problems.append(f"operationId 重复：{op_id!r}（{seen_ids[op_id]} 与 {method.upper()} {path}）")
                else:
                    seen_ids[str(op_id)] = f"{method.upper()} {path}"
            responses = op.get("responses")
            if not isinstance(responses, dict) or not responses:
                problems.append(f"{method.upper()} {path}: responses 不能为空")
                continue
            for status in responses:
                if status != "default" and not (isinstance(status, str) and status.isdigit() and len(status) == 3):
                    problems.append(f"{method.upper()} {path}: 非法状态码键 {status!r}")
            # 路径参数必须声明；未声明的 {id} 会让生成客户端报错
            declared = {
                p.get("name")
                for p in (op.get("parameters") or [])
                if isinstance(p, dict) and p.get("in") == "path"
            }
            for name in re.findall(r"\{([^{}]+)\}", path):
                if name not in declared:
                    problems.append(f"{method.upper()} {path}: 路径参数 {{{name}}} 未在 parameters 声明")
    return problems


def openapi_diff(old: Any, new: Any, prefix: str = "") -> list[str]:
    """结构化 diff；用于 CI 判断契约是否变更（忽略 info.version）。"""
    if prefix == "/info/version":
        return []
    if type(old) is not type(new):
        return [f"~ {prefix or '/'}: {type(old).__name__} -> {type(new).__name__}"]
    if isinstance(old, dict):
        out: list[str] = []
        for key in sorted(set(old) | set(new)):
            token = str(key).replace("~", "~0").replace("/", "~1")
            child = f"{prefix}/{token}"
            if key not in old:
                out.append(f"+ {child}")
            elif key not in new:
                out.append(f"- {child}")
            else:
                out.extend(openapi_diff(old[key], new[key], child))
        return out
    if isinstance(old, list):
        if old == new:
            return []
        if len(old) != len(new):
            return [f"~ {prefix or '/'}: 数组长度 {len(old)} -> {len(new)}"]
        out = []
        for i, (a, b) in enumerate(zip(old, new)):
            out.extend(openapi_diff(a, b, f"{prefix}/{i}"))
        return out
    if old != new:
        return [f"~ {prefix or '/'}: {old!r} -> {new!r}"]
    return []


def _api_request(method: str, url: str, token: str, **kwargs: Any) -> Any:
    """带 token 的 JSON 请求；失败时抛 RuntimeError（CLI 打印后返回 1）。"""
    import httpx

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(timeout=30.0, headers=headers) as client:
        resp = client.request(method, url, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:500]}")
    return resp.json()


def openapi_export(project_id: int, base_url: str, token: str) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/v1/projects/{project_id}/openapi.json"
    return _api_request("GET", url, token)


def openapi_import(project_id: int, base_url: str, token: str, spec: Any, strategy: str) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/api/v1/projects/{project_id}/import-openapi"
    return _api_request(
        "POST", url, token, json={"spec": spec, "conflict_strategy": strategy}
    )


def _openapi_command(args: argparse.Namespace) -> int:
    if args.openapi_command == "export":
        token = args.token or os.getenv("MOCKAPI_TOKEN", "")
        base = args.base_url or os.getenv("MOCKAPI_BASE_URL", "http://localhost:8000")
        try:
            data = openapi_export(args.project_id, base, token)
        except Exception as exc:  # noqa: BLE001 - CLI 边界统一转退出码
            print(f"error: {exc}", file=sys.stderr)
            return 1
        _write_json(args.output, data)
        print(f"exported {len(data.get('paths') or {})} paths -> {args.output}", file=sys.stderr)
        return 0
    if args.openapi_command == "import":
        token = args.token or os.getenv("MOCKAPI_TOKEN", "")
        base = args.base_url or os.getenv("MOCKAPI_BASE_URL", "http://localhost:8000")
        try:
            spec = _read_json(args.file)
            result = openapi_import(args.project_id, base, token, spec, args.strategy)
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.openapi_command == "lint":
        try:
            spec = _read_json(args.file)
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 2
        problems = openapi_lint(spec)
        for problem in problems:
            print(f"LINT {problem}", file=sys.stderr)
        print(f"{'OK' if not problems else 'FAIL'}: {len(problems)} problem(s)")
        return 0 if not problems else 1
    if args.openapi_command == "diff":
        try:
            old = _read_json(args.old)
            new = _read_json(args.new)
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 2
        changes = openapi_diff(old, new)
        for change in changes:
            print(change)
        print(f"{len(changes)} change(s)")
        return 0 if not changes else 1
    return 2


def _verify_command(args: argparse.Namespace) -> int:
    token = args.token or os.getenv("MOCKAPI_TOKEN", "")
    base = (args.base_url or os.getenv("MOCKAPI_BASE_URL", "http://localhost:8000")).rstrip("/")
    payload: dict[str, object] = {"timeout_s": args.timeout}
    if args.example_id:
        payload["example_ids"] = args.example_id
    try:
        with httpx.Client(timeout=args.timeout + 5) as client:
            resp = client.post(
                f"{base}/api/v1/projects/{args.project_id}/verify",
                json=payload,
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )
        if resp.status_code >= 400:
            print(f"error: HTTP {resp.status_code}: {resp.text[:300]}", file=sys.stderr)
            return 2
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for item in data.get("results") or []:
        if item.get("passed"):
            continue
        print(
            f"FAIL example={item.get('example_id')} {item.get('method')} {item.get('path')} "
            f"status={item.get('status')} error={item.get('error') or ''}"
        )
        for check in item.get("assertions") or []:
            if not check.get("passed"):
                print(f"  - {check.get('source')} {check.get('path')} {check.get('op')}: {check.get('message')}")
    print(
        f"passed={data.get('passed', 0)} failed={data.get('failed', 0)} "
        f"skipped={data.get('skipped', 0)} total={data.get('total', 0)}"
    )
    return 0 if not data.get("failed") else 1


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

    openapi_parser = sub.add_parser("openapi", help="OpenAPI 导出/导入/校验/diff")
    openapi_sub = openapi_parser.add_subparsers(dest="openapi_command", required=True)

    def add_http_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--project-id", type=int, required=True, help="项目 ID")
        p.add_argument("--base-url", default="", help="平台地址，默认取 MOCKAPI_BASE_URL")
        p.add_argument("--token", default="", help="项目 token，默认取 MOCKAPI_TOKEN")

    export_parser = openapi_sub.add_parser("export", help="导出 OpenAPI 3.1")
    add_http_args(export_parser)
    export_parser.add_argument("--output", default="-", help="输出文件，默认 stdout")

    import_parser = openapi_sub.add_parser("import", help="导入 OpenAPI 3")
    add_http_args(import_parser)
    import_parser.add_argument("--file", required=True, help="OpenAPI JSON 文件")
    import_parser.add_argument(
        "--strategy", default="rename", choices=["rename", "skip", "overwrite"], help="冲突策略"
    )

    lint_parser = openapi_sub.add_parser("lint", help="静态检查 OpenAPI 文档")
    lint_parser.add_argument("--file", required=True, help="OpenAPI JSON 文件")

    diff_parser = openapi_sub.add_parser("diff", help="比较两份 OpenAPI；有变更返回 1")
    diff_parser.add_argument("--old", required=True, help="旧文档")
    diff_parser.add_argument("--new", required=True, help="新文档")

    verify_parser = sub.add_parser("verify", help="跑项目模板断言；有失败返回 1")
    verify_parser.add_argument("--project-id", type=int, required=True, help="项目 ID")
    verify_parser.add_argument("--base-url", default="", help="平台地址，默认取 MOCKAPI_BASE_URL")
    verify_parser.add_argument("--token", default="", help="项目 token，默认取 MOCKAPI_TOKEN")
    verify_parser.add_argument(
        "--example-id", type=int, action="append", default=[],
        help="只校验指定模板，可重复；默认跑项目内全部有断言的模板",
    )
    verify_parser.add_argument("--timeout", type=float, default=10.0, help="单请求超时秒数")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主入口，返回进程退出码。

    抽出成函数，方便在 pytest 中直接调用而不必 fork 子进程。
    """
    args = build_parser().parse_args(argv)

    if args.command == "init-admin":
        return asyncio.run(init_admin(args.username, args.password))
    if args.command == "openapi":
        return _openapi_command(args)
    if args.command == "verify":
        return _verify_command(args)

    # argparse 在 required=True 时已经处理过缺失子命令的情况，
    # 这里兜底返回 2，与 POSIX 习惯保持一致
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
