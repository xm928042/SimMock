"""误杀守卫：**正确但写法不同**的 SQL 必须全部被判定层接受。

2026-10-16（A15 的副产品）：为了堵「骨架对、值写错」把断言收紧之后，
我拿一批正确变体自测，发现 20 条里 **14 条被误杀**——判据实际是
「照参考实现抄」而非语义检查。这与漏判是**相反方向的同一类错误**，
且会让基线数字系统性偏低。

语料在 `false_negative_corpus.json`，**每轮须外部刷新**（硬规则 1）。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.judge import judge_sql  # noqa: E402
from benchmark.reference import load_cases  # noqa: E402

_CORPUS = json.loads(
    (Path(__file__).parent / "false_negative_corpus.json").read_text(encoding="utf-8"))


def _mysql_up() -> bool:
    """**配置的**库可达才跑（2026-11-01 校准）。

    历史实现硬查 127.0.0.1:13306，但 `benchmark/tests/conftest.py` 故意把
    `MOCKAPI_DB_URL` 指向不可达端口（这些守卫本不该连库），本用例是唯一例外。
    旧守卫于是出现"端口探测通过、SessionLocal 却连 :1 失败"的 2003 假失败。
    """
    url = os.environ.get("MOCKAPI_DB_URL") or ""
    if not url:
        return False
    try:
        from sqlalchemy.engine import make_url

        u = make_url(url)
        host, port = u.host, u.port or 3306
    except Exception:  # noqa: BLE001 —— 连接串非法时按不可达处理
        return False
    if not host:
        return False
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


pytestmark = pytest.mark.skipif(
    not _mysql_up(), reason="误杀语料需要配置的 MySQL 可达（设置 MOCKAPI_DB_URL）")


async def _run_all() -> list[str]:
    from app.db import SessionLocal
    from app.models.data_source import DataSource
    from app.services.step_runner import run_db_query

    cases = {c["id"]: c for c in load_cases(surface="sql")}
    failures: list[str] = []
    async with SessionLocal() as session:
        for case_id, label, sql in _CORPUS["variants"]:
            case = cases[case_id]
            ds = await session.get(DataSource, case["datasource_id"])
            if ds is None:
                # 语料是外部刷新物（文件头硬规则 1），本机库不一定还留着对应数据源。
                # 这是环境缺口，不是判定层误杀 —— 明确 skip，别伪装成通过。
                pytest.skip(
                    f"误杀语料引用的 datasource_id={case['datasource_id']} "
                    "在当前库不存在；请先恢复语料对应的数据源再跑本守卫"
                )
            try:
                r = await run_db_query(ds, sql, timeout_ms=8000, max_rows=20)
                result = {"sql": sql, "run_ok": True, "sample_rows": r.get("rows", []),
                          "row_count": r.get("row_count", 0), "row_cap": 20,
                          "capture_suggestions": []}
            except Exception as e:  # noqa: BLE001
                result = {"sql": sql, "run_ok": False, "sample_rows": [], "row_count": 0,
                          "row_cap": 20, "capture_suggestions": [],
                          "error": f"{type(e).__name__}: {e}"}
            v = judge_sql(result, case)
            if not v["semantic_ok"]:
                failures.append(f"{case_id} [{label}] → {v['attribution']}")
    return failures


def test_correct_but_differently_written_sql_is_accepted():
    """一条断言都不许误杀。失败信息会一次性列出全部误杀项。"""
    failures = asyncio.run(_run_all())
    assert not failures, (
        "判定层拒绝了**正确**的 SQL（这是误杀，会让基线系统性偏低）：\n  "
        + "\n  ".join(failures))
