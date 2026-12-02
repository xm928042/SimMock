"""token 用量：按用户 AI 配置的 max_tokens 判定 + 所有 LLM 调用点必须记账。"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.ai_usage import budget_status, effective_max_tokens

APP = Path(__file__).resolve().parents[1] / "app"

#: 尚未入账的既有调用点（文件, 函数）——只允许减少，不允许新增。
ALLOWLIST: dict[tuple[str, str], str] = {}


@pytest.mark.parametrize(
    ("completion", "limit", "expected"),
    [
        (500, None, "unlimited"),
        (500, 0, "unlimited"),
        (100, 1000, "ok"),
        (899, 1000, "ok"),
        (900, 1000, "near_limit"),
        (1000, 1000, "at_limit"),
        (1200, 1000, "at_limit"),
    ],
)
def test_budget_status_uses_user_max_tokens(completion, limit, expected):
    assert budget_status(completion, limit) == expected


def test_effective_max_tokens_prefers_call_level_then_config():
    cfg = SimpleNamespace(max_tokens=4000)
    assert effective_max_tokens(SimpleNamespace(max_tokens=2000), cfg) == 2000
    assert effective_max_tokens(SimpleNamespace(max_tokens=None), cfg) == 4000
    assert effective_max_tokens(SimpleNamespace(), None) is None


def _llm_callsites_without_usage() -> list[tuple[str, str]]:
    missing: list[tuple[str, str]] = []
    for path in APP.rglob("*.py"):
        rel = str(path.relative_to(APP))
        if rel == "services/ai_assist.py":
            continue  # _call_llm 定义处；生成链路在 runner 记账
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
            names = {getattr(c.func, "id", getattr(c.func, "attr", "")) for c in calls}
            if "_call_llm" not in names:
                continue
            has_usage = any(
                getattr(c.func, "id", getattr(c.func, "attr", "")) == "record_usage"
                and any(k.arg == "purpose" for k in c.keywords)
                for c in calls
            )
            if not has_usage and (rel, fn.name) not in ALLOWLIST:
                missing.append((rel, fn.name))
    return missing


def test_every_llm_callsite_records_usage_with_purpose():
    assert _llm_callsites_without_usage() == []


def test_replan_does_not_call_main_session_get_between_commit_and_relock():
    """F2 回归：run_replan 记账走 ai_config_id 旁路，不得在主 session 上 session.get。"""
    replan_src = (APP / "services" / "ai_assistant" / "v2" / "replan.py").read_text(
        encoding="utf-8",
    )
    tree = ast.parse(replan_src)
    run_replan_fn = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_replan"
    )
    for node in ast.walk(run_replan_fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "session"
                and node.func.attr == "get"
            ):
                raise AssertionError("run_replan 不得在主 session 上调用 session.get")
