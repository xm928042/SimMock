"""从历史评测结果收割参考模板（一次性脚本，零 LLM 调用）。

用法：cd backend && .venv/bin/python benchmark/harvest_refs.py
产出：cases/v2/_reference/<case_id>.json
"""

from __future__ import annotations

import json
import re
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parent
SRC = BENCHMARK_DIR / "results" / "production_mt4000_enhanced__full.json"
OUT = BENCHMARK_DIR / "cases" / "v2" / "_reference"


def envelope(raw: str) -> str | None:
    """从模型原始回复里取出 template 字符串。"""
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
            return obj["template"]
    return None


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    data = json.loads(SRC.read_text(encoding="utf-8"))
    written = 0
    for r in data["results"]:
        if not r.get("render_ok"):
            print(f"跳过（渲染失败，需手写参考模板）：{r['case_id']}")
            continue
        rounds = r.get("rounds") or []
        tpl = envelope(rounds[-1]["output"]) if rounds else None
        if tpl is None:
            print(f"跳过（解析不出模板）：{r['case_id']}")
            continue
        (OUT / f"{r['case_id']}.json").write_text(
            json.dumps({"template": tpl}, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        written += 1
    print(f"已收割 {written} 份参考模板到 {OUT}")


if __name__ == "__main__":
    main()
