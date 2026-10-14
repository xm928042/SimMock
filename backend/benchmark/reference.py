"""v2 用例与参考模板的加载。

用例目录：backend/benchmark/cases/v2/*.json（每个文件一个 tier）
参考模板：backend/benchmark/cases/v2/_reference/<case_id>.json
  - surface=template → {"template": "..."}
  - surface=sql      → {"sql": "..."}
"""

from __future__ import annotations

import json
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parent
V2_DIR = BENCHMARK_DIR / "cases" / "v2"
REF_DIR = V2_DIR / "_reference"


def load_cases(surface: str | None = None, tiers: list[str] | None = None) -> list[dict]:
    """读全部 v2 用例（不含 _reference 目录）。"""
    cases: list[dict] = []
    if not V2_DIR.exists():
        return cases
    for f in sorted(V2_DIR.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        cases.extend(data.get("cases", []))
    if surface:
        cases = [c for c in cases if c.get("surface") == surface]
    if tiers:
        cases = [c for c in cases if c.get("tier") in tiers]
    return cases


def load_reference(case_id: str) -> dict | None:
    """读参考模板/参考 SQL；不存在返回 None。"""
    path = REF_DIR / f"{case_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
