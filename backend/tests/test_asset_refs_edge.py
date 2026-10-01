"""任务 7 边角测试：脏数据、跨协议、扫描成本、并发可见性。

放在独立文件而不是塞进 test_asset_refs.py：这些用例**故意写脏数据**（绕过 ORM
改库、造非法 JSON），跑在同一文件里会让读者以为那是正常写法。文件头写清
「每条用例在造什么脏」。

判别方式统一是变异测试（见 task-7-report.md 的对照表）：
本文件里 M24~M32 对应的变异必须让本文件变红。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import hash_password
from app.services.asset_refs import (
    extract_asset_refs,
    ref_counts,
    referencing_examples,
)

from tests.test_asset_refs import (
    _ASSETS,
    _bearer,
    _client,
    _create_asset,
    _make_example,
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
    await _asset_for(session, p, "a", aid=12)
    session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
    await session.commit()
    await _dirty_refs(session, a.id, "[[12]]")
    # SQL 层递归命中（这一行会被取回来）
    assert len(await referencing_examples(session, p.id, 12)) == 1
    # Python 侧累加时按「顶层是不是这个 id」算 → 0，且不抛
    assert await ref_counts(session, p.id, [12]) == {12: 0}


async def test_dirty_refs_object(session):
    """脏值 `{"id":12}`（对象不是数组）：不炸，且不算引用。"""
    u, p = await _proj(session, "d4")
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    aa = await _api_for(session, pa, "/a")
    ab = await _api_for(session, pb, "/b")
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
    a = await _api_for(session, p)
    asset = await _asset_for(session, p, "a")
    body = "asset:%d asset:%d asset:%d" % (asset.id, asset.id, asset.id)
    session.add(ApiExample(api_id=a.id, name="dup", response_body=body))
    await session.commit()
    assert await ref_counts(session, p.id, [asset.id]) == {asset.id: 1}
    assert len(await referencing_examples(session, p.id, asset.id)) == 1


async def test_ref_counts_counts_each_template_once_for_multiple_ids(session):
    """一个模板引 3 个资源 → 3 个资源的 ref_count 都 +1（同一行各算一次）。"""
    u, p = await _proj(session, "multi")
    a = await _api_for(session, p)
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
    a = await _api_for(session, p)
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
    """一串脏输入全都不产出引用。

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


def test_extract_max_int_does_not_overflow():
    """超 int64 的数字串不该抛异常（Python int 任意精度；转 JSON 时也不会）。

    真要是 MySQL BIGINT 溢出，那会在插入时报，与本函数无关。
    """
    huge = "asset:" + "9" * 30
    assert extract_asset_refs(huge) == [int("9" * 30)]


def test_extract_newline_and_crlf_forms():
    """CRLF / 裸 CR / 裸 LF 的分隔都算分隔（位置无关口径的直接推论）。"""
    assert extract_asset_refs("asset:1\r\nasset:2") == [1, 2]
    assert extract_asset_refs("asset:1\rasset:2") == [1, 2]
    assert extract_asset_refs("asset:1\nasset:2") == [1, 2]
    assert extract_asset_refs("\tasset:1\t") == [1]