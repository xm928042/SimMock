"""SQL 参考校准：把每份参考 SQL 在真实数据源上跑一遍，确认它满足该用例的全部断言。

这是 S2 的「防过严」守卫——参考 SQL 跑不过断言 = 断言写错或需求理解错。
需要数据库与数据源可达（与 benchmark/tests 的纯逻辑单测分开，故做成脚本而非 pytest）。

用法：cd backend && .venv/bin/python benchmark/calibrate_sql.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark.judge import judge_sql  # noqa: E402
from benchmark.reference import load_cases, load_reference  # noqa: E402


async def main_async() -> None:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.data_source import DataSource
    from app.services.step_runner import run_db_query

    bad = 0
    async with SessionLocal() as session:
        for case in load_cases(surface="sql"):
            ref = load_reference(case["id"])
            if not ref or not ref.get("sql"):
                print(f"SKIP {case['id']}（无参考 SQL）")
                bad += 1
                continue
            ds = (await session.execute(
                select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
            try:
                r = await run_db_query(ds, ref["sql"], timeout_ms=8000, max_rows=20)
                result = {"sql": ref["sql"], "run_ok": True,
                          "sample_rows": r.get("rows", []), "row_count": r.get("row_count", 0),
                          "row_cap": 20, "capture_suggestions": []}
            except Exception as e:  # noqa: BLE001
                result = {"sql": ref["sql"], "run_ok": False, "sample_rows": [],
                          "row_count": 0, "row_cap": 20, "capture_suggestions": [],
                          "error": str(e)}
            v = judge_sql(result, case)
            mark = "OK  " if v["semantic_ok"] else "FAIL"
            if not v["semantic_ok"]:
                bad += 1
            print(f"{mark} {case['id']}  {v['attribution']}")
            for a in v["asserts"]:
                if not a["ok"]:
                    print(f"       #{a['index']} {a['op']}: {a['detail']}")
    print(f"完成，{bad} 条不达标（不达标 = 断言或参考 SQL 要改）")


if __name__ == "__main__":
    asyncio.run(main_async())
