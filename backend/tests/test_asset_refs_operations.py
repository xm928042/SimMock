"""资产被**接口请求操作**引用时的删除/转外链保护（0047）。

安全背景：``binary`` 的 ``http_body_asset_id`` 与 ``form-data`` 的 file 行
让操作表第一次**真的按 id 引用**一个资产（此前唯一的资产引用是响应模板里的
``asset:<id>`` 文本，由 ``asset_refs`` 派生列维护）。删除或 ``convert-to-url``
会清掉字节，而放行的后果不是「多一个孤儿资源」——是那个操作在运行期**静默发
一个空 body**，用户从「删了个资源」到「某个请求体空了」之间没有任何线索。

所以这里钉三件事：**拦得住**（三种改动路径都拦）、**拦得准**（只认真的引用，
文本里写着数字不算）、**sqlite 下也真跑**（不用 JSON_CONTAINS，见
``referencing_operations`` 的 docstring —— 那个函数是 MySQL 专有的，默认
``pytest -q`` 跑 sqlite，用了它这组用例就会整组 skip 变成零覆盖）。

跑法：cd backend && .venv/bin/pytest tests/test_asset_refs_operations.py -q
"""

from __future__ import annotations

import base64

import pytest
from httpx import ASGITransport, AsyncClient

from app.db import engine
from app.main import app
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.asset_refs import referencing_operations

_ASSETS = "/api/v1/projects/{pid}/assets"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8"
    "AAAwAB/AL+iFUFAAAAAElFTkSuQmCC")


def _bearer(u: str = "alice") -> dict:
    return {"Authorization": f"Bearer {create_access_token(u)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str = "opref"):
    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _asset(session, p, aid: int, kind: str = "upload") -> Asset:
    """直接建行而不是走上传端点：用例要的是「库里有这个资产」，不是上传链路。"""
    row = Asset(
        id=aid, project_id=p.id, kind=kind, name=f"a{aid}",
        mime="image/png" if kind == "upload" else "application/octet-stream",
        filename=f"a{aid}.png", size_bytes=len(PNG) if kind == "upload" else 0,
        content_b64=base64.b64encode(PNG).decode() if kind == "upload" else None,
        url=None if kind == "upload" else "http://x/y.png",
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _op(session, p, name: str, **kw) -> BankOperation:
    base = dict(project_id=p.id, name=name, op_type="http_request",
                http_method="POST", http_url="https://93.184.216.34/api")
    base.update(kw)
    op = BankOperation(**base)
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


# ---------------------------------------------------------------------------
# 1) 判定函数本身：只认真的引用
# ---------------------------------------------------------------------------

async def test_binary_column_is_gone(session):
    """0048 把 binary 整块去掉了——列不该还在模型里。

    「不认识的格式必须 400 而不是静默按 raw 发」那条在
    ``test_step_runner_http.py::test_unknown_format_fails_instead_of_falling_back_to_raw``
    里钉（手改库写成 binary 时会走到），这里只钉列本身。
    """
    from app.models.bank_operation import BankOperation

    cols = {c.name for c in BankOperation.__table__.columns}
    assert "http_body_asset_id" not in cols, "列已删，模型里不该还有"
    _, p = await _seed(session, "opref1")
    # 用得少的字段也要能正常建行（删列不能把 db_query 也带坏）
    op = await _op(session, p, "普通操作", http_body_format="raw")
    assert op.id is not None

async def test_form_data_file_row_is_detected(session):
    """嵌套在行里的 asset_id 也要认 —— 这是 JSON_CONTAINS 判不了的那一半。"""
    _, p = await _seed(session, "opref2")
    a = await _asset(session, p, 9002)
    await _op(session, p, "带文件表单", http_body_format="form_data",
              http_form_data=[
                  {"key": "grant_type", "value": "password", "type": "text"},
                  {"key": "avatar", "type": "file", "asset_id": a.id},
              ])
    hits = await referencing_operations(session, p.id, a.id)
    assert [h["name"] for h in hits] == ["带文件表单"]


async def test_text_row_whose_value_mentions_the_id_is_not_a_reference(session):
    """文本行里写着这个数字不算引用。

    误拦的代价是用户删不掉自己的资源，所以判定必须精确到「file 行的 asset_id」，
    不能在整个 JSON 文本里搜数字。
    """
    _, p = await _seed(session, "opref3")
    a = await _asset(session, p, 9003)
    await _op(session, p, "提到数字而已", http_body_format="form_data",
              http_form_data=[{"key": "note", "value": f"资产 {a.id} 的说明",
                               "type": "text"}])
    assert await referencing_operations(session, p.id, a.id) == []


async def test_disabled_file_row_still_counts_as_reference(session):
    """停用的 file 行也算引用。

    用户随时能把它重新勾上，那时资产必须还在 —— 按「当前是否启用」判定等于
    给「先取消勾选→删资源→再勾上」留了一条静默坏掉的路。
    """
    _, p = await _seed(session, "opref4")
    a = await _asset(session, p, 9004)
    await _op(session, p, "暂时停用", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file",
                               "asset_id": a.id, "enabled": False}])
    assert len(await referencing_operations(session, p.id, a.id)) == 1


