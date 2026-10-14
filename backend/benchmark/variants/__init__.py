"""提示词变体加载。

变体有两种形态：
1. Python 变体：本目录下 `<name>.py`，导出
   `build_system_prompt(intent="", knowledge_text="", ui_lang="zh", mode="json") -> str`
2. JSON 变体（声明式，推荐）：`<name>.json`，形如
   `{"order": [...], "disable": [...], "compact_fn_catalog": "names"|"hits"}`
   —— 声明式变体可以被**机械生成**（零 LLM），这是机械搜索的基础。
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

_VARIANTS_DIR = Path(__file__).resolve().parent


def load_variant(name: str):
    """加载 Python 变体，返回其 build_system_prompt。"""
    try:
        mod = importlib.import_module(f"benchmark.variants.{name}")
    except ModuleNotFoundError as e:
        raise ValueError(f"没有名为 {name!r} 的提示词变体") from e
    fn = getattr(mod, "build_system_prompt", None)
    if not callable(fn):
        raise ValueError(f"变体 {name!r} 未导出 build_system_prompt")
    return fn


def load_json_variant(name: str) -> dict | None:
    """读声明式变体 `<name>.json`；不存在返回 None。"""
    path = _VARIANTS_DIR / f"{name}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
