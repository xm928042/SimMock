"""接口请求正文格式五列（0047）的 schema 层：形状校验与更新语义。

为什么单开一个文件：这五列的写入路径是 ``exclude_unset=True`` + 盲 ``setattr``
（``routers/bank.py``），任何形状都能被塞进 JSON 列 —— 包括直接调 API 传进来的
脏数据。``_normalize_headers`` 存在的原因就是这类脏数据；不建模的话，执行端每读
一行都要先判十种可能，漏一种就是 500。本文件钉住「脏数据在第一发就被 422 拦下、
零写入」，与 ``test_bank_capture_regex.py`` 对 ``capture_rules`` 是同一条策略
（那边 docstring 原话：「第一发就 422，零写入」）。

本文件只测 schema，不起 app、不碰数据库。

跑法：cd backend && .venv/bin/pytest tests/test_bank_http_body_schema.py -q
"""

import pytest
from pydantic import ValidationError

from app.schemas.bank import (
    HttpFormRow,
    OperationBase,
    OperationPreviewRequest,
    OperationUpdate,
)

FMT = ("none", "urlencoded", "raw", "form_data", "binary")


# ---------------------------------------------------------------------------
# 1) HttpFormRow 的默认值与边界
# ---------------------------------------------------------------------------

def test_row_defaults_are_the_common_case():
    """空 dict 就是一行「启用中的空文本字段」。

    前端新增行时只填 key，其余必须落成安全默认而不是 None —— value=None 会让
    执行端多一条判空分支，type=None 则连「这是文本还是文件」都答不上来。
    """
    r = HttpFormRow.model_validate({})
    assert (r.key, r.value, r.type, r.asset_id, r.enabled) == (
        "", "", "text", None, True)


def test_row_accepts_text_and_file():
    text = HttpFormRow.model_validate({"key": "a", "value": "b"})
    assert (text.type, text.asset_id) == ("text", None)
    f = HttpFormRow.model_validate(
        {"key": "f", "type": "file", "asset_id": 12, "enabled": False})
    assert (f.type, f.asset_id, f.enabled) == ("file", 12, False)


@pytest.mark.parametrize("bad", [
    {"type": "json"},            # 只有 text/file 两种，别的是拼错或误解
    {"type": "FILE"},            # 大小写敏感：Literal 不做归一
    {"type": None},              # None 不是合法取值，默认值只在缺省时生效
    {"asset_id": 0},             # 资源 id 从 1 开始
    {"asset_id": -3},
    {"asset_id": "12"},          # 严格模式：数字字符串也不放过（见下方专项）
    {"asset_id": 12.0},          # 浮点同样拒
    {"asset_id": True},          # ★承重：宽松模式会把 True coerce 成 1，
    {"asset_id": "abc"},         #   于是手改 JSON 写下 true 就静默指向资产 1
    {"asset_id": []},
    {"key": "k" * 129},
    {"value": "v" * 4097},
])
def test_row_rejects_dirty_data(bad):
    """脏行在第一发就被拦下，不进 JSON 列。"""
    with pytest.raises(ValidationError):
        HttpFormRow.model_validate(bad)


def test_asset_id_is_strict_int():
    """asset_id 只认真 int —— 单独钉住，因为这条最容易被「顺手放宽」。

    实测过宽松模式的行为：``True`` → ``1``、``"12"`` → ``12``、``12.0`` → ``12``。
    前两个都是坑：布尔和数字字符串都不是用户在想「这是哪个资源」时会打的东西，
    放过它们等于把 typo 变成一个指向别处资产的静默成功。
    """
    assert HttpFormRow.model_validate({"key": "f", "asset_id": 12}).asset_id == 12
    assert HttpFormRow.model_validate({"key": "f"}).asset_id is None
    for bad in (True, False, "12", 12.0, "0x0c"):
        with pytest.raises(ValidationError):
            HttpFormRow.model_validate({"key": "f", "asset_id": bad})


def test_row_drops_unknown_keys_instead_of_storing_them():
    """多余键被丢掉而不是存下来。

    若把整行原样塞进 JSON 列，执行端就要为「将来某天多出来的键」一直背着兼容
    分支；丢在这里 = 数据库里躺的只有这五个字段。
    """
    r = HttpFormRow.model_validate({"key": "a", "bogus": 1, "value": "b"})
    dumped = r.model_dump()
    assert dumped == {"key": "a", "value": "b", "type": "text",
                      "asset_id": None, "enabled": True}


