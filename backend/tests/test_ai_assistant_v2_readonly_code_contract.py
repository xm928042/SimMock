"""Task 7 Ruling 14: frontend/backend step-form control contract.

Pure logic + AST/text double read; no DB, so it runs with --noconftest.
The backend is the only producer of step.form fields. If a control exists on
only one side, the form branch is either unreachable or an unhandled value.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from app.services.ai_assistant.v2.tool_forms import build_step_form

ROOT = Path(__file__).resolve().parents[2]
TOOL_FORMS_PATH = ROOT / "backend/app/services/ai_assistant/v2/tool_forms.py"
FRONTEND_API_PATH = ROOT / "frontend/src/api/aiAssistantV2.ts"
FORM_COMPONENT_PATH = ROOT / "frontend/src/components/assistant/StepInputForm.vue"


def _backend_controls() -> set[str]:
    """Read the real Control Literal with Python AST (not a regex over text)."""
    tree = ast.parse(TOOL_FORMS_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "Control"
            for target in node.targets
        ):
            literal = node.value
            assert isinstance(literal, ast.Subscript)
            elts = literal.slice.elts  # type: ignore[union-attr]
            return {
                elt.value for elt in elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
    raise AssertionError("Control = Literal[...] not found in tool_forms.py")


def _union_controls() -> set[str]:
    api = FRONTEND_API_PATH.read_text(encoding="utf-8")
    block = re.search(r"interface V2FormField\s*\{([\s\S]*?)\n\}", api)
    assert block, "V2FormField interface not found"
    line = re.search(r"^\s*control:\s*([^\n]+)", block.group(1), re.M)
    assert line, "V2FormField.control union not found"
    return set(re.findall(r"'([a-z_]+)'", line.group(1)))


def _component_controls() -> set[str]:
    component = FORM_COMPONENT_PATH.read_text(encoding="utf-8")
    return set(re.findall(r"field\.control === '([a-z_]+)'", component))


def test_bank_sql_text_is_produced_as_readonly_code():
    """1) Real build_step_form: bank_operation.create sql_text is reachable."""
    form = build_step_form("bank_operation.create", {"sql_text": "SELECT 1"})
    assert form is not None
    sql = next(field for field in form["fields"] if field["name"] == "sql_text")
    assert sql["control"] == "readonly_code"


def test_frontend_union_equals_backend_control_literal():
    """2) Both sides are parsed; equality catches either one drifting alone."""
    backend = _backend_controls()
    frontend = _union_controls()
    assert backend, "backend Control Literal parsed as empty"
    assert frontend, "frontend control union parsed as empty"
    assert frontend == backend, f"frontend-only={frontend - backend}, backend-only={backend - frontend}"


def test_step_input_form_covers_every_backend_control():
    """3) Real v-else-if branch per backend control; API union is cross-checked too."""
    branch_controls = _component_controls()
    missing = _backend_controls() - branch_controls
    assert not missing, f"StepInputForm missing branches: {sorted(missing)}"


def test_readonly_code_and_editable_code_are_distinct():
    """4) SQL is readonly; response_body/capture_rules stay editable."""
    bank = build_step_form("bank_operation.update", {"sql_text": "SELECT 1"})
    example = build_step_form("api_example.create", {"response_body": '{"ok":true}'})
    assert bank is not None and example is not None
    sql = next(field for field in bank["fields"] if field["name"] == "sql_text")
    body = next(field for field in example["fields"] if field["name"] == "response_body")
    rules = next(field for field in bank["fields"] if field["name"] == "capture_rules")
    assert sql["control"] == "readonly_code"
    assert body["control"] == "code"
    assert rules["control"] == "code"


def test_no_second_control_alias():
    """Ruling 14: only readonly_code was added; no collapsible_code alias."""
    backend = _backend_controls()
    frontend = _union_controls()
    assert "readonly_code" in backend and "readonly_code" in frontend
    assert "collapsible_code" not in backend | frontend
    assert "collapsible_code" not in _component_controls()
