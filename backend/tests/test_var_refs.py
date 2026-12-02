import pytest

from app.errors import AppError, ErrorCode
from app.services import var_refs as var_refs_module
from app.services.var_refs import (
    scan_refs_ex, render_refs, resolve_ref_values, validate_ref, has_interface_ref,
    render_json_leaves,
)

VARS = {"global": {"n": 1, "b": True, "nul": None, "obj": {"a": "x"}},
        "interface": {"tok": "T"}}

def test_render_whole_and_embedded_multi_refs():
    out = render_refs("${vars.global.obj.a}-${vars.interface.tok}", VARS)
    assert out.ok and out.text == "x-T"

def test_stringify_matches_engine_to_string():
    assert render_refs("${vars.global.nul}", VARS).text == "null"
    assert render_refs("${vars.global.b}", VARS).text == "true"
    assert render_refs("${vars.global.obj}", VARS).text == '{"a": "x"}'

def test_missing_and_bad_expr_are_distinct():
    out = render_refs("${vars.global.nope}/${request.query.id}", VARS)
    assert not out.ok
    assert out.missing == ["vars.global.nope"]
    assert out.bad_expr == ["request.query.id"]

def test_escaped_placeholder_outputs_literal():
    out = render_refs("$${vars.global.n}", VARS)
    assert out.ok and out.text == "${vars.global.n}"
    assert scan_refs_ex("$${vars.global.n}")[0] == []

def test_resolve_ref_values_keeps_native_types():
    pairs, missing, bad, truncated = resolve_ref_values("${vars.global.n}-${vars.global.nul}", VARS)
    assert [v for _, v in pairs] == [1, None]
    assert not missing and not bad and not truncated

def test_validate_ref_only_accepts_two_namespaces():
    assert validate_ref("vars.global.a.b") == ("global", "a.b")
    assert validate_ref("vars.globals.a") is None
    assert validate_ref("vars.interface.") is None
    assert has_interface_ref("x ${vars.interface.tok}") is True


def test_render_json_leaves_recurses_and_preserves_non_strings():
    value = {"a": "${vars.global.n}", "b": [1, {"c": "x-${vars.interface.tok}"}],
             "d": None, "e": True}
    assert render_json_leaves(value, VARS) == {
        "a": "1", "b": [1, {"c": "x-T"}], "d": None, "e": True,
    }


def test_render_json_leaves_raises_apperror_with_key_and_params():
    with pytest.raises(AppError) as exc:
        render_json_leaves({"a": "${vars.global.nope}"}, VARS)
    err = exc.value
    assert err.code == "bad_request"
    assert err.code_enum == ErrorCode.BAD_REQUEST
    assert err.key == "errors.varRefs.undefined"
    assert err.params == {"p1": "vars.global.nope"}
    assert err.message == "变量引用无法解析：vars.global.nope"

    with pytest.raises(AppError) as exc2:
        render_json_leaves("${request.query.id}", VARS)
    assert exc2.value.params == {"p1": "request.query.id"}
    assert exc2.value.message == "变量引用无法解析：request.query.id"


def test_render_json_leaves_truncated_uses_ellipsis(monkeypatch):
    monkeypatch.setattr(var_refs_module, "scan_placeholders_ex", lambda text: ([], True))
    with pytest.raises(AppError) as exc:
        render_json_leaves("x ${vars.global.n}", VARS)
    assert exc.value.params == {"p1": "…"}
    assert exc.value.message == "变量引用无法解析：…"


def test_render_refs_failure_never_returns_partial_text():
    out = render_refs("ok-${vars.global.nope}", VARS)
    assert out.ok is False
    assert out.text is None


def test_escaped_and_real_refs_adjacent():
    out = render_refs("$${vars.global.n}|${vars.global.n}", VARS)
    assert out.ok and out.text == "${vars.global.n}|1"
