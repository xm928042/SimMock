"""The planning-only exemption must not exempt execution authorization."""
import ast
import importlib.util
from pathlib import Path
import sys

import pytest


_SPEC = importlib.util.spec_from_file_location(
    "_followup_auth_guard_contract", Path(__file__).with_name("test_auth_lock_guard.py"),
)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = guard
_SPEC.loader.exec_module(guard)


PATH = "services/ai_assistant/v2/followup_targets.py"
KEY = (PATH, "build_followup_targets")
CALL = "return await can_write_project(s, p, u)"


def test_followup_preflight_declaration_is_exact_and_revocable(monkeypatch):
    reason = guard.ALLOWLIST.get(KEY, "")
    assert "只读" in reason and "执行" in reason
    source = f"async def build_followup_targets(s, p, u):\n    {CALL}\n"
    assert guard.violations(PATH, source) == []
    monkeypatch.delitem(guard.ALLOWLIST, KEY)
    assert guard.violations(PATH, source), "removing the declaration must fail"


def test_followup_declaration_does_not_cover_other_callsites():
    cases = [
        (PATH, f"async def execute_followup(s, p, u):\n    {CALL}\n"),
        ("services/ai_assistant/v2/tools.py",
         f"async def build_followup_targets(s, p, u):\n    {CALL}\n"),
        (PATH, "class Executor:\n"
         f"    async def build_followup_targets(s, p, u):\n        {CALL}\n"),
        (PATH, "async def outer():\n"
         f"    async def build_followup_targets(s, p, u):\n        {CALL}\n"),
    ]
    for path, source in cases:
        assert guard.violations(path, source), (path, source)


@pytest.mark.parametrize(("source", "scope"), [
    ("@can_write_project(s, p, u)\n"
     "async def build_followup_targets(s, p, u):\n    pass\n", "<module>"),
    ("async def build_followup_targets(s, p, u=can_write_project(s, p, u)):\n"
     "    pass\n", "<module>"),
    ("async def build_followup_targets(s, p, *, u=can_write_project(s, p, u)):\n"
     "    pass\n", "<module>"),
    ("async def build_followup_targets(s, p, u: can_write_project(s, p, u)):\n"
     "    pass\n", "<module>"),
    ("async def build_followup_targets(s, p, u) -> can_write_project(s, p, u):\n"
     "    pass\n", "<module>"),
    ("async def build_followup_targets(s, p, u):\n"
     "    callback = lambda: can_write_project(s, p, u)\n"
     "    return callback\n", "build_followup_targets.<lambda>"),
], ids=["decorator", "default", "keyword-default", "argument-annotation",
        "return-annotation", "lambda-body"])
def test_readonly_declaration_does_not_cover_other_evaluation_scopes(source, scope):
    diagnostics = guard.violations(PATH, source)
    assert len(diagnostics) == 1, diagnostics
    assert f" {scope}: can_write_project 缺 current=" in diagnostics[0]


@pytest.mark.parametrize("keyword", ["", ", current=False"], ids=["default", "false"])
def test_readonly_body_keeps_ordinary_read_semantics(keyword):
    # deps._can_write defaults to False: both spellings are the same read-only preflight.
    source = ("async def build_followup_targets(s, p, u):\n"
              f"    return await can_write_project(s, p, u{keyword})\n")
    assert guard.violations(PATH, source) == []


def test_execution_authorization_keeps_its_current_read_fence():
    source = (guard.APP_DIR / "routers" / "ai_assistant.py").read_text()
    module = ast.parse(source)
    route = next(node for node in module.body if isinstance(
        node, ast.AsyncFunctionDef) and node.name == "run_v2_task_step")
    authorize = next(node for node in ast.walk(route) if isinstance(
        node, ast.AsyncFunctionDef) and node.name == "authorize_step")

    def member_calls(tree):
        return [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "can_write_project"]

    calls = member_calls(authorize)
    assert len(calls) == 1
    current = guard._keyword(calls[0], "current")
    assert isinstance(current, ast.Name) and current.id == "locked"
    assert isinstance(calls[0].args[2], ast.Name)
    assert calls[0].args[2].id == "auth_user"
    locks = [node for node in ast.walk(authorize) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id in {
                 "lock_project_exclusive", "lock_project_shared",
             }]
    refresh = [node for node in ast.walk(authorize) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Name)
               and node.func.id == "refresh_actor_current"]
    assert {node.func.id for node in locks} == {
        "lock_project_exclusive", "lock_project_shared",
    }
    assert len(refresh) == 1
    assert all(node.lineno < refresh[0].lineno < calls[0].lineno for node in locks)

    # Static order anchors complement, not replace, runtime concurrency tests.
    # Mutate an AST copy, not the application: a false execution fence stays bad.
    broken = ast.parse(ast.unparse(authorize))
    keyword = next(kw for kw in member_calls(broken)[0].keywords
                   if kw.arg == "current")
    keyword.value = ast.Constant(value=False)
    diagnostics = guard.violations("routers/ai_assistant.py", ast.unparse(broken))
    assert len(diagnostics) == 1, diagnostics
    assert diagnostics[0].startswith("routers/ai_assistant.py:")
    assert " authorize_step: can_write_project 缺 current=" in diagnostics[0]
