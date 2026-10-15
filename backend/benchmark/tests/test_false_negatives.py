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
    s = socket.socket()
    s.settimeout(1.0)
    try:
        s.connect(("127.0.0.1", 13306))
        return True
    except OSError:
        return False
    finally:
        s.close()


pytestmark = pytest.mark.skipif(
    not _mysql_up(), reason="误杀语料需要开发库 MySQL (127.0.0.1:13306)")


async def _run_all() -> list[str]:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.data_source import DataSource
    from app.services.step_runner import run_db_query

    cases = {c["id"]: c for c in load_cases(surface="sql")}
    failures: list[str] = []
    async with SessionLocal() as session:
        for case_id, label, sql in _CORPUS["variants"]:
            case = cases[case_id]
            ds = (await session.execute(
                select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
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
