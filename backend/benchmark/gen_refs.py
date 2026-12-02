"""用最强模型批量生成参考模板/SQL 候选，机械校验后落盘。

用法：
  cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface template
  cd backend && .venv/bin/python benchmark/gen_refs.py --provider "GPT-5.5" --surface sql
一次调用一条用例，校验全机械——**不消耗 agent token**。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from benchmark.judge import judge_case, judge_sql  # noqa: E402
from benchmark.providers import build_override, pick_provider  # noqa: E402
from benchmark.reference import REF_DIR, load_cases  # noqa: E402


async def gen_one_template(session, override, case) -> dict | None:
    from app.services.ai_assist import assist

    r = await assist(session=session, project_id=None, intent=case["intent"],
                     mode=case.get("mode", "json"), context=case.get("context"),
                     sample_vars=case.get("sample_vars"), max_attempts=3,
                     override=override)
    if not r.get("render_ok"):
        return None
    tpl = r["template"]
    return {"template": tpl} if judge_case(tpl, case)["semantic_ok"] else None


async def gen_one_sql(session, override, case) -> dict | None:
    from sqlalchemy import select

    from app.models.data_source import DataSource
    from app.services.ai_assist import generate_sql

    ds = (await session.execute(
        select(DataSource).where(DataSource.id == case["datasource_id"]))).scalar_one()
    r = await generate_sql(session=session, datasource=ds, intent=case["intent"],
                           max_attempts=3, override=override)
    if not r.get("run_ok"):
        return None
    return {"sql": r["sql"]} if judge_sql(r, case)["semantic_ok"] else None


async def main_async(args) -> None:
    from app.db import SessionLocal

    cases = load_cases(surface=args.surface,
                       tiers=args.tier.split(",") if args.tier else None)
    REF_DIR.mkdir(parents=True, exist_ok=True)
    ok = fail = skip = 0
    async with SessionLocal() as session:
        rows = await pick_provider(session, args.provider)
        override = build_override(rows[0])
        for case in cases:
            if (REF_DIR / f"{case['id']}.json").exists() and not args.force:
                skip += 1
                continue
            try:
                ref = (await gen_one_template(session, override, case)
                       if args.surface == "template"
                       else await gen_one_sql(session, override, case))
            except Exception as e:  # noqa: BLE001 —— 单条失败不拖垮整批
                print(f"ERR  {case['id']}  {type(e).__name__}: {e}")
                ref = None
            if ref:
                (REF_DIR / f"{case['id']}.json").write_text(
                    json.dumps(ref, ensure_ascii=False, indent=1), encoding="utf-8")
                ok += 1
                print(f"OK   {case['id']}")
            else:
                fail += 1
                print(f"FAIL {case['id']}  ← 需手写参考")
    print(f"生成 {ok} 条，失败 {fail} 条，跳过 {skip} 条（失败的手写）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True)
    ap.add_argument("--surface", choices=["template", "sql"], required=True)
    ap.add_argument("--tier")
    ap.add_argument("--force", action="store_true")
    asyncio.run(main_async(ap.parse_args()))
