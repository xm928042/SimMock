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
#: 基准判定用的 faker locale。**必须显式钉住**，不能靠 DEFAULT_LOCALE 的隐式默认：
#: 4 条用例的断言硬依赖中文姓名/手机号形态（intent 也写的是「随机中文姓名」），
#: 而生产用的是 `project.faker_locale`。隐式默认一旦被上游改掉，判定会静默漂移
#: （2026-10-15 审计 B3：实测 4/30 ≈ 11% 的偏乐观，用例文件里此前零处声明该前提）。
BENCH_FAKER_LOCALE = "zh_CN"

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
