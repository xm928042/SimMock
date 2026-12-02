"""Exercise the AppError params guard through its file-scanning entry point."""
import json
from pathlib import Path

import pytest

from tests import test_diagnostic_messages_i18n as guard


_RELATIVE_FILE = Path("app/services/ai_assistant/log_diagnosis.py")
_REQUIRED = "接口 {p1} 不存在"
_PLAIN = '头部必须是对象（{"头名": "值"}）'


@pytest.fixture
def check_params(tmp_path, monkeypatch):
    source = tmp_path / _RELATIVE_FILE
    source.parent.mkdir(parents=True)
    catalog = tmp_path / "errors_map.json"
    catalog.write_text(json.dumps({"entries": [
        {"key": "errors.probe.required", "template": _REQUIRED},
        {"key": "errors.probe.plain", "template": _PLAIN},
    ]}), encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard, "_CATALOG_PATH", catalog)

    def check(src):
        source.write_text(src, encoding="utf-8")
        guard.test_app_error_params_match_key_template()

    return check


def _after_separator(src, separator=" "):
    # Python keeps the separator inside the literal. str.splitlines() produces
    # an extra row, so the legacy preprocessor would erase the closing `)`.
    return f'separator = "{separator}"\n{src}\n# Comment after the call.\n'


@pytest.mark.parametrize("separator", [" ", " "], ids=["line-separator", "paragraph-separator"])
def test_params_guard_accepts_complex_valid_source(check_params, separator):
    source = '''raise AppError(
    code,
    f"""Quoted '# )', braces {{}}; value={(1, 'literal ] }')}""",
    key="errors.probe.required",
    params={"p1": ("x#)", ("[", "]"))},
)'''
    check_params(_after_separator(source, separator))


@pytest.mark.parametrize(("arguments", "diagnostic"), [
    (
        '''code, "text says params={}", key="errors.probe.required"''',
        f"errors.probe.required: 模板 {_REQUIRED!r} 要占位符，调用没给 params",
    ),
    (
        '''code, "x", key="errors.probe.plain", params={"p1": 1}''',
        f"errors.probe.plain: 模板 {_PLAIN!r} 没有占位符，却传了 params",
    ),
], ids=["missing-params", "extra-params"])
def test_params_guard_reports_real_mismatch(check_params, arguments, diagnostic):
    with pytest.raises(AssertionError) as failure:
        check_params(_after_separator(f"raise errors.AppError(\n    {arguments},\n)"))
    # Pytest assertion rewriting indents the diagnostic and appends its own details.
    summary, *details = str(failure.value).splitlines()
    assert summary == "key 模板与 params 不配套："
    assert [line.lstrip() for line in details if line.lstrip().startswith("app/")] == [
        f"{_RELATIVE_FILE}: {diagnostic}",
    ]


@pytest.mark.parametrize("decoy", [
    '''msg = "AppError(code, 'x', key='errors.probe.required')"''',
    '''"""AppError(code, "x", key="errors.probe.required")"""''',
    '''# AppError(code, "x", key="errors.probe.plain", params={"p1": 1})''',
], ids=["quoted-text", "docstring", "comment"])
def test_params_guard_ignores_non_call_text(check_params, decoy):
    check_params(f'{decoy}\nraise AppError(code, "valid", key="errors.probe.plain")\n')


def test_params_guard_does_not_hide_invalid_python(check_params):
    with pytest.raises(SyntaxError):
        check_params('raise AppError(, key="errors.probe.required")\n')
