"""开发库演示种子脚本共用的硬护栏。

只接受解析后库名恰为 ``simmock``、主机为 localhost/127.0.0.1/::1 的 URL；
不做裸字符串匹配，也不提供关闭护栏的环境变量开关。任何生产库、测试库、
用户名/口令/query 里夹带本地地址的远程库都会被拒绝。
"""
from __future__ import annotations

import os
import sys

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def dev_db_url(*, env: dict[str, str] | None = None) -> str:
    raw = (os.environ if env is None else env).get("SIMMOCK_DB_URL", "")
    if not raw:
        print("拒绝执行：SIMMOCK_DB_URL 未设置", file=sys.stderr)
        raise SystemExit(2)
    try:
        url = make_url(raw)
        host = url.host
        database = url.database
    except (ArgumentError, ValueError, TypeError):
        print("拒绝执行：SIMMOCK_DB_URL 不是可解析的数据库连接串", file=sys.stderr)
        raise SystemExit(2) from None
    if database != "simmock" or host not in LOCAL_HOSTS:
        print("拒绝执行：只允许本机开发库 /simmock（禁止测试库/生产库）", file=sys.stderr)
        raise SystemExit(2)
    return raw