async def test_other_project_operation_is_out_of_scope(session):
    """别的项目引用了这个 id 也不拦（资源是项目级的）。

    顺带证明不会把别的项目的操作名写进文案 —— 那是跨项目存在性探测口。
    """
    u, p = await _seed(session, "opref5")
    other = Project(code="opref5o", name="opref5o", owner_id=u.id)
    session.add(other)
    await session.commit()
    await session.refresh(other)
    a = await _asset(session, p, 9005)
    await _op(session, other, "别项目的操作", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file", "asset_id": a.id}])
    assert await referencing_operations(session, p.id, a.id) == []


async def test_dirty_form_data_does_not_explode(session):
    """脏行（不是 dict / asset_id 是字符串）不能让守卫 500。

    守卫跑在删除路径上，它自己炸掉比放行更糟：用户看到 500，而资源可能已经
    被删了一半（批量删是逐条提交的）。
    """
    _, p = await _seed(session, "opref6")
    a = await _asset(session, p, 9006)
    await _op(session, p, "脏数据", http_body_format="form_data",
              http_form_data=["not-a-dict", {"key": "k", "type": "file",
                                             "asset_id": "9006"}])
    # 不炸即是过；命中与否都不重要（脏数据本就该在写入时被 schema 拦下）
    hits = await referencing_operations(session, p.id, a.id)
    assert isinstance(hits, list)


# ---------------------------------------------------------------------------
# 2) 三条改动路径都拦得住
# ---------------------------------------------------------------------------

async def test_delete_asset_blocked_by_operation_reference(session):
    _, p = await _seed(session, "opref7")
    a = await _asset(session, p, 9007)
    await _op(session, p, "别删我", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file", "asset_id": a.id}])
    async with _client() as c:
        r = await c.delete(_ASSETS.format(pid=p.id) + f"/{a.id}",
                           headers=_bearer())
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "别删我" in msg, f"文案要点名操作，实际：{msg}"
    assert "请求体" in msg
    # 被拦下的删除不得留下副作用。**查库而不是查列表端点**：后者当前正红着
    # （资产库未提交改动里 ref_counts 的 KeyError，与本用例无关），用例不该
    # 因为一个不相干的端点坏掉而失败。
    row = await session.get(Asset, a.id)
    assert row is not None, "被拦下的删除必须把资源留下"


async def test_batch_delete_reports_operation_reference(session):
    """批量删除：被操作引用的那条进 failed 并点名，不能整批回滚。

    只放被引用的那一条 —— 「没被引用的照样删」那一半要走
    ``referencing_examples``（MySQL 专有 json_contains，sqlite 上直接
    OperationalError），归到下面 ``test_unreferenced_asset_still_deletable``
    里在 MySQL 下验。这里只保证守卫本身在两种方言下都真的拦得住。
    """
    _, p = await _seed(session, "opref8")
    used = await _asset(session, p, 9008)
    await _op(session, p, "占着 9008", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file", "asset_id": used.id}])
    async with _client() as c:
        r = await c.post(_ASSETS.format(pid=p.id) + "/batch-delete",
                         headers=_bearer(), json={"ids": [used.id]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] == [], body
    assert [f["id"] for f in body["failed"]] == [used.id]
    assert "占着 9008" in body["failed"][0]["reason"]
    assert await session.get(Asset, used.id) is not None, "被拦下的必须留下"


async def test_convert_to_url_blocked_by_operation_reference(session):
    """转外链会清空 content_b64 —— 请求体会跟着变空，必须拦。"""
    _, p = await _seed(session, "opref9")
    a = await _asset(session, p, 9010)
    await _op(session, p, "还在用", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file", "asset_id": a.id}])
    async with _client() as c:
        r = await c.post(
            _ASSETS.format(pid=p.id) + f"/{a.id}/convert-to-url",
            headers=_bearer(), json={"url": "https://cdn.example.com/m.png"})
    assert r.status_code == 400, r.text
    assert "还在用" in r.json()["message"]
    # 字节必须没被清掉
    row = await session.get(Asset, a.id)
    assert row.content_b64, "被拦下的转换不得清空 content_b64"


@pytest.mark.skipif(
    engine.dialect.name != "mysql",
    reason="这条要走到 referencing_examples（MySQL 专有 json_contains）；SQLite 上"
           "跳过，与既有 15 个 assets 删除测试同因。操作引用那几条不 skip——守卫排在它前面",
)
async def test_unreferenced_asset_still_deletable(session):
    """没被引用的资源照常删 —— 守卫不能变成「什么都删不掉」。"""
    _, p = await _seed(session, "opref10")
    used = await _asset(session, p, 9011)
    free = await _asset(session, p, 9012)
    free2 = await _asset(session, p, 9013)
    await _op(session, p, "用别的资源", http_body_format="form_data",
              http_form_data=[{"key": "avatar", "type": "file", "asset_id": used.id}])
    # 单删：没被引用的照常删
    async with _client() as c:
        r = await c.delete(_ASSETS.format(pid=p.id) + f"/{free.id}",
                           headers=_bearer())
    assert r.status_code == 204, r.text
    # 批量：被引用的进 failed，没被引用的照样删（逐条记账，不整批回滚）
    async with _client() as c:
        rb = await c.post(_ASSETS.format(pid=p.id) + "/batch-delete",
                          headers=_bearer(), json={"ids": [used.id, free2.id]})
    assert rb.status_code == 200, rb.text
    body = rb.json()
    assert body["deleted"] == [free2.id], body
    assert [f["id"] for f in body["failed"]] == [used.id], body
