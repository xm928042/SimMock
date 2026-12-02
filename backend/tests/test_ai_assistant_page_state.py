from app.services.ai_assistant.page_state import (
    parse_page_state, page_state_hints, truncate_generation_hint,
)


def test_example_editor_contract_truncates_and_ignores_unknown():
    parsed = parse_page_state({
        "kind": "example_editor",
        "page_token": "t" * 80,
        "project_id": 1, "api_id": 2, "example_id": 3,
        "response_format": "text",
        "current_body": "x" * 20050,
        "selection": {"text": "y" * 2100, "extra": 1},
        "sample_vars": {"interface": {"a": "v" * 600}, "global": {}, "other": {"z": "1"}},
        "readonly": False, "junk": 1,
    })
    assert parsed.state.kind == "example_editor"
    assert len(parsed.state.page_token) == 64
    assert len(parsed.state.current_body) == 20000
    assert len(parsed.state.selection.text) == 2000
    assert len(parsed.state.sample_vars["interface"]["a"]) == 500
    assert "other" not in parsed.state.sample_vars
    assert parsed.truncated is True


def test_unknown_kind_and_bad_type_return_empty_without_raising():
    assert parse_page_state({"kind": "other", "project_id": 1}).state is None
    assert parse_page_state({"kind": "bank_op", "project_id": "1"}).state is None
    assert parse_page_state(None).state is None


def test_bank_op_hints_keep_only_routing_fields():
    parsed = parse_page_state({
        "kind": "bank_op", "page_token": "p", "project_id": 1,
        "datasource_id": 3, "operation_id": 8, "name": "订单查询",
        "current_sql": "SELECT 1", "readonly": False,
    })
    hints = page_state_hints(parsed.state)
    assert hints == {
        "page_kind": "bank_op", "project_id": 1, "api_id": None,
        "example_id": None, "operation_id": 8, "datasource_id": 3,
        "readonly": False,
    }


def test_generation_hint_truncates_at_4000():
    assert truncate_generation_hint("  ") == (None, False)
    text, cut = truncate_generation_hint("a" * 4001)
    assert cut is True and len(text) == 4000
