"""任务 7 边角测试：脏数据、跨协议、扫描成本、并发可见性。

放在独立文件而不是塞进 test_asset_refs.py：这些用例**故意写脏数据**（绕过 ORM
改库、造非法 JSON），跑在同一文件里会让读者以为那是正常写法。文件头写清
「每条用例在造什么脏」。

判别方式统一是变异测试（见 task-7-report.md 的对照表）：
本文件里 M24~M32 对应的变异必须让本文件变红。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.asset import Asset
from app.models.audit_log import AuditLog
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.asset_refs import (
    ASSET_REF_ERROR_MSG,
    extract_asset_refs,
    find_unreconciled_examples,
    ref_counts,
    referencing_examples,
)

from tests.test_asset_refs import (
    _ASSETS,
    _api,
    _asset,
    _bearer,
    _client,
    _create_asset,
    _make_example,
    _project,
)


async def _proj(session: AsyncSession, code: str) -> tuple[User, Project]:
    """本文件统一用 `alice` 当 owner（复用 test_asset_refs.py 的 `_bearer` 硬编码
    的那个用户名；`_client` / `_create_asset` / `_make_example` 都签死 alice）。
    每个用例自己的项目靠不同的 `code` 区分。"""
    u = (await session.execute(
        select(User).where(User.username == "alice")
    )).scalar_one_or_none()
    if u is None:
        u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
        session.add(u)
        await session.commit()
        await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _api_for(session: AsyncSession, p: Project, path: str = "/x") -> Api:
    a = Api(project_id=p.id, method="GET", path=path, match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


async def _asset_for(
    session: AsyncSession, p: Project, name: str, aid: int | None = None
) -> Asset:
    """URL 型资源（不存字节，最省事）。给了 aid 就显式定 id。

    显式定 id 的理由：脏 JSON 用例里的数字是**写死在断言里的**（`"12"`、
    `[[12]]`），如果资源 id 恰好等于 1（`_init_db` 重建表后自增从 1 起），
    断言就变成「查 #1 而脏值里写 12」—— 恒绿且什么都没验。
    """
    row = Asset(project_id=p.id, kind="url", name=name,
                mime="application/octet-stream", filename="http://x/a.png",
                size_bytes=0, url="http://x/a.png", delivery="inline",
                **({} if aid is None else {"id": aid}))
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


def _load_0042():
    """按文件路径加载迁移脚本 `0043_assets.py`。

    `alembic/versions/` **不是包**（没有 __init__.py，目录名还是复数），
    所以 `import alembic.versions.…` 拿不到。这条要验的是**发布产物**
    （迁移脚本里那个 backfill 函数），所以必须真的加载那个文件 ——
    在测试里重写一遍 backfill 逻辑验的就不是同一份代码了。
    """
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "alembic/versions/0043_assets.py"
    spec = importlib.util.spec_from_file_location("_t7_mig_0042", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. asset_refs 是脏 JSON（裸 SQL 改库能塞任意形态）
# ---------------------------------------------------------------------------


async def _dirty_refs(session, api_id: int, raw_json: str) -> None:
    """把该 API 下所有模板的 asset_refs 覆写成给定的 JSON 字面量（脏数据）。

    三条用例共用：它们的差别只在 JSON 形态，而触发条件（绕过 ORM 改库）
    完全一样 —— 复制三遍只会让「脏」这个动作本身散在三个地方。
    """
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs=:j WHERE api_id=:a"),
        {"j": raw_json, "a": api_id})


async def test_list_ref_count_ignores_keyword(session):
    """`?keyword=asset:5` **不得**影响 ref_count。

    keyword 是「按资源名搜索」的过滤条件。用户搜 `asset:5` 只是在找一个名字
    带这串字的资源，**不代表任何响应引用了它**。把 keyword 也算进引用会让
    「搜一下再删」这条正常路径莫名被 400 拦。
    """
    u, p = await _proj(session, "kw")
    a = await _api(session, p)
    auth = _bearer("alice")
    async with _client() as c:
        hit = await _create_asset(c, p.id, "logo")
        # 名字里真含 `asset:5`（资源名白名单不含 `:`，所以走不了正规上传路径，
        # 这里用 URL 型 + 名字 `refasset5` 让 keyword 命中另一个资源）
        other = await _create_asset(c, p.id, "refasset5")
        await _make_example(c, a.id, "e", f"asset:{hit}")
        plain = await c.get(_ASSETS.format(pid=p.id), headers=auth)
        # keyword=logo 命中被引用的那个：ref_count 必须是 1，且不能因为
        # keyword 字符串里含 `asset:` 之类的字样而多算
        searched = await c.get(_ASSETS.format(pid=p.id) + "?keyword=refasset5",
                               headers=auth)
        searched2 = await c.get(_ASSETS.format(pid=p.id) + "?keyword=asset:" +
                                str(hit), headers=auth)
    assert plain.status_code == 200
    assert {it["name"]: it["ref_count"] for it in plain.json()["items"]} == {
        "refasset5": 0, "logo": 1}
    assert {it["name"]: it["ref_count"] for it in searched.json()["items"]} == {
        "refasset5": 0}
    # keyword 里带 `asset:<真 id>` 也搜不到任何资源（资源名里没有冒号），
    # 关键是这条不能 500、也不能凭空给 ref_count
    assert searched2.status_code == 200, searched2.text
    assert searched2.json()["items"] == []


async def test_list_ref_count_scopes_query_to_current_page(session, monkeypatch):
    """列表的引用数查询**只按当前页的 id** 查，不是全项目。

    ⚠️ 这条是「性能不变量」，光断言结果对不对**验不出来** —— 全项目查的结果
    完全正确，只是慢。所以这里数 SQL 语句条数：`ref_counts` 发几条取决于
    `asset_ids` 的长度（一条 `or_` 查询），全项目查会让它随项目资源总数线性涨。

    「把 id 列表换成全项目范围」这个变异（报告 §6 的 M21）在别的用例里表现为
    500（`or_` 撑到几百个条件后 SQL 太长），而不是结果错 —— 也就是说只靠
    结果断言，那个变异是靠**崩溃**被抓住的，不是靠本条语义。这条把「按页查」
    本身钉成不变量。
    """
    u, p = await _proj(session, "scope")
    a = await _api(session, p)
    from sqlalchemy import event as sa_event

    from app.db import engine

    stmts: list[str] = []

    def ref_queries() -> list[str]:
        """只数引用数那条 SELECT。

        两个过滤条件都必要：INSERT 语句里也含 `asset_refs` 列名（派生列会
        一起被写），而 `before_cursor_execute` 对 INSERT 同样触发。
        """
        return [s for s in stmts
                if "json_contains" in s and s.lstrip().upper().startswith("SELECT")]

    def conds(sqls: list[str]) -> int:
        """这些查询里一共出现了多少个 json_contains 条件。

        **光数「几条查询」不够**：改成「先查出项目全部资源 id，再一次
        `ref_counts`」的话查询条数仍是 1（照样绿），而 `or_` 里的条件数会
        从 20 涨到项目资源总数。条件数才是这条不变量的判据。
        """
        return sum(s.count("json_contains") for s in sqls)

    # 监听器只注册/注销一次；用 recording 开关分段采样，而不是反复 add/remove
    # （remove 之后 SQLAlchemy 会清空该事件的整个 dispatcher，
    #  第二个 remove 会抛 "No listeners found"）。
    recording = {"on": False}

    @sa_event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count(conn, cursor, statement, params, context, executemany):
        if recording["on"]:
            stmts.append(statement)

    try:
        async with _client() as c:
            for i in range(25):
                await _create_asset(c, p.id, f"f{i:02d}")
            await _make_example(c, a.id, "e", "asset:1")

            recording["on"] = True
            try:
                r = await c.get(_ASSETS.format(pid=p.id), headers=_bearer("alice"))
            finally:
                recording["on"] = False
        assert r.status_code == 200, r.text
        # 项目共 25 个资源，第一页 20 条。引用数那条查询只能是 1 条，
        # 且 json_contains 条件数 ≤ 20（页大小），不能是 25（全项目）。
        page1 = ref_queries()
        assert len(page1) == 1, f"发了 {len(page1)} 条 json_contains 查询"
        assert conds(page1) <= 20, (
            f"引用数查询带了 {conds(page1)} 个 json_contains 条件"
            f"（页大小 20，项目资源总数 25）—— 查的是全项目而不是当前页"
        )

        stmts.clear()
        async with _client() as c:
            recording["on"] = True
            try:
                r2 = await c.get(_ASSETS.format(pid=p.id) + "?page=2",
                                  headers=_bearer("alice"))
            finally:
                recording["on"] = False
        assert r2.status_code == 200, r2.text
        page2 = ref_queries()
        assert len(page2) == 1, f"第 2 页发了 {len(page2)} 条 json_contains 查询"
        # 第 2 页只剩 5 条 → 条件数必须降到 5 附近，而不是又是 25
        assert conds(page2) <= 5, (
            f"第 2 页（5 条资源）却带了 {conds(page2)} 个 json_contains 条件"
        )
    finally:
        sa_event.remove(engine.sync_engine, "before_cursor_execute", _count)


async def test_dirty_refs_string_json_not_matched(session):
    """脏值 `"12"`（JSON 字符串，不是数字）：**不该**算引用 #12。

    危险方向是反的：`asset_refs LIKE '%12%'` 会命中字符串 `"12"`，
    于是删 #12 被一条根本不是引用的脏行拦住。`JSON_CONTAINS` 天然不做
    字符串/数字互认 —— 这条把它钉住。

    用固定 id=12 的资源（不是 `asset.id`）：`_init_db` 每轮重建表，
    自增从 1 开始，`asset.id` 恰好等于脏值里的数字会让本用例**恒绿**
    —— 那正是「探针挑了必然安全的值」这类假保证。
    """
    u, p = await _proj(session, "d1")
    a = await _api(session, p)
    asset = await _asset_for(session, p, "a", aid=12)
    session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
    await session.commit()
    await _dirty_refs(session, a.id, '"12"')
    assert asset.id == 12
    assert await referencing_examples(session, p.id, 12) == []


async def test_dirty_refs_bare_number_json(session):
    """脏值 `12`（裸数字，不是数组）：`JSON_CONTAINS('12','12')` 为真 → 算引用。

    这条不是"要修"，是**钉住行为**：JSON_CONTAINS 递归匹配，所以裸数字也算含。
    宁可多拦一次删除（用户去看那条脏数据），也不能漏拦。
    """
    u, p = await _proj(session, "d2")
    a = await _api(session, p)
    await _asset_for(session, p, "a", aid=12)
    session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
    await session.commit()
    await _dirty_refs(session, a.id, "12")
    assert len(await referencing_examples(session, p.id, 12)) == 1


async def test_dirty_refs_nested_list_survives_ref_counts(session):
    """脏值 `[[12]]`：`JSON_CONTAINS` 递归命中，但 Python 侧必须不炸。

    去掉 `type(i) is int` 守卫时，`for i in [[12]]` 里的 `i` 是 list，
    `i in wanted`（set）抛 `TypeError: unhashable type: 'list'`。
    """
    u, p = await _proj(session, "d3")
    a = await _api(session, p)
    await _asset_for(session, p, "a", aid=12)
    session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
    await session.commit()
    await _dirty_refs(session, a.id, "[[12]]")
    # SQL 层递归命中（这一行会被取回来）
    assert len(await referencing_examples(session, p.id, 12)) == 1
    # **两个出口必须给同一答案**（旧实现在这里给 0 → 列表说 0 处却删不掉）
    counts = await ref_counts(session, p.id, [12])
    assert counts == {12: 1}, counts
    assert counts[12] == len(await referencing_examples(session, p.id, 12))


async def test_dirty_refs_object(session):
    """脏值 `{"id":12}`（对象不是数组）：不炸，且不算引用。"""
    u, p = await _proj(session, "d4")
    a = await _api(session, p)
    asset = await _asset_for(session, p, "a", aid=12)
    session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
    await session.commit()
    await _dirty_refs(session, a.id, '{"id":12}')
    assert asset.id == 12
    # JSON_CONTAINS('{"id":12}', '12') = 0（对象不是数组，不递归进值）
    assert await referencing_examples(session, p.id, 12) == []
    assert await ref_counts(session, p.id, [12]) == {12: 0}


# ---------------------------------------------------------------------------
# 2. 跨协议 / 跨字段串扰
# ---------------------------------------------------------------------------


def test_base64_payload_matching_asset_text_is_a_reference():
    """⚠️ **已知的过度拦截**：base64 里出现 `asset:12` 字面会被算成引用。

    base64 字符表是 `A-Za-z0-9+/=`，`:` 不在其中，所以**裸 base64 不可能**
    产生假引用。这条把这个结论钉住 —— 将来若有人改用 base64url 或某种
    含 `:` 的编码，这条会红，提示「删除保护会误拦」。
    """
    import base64

    b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"asset:12").decode()
    assert ":" not in b64
    assert extract_asset_refs(b64) == []


def test_request_side_fields_not_scanned():
    """只扫 `response_body`，不扫 match_headers / match_body。

    匹配条件里的 `asset:12` 是**匹配用的字面量**，不是响应里的引用 ——
    用户拿它来匹配请求，不该因此被拦住删资源。
    """
    ex = ApiExample(
        api_id=1,
        response_body='{"ok":1}',
        match_headers={"X-Asset": "asset:12"},
        match_body={"note": "asset:12"},
        pre_steps=[{"op_id": 1, "note": "asset:12"}],
    )
    assert ex.asset_refs is None


async def test_response_headers_asset_text_not_scanned(session):
    """`response_headers` 里的 `asset:12` 也不算引用（同上，且运行时
    CT 归资源 mime 管，header 里那个串只是占位）。"""
    u, p = await _proj(session, "x1")
    a = await _api(session, p)
    asset = await _asset_for(session, p, "a")
    ex = ApiExample(api_id=a.id, name="hdr", response_body='{"ok":1}',
                    response_headers={"X-Ref": "asset:%d" % asset.id})
    session.add(ex)
    await session.commit()
    assert await referencing_examples(session, p.id, asset.id) == []


# ---------------------------------------------------------------------------
# 3. 大 body / 扫描成本
# ---------------------------------------------------------------------------


async def test_big_body_sync_is_row_local(session):
    """1MB body 中段藏一个引用：派生列照样抽出来，且**只影响这一行**。

    顺带钉住「派生列是小 JSON 列」这个设计前提：反查只读 asset_refs，
    不会为了找引用把 1MB 的 body 拉出来。
    """
    u, p = await _proj(session, "big")
    a = await _api(session, p)
    aid = 77
    await _asset_for(session, p, "a", aid=aid)
    filler = "x" * (512 * 1024)
    session.add(ApiExample(api_id=a.id, name="big",
                           response_body=filler + f"asset:{aid}" + filler))
    session.add(ApiExample(api_id=a.id, name="clean", response_body='{"ok":1}'))
    await session.commit()
    hits = await referencing_examples(session, p.id, aid)
    assert [h["name"] for h in hits] == ["big"]
    assert await ref_counts(session, p.id, [aid]) == {aid: 1}


def test_extract_handles_very_long_body_without_stack_error():
    """10 万次出现的长 body：不能递归爆栈、不能 O(n²)。

    正则里没有嵌套量词，`finditer` 是线性的；这条钉住「别把 finditer
    改成 while + re.match 逐位推进」那种改法。
    """
    body = ("asset:12 " * 50_000)
    assert extract_asset_refs(body) == [12]


def test_many_distinct_refs_deduped_in_order():
    """1 万个不同 id：去重后仍按首次出现顺序，长度正确。"""
    body = " ".join(f"asset:{i}" for i in range(1, 10_001))
    out = extract_asset_refs(body)
    assert len(out) == 10_000
    assert out[:3] == [1, 2, 3]
    assert out[-1] == 10_000


# ---------------------------------------------------------------------------
# 4. 并发可见性 / 端到端边角
# ---------------------------------------------------------------------------


async def test_delete_blocked_then_free_after_bulk_api_delete(session):
    """`batch-delete` 把模板批量删掉后，资源必须可删。

    这是另一条解除引用路径（简报只提了改 body 与删单条模板）。
    """
    u, p = await _proj(session, "bd")
    a = await _api(session, p)
    auth = _bearer("alice")
    async with _client() as c:
        aid = await _create_asset(c, p.id, "bd")
        e1 = await _make_example(c, a.id, "e1", f"asset:{aid}")
        e2 = await _make_example(c, a.id, "e2", f"asset:{aid}")
        blocked = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                                 headers=auth)
        assert blocked.status_code == 400, blocked.text
        r = await c.post(f"/api/v1/apis/{a.id}/examples/batch-delete",
                         headers=auth, json={"ids": [e1, e2]})
        assert r.status_code == 204, r.text
        ok = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}", headers=auth)
    assert ok.status_code == 204, ok.text


async def test_cross_project_asset_ref_does_not_block_owner_delete(session):
    """项目 A 的模板 body 写着项目 B 的资源 id：
    B 删自己的资源**不该**被 A 的模板拦住。

    资源是项目级的，跨项目引用本来就非法；A 的模板将来只会拿到
    「资源 #N 不存在或已被删除」（规格 §9）。而如果这里拦住，B 就永远
    删不掉一个自己项目里的资源 —— 而且 A 的模板本无权决定 B 的资源寿命。
    """
    ua, pa = await _proj(session, "own")
    ub, pb = await _proj(session, "other")
    aa = await _api(session, pa, "/a")
    ab = await _api(session, pb, "/b")
    asset_b = await _asset_for(session, pb, "inb")
    session.add(ApiExample(api_id=aa.id, name="跨项目", response_body=f"asset:{asset_b.id}"))
    await session.commit()

    assert await referencing_examples(session, pb.id, asset_b.id) == []
    # ref_counts 同样必须是项目内的：不加 project_id 过滤时，A 的模板会把 B 的
    # 资源计数成 1，资源库页显示「1 处引用」而删除却放行 —— 自相矛盾。
    assert await ref_counts(session, pb.id, [asset_b.id]) == {asset_b.id: 0}
    # 反过来从 A 的视角查：那条模板确实在 A 项目里、确实写着这个 id → 1。
    # （B 项目的资源没有 ref_count 可言，因为列表端点永远只按 owner 项目查。）
    assert await ref_counts(session, pa.id, [asset_b.id]) == {asset_b.id: 1}
    async with _client() as c:
        r = await c.delete(_ASSETS.format(pid=pb.id) + f"/{asset_b.id}",
                           headers=_bearer("alice"))
    assert r.status_code == 204, r.text


async def test_same_ref_twice_in_one_body_counts_once(session):
    """一个模板里 `asset:N` 出现 5 次 → 引用数按**模板数**算，不是出现次数。

    用户心智是「有几个响应在用它」，不是「字符串出现了几次」。
    这条钉住 `ref_counts` 按行累加而不是按出现次数累加。
    """
    u, p = await _proj(session, "dup")
    a = await _api(session, p)
    asset = await _asset_for(session, p, "a")
    body = "asset:%d asset:%d asset:%d" % (asset.id, asset.id, asset.id)
    session.add(ApiExample(api_id=a.id, name="dup", response_body=body))
    await session.commit()
    assert await ref_counts(session, p.id, [asset.id]) == {asset.id: 1}
    assert len(await referencing_examples(session, p.id, asset.id)) == 1


async def test_ref_counts_counts_each_template_once_for_multiple_ids(session):
    """一个模板引 3 个资源 → 3 个资源的 ref_count 都 +1（同一行各算一次）。"""
    u, p = await _proj(session, "multi")
    a = await _api(session, p)
    x = await _asset_for(session, p, "x")
    y = await _asset_for(session, p, "y")
    z = await _asset_for(session, p, "z")
    body = f"asset:{x.id} asset:{y.id} asset:{z.id}"
    session.add(ApiExample(api_id=a.id, name="three", response_body=body))
    await session.commit()
    assert await ref_counts(session, p.id, [x.id, y.id, z.id]) == {
        x.id: 1, y.id: 1, z.id: 1}


async def test_deleted_example_no_longer_blocks(session):
    """删模板 → 其历史版本里的引用**不**继续拦（历史不是活的引用）。

    `referencing_examples` 只查 mockplat_api_examples，不 join
    example_versions。这条钉住「回滚**之后**才会重新变成活的引用」
    （回滚会把 body 写回活模板，那时该拦）。
    """
    u, p = await _proj(session, "hist")
    a = await _api(session, p)
    async with _client() as c:
        aid = await _create_asset(c, p.id, "hist")
        eid = await _make_example(c, a.id, "h", f"asset:{aid}")
        assert len(await referencing_examples(session, p.id, aid)) == 1
        r = await c.delete(f"/api/v1/examples/{eid}", headers=_bearer("alice"))
    assert r.status_code == 204, r.text
    assert await referencing_examples(session, p.id, aid) == []


# ---------------------------------------------------------------------------
# 5. 纯函数：空与极端输入
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("body", [
    "", None, "   ", "\n\n", "asset:", "asset: ", ":", ":::", "a:1",
    "ASSET:1", "asset:-1", "asset: 1",
    "asset:00000000000000000000001",
])
def test_extract_none_of_the_garbage_yields_a_ref(body):
    r"""一串脏输入全都不产出引用。

    `asset:0000...01` 是特意加的：`[1-9]\d*` 要求首字符 1-9，
    所以前导零一律不算（id 自增从不产生这种串，写它进来的人是把
    字符串当 id 用了，拦住比放行好）。
    """
    assert extract_asset_refs(body) == []


@pytest.mark.parametrize("body,expect", [
    # ⚠️ 这三条**故意**产出引用，是「任何位置都算」口径的代价，写出来钉住它。
    # 用户在 json 里写 "asset:1a" 大概是想写字符串，但提取无从分辨
    # 「id 1 后跟字母」与「id 1」—— 保守多拦一次删除。
    ("asset:1a", [1]),
    ("asset:1.0", [1]),
    ("asset:12abc", [12]),
    ("v1 asset:2 注释", [2]),
])
def test_extract_overcounts_on_ambiguous_suffix(body, expect):
    """数字后面跟非数字时**仍然算引用**（过拦，不是漏拦）。

    漏拦的后果是删掉正在被引用的资源；过拦的后果是用户改掉几个字。
    两条不对称，所以选过拦。`parse_asset_ref` 是另一回事 —— 它要求整串
    就是 `asset:<id>`，所以 `asset:1a` 在保存 asset 格式模板时会被 400 拒。
    """
    assert extract_asset_refs(body) == expect


def test_beyond_bigint_is_not_a_reference():
    """超过 BIGINT 的数字串**不是引用**，且**不抛**（不溢出、不 500）。

    ⚠️ **本用例的期望值在 2026-10-05 翻转过**：原名 `test_extract_max_int_does_not_overflow`、
    原断言是 `extract_asset_refs("asset:" + "9"*30) == [int("9"*30)]` ——
    它把「无界 `int()`」这个**缺陷本身**钉成了期望行为。留着它的话，下面
    `TestOverlongDigitRuns` 那整组端到端防线都会被它拖红（两处期望直接矛盾）。

    原断言的**意图**（「超 int64 不该炸」）本身是对的，只是达成方式错了：
    正确形态是**在正则里限长**，于是 30 位串根本不进 `int()`，于是既不溢出
    也不抛 —— 「不是引用」与「不抛」由同一条判据同时得到。

    判据来源：`Asset.id` 是 INT，最大 `2**31-1 = 2147483647` = 10 位，30 位越界。
    """
    assert len(str(2**31 - 1)) == 10# 判据的独立来源
    # 越界 → 不是引用（不是「抛出来」也不是「截断成一个别的 id」）
    assert extract_asset_refs("asset:" + "9" * 30) == []
    assert extract_asset_refs("asset:" + "9" * 30 + " asset:12") == [12]
    # 区间内最后一个仍然算引用（证明这不是「一律拒绝超长 body」）
    assert extract_asset_refs("asset:" + "9" * 10) == [int("9" * 10)]


def test_extract_newline_and_crlf_forms():
    """CRLF / 裸 CR / 裸 LF 的分隔都算分隔（位置无关口径的直接推论）。"""
    assert extract_asset_refs("asset:1\r\nasset:2") == [1, 2]
    assert extract_asset_refs("asset:1\rasset:2") == [1, 2]
    assert extract_asset_refs("asset:1\nasset:2") == [1, 2]
    assert extract_asset_refs("\tasset:1\t") == [1]


# ---------------------------------------------------------------------------
# 6. 全写入点逐条走通后查库（C2 的真正防线，不是源码字面断言）
# ---------------------------------------------------------------------------


async def test_audit_restore_re_derives(session):
    """**审计还原必须重推派生列**（第 6 处写入点，`routers/audit.py:342`）。

    审计还原是「时间旅行回滚」：把快照里的 `response_body` 写回去。它走
    `setattr(example, k, v)`，事件会触发 —— 但这是**推断**，必须验。

    为什么这条特别值得验：审计还原的快照是**很久以前**的，body 里可能带着
    当时引用的资源 id。漏派生的话，用户「还原」一次就凭空造出一个指向已被
    删除资源的引用，而删除保护对此一无所知。
    """
    u, p = await _proj(session, "aud")
    a = await _api(session, p, "/aud")
    auth = _bearer("alice")
    async with _client() as c:
        aid = await _create_asset(c, p.id, "aud")
        eid = await _make_example(c, a.id, "带引用", f"asset:{aid}")
        # 改掉引用 → 资源此刻可删
        u = await c.put(f"/api/v1/examples/{eid}", headers=auth,
                        json={"response_body": '{"ok":true}'})
        assert u.status_code == 200, u.text
        d0 = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}", headers=auth)
        assert d0.status_code == 204, d0.text
        # 重新建一个资源（id 不同），把审计日志里的那个 id 塞回去
        aid2 = await _create_asset(c, p.id, "aud2")
        # 找审计日志：那次 update 的 snapshot_before 里是 asset:<aid>
        rows = (await session.execute(
            select(AuditLog).where(AuditLog.resource_type == "example")
            .order_by(AuditLog.id.desc())
        )).scalars().all()
        log = next(r for r in rows
                   if r.action == "update"
                   and (r.snapshot_before or {}).get("response_body") == f"asset:{aid}")
        log.snapshot_before = dict(log.snapshot_before)
        log.snapshot_before["response_body"] = f"asset:{aid2}"
        await session.commit()
        rr = await c.post(f"/api/v1/audit-logs/{log.id}/restore", headers=auth)
        assert rr.status_code == 200, rr.text
        row = (await session.execute(
            select(ApiExample).where(ApiExample.id == eid))).scalar_one()
        assert row.response_body == f"asset:{aid2}"
        assert row.asset_refs == [aid2], row.asset_refs
        hits = await referencing_examples(session, p.id, aid2)
        assert [h["name"] for h in hits] == ["带引用"], hits


async def test_recycle_restore_re_derives(session):
    """**回收站还原必须重推派生列**（第 7 处写入点，`services/recycle.py`）。

    走服务层而不是 HTTP：整树还原端点的 payload 组装太重，而这条要验的是
    「`ApiExample(**kwargs)` 触发事件」这一件事，与谁调用它无关。
    """
    from app.services.recycle import restore_example_from_snapshot

    u, p = await _proj(session, "rec")
    a = await _api(session, p, "/rec")
    aid = 4242
    await _asset_for(session, p, "rec", aid=aid)
    ex = await restore_example_from_snapshot(
        await _get_session(session),
        {"api_id": a.id, "name": "还原的", "response_body": f"asset:{aid}"},
        force_non_default=True,
    )
    assert ex.asset_refs == [aid], ex.asset_refs
    hits = await referencing_examples(session, p.id, aid)
    assert [h["name"] for h in hits] == ["还原的"]


async def _get_session(session):
    """复用测试 session（MySQL 下它是 AUTOCOMMIT 独立引擎，能看到自己的写入）。"""
    return session


# ---------------------------------------------------------------------------
# 7. 迁移 0042 的 backfill（I1）
# ---------------------------------------------------------------------------


async def test_migration_backfill_fills_existing_rows(session):
    """**0042 的 backfill 必须真的回填存量行**。

    造「加列之前就存在、body 里写着 asset:N」的脏行（asset_refs=NULL），
    然后直接调迁移里那个 `_backfill_asset_refs()`，断言它被填上。

    这条直接打的是**发布产物**（迁移脚本本身），不是「服务层能算对」——
    后者一直是对的，错的是迁移没调用它。端到端用例区分不出这两者。
    """
    _0042 = _load_0042()

    _, p = await _proj(session, "bf")
    a = await _api(session, p, "/bf")
    session.add(ApiExample(api_id=a.id, name="存量", response_body='{"i":"asset:12"}'))
    session.add(ApiExample(api_id=a.id, name="存量2", response_body='{"i":"asset:7"}'))
    session.add(ApiExample(api_id=a.id, name="无引用", response_body='{"ok":1}'))
    session.add(ApiExample(api_id=a.id, name="大写", response_body="Asset:12"))
    session.add(ApiExample(api_id=a.id, name="插值", response_body="asset:${v.a}"))
    await session.commit()
    # 模拟「刚加完列」：全部 NULL
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs=NULL WHERE api_id=:a"),
        {"a": a.id})
    assert (await _raw_refs(session, a.id)) == {
        "存量": None, "存量2": None, "无引用": None,
        "大写": None, "插值": None,
    }

    conn = await session.connection()
    # run_sync 给的是**同步** Connection —— 迁移本身就跑在 run_sync 里，
    # 这里保持同一条路径，别用 async 接口去调同步代码。
    await conn.run_sync(_0042._backfill_asset_refs)

    # 只有真引用被填；大写与插值保持 NULL（与运行时的 extract 同口径）
    assert await _raw_refs(session, a.id) == {
        "存量": [12], "存量2": [7], "无引用": None,
        "大写": None, "插值": None,
    }
    # 回填后删除保护立刻生效
    assert len(await referencing_examples(session, p.id, 12)) == 1


async def test_migration_backfill_is_idempotent(session):
    """backfill 跑第二遍不改变任何东西（幂等：迁移可能被重跑）。"""
    _0042 = _load_0042()
    _, p = await _proj(session, "bf2")
    a = await _api(session, p, "/bf2")
    session.add(ApiExample(api_id=a.id, name="存量", response_body='{"i":"asset:12"}'))
    await session.commit()
    conn = await session.connection()
    # run_sync 给的是**同步** Connection —— 迁移本身就跑在 run_sync 里，
    # 这里保持同一条路径，别用 async 接口去调同步代码。
    await conn.run_sync(_0042._backfill_asset_refs)
    first = await _raw_refs(session, a.id)
    await conn.run_sync(_0042._backfill_asset_refs)
    assert await _raw_refs(session, a.id) == first == {"存量": [12]}


async def _raw_refs(session, api_id: int) -> dict:
    """按模板名取库里的 asset_refs 原值（绕开 ORM 缓存，直接查库）。"""
    rows = (await session.execute(
        select(ApiExample.name, ApiExample.asset_refs)
        .where(ApiExample.api_id == api_id))).all()
    return {r[0]: r[1] for r in rows}


# ---------------------------------------------------------------------------
# 8. 自检：find_unreconciled_examples
# ---------------------------------------------------------------------------


async def test_self_check_finds_missing_refs(session):
    """存量脏行（body 有引用、派生列空）必须被自检查出来。"""
    _, p = await _proj(session, "sc1")
    a = await _api(session, p, "/sc1")
    session.add(ApiExample(api_id=a.id, name="漏了", response_body='{"i":"asset:12"}'))
    session.add(ApiExample(api_id=a.id, name="好的", response_body='{"i":"asset:7"}'))
    await session.commit()
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs=NULL WHERE api_id=:a"),
        {"a": a.id})
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs='[7]' WHERE api_id=:a AND name='好的'"),
        {"a": a.id})
    bad = await find_unreconciled_examples(session, p.id)
    assert [r["name"] for r in bad] == ["漏了"], bad
    assert bad[0]["reason"] == "missing"


async def test_self_check_finds_stale_refs(session):
    """反向：body 已无引用、派生列还留着（绕过写库的残留）也要查出来。"""
    _, p = await _proj(session, "sc2")
    a = await _api(session, p, "/sc2")
    session.add(ApiExample(api_id=a.id, name="脏残留", response_body='{"ok":1}'))
    await session.commit()
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs='[12]' WHERE api_id=:a"),
        {"a": a.id})
    bad = await find_unreconciled_examples(session, p.id)
    assert [(r["name"], r["reason"]) for r in bad] == [("脏残留", "stale")], bad


async def test_self_check_no_false_positive_on_case_and_interpolation(session):
    """**自检不许误报**：大写 `Asset:12` / 插值 `asset:${x}` 的行
    `asset_refs` 恒为 NULL，这是正确状态，不是「漏了」。

    这正是「SQL 里用 REGEXP 精确判」会踩的坑：MySQL 的 REGEXP 跟 collation
    走大小写不敏感，`Asset:12` 会被判成有引用 → 满屏误报。自检误报比少报
    更费人信任，所以判定必须用 `extract_asset_refs`。
    """
    _, p = await _proj(session, "sc3")
    a = await _api(session, p, "/sc3")
    session.add(ApiExample(api_id=a.id, name="大写", response_body="Asset:12"))
    session.add(ApiExample(api_id=a.id, name="插值", response_body="asset:${v.a}"))
    session.add(ApiExample(api_id=a.id, name="空体", response_body=None))
    await session.commit()
    assert await find_unreconciled_examples(session, p.id) == []


async def test_self_check_does_not_leak_other_projects(session):
    """自检只看本项目 —— 别把别的项目的模板名/路径带进诊断输出。"""
    _, p1 = await _proj(session, "scp1")
    _, p2 = await _proj(session, "scp2")
    a2 = await _api(session, p2, "/secret")
    session.add(ApiExample(api_id=a2.id, name="别的项目", response_body='{"i":"asset:12"}'))
    await session.commit()
    await session.execute(text(
        "UPDATE mockplat_api_examples SET asset_refs=NULL WHERE api_id=:a"),
        {"a": a2.id})
    assert len(await find_unreconciled_examples(session, p2.id)) == 1
    assert await find_unreconciled_examples(session, p1.id) == []


# ---------------------------------------------------------------------------
# 9. 400 文案上界（I4）
# ---------------------------------------------------------------------------


async def test_long_labels_truncated_in_delete_message(session):
    """超长 path/name 必须截断 —— 文案长度由 **DB 列宽** 决定，不是「名字通常很短」。

    **按真最坏造数据**：`_NAME_LIMIT`(10) 条以上的引用，每条的 `api_path`
    与 `name` 都顶到 DB 列宽（`Api.path` String(255)、`ApiExample.name`
    String(100)）。上一版只造 2 条就断言 `< 800`，那是个**松代理** ——
    把 `_LABEL_CHARS` 从 60 改成 120（文案 2309 字符）照样绿，因为 2 条根本
    撑不满那个上界。

    断言有两条，缺一不可：
    - `len(msg) <= worst`：上界。`worst` 由路由自己的常量算出，不是拍脑袋的数。
    - `len(msg) >= worst - 120`：**下界**，证明这批数据真的顶到了上界。
      没有它，上面的 `<=` 在「数据不够长」时是空断言 —— 正是「恒绿」的形态。
    """
    from app.routers.assets import _LABEL_CHARS, _NAME_LIMIT

    _, p = await _proj(session, "trunc")
    # 一条超长 path（顶到 255 列宽），12 个顶到 100 列宽的模板名 —— 12 > 10，
    # 于是点名列满 _NAME_LIMIT 且走「等 N 处」分支
    api = Api(project_id=p.id, method="GET", path="/" + "p" * 254,
              match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    asset = await _asset_for(session, p, "trunc")
    for i in range(12):
        session.add(ApiExample(api_id=api.id, name=f"{i:02d}" + "n" * 98,
                               response_body=f"asset:{asset.id}"))
    # 一条短名：截断不该误伤它（用户得能按自己起的名字找到那一条）
    session.add(ApiExample(api_id=api.id, name="短名",
                           response_body=f"asset:{asset.id}"))
    await session.commit()

    async with _client() as c:
        r = await c.delete(_ASSETS.format(pid=p.id) + f"/{asset.id}",
                           headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    msg = r.json()["message"]

    # 上界推导：_NAME_LIMIT 条 × (path 截断 + 「 · 」 + name 截断) + 9 个「、」
    #            + 首尾固定文案（宽裕按 80 算）
    per_entry = 2 * (_LABEL_CHARS + 1) + len(" · ")
    worst = _NAME_LIMIT * per_entry + (_NAME_LIMIT - 1) + 80
    assert len(msg) <= worst, (
        f"文案 {len(msg)} 字符，超过上界 {worst}（_LABEL_CHARS={_LABEL_CHARS}）"
    )
    # 下界：证明数据真的顶到了上界，否则上面那条是空断言。
    # 两侧夹逼是有意的：把 _LABEL_CHARS 改成 120 时是**下界**先红（文案 2300
    # vs 按新常量算的 2539），把造的数据改短时是上界那条失去鉴别力 ——
    # 只写单侧的话，另一种退化就查不出来。
    assert len(msg) >= worst - 120, (
        f"文案 {len(msg)} 字符与按当前常量算出的上界 {worst} 相差过大 —— "
        f"要么截断没按预期生效，要么造的数据没顶满，两者都会让这条断言失去鉴别力"
    )
    # 逐项核对：点名列满 10 条、短名那条排在第 11 位（不在名单里）
    assert msg.count(" · ") == _NAME_LIMIT, msg.count(" · ")
    assert msg.count("…") == _NAME_LIMIT * 2, msg.count("…")
    assert "短名" not in msg, msg
    assert " 等 13 处" in msg, msg
    # 截断后仍要能定位：保留前缀
    assert ("/" + "p" * 40) in msg, msg[:200]


async def test_message_gives_the_user_an_action(session):
    """文案必须告诉用户**下一步做什么**，而不只是「不能删」。

    提取是过拦的（`xasset:12` 也算引用），所以用户完全可能遇到「我根本没引用它」
    的 400。文案里给出「把响应里的 asset:N 改掉」才让他知道往哪走。
    """
    p = await _project(session)
    a = await _api(session, p, "/x")
    async with _client() as c:
        aid = await _create_asset(c, p.id, "act")
        await _make_example(c, a.id, "e", f"asset:{aid}")
        r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                           headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert f"asset:{aid}" in msg, msg
    assert "再删" in msg or "先改" in msg, msg


# ---------------------------------------------------------------------------
# 10. 空引用必须落成真正的 SQL NULL（`none_as_null`）
# ---------------------------------------------------------------------------


async def test_empty_refs_stored_as_sql_null_not_json_null(session):
    """没有引用时，库里必须是 **SQL NULL**，不是 JSON 字面量 `null`。

    `sa.JSON` 默认 `none_as_null=False`：绑 Python `None` 会被序列化成
    JSON `null`（一个**非 NULL** 的值）。后果不是「查不出来」，而是所有
    `WHERE asset_refs IS NULL` 条件**静默失效** —— 实测那种行上
    `asset_refs IS NULL` 返回 0，于是 backfill 与自检都以为「没问题」。

    这条直接查 `asset_refs IS NULL` 的计数，不看 ORM 读回来的值（读回来
    两种情况都是 None，看不出来）。
    """
    _, p = await _proj(session, "nan")
    a = await _api(session, p, "/nan")
    session.add(ApiExample(api_id=a.id, name="无引用", response_body='{"ok":1}'))
    session.add(ApiExample(api_id=a.id, name="有引用", response_body="asset:5"))
    await session.commit()
    row = (await session.execute(text(
        "SELECT SUM(asset_refs IS NULL) AS nulls,"
        "       SUM(JSON_TYPE(asset_refs) = 'NULL') AS json_nulls"
        "  FROM mockplat_api_examples WHERE api_id=:a"), {"a": a.id})).one()
    assert row[0] == 1, f"SQL NULL 的行数应为 1，实测 {row[0]}"
    assert row[1] == 0, f"JSON 字面量 null 的行数应为 0，实测 {row[1]}"


def test_model_column_keeps_none_as_null():
    """模型那列必须带 `none_as_null=True`（类型层守住上面那条）。"""
    col = ApiExample.__table__.c.asset_refs
    assert getattr(col.type, "none_as_null", False) is True, (
        "去掉 none_as_null 会让空引用落成 JSON null，所有 IS NULL 条件失效"
    )


async def test_migration_upgrade_calls_backfill():
    """`upgrade()` **必须调用** backfill —— 这条验的是**接线**，不是函数本身。

    上一轮我只测「`_backfill_asset_refs()` 这个函数能正确回填」，那**测不到
    「迁移有没有调它」**：把 upgrade() 里那行调用删掉，函数照样能跑、那条用例
    照样绿 —— 而发布产物就是个不 backfill 的迁移。这正是「变异靠别的用例才被
    抓」的典型。

    两条断言都用 `ast`，不用正则找那行字面 —— 正则会随格式变化失效：
      1. `upgrade()` 的函数体里有 `_backfill_asset_refs(...)` 的调用节点；
      2. **顺序**：它在 `add_column(...)` 之后（列还不存在时回填必然报错）。

    上一版这里还有一条 `assert stmts`（注释写着「只为防止变量被优化掉」）——
    那是一条**恒真断言**，正是本项目已被 policed 8 次的同一种形态，而且我明说
    它是恒真的就更不该留。现在顺序判定也走 ast（比较两个调用节点的 `lineno`），
    变量 `stmts` 没有别的用途，一并删掉。
    """
    import ast
    import inspect

    _0042 = _load_0042()
    tree = ast.parse(inspect.getsource(_0042.upgrade))

    def first_call(fname: str) -> int:
        """函数体里第一次调用 `fname(...)` 的行号；找不到返回 -1。

        裸调用（`fname(...)` → `ast.Name`）与带命名空间的调用
        （`op.fname(...)` → `ast.Attribute`）都认：`add_column` 走后者，
        `_backfill_asset_refs` 走前者，两种形态都要能查。
        """
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if (isinstance(f, ast.Name) and f.id == fname) or (
                    isinstance(f, ast.Attribute) and f.attr == fname):
                return node.lineno
        return -1

    add_at = first_call("add_column")
    backfill_at = first_call("_backfill_asset_refs")
    assert backfill_at > 0, "upgrade() 里没有调用 _backfill_asset_refs()"
    assert add_at > 0, "upgrade() 里没有调用 add_column()（本用例的前提）"
    assert add_at < backfill_at, (
        f"backfill 在第 {backfill_at} 行、add_column 在第 {add_at} 行 —— "
        f"顺序反了：列还没建就回填必然报错"
    )


# ---------------------------------------------------------------------------
# 11. 超长数字串 → 未捕获 ValueError → 500（真实缺陷的端到端防线）
# ---------------------------------------------------------------------------

# 造一个 5KB 的 `asset:<数字>` body。**5000 是刻意选的**：它跨过 CPython
# 3.11+ 的 4300 位 `int()` 上限（`sys.set_int_max_str_digits` 控制，
# CVV-2020 缓解项），所以它是「最小可复现体积」的代表值。判据来自
# `sys.get_int_max_str_digits()` 而不是从被测模块 import 什么常量 ——
# 那正是本项目登记过 11 次的恒真断言形态。
_5000 = "asset:" + "9" * 5000


async def _make_asset_example(c, api_id: int, name: str, body: str) -> int:
    """建一条**格式是 asset** 的模板。

    ⚠️ 不能直接用从 `test_asset_refs.py` import 进来的 `_make_example` ——
    那个 helper 把 `response_format` 写死成 `"json"`（它服务的是删除保护那组
    用例，格式对它们无所谓）。拿它建 asset 模板的话，`assets.py` / `mock.py`
    里那个 `if fmt == "asset"` 分支**根本进不去**，于是下面两条出货路径的
    用例会拿到一段普通文本然后照样绿 —— 断言看着在测「asset 出货」，实际
    测的是 json 出货。这正是「探针挑了必然安全的路径」的形态。

    `is_default=True`：mock 引擎只发**默认**模板，不设的话匹配到了 API 也
    取不到这条 body（第一版漏了它，表现为 mock 端点返回 404/非预期码）。
    """
    r = await c.post(
        f"/api/v1/apis/{api_id}/examples",
        headers=_bearer("alice"),
        json={"name": name, "response_format": "asset",
              "response_body": body, "is_default": True},
    )
    assert r.status_code == 201, f"建 asset 模板失败：{r.text}"
    return r.json()["id"]


def test_repro_shape_really_trips_cpython_digit_limit():
    """**前提自检**：5000 位确实能撞上 CPython 的上限。

    没有这条，下面那条端到端用例就有一个廉价的假绿方式：哪天 CPython 提高了
    上限（或项目在入口调了 `sys.set_int_max_str_digits`），缺陷不再复现，
    而「不是 500」那条断言**照样绿** —— 变成一条什么也没验的用例。
    这条让「缺陷仍可复现」本身变成被断言的事实。
    """
    import sys

    limit = sys.get_int_max_str_digits()
    assert limit != 0, "CPython 的位数上限被关掉了，本组用例的前提不成立"
    assert len("9" * 5000) > limit
    with pytest.raises(ValueError):
        int("9" * 5000)


async def _api_mockable(session, p: Project, path: str) -> Api:
    """建一条**能被 mock 引擎命中**的 API。

    ⚠️ 不能直接用 `test_asset_refs.py` 的 `_api`：那条不设 `directory_id`
    （默认 NULL），而 mock 的匹配查询按 `(project_id, directory_id, method,
    path)` 走 —— 建出来的行**匹配不上**，请求打过来就是 404。第一版就踩了
    这个：断言挂在 404 上，而 404 与「asset 出货对不对」毫无关系 ——
    一条恒绿的假绿（它甚至没走到被测分支）。

    `name` 也要给：日志/错误文案里用它。
    """
    a = Api(project_id=p.id, directory_id=0, method="GET", path=path,
            match_type="exact", name=path.strip("/"))
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


class TestOverlongDigitRuns:
    """`asset:` + 超过 10 位的数字串。

    缺陷：`extract_asset_refs` 对匹配到的数字串做无界 `int()`，而 Python
    3.11+ 对十进制串转整型有 4300 位上限 → `ValueError` 从 **ORM 事件
    监听器**里抛出（`models/example.py` 末尾注册的 `set` 事件），**不在
    任何 try/except 里** → 全局兜底 → **HTTP 500**。
    「任何项目成员用一个 5KB 的 body 就能稳定触发服务器错误」。

    修法：`_REF_RE` / `_STRICT_RE` 两条正则都把数字串限死在 10 位
    （`Asset.id` 是 INT，上限 `2**31-1 = 2147483647`）。10 位以上不是合法引用 ——
    库里不可能有那个 id，判「不是引用」是正确语义而非漏报。
    """

    async def test_post_overlong_body_is_not_500(self, session):
        """端到端：POST 那个 5000 位 body → **绝不是 500**。

        ⚠️ 断言写 `!= 500` 而不是 `== 201`：本组的职责是「不许 500」，
        而最终码由保存路径的分层决定（此处 `asset` 格式不进 64KB 内联闸门，
        实测 201）。把它钉成 201 会在别人合法地调整保存路径时变成假红 ——
        那正是「宣称宽于职责」的另一种形态。**但 500 必须显式排除**，
        否则 `500 != 500` 之外的口子（比如 200/204 也算通过）就漏了。
        """
        _, p = await _proj(session, "ovl")
        a = await _api(session, p, "/ovl")
        async with _client() as c:
            r = await c.post(f"/api/v1/apis/{a.id}/examples",
                             headers=_bearer("alice"),
                             json={"name": "超长", "response_format": "asset",
                                   "response_body": _5000})
        assert r.status_code != 500, (
            f"超长数字串把保存路径打成 500 了：{r.text[:300]}"
        )
        assert r.status_code in (200, 201, 400, 422), r.status_code
        # 响应体里不得出现 CPython 内部措辞
        assert "Exceeds the limit" not in r.text
        assert "set_int_max_str_digits" not in r.text

    async def test_overlong_body_does_not_break_delete_protection(self, session):
        """超长 body 的行**照样能落库、且派生列是 NULL**（不是半写状态）。

        这条守的是「修好之后没有引入新的不一致」：如果监听器被改成吞掉异常
        （`try/except` 一包了事），派生列会留成脏值或旧值，而自检工具会把
        这行报成不一致 —— 用户看到一条自相矛盾的自检报告。
        """
        _, p = await _proj(session, "ovl2")
        a = await _api(session, p, "/ovl2")
        session.add(ApiExample(api_id=a.id, name="超长", response_body=_5000))
        await session.commit()
        ex = (await session.execute(
            select(ApiExample).where(ApiExample.name == "超长"))).scalar_one()
        assert ex.asset_refs is None, ex.asset_refs
        # 自检不得把它报成不一致（body 里有 `asset:` 但判定是「无引用」，
        # SQL 粗筛会命中 `LIKE '%asset:%'`，Python 精确判必须把它排除掉）
        assert await find_unreconciled_examples(session, p.id) == []

    async def test_no_error_text_ever_contains_an_overlong_digit_run(self, session):
        r"""**超长数字串不得出现在任何错误文案里**（题面点名要的那条断言）。

        走两条真的会把它插进文案的路：
        1. `.../examples/{id}/image` 预览端点（`assets.py`）——
           `f"引用的资源 #{ref.asset_id} 不存在或已被删除"`
        2. mock 运行时（`mock.py`）—— 同一句文案
        两条的 `asset_id` 都来自 `parse_asset_ref`。限长之前，它们那条路上的
        超长串会先在 `int()` 抛 `ValueError`（CPython 原文），被各自的
        `except ValueError` 接住当成用户文案回显 —— 所以这条断言的不只是
        「没有 5000 位」，还包括「没有 CPython 的内部措辞」。

        判据用 `re.search(r"\d{40}")` 而不是「等于某个具体串」：40 位这个阈值
        远高于任何合法文案里的数字（资源 id ≤10 位、统计数 ≤3 位），
        又远低于 5000 位，两头都留了余量。
        """
        _, p = await _proj(session, "ovl3")
        a = await _api_mockable(session, p, "/ovl3")
        async with _client() as c:
            await _create_asset(c, p.id, "ovl3")
            eid = await _make_asset_example(c, a.id, "超长", _5000)
            # ⚠️ 端点是 `.../examples/{id}/image`（**不是** `.../assets/{id}/raw`
            # —— 后者是资源本身的字节出口，那条路上 `asset_id` 根本不存在）。
            # 我第一版写成了 `/raw`，拿到的是 FastAPI 路由未匹配的
            # `{"detail":"Not Found"}`（**不是**本 handler 的「响应不存在」）——
            # 断言挂在 404 上却与被测行为无关，又一次恒绿的假绿。
            raw = await c.get(f"/api/v1/projects/{p.id}/examples/{eid}/image",
                              headers=_bearer("alice"))
            mock = await c.get(f"/mock/{p.code}/ovl3")

        import re as _re

        long_digits = _re.compile(r"\d{40}")
        for label, resp in (("/raw", raw), ("mock", mock)):
            body = resp.text
            assert not long_digits.search(body), (
                f"{label} 的响应里出现了超长数字串：{body[:300]}"
            )
            for needle in ("Exceeds the limit", "set_int_max_str_digits"):
                assert needle not in body, f"{label} 泄露了 CPython 内部措辞：{needle}"
        # /raw 那条必须是受控错误（有 code、不是裸 500）
        assert raw.status_code == 400, raw.text
        assert raw.json()["message"] == ASSET_REF_ERROR_MSG
        # mock 运行时那条按渲染失败处理（规格 §6：对外 500 已脱敏，细节只进日志）
        assert mock.status_code == 500, mock.text
        assert mock.json()["message"] == ASSET_REF_ERROR_MSG
        assert mock.json()["code"] == "invalid_asset_body"


class TestParseRefParityWithExtract:
    """两条正则的判定必须一致（**只改一条不够**，这是本组的核心不变量）。

    纯函数层的逐档对照在 `test_asset_refs.py::TestParseImpliesExtract`；这里
    补的是**端到端那条同款**：模板存成 `asset` 格式后经 `/raw` 与 mock 两条
    出货路径，判定与保存时的 `extract` 不得分叉。分叉的后果是
    「列表说 0 处引用 / 运行时说要资源 #N」这类自相矛盾。
    """

    async def test_legal_id_still_ships_end_to_end(self, session):
        """合法 id 的出货路径**不受影响**（别把合法的也砍了）。

        对照组：与上面那条同一个 body 形态，只是数字串合法。少了它，
        「超长串被拒」可能是靠「asset 格式整体坏掉」实现的 ——
        那种实现同样能让上面那条绿，却把功能整个废掉。
        """
        _, p = await _proj(session, "oklegal")
        a = await _api_mockable(session, p, "/oklegal")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "oklegal")
            eid = await _make_asset_example(c, a.id, "引用", f"asset:{aid}")
            raw = await c.get(f"/api/v1/projects/{p.id}/examples/{eid}/image",
                              headers=_bearer("alice"))
            mock = await c.get(f"/mock/{p.code}/oklegal")
        # ⚠️ 这几条断言顺带证明**格式真的是 asset、且引用解析成功**：
        # json 格式的模板在 `/image` 上会回一段文本正文（不是 url 指针），
        # mock 上也不会 302。少了它们，一次「helper 把格式写回 json」的
        # 改动能让本组全部绿。
        assert raw.status_code == 200, raw.text
        assert raw.json() == {"kind": "url", "url": "http://x/a.png"}, raw.text
        # ⚠️ Location 是**资源自己的 URL**，不是资源 id —— 规格 §6「302 的
        # Location 必须原样」（url 型资源只 302、代抓才是 SSRF 原语）。
        # 我第一版断言「Location 里有 aid」，实测拿到的是 `http://x/a.png`：
        # 断言写错了，而它**照样红**，说明这条当时真的在跑；改的是断言不是代码。
        assert mock.status_code == 302, mock.text
        assert mock.headers["location"] == "http://x/a.png", mock.headers
        assert aid > 0   # 资源确实建出来了（前提自检）

    async def test_max_int_digit_id_is_accepted_end_to_end(self, session):
        r"""10 位（合法区间上限）在**保存**与**解析**两侧都放行。

        造法：先用 `Asset(id=…)` 显式定一个 10 位 id（自增给不出这么大的值，
        而 `mockapi_test` 的列是 INT，实际存不下 —— 所以这条只验**解析**
        侧：`_STRICT_RE` 认下它、`extract` 抽出它，不去真造库里那一行）。
        为什么要这条：只测「1 位、2 位」的话，一个把量词写成 `\d{0,1}` 的变异
        在小 id 上**看不出来**，而它恰好会在真实 id 增长后炸。

        上界取 **10 位 = `2**31-1`**：`Asset.id` 是 `Column(Integer)`，MySQL
        INT 最大 2147483647。曾用 19 位（BIGINT）—— 那是把更宽的整数类型套在
        INT 列上，会让 11~19 位本不该存在的串仍算引用（过拦，方向仍安全）。
        """
        from app.services.asset_refs import parse_asset_ref

        big = 2**31 - 1                      # 2147483647，10 位（INT 上限）
        assert len(str(big)) == 10
        assert parse_asset_ref(f"asset:{big}") == big
        assert extract_asset_refs(f'asset:{big}') == [big]
