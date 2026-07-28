"""内置函数库测试 - 走 render_text 全链路。"""

from __future__ import annotations

import json
import re

import pytest

from app.template import render_text
from app.template.context import build_default_context
from app.template.functions.id_fns import _reset_counters


@pytest.fixture(autouse=True)
def _clean_incr_counter():
    _reset_counters()
    yield
    _reset_counters()


def _ctx(**kwargs):
    return build_default_context(**kwargs)


def test_random_int_in_range():
    for _ in range(20):
        v = int(render_text("${random_int(1, 5)}", _ctx()))
        assert 1 <= v <= 5


def test_random_choice():
    v = render_text("${random_choice(['a','b','c'])}", _ctx())
    assert v in {"a", "b", "c"}


def test_random_str_length():
    v = render_text("${random_str(10)}", _ctx())
    assert len(v) == 10


def test_uuid_short_length_and_format():
    v = render_text("${uuid_short()}", _ctx())
    assert re.fullmatch(r"[0-9a-f]{8}", v)


def test_uuid_v4_standard_format():
    # 修复 manual 元数据(uuid_v4) 与注册名(旧为 uuid) 不一致：
    # 函数库面板点 uuid_v4 试运行必须能真正调用到该函数。
    v = render_text("${uuid_v4()}", _ctx())
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        v,
    )


def test_incr_grows():
    a = int(render_text("${incr('k')}", _ctx()))
    b = int(render_text("${incr('k')}", _ctx()))
    assert b == a + 1
    # 不同 key 互不影响
    c = int(render_text("${incr('other')}", _ctx()))
    assert c == 1


def test_snowflake_strictly_increasing():
    a = int(render_text("${snowflake()}", _ctx()))
    b = int(render_text("${snowflake()}", _ctx()))
    assert b > a


def test_md5_value():
    out = render_text("${md5('abc')}", _ctx())
    assert out == "900150983cd24fb0d6963f7d28e17f72"


def test_base64_roundtrip():
    enc = render_text("${base64_encode('hello')}", _ctx())
    assert enc == "aGVsbG8="
    dec = render_text("${base64_decode('aGVsbG8=')}", _ctx())
    assert dec == "hello"


def test_url_encode():
    out = render_text("${url_encode('a b/c')}", _ctx())
    assert out == "a%20b%2Fc"


def test_jwt_roundtrip():
    enc = render_text(
        "${jwt_encode({'uid': 1}, 'secret')}", _ctx()
    )
    # 解码并验证 payload
    payload = json.loads(
        render_text(
            f"${{json_dumps(jwt_decode('{enc}', 'secret'))}}", _ctx()
        )
    )
    assert payload["uid"] == 1


def test_date_format_from_iso():
    out = render_text(
        "${date_format('2026-06-23T10:30:00+00:00', '%Y-%m-%d')}", _ctx()
    )
    assert out == "2026-06-23"


def test_date_add():
    out = render_text(
        "${date_format(date_add('2026-06-23T00:00:00+00:00', days=2), '%Y-%m-%d')}",
        _ctx(),
    )
    assert out == "2026-06-25"


def test_now_ms_is_number():
    out = render_text("${now_ms()}", _ctx())
    assert out.isdigit()


def test_json_dumps_parse():
    out = render_text("${json_dumps({'a': 1})}", _ctx())
    assert json.loads(out) == {"a": 1}


def test_default_fallback():
    assert render_text("${default(None, 'fb')}", _ctx()) == "fb"
    assert render_text("${default('', 'fb')}", _ctx()) == "fb"
    assert render_text("${default('hi', 'fb')}", _ctx()) == "hi"


def test_len_and_range_and_sum():
    assert render_text("${len([1,2,3])}", _ctx()) == "3"
    # range 在模板里返回列表
    assert render_text("${range(3)}", _ctx()) == "[0, 1, 2]"
    assert render_text("${sum([1,2,3,4])}", _ctx()) == "10"


def test_faker_name_returns_string():
    out = render_text("${faker.name()}", _ctx())
    assert isinstance(out, str)
    assert len(out) > 0


def test_request_context_headers_case_insensitive():
    ctx = _ctx(headers={"X-User-Id": "1001"})
    assert render_text("${request.headers['x-user-id']}", ctx) == "1001"
    assert render_text("${request.headers['X-USER-ID']}", ctx) == "1001"


def test_request_json_parsed():
    ctx = _ctx(body='{"name":"alice"}')
    assert render_text("${request.json.name}", ctx) == "alice"


def test_path_params_injected():
    ctx = _ctx(path_params={"order_id": "42"})
    assert render_text("${path.order_id}", ctx) == "42"


def test_http_get_unsafe_url_returns_none():
    # localhost 在 SSRF 黑名单里，应直接返回 None
    out = render_text("${http_get('http://localhost/x')}", _ctx())
    assert out == "null"
