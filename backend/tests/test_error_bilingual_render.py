"""I2：``errors.ai.fieldRequired`` 的英文渲染不得夹中文/残留占位符。

I2 之前 en 模板是 ``{p1} cannot be empty``，而后端只下发中文 label（p1），
英文界面就会显示「name cannot be empty」之外的混合语言，例如
「服务地址 cannot be empty」。修复口径：构造点同时下发 ``p1``（中文）与
``p1_en``（英文），en 模板只引用 ``p1_en``。

本文件直接调用真实构造点 + 读 errors_map.json 的 en 模板渲染，
不靠静态文本断言；另加两条映射完整性守卫（缺英文/漏键）。
"""
from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

from app.errors import AppError
from app.routers.ai_providers import _SYSTEM_UPDATE_REQUIRED
from app.routers.users import _PERSONAL_UPDATE_REQUIRED
from app.services.ai_assist import validate_ai_base_url
from app.services.ai_assistant.v2.clarification_forms import (
    FIELD_LABELS_CN,
    FIELD_LABELS_EN,
    dependency_labels,
)
from app.utils.update_guard import reject_explicit_nulls

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERRORS_MAP = ROOT / "scripts" / "i18n" / "errors_map.json"
CJK_RE = re.compile(r"[一-鿿]")


def _en_template(key: str) -> str:
    entries = json.loads(ERRORS_MAP.read_text(encoding="utf-8"))["entries"]
    return next(entry["en"] for entry in entries if entry["key"] == key)


def _render_en(key: str, params: dict) -> str:
    return _en_template(key).format(**params)


def _assert_clean_en(rendered: str) -> None:
    assert not CJK_RE.search(rendered), f"英文模板渲染出中文: {rendered}"
    assert "{" not in rendered and "}" not in rendered, (
        f"英文模板残留未消费占位符: {rendered}")


def test_explicit_null_field_renders_english_label_only():
    with pytest.raises(AppError) as excinfo:
        reject_explicit_nulls(
            {"base_url": None}, {"base_url": ("服务地址", "service address")})
    error = excinfo.value
    assert error.key == "errors.ai.fieldRequired"
    assert error.params["p1"] == "服务地址"
    assert error.params["p1_en"] == "service address"
    rendered = _render_en(error.key, error.params)
    assert "service address cannot be empty" in rendered
    _assert_clean_en(rendered)


def test_base_url_validation_renders_english_label_only():
    with pytest.raises(AppError) as excinfo:
        validate_ai_base_url("", "个人 AI 服务地址", "personal AI endpoint address")
    error = excinfo.value
    assert error.key == "errors.ai.fieldRequired"
    assert error.params["p1_en"] == "personal AI endpoint address"
    rendered = _render_en(error.key, error.params)
    assert "personal AI endpoint address cannot be empty" in rendered
    _assert_clean_en(rendered)


def test_missing_english_label_falls_back_to_explicit_field():
    """没有英文映射时落成 "field"，不得把中文 label 塞进英文模板。"""
    with pytest.raises(AppError) as excinfo:
        validate_ai_base_url("", "某个未映射字段")
    error = excinfo.value
    assert error.params["p1_en"] == "field"
    rendered = _render_en(error.key, error.params)
    assert "field cannot be empty" in rendered
    _assert_clean_en(rendered)


@pytest.mark.parametrize("fields", [
    _PERSONAL_UPDATE_REQUIRED,
    _SYSTEM_UPDATE_REQUIRED,
])
def test_update_required_maps_have_english_labels(fields):
    for key, labels in fields.items():
        assert isinstance(labels, tuple) and len(labels) == 2, key
        label_cn, label_en = labels
        assert label_cn and label_en, key
        assert not CJK_RE.search(label_en), f"{key} 的英文标签夹中文: {label_en}"


# ---------------------------------------------------------------------------
# I1：clarificationDependencyMissing 的双语字段标签
# ---------------------------------------------------------------------------


def test_clarification_labels_en_cover_all_cn_keys():
    assert set(FIELD_LABELS_EN) == set(FIELD_LABELS_CN)
    for key, label_en in FIELD_LABELS_EN.items():
        assert label_en.strip(), key
        assert not CJK_RE.search(label_en), f"{key} 英文标签夹中文: {label_en}"


def test_clarification_dependency_renders_english_only():
    labels = dependency_labels("project_id", "api_id")
    params = {
        "p1": labels.blocked_cn,
        "p2": labels.field_cn,
        "p1_en": labels.blocked_en,
        "p2_en": labels.field_en,
    }
    rendered = _render_en("errors.ai.clarificationDependencyMissing", params)
    assert rendered == "Fill in project before API"
    _assert_clean_en(rendered)


def test_clarification_missing_english_label_falls_back_to_field():
    labels = dependency_labels("unknown", "api_id")
    assert labels.blocked_en == "field"
    params = {
        "p1": labels.blocked_cn,
        "p2": labels.field_cn,
        "p1_en": labels.blocked_en,
        "p2_en": labels.field_en,
    }
    rendered = _render_en("errors.ai.clarificationDependencyMissing", params)
    assert "field" in rendered
    _assert_clean_en(rendered)


