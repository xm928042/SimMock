"""step_runner http_request 防御测试：http_headers 类型归一（防 NoneType 500）。

背景（2026-08-31 排查）：JSON 列里的 http_headers 值可能是 int/bool/嵌套结构，
直接透传 httpx 会炸 TypeError 逃成 500（且 mock 主链路只捕 AppError，
异常会跳过调用日志）。_normalize_headers 统一转字符串、丢弃嵌套值。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AppError
from app.services.http_body import (
    HttpBodyPlan, apply_body_kwargs, build_http_body_plan,
)
from app.services.step_runner import _normalize_headers


def test_normalize_headers_none_passthrough():
    assert _normalize_headers(None) is None


def test_normalize_headers_coerces_scalars():
    assert _normalize_headers({"X-A": 1, "X-B": True, "X-C": 1.5}) == {
        "X-A": "1",
        "X-B": "True",
        "X-C": "1.5",
    }


def test_normalize_headers_drops_nested_values():
    assert _normalize_headers({"X-Ok": "v", "X-Bad": {"a": 1}, "X-Null": None}) == {
        "X-Ok": "v"
    }


def test_normalize_headers_rejects_non_dict():
    with pytest.raises(AppError):
        _normalize_headers(["X-A"])


# ---------------------------------------------------------------------------
# 0047：正文格式分支（build_http_body_plan / apply_body_kwargs）
#
# 本组只测「按格式准备要发的东西」与「怎么发」，**不发真 HTTP**：
# build_http_body_plan 是异步但只碰 session（取资产），apply_body_kwargs 是纯函数。
# 真发请求的路径由 test_bank.py 的 create→run 用例覆盖。
# ---------------------------------------------------------------------------

def _op(**kw) -> SimpleNamespace:
    """op-like 替身。刻意**不给** project_id / 格式列的默认值 —— 让每个用例自己
    决定给什么，这样「漏了某列会怎样」才是可见的。"""
    base = dict(op_type="http_request", project_id=1, http_method="POST",
                http_url="https://x/api")
    base.update(kw)
    return SimpleNamespace(**base)


# ---- 1) 存量行：NULL 一律按 raw 发，且与改造前逐字节一致 ----

async def test_legacy_null_format_sends_raw_body_verbatim():
    """0047 的安全红线：新列全 NULL 的存量行，发出的正文与改造前一致。

    改造前是 `content=op.http_body`（一个 str，没有任何 Content-Type）。
    这里断言 content 原样、且**没有** data/files —— 少一条 data 就变成了表单。
    """
    plan = await build_http_body_plan(
        _op(http_body='{"a":1}', http_body_format=None, http_raw_type=None), None)
    assert plan.content == '{"a":1}'
    assert plan.data is None and plan.files is None


async def test_legacy_empty_body_sends_nothing():
    """空正文 = 不发（改造前发的是空串，同样没有 CT）。"""
    plan = await build_http_body_plan(_op(http_body=""), None)
    assert plan.content is None and plan.data is None and plan.files is None


# ---- 2) 三种格式各自的形状 ----

async def test_raw_json_gets_json_content_type():
    plan = await build_http_body_plan(
        _op(http_body="{}", http_body_format="raw", http_raw_type="json"), None)
    assert (plan.content, plan.content_type) == ("{}", "application/json")


@pytest.mark.parametrize("raw_type,ct", [
    ("text", "text/plain"), ("xml", "application/xml")])
async def test_raw_text_and_xml_content_types(raw_type, ct):
    plan = await build_http_body_plan(
        _op(http_body="<a/>", http_body_format="raw", http_raw_type=raw_type), None)
    assert plan.content_type == ct


async def test_urlencoded_serializes_enabled_rows_only():
    """停用的行不进请求；顺序保持用户配的顺序。"""
    plan = await build_http_body_plan(_op(
        http_body_format="urlencoded",
        http_urlencoded=[
            {"key": "a", "value": "1", "enabled": True},
            {"key": "b", "value": "2", "enabled": False},
            {"key": "c", "value": "3", "enabled": True},
        ]), None)
    assert plan.data == [("a", "1"), ("c", "3")]
    assert plan.files is None


async def test_urlencoded_keeps_duplicate_keys():
    """同名字段不能丢 —— 用 dict 就会静默只剩最后一个。

    用 list of tuple 正是为了这个；这条钉住它。
    """
    plan = await build_http_body_plan(_op(
        http_body_format="urlencoded",
        http_urlencoded=[{"key": "tag", "value": "a"}, {"key": "tag", "value": "b"}],
    ), None)
    assert plan.data == [("tag", "a"), ("tag", "b")]


async def test_none_format_sends_no_body_at_all():
    plan = await build_http_body_plan(
        _op(http_body='{"a":1}', http_body_format="none"), None)
    assert plan.content is None and plan.data is None and plan.files is None


async def test_unknown_format_fails_instead_of_falling_back_to_raw():
    """不认识的格式必须炸。

    静默按 raw 发的后果：用户配了 form-data，发出去的却是 raw 正文，而界面上
    看不出任何异常。schema 层已封闭取值，这里防的是手工改库/导入写进来的值。
    """
    with pytest.raises(AppError) as e:
        await build_http_body_plan(_op(http_body_format="multipart"), None)
    assert "multipart" in str(e.value)


async def test_dirty_row_json_becomes_400_not_500():
    """JSON 列里的脏行在准备阶段就转 400。

    存量数据可能是本功能上线前写进去的旧形状，也可能是手工改过的。
    """
    with pytest.raises(AppError):
        await build_http_body_plan(_op(
            http_body_format="urlencoded", http_urlencoded=["not-a-dict"]), None)
    with pytest.raises(AppError):
        await build_http_body_plan(_op(
            http_body_format="urlencoded",
            http_urlencoded=[{"key": "a", "type": "nope"}]), None)


# ---- 3) Content-Type 裁定（承重：httpx 会自己写，用户残留的必须让位） ----

def test_multipart_strips_user_content_type():
    """用户头里残留 application/json 会盖掉 httpx 的 multipart boundary。

    服务端收到的是一个带错 boundary 的 multipart —— 请求不可解析，而报错往往在
    很远的地方。所以必须删，不是「尊重用户设置」。
    """
    kwargs, headers = apply_body_kwargs(
        HttpBodyPlan(data=[("a", "b")], files=[("f", ("n.png", b"x", "image/png"))]),
        "POST", {"Content-Type": "application/json", "X-Keep": "1"})
    assert "files" in kwargs and kwargs["data"] == [("a", "b")]
    assert not any(k.lower() == "content-type" for k in headers)
    assert headers["X-Keep"] == "1"


def test_urlencoded_strips_user_content_type():
    kwargs, headers = apply_body_kwargs(
        HttpBodyPlan(data=[("a", "b")]), "POST", {"content-type": "application/json"})
    assert kwargs == {"data": [("a", "b")]}
    assert headers == {}


@pytest.mark.parametrize("user_ct", [None, "application/vnd.custom+json"])
def test_raw_fills_content_type_only_when_missing(user_ct):
    """raw 缺失时才补 CT；用户显式写了就照他的发。"""
    headers = {} if user_ct is None else {"Content-Type": user_ct}
    kwargs, out = apply_body_kwargs(
        HttpBodyPlan(content="{}", content_type="application/json"), "POST", headers)
    assert kwargs == {"content": "{}"}
    want = user_ct or "application/json"
    assert out.get("Content-Type") == want


def test_get_and_head_send_no_body_even_with_form_data():
    """GET/HEAD 一律不发 body（改造前就抑制）。

    即便配了 form-data 也不该发出一个空 multipart。
    """
    for m in ("GET", "HEAD", "get"):
        kwargs, headers = apply_body_kwargs(
            HttpBodyPlan(data=[("a", "b")], files=[("f", ("n", b"x", "image/png"))]),
            m, {"Content-Type": "application/json"})
        assert kwargs == {}, f"{m} 不该带 body"
        # 头不动：抑制 body 不等于替用户改头
        assert headers == {"Content-Type": "application/json"}


def test_apply_does_not_mutate_caller_headers():
    """入参 headers 不能被就地改（调用方接着要用于日志/重试）。"""
    original = {"Content-Type": "application/json"}
    _, out = apply_body_kwargs(HttpBodyPlan(data=[("a", "b")]), "POST", original)
    assert original == {"Content-Type": "application/json"}
    assert out == {}


# ---- 4) form-data 的文本/文件混合 ----

async def test_form_data_mixes_text_and_file_rows(session):
    """文本行进 data，文件行进 files（各带 asset_id 指向的资产）。"""
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="hb", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    p = Project(code="hb", name="hb", owner_id=u.id)
    session.add(p)
    await session.commit()
    a = Asset(project_id=p.id, kind="upload", name="n.png", mime="image/png",
              filename="n.png", size_bytes=1, content_b64="aGk=")
    session.add(a)
    await session.commit()

    plan = await build_http_body_plan(_op(
        http_body_format="form_data",
        http_form_data=[
            {"key": "grant_type", "value": "password"},
            {"key": "avatar", "type": "file", "asset_id": a.id},
        ]), session)
    assert plan.data == [("grant_type", "password")]
    assert plan.files == [("avatar", ("n.png", b"hi", "image/png"))]


async def test_form_data_all_disabled_sends_nothing(session):
    """全是停用行 → 不发，而不是发一个空 multipart。"""
    plan = await build_http_body_plan(_op(
        http_body_format="form_data",
        http_form_data=[{"key": "a", "value": "b", "enabled": False}]), session)
    assert plan.content is None and plan.data is None and plan.files is None


# ---- 5) binary：资产字节 ----

async def test_binary_sends_asset_bytes_with_sniffed_mime(session):
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="bb", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    p = Project(code="bb", name="bb", owner_id=u.id)
    session.add(p)
    await session.commit()
    a = Asset(project_id=p.id, kind="upload", name="b.bin",
              mime="application/octet-stream", filename="b.bin",
              size_bytes=2, content_b64="aGk=")
    session.add(a)
    await session.commit()

    plan = await build_http_body_plan(
        _op(http_body_format="binary", http_body_asset_id=a.id), session)
    assert plan.content == b"hi"
    assert plan.content_type == "application/octet-stream"


async def test_binary_url_kind_asset_is_rejected(session):
    """URL 型不存字节 —— 拿它当请求体没有内容可发，必须 400。"""
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="bu", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    p = Project(code="bu", name="bu", owner_id=u.id)
    session.add(p)
    await session.commit()
    a = Asset(project_id=p.id, kind="url", name="r", mime="application/octet-stream",
              filename="x", size_bytes=0, url="http://x/y")
    session.add(a)
    await session.commit()

    with pytest.raises(AppError) as e:
        await build_http_body_plan(
            _op(http_body_format="binary", http_body_asset_id=a.id), session)
    assert "外部链接" in str(e.value)


async def test_binary_missing_asset_id_is_rejected(session):
    """没选文件就发，等于发一个空 body —— 必须 400。"""
    with pytest.raises(AppError):
        await build_http_body_plan(
            _op(http_body_format="binary", http_body_asset_id=None), session)


async def test_binary_cross_project_asset_is_rejected(session):
    """跨项目引用按「不存在」处理，不区分两种情况。

    区分开就等于给了一个跨项目存在性探测口。
    """
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="bx", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    other = Project(code="bxo", name="bxo", owner_id=u.id)
    mine = Project(code="bxm", name="bxm", owner_id=u.id)
    session.add_all([other, mine])
    await session.commit()
    a = Asset(project_id=other.id, kind="upload", name="o.bin", mime="image/png",
              filename="o.bin", size_bytes=1, content_b64="aGk=")
    session.add(a)
    await session.commit()

    # op 属于 mine，资产属于 other —— 必须按「不存在」处理
    with pytest.raises(AppError) as e:
        await build_http_body_plan(
            _op(project_id=mine.id, http_body_format="binary",
                http_body_asset_id=a.id), session)
    assert "不存在" in str(e.value)


async def test_binary_corrupt_base64_is_rejected(session):
    """content_b64 坏了要 400，不能让 binascii 的异常逃成 500。"""
    from app.models.asset import Asset
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="bc", password_hash=hash_password("x"))
    session.add(u)
    await session.commit()
    p = Project(code="bc", name="bc", owner_id=u.id)
    session.add(p)
    await session.commit()
    a = Asset(project_id=p.id, kind="upload", name="c.bin", mime="image/png",
              filename="c.bin", size_bytes=1, content_b64="!!!not-base64!!!")
    session.add(a)
    await session.commit()

    with pytest.raises(AppError):
        await build_http_body_plan(
            _op(http_body_format="binary", http_body_asset_id=a.id), session)
