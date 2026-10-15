"""把基准评测结果写进 AI 历史记录（`mockplat_ai_conversations` / `mockplat_ai_messages`）。

用途：让评测跑过的每一次真实 LLM 调用在**产品 UI 的 AI 历史**里可查——
不是只躺在 results/*.json 里。用户 2026-10-15 要求「看看你是怎么测的」。

口径（与产品真实流程一致）：
- **一个模型 = 一个会话**（kind="template"）。30 条用例如果各建一个会话，
  会把历史列表（`limit 50`）整个淹没，用户自己的会话被冲掉。
- 每条用例 = 一对 user/assistant 消息：
  - user      = 该用例的自然语言需求（就是发给模型的原文）
  - assistant = 生成的模板 + 解释 + 语法备注 + 逐轮产物/错误
  - meta      = 判定结果、归因码、探针明细、token、探针上下文

用法：
  cd backend && .venv/bin/python benchmark/import_to_history.py --project-id 2 --dry-run
  cd backend && .venv/bin/python benchmark/import_to_history.py --project-id 2
  cd backend && .venv/bin/python benchmark/import_to_history.py --project-id 2 --variant hits
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

RESULTS_DIR = Path(__file__).resolve().parent / "results"
CASE_TITLE_MAX = 50

# 同一次写入运行，避免重复导入（imported_* 这个 title 前缀）
TITLE_PREFIX = "[基准] "


def envelope(raw: str) -> tuple[str | None, str, list[str]]:
    """从模型原始回复里取出 (template, explain, syntax_notes)。"""
    b = (raw or "").strip()
    if "<think>" in b:
        b = re.sub(r"<think>.*?</think>", "", b, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)\s*```", b, flags=re.S)
    for cand in [b] + ([fence.group(1)] if fence else []):
        try:
            obj = json.loads(cand)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict) and isinstance(obj.get("template"), str):
            notes = obj.get("syntax_notes")
            return (obj["template"], str(obj.get("explain") or ""),
                    [str(n) for n in notes if isinstance(n, (str, int, float))][:8]
                    if isinstance(notes, list) else [])
    return None, "", []


def build_thinking_nodes(result: dict) -> list[dict]:
    """逐轮产物与错误（产品里「思考过程」折叠栏的数据）。"""
    nodes = []
    for r in result.get("rounds") or []:
        nodes.append({
            "attempt": r.get("attempt"),
            "error": r.get("error"),
            "content": (r.get("output") or "")[:8000],
            "reasoning": (r.get("reasoning") or "")[:4000],
            "usage": r.get("usage"),
        })
    return nodes


def title_for(cfg: str, model: str, stage: str, variant: str, ma: int, temp) -> str:
    return (f"{TITLE_PREFIX}{cfg} | {variant} | att{ma} | "
            f"temp{temp} | {stage}")[:200]


async def import_file(session, path: Path, project_id: int, force: bool, dry: bool) -> str:
    from app.models.ai_conversation import AIConversation, AIMessage

    payload = json.loads(path.read_text(encoding="utf-8"))
    results = payload.get("results") or []
    if not results:
        return f"SKIP {path.name}（无结果）"
    # 跑了一半的残缺结果不导入（会误导「模型只测了 4 条」）
    if not force and len(results) < 30 and payload.get("stage") == "full":
        return f"SKIP {path.name}（残缺：只有 {len(results)}/30 条）"
    cfg = payload.get("config") or path.stem
    model = payload.get("model")
    title = title_for(cfg, model, payload.get("stage", ""), payload.get("variant", "baseline"),
                      payload.get("max_attempts", 1), payload.get("temperature"))

    existing = (await session.execute(
        __import__("sqlalchemy").select(AIConversation).where(
            AIConversation.project_id == project_id,
            AIConversation.title == title,
        )
    )).scalar_one_or_none()
    if existing and not force:
        return f"SKIP {path.name}（会话已存在 id={existing.id}）"

    if dry:
        return f"DRY  {path.name} → 将建会话「{title}」+ {len(results)} 对消息"

    conv = AIConversation(project_id=project_id, kind="template", title=title)
    session.add(conv)
    await session.flush()

    now = datetime.now(timezone.utc)
    written = 0
    for r in results:
        rounds = r.get("rounds") or []
        raw = rounds[-1].get("output", "") if rounds else ""
        tpl, explain, notes = envelope(raw)
        nodes = build_thinking_nodes(r)
        sample = None
        probes = r.get("probes") or []
        if probes:
            sample = {"probes": [{"name": p.get("name"),
                                  "asserts": p.get("asserts")} for p in probes],
                      "attribution": r.get("attribution")}
        meta = {
            "benchmark": True,
            "case_id": r.get("case_id"),
            "tier": r.get("tier"),
            "semantic_ok": r.get("semantic_ok"),
            "first_pass": r.get("first_pass"),
            "attempts": r.get("attempts"),
            "attribution": r.get("attribution"),
            "render_ok": r.get("render_ok"),
            "model": model,
            "variant": payload.get("variant"),
            "temperature": payload.get("temperature"),
            "token_in": r.get("token_in"),
            "token_out": r.get("token_out"),
            "cached_tokens": r.get("cached_tokens"),
            "effective_input": r.get("effective_input"),
            "probe_contexts": _probe_contexts(r.get("case_id")),
        }
        session.add(AIMessage(conversation_id=conv.id, role="user",
                              content=_intent_of(r.get("case_id"))[:8000]))
        session.add(AIMessage(
            conversation_id=conv.id, role="assistant",
            content=json.dumps({"template": tpl or "", "explain": explain,
                                "syntax_notes": notes, "render_ok": r.get("render_ok"),
                                "thinking_nodes": nodes}, ensure_ascii=False),
            meta=meta,
        ))
        written += 1
    conv.updated_at = now
    await session.commit()
    return f"OK   {path.name} → 会话 id={conv.id}「{title}」+ {written} 对消息"


_CASES: dict[str, dict] = {}


def _case(case_id: str | None) -> dict | None:
    if not case_id:
        return None
    if not _CASES:
        from benchmark.reference import load_cases

        for c in load_cases():
            _CASES[c["id"]] = c
    return _CASES.get(case_id)


def _intent_of(case_id: str | None) -> str:
    """用例的自然语言需求（就是当时发给模型的原文）。"""
    c = _case(case_id)
    return (c or {}).get("intent") or f"[用例 {case_id}]"


def _probe_contexts(case_id: str | None) -> list[dict]:
    """该用例的探针请求上下文（用户想知道「当时发的是什么请求」）。"""
    c = _case(case_id)
    if not c:
        return []
    return [{"name": p.get("name"), "context": p.get("context"),
             "sample_vars": p.get("sample_vars")} for p in c.get("probes") or []]


async def main_async(args) -> None:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.ai_conversation import AIConversation

    pattern = f"*{args.glob}*.json" if args.glob else "*.json"
    files = sorted(RESULTS_DIR.glob(pattern))
    files = [f for f in files if f.name not in (".cache.json",)]
    if args.variant:
        files = [f for f in files if f"__{args.variant}__" in f.name]
    if not files:
        print(f"没有匹配的结果文件：{RESULTS_DIR / pattern}")
        return

    async with SessionLocal() as session:
        if args.clean:
            rows = (await session.execute(
                select(AIConversation).where(
                    AIConversation.project_id == args.project_id,
                    AIConversation.title.like(f"{TITLE_PREFIX}%"),
                )
            )).scalars().all()
            if args.dry_run:
                print(f"DRY  将删除 {len(rows)} 个基准会话")
            else:
                for r in rows:
                    await session.delete(r)
                await session.commit()
                print(f"已删除 {len(rows)} 个基准会话")

        for f in files:
            msg = await import_file(session, f, args.project_id, args.force, args.dry_run)
            print(msg)

    if not args.dry_run:
        async with SessionLocal() as session:
            n = (await session.execute(
                select(AIConversation).where(
                    AIConversation.project_id == args.project_id,
                    AIConversation.title.like(f"{TITLE_PREFIX}%"),
                )
            )).scalars().all()
            print(f"\n项目 {args.project_id} 下现有基准会话 {len(n)} 个")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--glob", help="结果文件名过滤子串，如 baseline")
    ap.add_argument("--variant", help="只导入指定变体，如 baseline / hits")
    ap.add_argument("--force", action="store_true", help="已存在则重建")
    ap.add_argument("--clean", action="store_true", help="先删掉已有的基准会话")
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