def test_clarification_raise_site_sends_bilingual_params():
    """钉住 raise 点本身：参数键、取值来源与 helper 调用缺一不可。

    只查“文件里出现过 p1_en”会漏两种等价缺陷：键还在但值换成中文标签、
    或 EN 推导被删掉只留键。这里要求：
    - 唯一一条 ``raise AppError(...)``（不是别的调用）；
    - params 恰为 p1/p2/p1_en/p2_en；
    - 四个值分别来自 ``labels.blocked_cn/field_cn/blocked_en/field_en``；
    - 同一函数里确实有 ``labels = dependency_labels(...)``。
    """
    source_path = ROOT / "app" / "routers" / "ai_assistant.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    key = "errors.ai.clarificationDependencyMissing"
    found: list[dict[str, ast.expr]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
            continue
        call = node.exc
        if not (isinstance(call.func, ast.Name) and call.func.id == "AppError"):
            continue
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
        key_node = kwargs.get("key")
        if not (
            isinstance(key_node, ast.Constant) and key_node.value == key
        ):
            continue
        params = kwargs.get("params")
        assert isinstance(params, ast.Dict), "params 必须是字面量字典"
        items = {
            item_key.value: item_value
            for item_key, item_value in zip(params.keys, params.values)
            if isinstance(item_key, ast.Constant)
            and isinstance(item_key.value, str)
        }
        found.append(items)

    assert len(found) == 1, f"raise AppError 构造点数量异常: {len(found)}"
    items = found[0]
    assert set(items) == {"p1", "p2", "p1_en", "p2_en"}, items.keys()

    def _label_attr(expr: ast.expr) -> str:
        assert isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
        assert expr.func.id == "str", ast.dump(expr)
        inner = expr.args[0]
        assert isinstance(inner, ast.Attribute), ast.dump(expr)
        assert isinstance(inner.value, ast.Name) and inner.value.id == "labels"
        return inner.attr

    assert _label_attr(items["p1"]) == "blocked_cn"
    assert _label_attr(items["p2"]) == "field_cn"
    assert _label_attr(items["p1_en"]) == "blocked_en"
    assert _label_attr(items["p2_en"]) == "field_en"

    assigned = any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "labels"
            for target in node.targets
        )
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "dependency_labels"
        for node in ast.walk(tree)
    )
    assert assigned, "raise 前的 labels 必须由 dependency_labels(...) 生成"



# ---------------------------------------------------------------------------
# H4：删用户的两条新 CONFLICT 键（并发复核 / 项目并集超限）必须双语
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key,expected", [
    ("errors.user.deleteScopeChanged", "kept changing during deletion"),
    ("errors.user.deleteTooManyProjects", "more than 200 projects"),
])
def test_user_delete_errors_render_english_only(key, expected):
    rendered = _render_en(key, {})
    assert expected in rendered
    _assert_clean_en(rendered)


def test_user_delete_error_keys_exist_at_raise_sites():
    """两个键必须真的挂在 users.py 的 raise 上（防止只补映射、接线已改名）。"""
    source = (ROOT / "app" / "routers" / "users.py").read_text(encoding="utf-8")
    for key in (
        "errors.user.deleteScopeChanged",
        "errors.user.deleteTooManyProjects",
    ):
        assert f'key="{key}"' in source, key


# ---------------------------------------------------------------------------
# 审计 D P3：fieldHasControlChars / fieldMalformedUrl / fieldNotHttpUrl /
# fieldHasCredentials 四族英文标签
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value,key,expected", [
    ("http://example.com\x01", "errors.ai.fieldHasControlChars",
     "personal AI endpoint address cannot contain control characters"),
    ("http://[::1", "errors.ai.fieldMalformedUrl",
     "Invalid format for personal AI endpoint address: ValueError"),
    ("ftp://example.com", "errors.ai.fieldNotHttpUrl",
     "personal AI endpoint address must be an http(s) URL"),
    ("http://u:p@example.com", "errors.ai.fieldHasCredentials",
     "personal AI endpoint address cannot contain a username or password"),
])
def test_base_url_field_errors_render_english_label(value, key, expected):
    with pytest.raises(AppError) as excinfo:
        validate_ai_base_url(
            value, "个人 AI 服务地址", "personal AI endpoint address")
    error = excinfo.value
    assert error.key == key
    assert error.params["p1_en"] == "personal AI endpoint address"
    rendered = _render_en(key, error.params)
    assert expected in rendered
    _assert_clean_en(rendered)


def test_base_url_field_errors_fall_back_to_field_without_english_map():
    with pytest.raises(AppError) as excinfo:
        validate_ai_base_url("ftp://example.com", "某个未映射字段")
    error = excinfo.value
    assert error.key == "errors.ai.fieldNotHttpUrl"
    assert error.params["p1_en"] == "field"
    rendered = _render_en(error.key, error.params)
    assert "field must be an http(s) URL" in rendered
    _assert_clean_en(rendered)
