"""multipart 真跑解析 + form_data 预判正文（2026-11-13 round2 P1-4 纯逻辑守卫）。

不碰 DB：`_parse_multipart` / `_parse_body` / `form_body_preview` 都是纯函数，
`--noconftest` 可跑。

判别力自证（反向改动会让哪条红）：
- 删掉 `_parse_body` 里的 multipart 分支 → `test_parse_body_routes_multipart_to_form` 红
  （正文落回 `parse_qsl`，键变成 `--X\\r\\nContent-Disposition…` 垃圾）
- 文件部件也收进 form → `test_file_parts_ignored` 红
- 重复 key 取第一个 → `test_last_wins_duplicate_key` 红
- 预判把停用/文件行也算进去 → `test_preview_excludes_disabled_and_file_rows` 红
- 预判用 urlencoded 串中转（`k=v&`）→ `test_preview_value_with_special_chars` 红
"""

from __future__ import annotations

import json

from app.routers.examples import MatchTestBodyRow, form_body_preview
from app.services.mock_router import _parse_body, _parse_multipart

BOUNDARY = "----WebKitFormBoundaryABC123"


def _body(*parts: str) -> str:
    inner = "".join(f"--{BOUNDARY}\r\n{part}\r\n" for part in parts)
    return f"{inner}--{BOUNDARY}--\r\n"


def _text_part(name: str, value: str) -> str:
    return (
        f'Content-Disposition: form-data; name="{name}"\r\n'
        f"\r\n"
        f"{value}"
    )


def _file_part(name: str, filename: str) -> str:
    return (
        f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n"
        f"\r\n"
        f"binary-bytes"
    )


def test_basic_multipart_fields() -> None:
    parsed = _parse_multipart(_body(
        _text_part("status", "paid"),
        _text_part("amount", "12"),
    ))
    assert parsed == {"status": "paid", "amount": "12"}


def test_last_wins_duplicate_key() -> None:
    """与表单分支 / 前端 form_body_preview 同一口径：重复 key 取最后一个。"""
    parsed = _parse_multipart(_body(
        _text_part("k", "first"),
        _text_part("k", "second"),
    ))
    assert parsed == {"k": "second"}


def test_file_parts_ignored() -> None:
    """文件部件不是文本字段；`filename="x"` 也不能被 name 正则误读成字段名。"""
    parsed = _parse_multipart(_body(
        _text_part("status", "paid"),
        _file_part("avatar", "a.png"),
    ))
    assert parsed == {"status": "paid"}
    assert "a.png" not in parsed


def test_value_with_equals_and_ampersand() -> None:
    """值里的 `=` / `&` / 中文不能被切坏（urlencoded 中转会坏）。"""
    parsed = _parse_multipart(_body(
        _text_part("expr", "a=1&b=2"),
        _text_part("note", "已支付"),
    ))
    assert parsed == {"expr": "a=1&b=2", "note": "已支付"}


def test_value_with_newline_preserved() -> None:
    parsed = _parse_multipart(_body(_text_part("memo", "line1\r\nline2")))
    assert parsed == {"memo": "line1\r\nline2"}


def test_not_multipart_returns_none() -> None:
    assert _parse_multipart('{"a":1}') is None
    assert _parse_multipart("a=1&b=2") is None
    # 首行是边界但**没有收尾边界**：不能猜，按普通文本
    assert _parse_multipart(f"--{BOUNDARY}\r\nContent-Disposition: form-data\r\n") is None
    # 收尾边界在，但没有任何带 name 的部件
    assert _parse_multipart(f"--{BOUNDARY}--\r\n") is None


def test_parse_body_routes_multipart_to_form() -> None:
    """回归判据：无 multipart 分支时正文会被 parse_qsl 解成垃圾 dict。"""
    parsed, fmt = _parse_body(_body(
        _text_part("status", "paid"),
        _text_part("amount", "12"),
    ))
    assert fmt == "form"
    assert parsed == {"status": "paid", "amount": "12"}
    # 反例形状：旧行为产生的垃圾键
    assert not any(key.startswith("--") for key in parsed)


def test_preview_excludes_disabled_and_file_rows() -> None:
    rows = [
        MatchTestBodyRow(key="status", value="paid"),
        MatchTestBodyRow(key="off", value="x", enabled=False),
        MatchTestBodyRow(key="avatar", value="a.png", type="file"),
        MatchTestBodyRow(key="", value="no-key"),
    ]
    assert form_body_preview(rows) == '{"status": "paid"}'


def test_preview_last_wins() -> None:
    rows = [
        MatchTestBodyRow(key="k", value="first"),
        MatchTestBodyRow(key="k", value="second"),
    ]
    assert form_body_preview(rows) == '{"k": "second"}'


def test_preview_value_with_special_chars() -> None:
    """JSON 中转：值里的引号/等号/& 原样保留，不会切出多余字段。"""
    rows = [MatchTestBodyRow(key="expr", value='a=1&b="2"')]
    assert form_body_preview(rows) == '{"expr": "a=1&b=\\"2\\""}'


def test_empty_value_text_field_is_kept() -> None:
    """空值部件必须保留 ``"a": ""``。

    旧实现 ``part.strip("\\r\\n")`` 会把「头/体分隔空行」一起吃掉，
    partition 找不到分隔 → 整个字段被丢弃；预判 form_body_preview 却保留它，
    exists / absent / equalTo "" 在两条路上给出相反结论。
    """
    parsed = _parse_multipart(_body(
        _text_part("a", ""),
        _text_part("b", "x"),
    ))
    assert parsed == {"a": "", "b": "x"}


def test_empty_value_duplicate_key_last_wins() -> None:
    """重复 key 且末项为空：真跑与预判一样 last-wins 成空串。"""
    parsed = _parse_multipart(_body(
        _text_part("k", "first"),
        _text_part("k", ""),
    ))
    assert parsed == {"k": ""}


def test_preview_and_true_run_field_sets_agree() -> None:
    """同一份 rows：预判 dict 与真跑解析 dict 必须相等。

    覆盖空值行、重复 key 末项为空、停用行、文件行（文件行两侧都跳过）。
    """
    rows = [
        MatchTestBodyRow(key="a", value=""),
        MatchTestBodyRow(key="b", value="x"),
        MatchTestBodyRow(key="k", value="first"),
        MatchTestBodyRow(key="k", value=""),
        MatchTestBodyRow(key="off", value="z", enabled=False),
        MatchTestBodyRow(key="avatar", value="123", type="file"),
    ]
    parts = [
        _text_part(r.key, r.value)
        for r in rows
        if r.enabled is not False and (r.type or "").lower() != "file" and r.key
    ]
    parsed, fmt = _parse_body(_body(*parts))
    assert fmt == "form"
    assert parsed == json.loads(form_body_preview(rows))
    assert parsed["a"] == ""
