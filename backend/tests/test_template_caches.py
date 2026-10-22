"""WP11/WP12：表达式编译缓存与 JSON AST 缓存。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from app.template import json_ast, sandbox
from app.template.errors import TemplateRenderError


@pytest.fixture(autouse=True)
def _clear_caches():
    sandbox.clear_expression_cache()
    json_ast.clear_ast_cache()
    yield
    sandbox.clear_expression_cache()
    json_ast.clear_ast_cache()


def test_expression_cache_compiles_once(monkeypatch):
    calls = 0
    original = sandbox._SAFE_ENV.compile_expression

    def counted(expr, **kwargs):
        nonlocal calls
        calls += 1
        return original(expr, **kwargs)

    monkeypatch.setattr(sandbox._SAFE_ENV, "compile_expression", counted)
    for _ in range(100):
        assert sandbox.eval_expression("1 + 2", {}) == 3
    assert calls == 1

    assert sandbox.eval_expression("2 + 3", {}) == 5
    assert calls == 2


def test_expression_cache_does_not_cache_syntax_errors(monkeypatch):
    calls = 0
    original = sandbox._SAFE_ENV.compile_expression

    def counted(expr, **kwargs):
        nonlocal calls
        calls += 1
        return original(expr, **kwargs)

    monkeypatch.setattr(sandbox._SAFE_ENV, "compile_expression", counted)
    for _ in range(2):
        with pytest.raises(TemplateRenderError) as ei:
            sandbox.eval_expression("1 +", {})
        assert ei.value.code == "template_syntax_error"
    assert calls == 2


def test_expression_cache_can_be_disabled(monkeypatch):
    calls = 0
    original = sandbox._SAFE_ENV.compile_expression

    def counted(expr, **kwargs):
        nonlocal calls
        calls += 1
        return original(expr, **kwargs)

    monkeypatch.setattr(sandbox._SAFE_ENV, "compile_expression", counted)
    monkeypatch.setattr(sandbox, "_EXPR_CACHE_SIZE", 0)
    for _ in range(3):
        assert sandbox.eval_expression("1 + 2", {}) == 3
    assert calls == 3


def test_expression_cache_results_match_uncached(monkeypatch):
    cases = [
        ("1 + 2", {}),
        ("name", {"name": "Ada"}),
        ("none", {}),
        ("true", {}),
        ("'a' ~ 'b'", {}),
        ("1 / 2", {}),
    ]
    first = [sandbox.eval_expression(expr, ctx) for expr, ctx in cases]
    second = [sandbox.eval_expression(expr, ctx) for expr, ctx in cases]
    assert first == second


def test_expression_cache_thread_safe():
    def work(_):
        return sandbox.eval_expression("1 + 2", {})

    with ThreadPoolExecutor(max_workers=8) as ex:
        assert list(ex.map(work, range(200))) == [3] * 200


def test_json_ast_cache_hit_and_miss():
    template = '{"a": "${1 + 1}", "b": [1, 2, 3]}'
    assert json_ast.render_json(template, {}) == '{"a": 2, "b": [1, 2, 3]}'
    assert json_ast.render_json(template, {}) == '{"a": 2, "b": [1, 2, 3]}'
    info = json_ast.ast_cache_info()
    assert info["entries"] == 1
    assert info["hits"] == 1
    assert info["misses"] == 1


def test_json_ast_static_output_cache():
    template = '{"a": 1, "b": [1, 2, 3]}'
    first = json_ast.render_json(template, {})
    second = json_ast.render_json(template, {})
    assert first == second == '{"a": 1, "b": [1, 2, 3]}'
    info = json_ast.ast_cache_info()
    assert info["static_entries"] == 1
    assert info["static_hits"] == 1


def test_json_ast_cache_evicts_by_entries(monkeypatch):
    cache = json_ast._JsonAstCache(max_entries=2, max_chars=10000, max_entry_chars=10000)
    monkeypatch.setattr(json_ast, "_AST_CACHE", cache)
    for i in range(3):
        json_ast.render_json('{"i": %d}' % i, {})
    info = json_ast.ast_cache_info()
    assert info["entries"] == 2
    assert info["evictions"] == 1


def test_json_ast_cache_skips_oversized(monkeypatch):
    cache = json_ast._JsonAstCache(max_entries=8, max_chars=10000, max_entry_chars=5)
    monkeypatch.setattr(json_ast, "_AST_CACHE", cache)
    json_ast.render_json('{"a": 1}', {})
    info = json_ast.ast_cache_info()
    assert info["entries"] == 0
    assert info["misses"] == 1


def test_json_ast_cache_results_are_stable_for_directives():
    template = """{
      "$set": {"n": "2"},
      "items": ["${repeat(n)}", {"i": "${index}", "v": "${index + 1}"}],
      "if": {"$if": "n == '2'", "$then": {"ok": true}, "$else": {"ok": false}},
      "switch": {"$switch": [{"$if": "n == '2'", "$then": "two"}, {"$else": "other"}]},
      "raw": {"$raw": {"x": "${1 + 1}"}}
    }"""
    first = json_ast.render_json(template, {})
    second = json_ast.render_json(template, {})
    assert first == second
    assert '"ok": true' in first
    assert '"two"' in first
    assert '"x": "${1 + 1}"' in first


def test_json_ast_cache_thread_safe():
    template = '{"a": 1, "b": "${1 + 1}"}'

    def work(_):
        return json_ast.render_json(template, {})

    with ThreadPoolExecutor(max_workers=8) as ex:
        assert list(ex.map(work, range(200))) == ['{"a": 1, "b": 2}'] * 200