# ---------------------------------------------------------------------------
# 2) 三个载体都带上了格式字段
# ---------------------------------------------------------------------------

def test_preview_request_carries_format_fields():
    """草稿试运行必须带格式字段。

    漏了它，「在编辑器里配好 form-data 再点试一试」会按 raw 发出去 —— 用户在
    界面上看到的东西和真正发出去的东西不一致，是最难查的一类问题。
    """
    body = OperationPreviewRequest.model_validate({
        "op_type": "http_request",
        "http_url": "https://x",
        "http_body_format": "form_data",
        "http_raw_type": "json",
        "http_urlencoded": [{"key": "a", "value": "b"}],
        "http_form_data": [{"key": "f", "type": "file", "asset_id": 9}],
        "http_body_asset_id": 12,
    })
    assert body.http_body_format == "form_data"
    assert body.http_raw_type == "json"
    assert [r.key for r in body.http_urlencoded] == ["a"]
    assert body.http_form_data[0].asset_id == 9
    assert body.http_body_asset_id == 12


def test_preview_request_format_defaults_to_none():
    """不传 = NULL = 改造前的 raw 形态（存量行的口径）。"""
    body = OperationPreviewRequest.model_validate({"op_type": "http_request"})
    assert body.http_body_format is None
    assert body.http_raw_type is None
    assert body.http_urlencoded is None
    assert body.http_form_data is None
    assert body.http_body_asset_id is None


@pytest.mark.parametrize("fmt", FMT)
def test_every_format_value_is_accepted(fmt):
    body = OperationBase.model_validate({
        "name": "n", "op_type": "http_request", "http_body_format": fmt})
    assert body.http_body_format == fmt


@pytest.mark.parametrize("bad", ["json", "formdata", "multipart", "RAW", ""])
def test_unknown_format_rejected(bad):
    """格式取值是封闭集合。

    开放成自由字符串的后果：执行端要多一条 else 分支决定「不认识的格式怎么发」，
    而那条分支一定是静默按 raw 发 —— 用户配了 form-data 却发出 raw，无人知晓。
    """
    with pytest.raises(ValidationError):
        OperationBase.model_validate({
            "name": "n", "op_type": "http_request", "http_body_format": bad})


@pytest.mark.parametrize("bad", ["JSON", "plain", "html", "text/plain"])
def test_unknown_raw_type_rejected(bad):
    with pytest.raises(ValidationError):
        OperationBase.model_validate({
            "name": "n", "op_type": "http_request", "http_raw_type": bad})


# ---------------------------------------------------------------------------
# 3) 更新语义：缺省=不改，显式 null=清空
# ---------------------------------------------------------------------------

def test_update_absent_field_means_unchanged():
    """缺省的字段不进 model_dump(exclude_unset=True)。

    这条是承重的：更新路径是 `for key, value in data.items(): setattr(op, key,
    value)`，字段一旦出现在 dump 里就会被写进数据库。所以「只想改个名字」
    绝不能让格式字段跟着被清空。
    """
    payload = OperationUpdate.model_validate({"name": "新名字"})
    data = payload.model_dump(exclude_unset=True)
    assert "http_body_format" not in data
    assert "http_form_data" not in data
    assert "http_body_asset_id" not in data
    assert data == {"name": "新名字"}


def test_update_explicit_null_clears():
    """显式传 null = 清空，回落成 raw。

    「用户把格式从 form-data 切回 raw」在 UI 上就是把格式字段置空，若 null 被
    当成「不改」，切格式这件事永远存不进去。
    """
    payload = OperationUpdate.model_validate({
        "http_body_format": None, "http_form_data": None,
        "http_body_asset_id": None, "http_urlencoded": None})
    data = payload.model_dump(exclude_unset=True)
    assert data["http_body_format"] is None
    assert data["http_form_data"] is None
    assert data["http_body_asset_id"] is None
    assert data["http_urlencoded"] is None


def test_update_rejects_dirty_rows_before_touching_db():
    """坏行在 schema 层就 422，不会写进 JSON 列留到执行期炸。"""
    with pytest.raises(ValidationError):
        OperationUpdate.model_validate({
            "http_form_data": [{"key": "f", "type": "nope"}]})
    with pytest.raises(ValidationError):
        OperationUpdate.model_validate({
            "http_urlencoded": ["not-a-dict"]})
