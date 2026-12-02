"""ProTeGi / GEPA-lite 反思器：段落消融改不了的散文措辞，交给一次廉价模型调用。

输入 = 失败探针 + 归因直方图 + 当前段落文本；输出 = 修改后的段落文本。
一轮 1 次调用，成本可忽略。

用法（Task 12）：
  cd backend && .venv/bin/python -m benchmark.reflect \
      --section protocol --provider "GLM-5.3-Flash" --out variants/search_1_reflected.json
"""

from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable

REFLECT_SYSTEM = """你是提示词工程师。下面是一段用于让大模型生成 JSON 模板的系统提示词段落，
以及它在评测中失败的样例。请只输出**修改后的段落原文**，不要解释、不要 markdown 围栏。

约束：
- 只做**最小必要修改**，不要重写整段
- 保持原文的 markdown 结构与小节标题
- 不要引入原文没有的新概念或新函数名"""

_FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n(.*?)\n\s*```\s*$", re.S)


def strip_fence(text: str) -> str:
    """剥掉整段包裹的 markdown 代码围栏（模型常加）。"""
    m = _FENCE_RE.match(text or "")
    return m.group(1) if m else (text or "").strip()


def build_reflect_prompt(failures: list[dict], section_text: str) -> str:
    """构造反思提示词：归因直方图 + 失败样例 + 当前段落。"""
    hist: dict[str, int] = {}
    for f in failures:
        key = (f.get("attribution") or "unknown").split(":")[0]
        hist[key] = hist.get(key, 0) + 1
    slim = [{k: f.get(k) for k in ("case_id", "attribution")} for f in failures[:5]]
    return (
        f"## 失败归因直方图\n{json.dumps(hist, ensure_ascii=False)}\n\n"
        f"## 失败样例（最多 5 条）\n{json.dumps(slim, ensure_ascii=False, indent=1)}\n\n"
        f"## 当前段落原文\n{section_text}\n\n"
        "请输出修改后的段落原文。"
    )


async def reflect(failures: list[dict], section_text: str,
                  llm_call: Callable[[str, str], Awaitable[str]]) -> str:
    """一次调用产出改进后的段落。llm_call(system, user) -> 文本。"""
    raw = await llm_call(REFLECT_SYSTEM, build_reflect_prompt(failures, section_text))
    return strip_fence(raw)


async def _main_async(args) -> None:
    import glob
    from pathlib import Path

    from app.db import SessionLocal

    from benchmark.providers import build_override, pick_provider

    failures: list[dict] = []
    for pattern in args.from_results:
        for f in glob.glob(pattern):
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            failures.extend(r for r in data.get("results", []) if not r.get("semantic_ok"))
    print(f"失败样例 {len(failures)} 条")

    from benchmark.variants.sections import render_sections
    parts = render_sections(intent=args.sample_intent, ui_lang="zh", mode="json")
    section_text = parts[args.section]

    async with SessionLocal() as session:
        rows = await pick_provider(session, args.provider)
        override = build_override(rows[0])

    from app.services.ai_assist import _call_llm, AISettings

    settings = AISettings(base_url=override["base_url"], api_key=override["api_key"],
                          model=override["model"], timeout_s=override["timeout_s"],
                          api_format=override["api_format"], source="override")

    async def llm_call(system: str, user: str) -> str:
        return await _call_llm(settings, [{"role": "system", "content": system},
                                          {"role": "user", "content": user}])

    improved = await reflect(failures, section_text, llm_call)
    spec: dict[str, Any] = {"disable": [], "order": None,
                            "_reflect": {args.section: improved}}
    Path(args.out).write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"反思结果已写入 {args.out}（{len(improved)} 字符，原 {len(section_text)} 字符）")


def main() -> None:
    import argparse
    import asyncio
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-results", nargs="+", required=True)
    ap.add_argument("--section", default="protocol")
    ap.add_argument("--provider", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample-intent", default="注册响应，返回 username")
    asyncio.run(_main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
