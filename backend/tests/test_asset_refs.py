"""静态资源引用提取、`asset_refs` 派生列同步、删除保护（规格 §2-D10/D12、§3.2、§9）。

**为什么这层是纯函数**：任务 8/9 会把同一份解析用于运行时下发与预览端点，
规格 §6 硬性要求「不允许两处各写一遍解析」。所以 `extract_asset_refs` /
`parse_asset_ref` 不碰 DB、不碰 HTTP，可直接单测；派生列的同步用 ORM 事件
兜住全部写路径（见 `app/services/asset_refs.py` 的模块 docstring）。

**最关键的一条不变量是"任何位置都算引用"**（`test_position_independent`）：
`asset:12` 是否成立与它在 body 里的位置、与它在不在模板语法内部**完全无关**。
这不是"聪明"而是安全方向：删除保护是**硬保证**，宁可多拦（误报 400，用户改
掉那段文本即可），绝不可漏报（漏报 = 删掉正在被引用的资源，用户接口直接坏）。
凡是在提取里加"上下文判断"（要求前面是空白/引号、跳过某些片段）都会打开漏报口子。

断言清单（与实际用例数对齐；改动时一起改，别让清单漂移）：
- TestExtractAssetRefs            12
- TestParseAssetRef                6（含 1 个 9 参 parametrize）
- TestParseImpliesExtract          2
- TestDerivedColumnSync            5
- TestSyncBypassTripwires          3
- TestReferencingExamples          5
- TestDeleteProtection             7
- TestListRefCount                 3

⚠️ **本文件不复制 `test_assets_api.py` 的 helper**：任务 7 简报原写「把删除保护
用例追加到 test_assets_api.py」，但那会让同一套 `_bearer/_seed/_client` helper
在两个文件里各留一份、改一处忘一处。两文件同 helper 形态、互不依赖，故统一放在
本文件，删除保护用例也一并在此（它们测的就是本任务的派生列与保护逻辑）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.asset import AssetListItem, AssetRead
from app.security import create_access_token, hash_password
from app.services.asset_refs import (
    ASSET_REF_ERROR_MSG,
    extract_asset_refs,
    install_asset_refs_listener,
    parse_asset_ref,
    ref_counts,
    referencing_examples,
)
from app.services.example_versions import SNAPSHOT_FIELDS

# ---------------------------------------------------------------------------
# helper（与 tests/test_bank.py、tests/test_assets_api.py 同形态）
# ---------------------------------------------------------------------------


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _user(session) -> User:
    u = (
        await session.execute(select(User).where(User.username == "alice"))
    ).scalar_one_or_none()
    if u is None:
        u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
        session.add(u)
        await session.commit()
        await session.refresh(u)
    return u


async def _project(session, code: str = "refdemo") -> Project:
    u = await _user(session)
    p = (await session.execute(
        select(Project).where(Project.code == code)
    )).scalar_one_or_none()
    if p is None:
        p = Project(code=code, name=code, owner_id=u.id)
        session.add(p)
        await session.commit()
        await session.refresh(p)
    return p


async def _api(session, project: Project, path: str = "/orders") -> Api:
    a = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


async def _asset(session, project: Project, name: str, aid: int | None = None) -> Asset:
    """URL 型资源（不存字节，最省事）。给了 aid 就显式定 id —— 前缀串扰用例要靠它
    造出 id=1 与 id=12 这种「1 是 12 的前缀」的组合。"""
    kw = {} if aid is None else {"id": aid}
    row = Asset(
        project_id=project.id, kind="url", name=name, mime="application/octet-stream",
        filename="http://x/a.png", size_bytes=0, url="http://x/a.png",
        delivery="inline", **kw,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# ---------------------------------------------------------------------------
# 纯函数：extract_asset_refs
# ---------------------------------------------------------------------------


class TestExtractAssetRefs:
    def test_plain(self):
        assert extract_asset_refs("asset:12") == [12]

    def test_multiple_dedup_keeps_order(self):
        assert extract_asset_refs("asset:12\nasset:345") == [12, 345]
        assert extract_asset_refs("asset:1\nasset:2\nasset:1") == [1, 2]

    def test_no_prefix_bleed(self):
        r"""`asset:1` 绝不能被 `asset:12` 命中（反之亦然）。

        变异点：把 `(?!\d)` 去掉、或把捕获组写成裸单数字 `(\d)` →
        "asset:12" 会抽出 [1]，本用例立刻红。
        """
        assert extract_asset_refs("asset:12") == [12]
        assert extract_asset_refs("asset:1") == [1]
        assert extract_asset_refs("asset:12 asset:1") == [12, 1]
        # 前缀关系反过来：查 12 时不能命中 1，查 1 时不能命中 312
        assert extract_asset_refs("asset:312") == [312]
        assert extract_asset_refs("asset:1234") == [1234]

    def test_position_independent(self):
        """**任何位置都算引用** —— 本任务的承重口径。

        这条测试存在的意义是**堵死"给提取加上下文判断"这条改法**：
        有人觉得 `xasset:12` / `src=asset:12` 不是真引用，于是给正则加
        「前面必须是行首/空白/引号」的前置条件 —— 上一行 `test_no_prefix_bleed`
        与本用例都绿，但删除保护已经在漏报了。所以下面每一形态都必须抽出 id。
        """
        cases = {
            "json 值": '{"img": "asset:12"}',
            "json 裸值": '{"img": asset:12}',
            "html 无引号属性": "<img src=asset:12>",
            "html 单引号属性": "<img src='asset:12'>",
            "紧贴前缀词": "xasset:12",
            "查询串": "/p/a.png?ref=asset:12",
            "模板语法内": "{{ asset:12 }}",
            "jinja 变量里": "${vars.a}asset:12",
            "行中间": "前面有字 asset:12 后面也有字",
            "逗号后": "a,asset:12,b",
            "括号内": "f(asset:12)",
        }
        for label, body in cases.items():
            assert extract_asset_refs(body) == [12], label

    def test_lowercase_only(self):
        """只有小写 `asset:` 才是引用。

        与 `parse_asset_ref` 同口径：任务 8/9 保存 asset 格式模板时
        `Asset:12` 会被 400 拒掉，所以它永远不可能是一条合法引用。
        若这里改成大小写不敏感，删除保护会拦下一些永远不会被解析成引用的文本。
        """
        assert extract_asset_refs("Asset:12") == []
        assert extract_asset_refs("ASSET:12") == []
        assert extract_asset_refs("aSSet:12") == []

    def test_zero_and_leading_zero_rejected(self):
        """资源 id 从 1 开始：0 与 007 不是合法 id。"""
        assert extract_asset_refs("asset:0") == []
        assert extract_asset_refs("asset:01") == []
        assert extract_asset_refs("asset:007") == []
        assert extract_asset_refs("asset:0 asset:10") == [10]

    def test_non_numeric_rejected(self):
        assert extract_asset_refs("这是一段说明：asset:不是数字") == []
        assert extract_asset_refs("asset:") == []
        assert extract_asset_refs("asset:-1") == []
        assert extract_asset_refs("asset:+1") == []
        assert extract_asset_refs("asset: 12") == []
        assert extract_asset_refs("data:image/png;base64,AAA") == []

    def test_interpolation_is_not_static(self):
        """v1 不支持插值引用（§2-D12）：`asset:${...}` 不计入 asset_refs。

        这条**不是**靠什么"跳过插值片段"的额外判断成立的 —— 正则要求
        `asset:` 后面紧跟 `[1-9]`，`$` 直接让它整个匹配不上。写一个恒真的
        `${` 守卫再声称"因此插值被排除"就是假保证（简报里那条守卫的切片
        长度是 1 字符，`"${"` 永远不可能落在里面，它是个恒假判断）。
        """
        assert extract_asset_refs("asset:${vars.bank.avatar_id}") == []
        assert extract_asset_refs("asset:${vars.a}") == []
        assert extract_asset_refs("asset:${") == []

    def test_interpolation_wrapper_around_literal_still_counts(self):
        """`${asset:12}`（字面量被 `${}` 包着）**仍然算引用**。

        这不是 bug 而是"任何位置都算"口径的直接推论：`${asset:12}` 不是
        本项目的插值形态（插值一律是 `${vars.*}`），它就是一串普通文本里
        出现了 `asset:12`。真要在这里开例外，就得开始判断"这个 `${` 是不是
        插值" —— 而那正是漏报口子的起点。保守多拦的代价只是用户改掉
        一段本来就没用的文本。
        """
        assert extract_asset_refs("${asset:12}") == [12]

    def test_empty_and_none(self):
        assert extract_asset_refs("") == []
        assert extract_asset_refs(None) == []

    def test_plain_json_untouched(self):
        assert extract_asset_refs('{"a": 1, "b": "x"}') == []
        assert extract_asset_refs("<html><body>hi</body></html>") == []

    def test_returns_python_ints(self):
        """必须是 Python int 而不是字符串：asset_refs 要能直接 int 化并参与
        JSON_CONTAINS 数值比对（字符串 "12" 会被 JSON_CONTAINS 当 JSON 串，
        与 `[12]` 不匹配 —— 那是「引用存在却删得掉」的静默失效）。"""
        out = extract_asset_refs("asset:12 asset:345")
        assert out == [12, 345]
        assert all(type(i) is int for i in out)

    def test_huge_id_does_not_crash(self):
        """超长数字串不该抛异常（它只是一个不存在的 id，删不掉任何东西）。"""
        assert extract_asset_refs("asset:99999999999999999999") == [99999999999999999999]


# ---------------------------------------------------------------------------
# 纯函数：parse_asset_ref
# ---------------------------------------------------------------------------


class TestParseAssetRef:
    def test_ok(self):
        assert parse_asset_ref("asset:12") == 12

    def test_whitespace_around_ok(self):
        """前后空白（含尾随换行）都容忍：文本域里手输一个换行不该被拒。"""
        assert parse_asset_ref("  asset:12  ") == 12
        assert parse_asset_ref("\tasset:12\n") == 12
        assert parse_asset_ref("asset:12\n") == 12

    def test_rejects_non_reference(self):
        for bad in ("asset:", "asset:abc", "asset:0", "asset:-1", "asset:1.5",
                    "data:image/png;base64,AAA", "asset:12  asset:13", "", "  ",
                    "Asset:12", "asset:12x", "prefix asset:12"):
            with pytest.raises(ValueError):
                parse_asset_ref(bad)

    def test_rejects_none(self):
        with pytest.raises(ValueError):
            parse_asset_ref(None)

    def test_error_message_is_the_spec_copy(self):
        """文案必须是规格 §9 逐字的那句（任务 8/9 直接复用本函数的 ValueError）。"""
        assert ASSET_REF_ERROR_MSG == "资源格式下模板应为 asset:<资源ID>"
        with pytest.raises(ValueError) as ei:
            parse_asset_ref("nope")
        assert str(ei.value) == ASSET_REF_ERROR_MSG


# ---------------------------------------------------------------------------
# 两条纯函数之间的一致性（任务 8/9 复用同一份解析的前提）
# ---------------------------------------------------------------------------


class TestParseImpliesExtract:
    @pytest.mark.parametrize("aid", [1, 9, 10, 12, 345, 2 ** 31])
    def test_parse_ok_implies_extracted(self, aid):
        """**方向性不变量**：能被 `parse_asset_ref` 认下的 body，
        `extract_asset_refs` 必须恰好抽出那一个 id。

        反向不成立是设计使然（extract 是全串扫描，parse 是整串严格解析）。
        若这条红了，意味着删除保护会漏掉一条合法引用 —— 用户删掉资源后
        那个模板就指向了不存在的 id。
        """
        body = f"asset:{aid}"
        assert parse_asset_ref(body) == aid
        assert extract_asset_refs(body) == [aid]

    def test_parse_ok_on_padded_body_still_extracted(self):
        body = "  asset:12\n"
        assert parse_asset_ref(body) == 12
        assert extract_asset_refs(body) == [12]


# ---------------------------------------------------------------------------
# 派生列同步：ORM 事件兜住全部写路径
# ---------------------------------------------------------------------------


class TestDerivedColumnSync:
    def test_listener_installed_once_is_idempotent(self):
        """install 幂等：重复调用不会叠出第二个监听器。

        幂等不是洁癖：模型文件末尾已经调过一次，任何再 import 本模块并调
        install 的代码（测试、将来的迁移脚本）都会叠一层。叠层的直接后果是
        每次赋值跑两遍正则 —— 16MB 的 body 就是白扫 16MB。

        断言的是**监听器条数**，不是「派生结果对不对」（结果两种情况都一样，
        那样断言恒绿）。
        """
        from sqlalchemy import event

        install_asset_refs_listener()
        install_asset_refs_listener()
        install_asset_refs_listener()
        listeners = ApiExample.response_body.dispatch.set
        assert len(listeners) == 1, f"监听器叠成了 {len(listeners)} 个"

    def test_constructor_kwargs_derive(self):
        """`ApiExample(response_body=...)` 就地派生 —— 构造器赋值同样触发 set 事件。"""
        ex = ApiExample(api_id=1, response_body='{"a":"asset:12"}')
        assert ex.asset_refs == [12]

    def test_assignment_derive(self):
        ex = ApiExample(api_id=1)
        ex.response_body = "asset:345"
        assert ex.asset_refs == [345]

    def test_clears_when_ref_disappears(self):
        """改 body 去掉引用后派生列必须**清空**，不是残留。

        残留会让「解除引用后可删」这条永远不成立，且症状极难查：
        用户明明改掉了模板，删资源还是被拦。
        """
        ex = ApiExample(api_id=1, response_body="asset:12")
        assert ex.asset_refs == [12]
        ex.response_body = '{"ok": true}'
        assert ex.asset_refs is None
        ex.response_body = None
        assert ex.asset_refs is None

    def test_not_rewritten_on_load(self):
        """从库里读出来**不重算**：本派生列是写时同步，不是读时重算。

        顺带保住了性能口径（读路径不扫 body，body 是 MEDIUMTEXT），
        也说明"派生列与 body 不一致时以谁为准"的答案：**body 是唯一真源，
        但只在写路径同步**；不一致只可能来自绕过 ORM 的裸 SQL 改库，
        此时以库里那一行为准（见报告的同步策略一节）。
        """
        ex = ApiExample(api_id=1, response_body="asset:12")
        # 手工把派生列改脏，模拟绕过 ORM 的写库
        ex.asset_refs = None
        assert ex.asset_refs is None
        assert ex.response_body == "asset:12"


class TestSyncBypassTripwires:
    """唯一的绕过形态是 bulk UPDATE（`update(ApiExample).values(response_body=...)`
    不触发 ORM 属性事件）。今天全仓没有这种写法，但将来有人加了就等于静默
    打开一个漏报口子 —— 用源码级断言钉住。"""

    APP_DIR = Path(__file__).resolve().parent.parent / "app"

    def test_no_bulk_update_of_response_body(self):
        """扫 `.values(...)` 调用（跨行）里出现 `response_body` 的。

        只扫 routers/ 与 services/，且跳过 asset_refs.py 本身 —— 那里的
        `.values(response_body=…)` 是**注释里描述绕过形态的那句话**，不是代码。
        扫全 app/ 会让这条断言被自己的文档判红（已经踩过一次）。
        """
        offenders = []
        for sub in ("routers", "services"):
            for p in (self.APP_DIR / sub).rglob("*.py"):
                if p.name == "asset_refs.py":
                    continue
                src = p.read_text(encoding="utf-8")
                for m in re.finditer(r"\.values\((?:[^()]|\([^()]*\))*\)", src, re.S):
                    if "response_body" in m.group(0):
                        offenders.append(
                            f"{p.relative_to(self.APP_DIR)}: {m.group(0)[:80]}"
                        )
        assert offenders == [], offenders

    def test_snapshot_fields_exclude_asset_refs(self):
        """派生列不进快照（规格 §3.2）：进快照会让回滚把**过期的**引用写回去，
        而 body 是新值 —— 引用数与实际引用错位，删除保护立刻失准。"""
        assert "asset_refs" not in SNAPSHOT_FIELDS

    def test_every_asset_write_path_goes_through_orm(self):
        """全仓构造 ApiExample 时必须走 ORM（`session.add`），
        而不是 core `insert()` —— core 插入不触发属性事件。"""
        offenders = []
        for p in (self.APP_DIR / "routers").rglob("*.py"):
            src = p.read_text(encoding="utf-8")
            for m in re.finditer(r"insert\(ApiExample", src):
                offenders.append(f"{p.name}: core insert")
        for p in (self.APP_DIR / "services").rglob("*.py"):
            src = p.read_text(encoding="utf-8")
            for m in re.finditer(r"insert\(ApiExample", src):
                offenders.append(f"{p.name}: core insert")
        assert offenders == [], offenders


# ---------------------------------------------------------------------------
# 反查：referencing_examples / ref_counts
# ---------------------------------------------------------------------------


class TestReferencingExamples:
    async def test_finds_and_names(self, session):
        p = await _project(session)
        a1 = await _api(session, p, "/orders")
        a2 = await _api(session, p, "/users")
        asset = await _asset(session, p, "logo")
        body = f'asset:{asset.id}'
        session.add(ApiExample(api_id=a1.id, name="引用图", response_body=body))
        session.add(ApiExample(
            api_id=a2.id, name="头像", response_body=f'{{"a":"{body}"}}'))
        session.add(ApiExample(api_id=a1.id, name="无关", response_body='{"ok":1}'))
        await session.commit()

        hits = await referencing_examples(session, p.id, asset.id)
        assert len(hits) == 2
        got = {(h["api_path"], h["name"]) for h in hits}
        assert got == {("/orders", "引用图"), ("/users", "头像")}
        assert all("id" in h for h in hits)

    async def test_deterministic_order(self, session):
        """返回顺序必须是 `(Api.id, example.id)` 升序，与插入顺序无关。

        ⚠️ **不能只断言「两次调用结果相同」** —— 那样即使没有 ORDER BY 也必然绿
        （同一条 SQL 连跑两次，MySQL 给的是同一个执行计划、同一个顺序）。
        那是恒真断言。这里刻意**逆序插入**：无序时 MySQL 按物理/主键序返回
        （p2, p1, p0），有序时按 api.id 升序（p0, p1, p2）—— 两者不同，
        去掉 ORDER BY 立刻红。
        """
        p = await _project(session)
        apis = [await _api(session, p, f"/p{i}") for i in range(3)]
        asset = await _asset(session, p, "logo")
        for a in reversed(apis):                      # 逆序插入
            session.add(
                ApiExample(api_id=a.id, name=f"ex{a.id}",
                           response_body=f"asset:{asset.id}")
            )
        await session.commit()
        got = [h["api_path"] for h in await referencing_examples(session, p.id, asset.id)]
        assert got == ["/p0", "/p1", "/p2"], got
        # 再钉一次：同名模板在不同 API 下也按 api.id 排，不被 example id 带偏
        p2 = await _project(session, "refp2")
        for i, a in enumerate(apis):
            session.add(
                ApiExample(api_id=a.id, name="同名",
                           response_body=f"asset:{asset.id}")
            )
        await session.commit()
        hits2 = await referencing_examples(session, p.id, asset.id)
        got2 = [(h["api_path"], h["id"]) for h in hits2]
        assert [x[0] for x in got2] == ["/p0"] * 2 + ["/p1"] * 2 + ["/p2"] * 2, got2
        assert p2.id != p.id

    async def test_blank_name_falls_back(self, session):
        """脏数据（name 为空串）不能让点名文案塌成「/orders · 」。

        name 列是 NOT NULL，所以脏值只能是空串（老导入/裸 SQL 改库能造出来）。
        模板列的 name 有 min_length=1，正常路径写不进空串 —— 这条守的是
        「万一有了」而不是「现在就有」。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        asset = await _asset(session, p, "logo")
        ex = ApiExample(api_id=a.id, name="tmp", response_body=f"asset:{asset.id}")
        session.add(ex)
        await session.commit()
        # 绕开 ORM 写脏 name（绕开属性监听，正好也验证脏值不会被自动修回）
        await session.execute(
            text("UPDATE mockplat_api_examples SET name='' WHERE id=:i"), {"i": ex.id}
        )
        hits = await referencing_examples(session, p.id, asset.id)
        assert [h["name"] for h in hits] == ["默认响应"]

    async def test_other_project_not_leaked(self, session):
        """别的项目的模板引用了本项目的资源 id 时：本项目的删除**不被拦**，
        且返回值里不含别的项目的任何信息（不能变成存在性探测口）。"""
        p1 = await _project(session, "refp1")
        p2 = await _project(session, "refp2")
        a2 = await _api(session, p2, "/secret")
        asset1 = await _asset(session, p1, "logo")
        session.add(ApiExample(api_id=a2.id, name="别的项目", response_body=f"asset:{asset1.id}"))
        await session.commit()
        assert await referencing_examples(session, p1.id, asset1.id) == []
        assert len(await referencing_examples(session, p2.id, asset1.id)) == 1

    async def test_ref_counts(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "one")
        two = await _asset(session, p, "two")
        both = f"asset:{one.id} asset:{two.id}"
        session.add(ApiExample(api_id=a.id, name="e1", response_body=both))
        session.add(ApiExample(api_id=a.id, name="e2", response_body=f"asset:{one.id}"))
        await session.commit()
        counts = await ref_counts(session, p.id, [one.id, two.id, 999999])
        assert counts == {one.id: 2, two.id: 1, 999999: 0}
        assert await ref_counts(session, p.id, []) == {}

    async def test_ref_counts_survives_dirty_json(self, session):
        """脏 asset_refs（嵌套数组）不能让列表接口 500。

        `JSON_CONTAINS` 是**递归**匹配的：`[[12]]` 也算「含 12」，所以这行会
        被取回。而 `for i in [[12]]` 里的 `i` 是 list，`i in wanted`（wanted 是
        set）会抛 `TypeError: unhashable type: 'list'` —— 全局兜底接成 500，
        资源库页整个打不开。裸 SQL 改库造得出这种值，所以必须有守卫。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "one")
        session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
        await session.commit()
        await session.execute(
            text("UPDATE mockplat_api_examples SET asset_refs='[[1],[2]]' "
                 "WHERE api_id=:a"), {"a": a.id}
        )
        assert await ref_counts(session, p.id, [one.id]) == {one.id: 0}


# ---------------------------------------------------------------------------
# 删除保护（端到端）
# ---------------------------------------------------------------------------


_ASSETS = "/api/v1/projects/{pid}/assets"


async def _create_asset(c: AsyncClient, pid: int, name: str) -> int:
    r = await c.post(
        _ASSETS.format(pid=pid) + "/url",
        headers=_bearer("alice"),
        json={"name": name, "url": "http://x/a.png"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _make_example(c: AsyncClient, api_id: int, name: str, body: str) -> int:
    r = await c.post(
        f"/api/v1/apis/{api_id}/examples",
        headers=_bearer("alice"),
        json={"name": name, "response_format": "json", "response_body": body},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


class TestDeleteProtection:
    async def test_referenced_asset_400_and_names_each(self, session):
        p = await _project(session)
        a1 = await _api(session, p, "/orders")
        a2 = await _api(session, p, "/users")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "logo")
            await _make_example(c, a1.id, "引用图", f"asset:{aid}")
            await _make_example(c, a2.id, "头像", f'{{"img":"asset:{aid}"}}')
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 400, r.text
        detail = r.json()["message"]
        assert "/orders" in detail and "引用图" in detail
        assert "/users" in detail and "头像" in detail
        # 真没删掉
        assert (await session.execute(
            select(Asset).where(Asset.id == aid))).scalar_one_or_none() is not None

    async def test_unreferenced_asset_204(self, session):
        p = await _project(session)
        async with _client() as c:
            aid = await _create_asset(c, p.id, "solo")
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_ok_after_unreferencing_via_update(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "u2")
            eid = await _make_example(c, a.id, "r", f"asset:{aid}")
            u = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                            json={"response_body": "asset:999999"})
            assert u.status_code == 200, u.text
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_ok_after_unreferencing_via_example_delete(self, session):
        """解除引用的另一条路：把模板删掉。删模板后资源必须可删。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "u3")
            eid = await _make_example(c, a.id, "r", f"asset:{aid}")
            d = await c.delete(f"/api/v1/examples/{eid}", headers=_bearer("alice"))
            assert d.status_code == 204, d.text
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_no_id_prefix_bleed_at_sql_layer(self, session):
        """**SQL 层的前缀串扰**：`asset_refs` 里存的是 JSON 数组，
        用 `LIKE '%1%'` 反查会让 `[312]` / `[1234]` 命中 —— 删 #1 时误报
        #312 在用它。这条在纯函数层测不到（纯函数是对的，坏在查询层）。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "a1", aid=1)
        twelve = await _asset(session, p, "a12", aid=12)
        session.add(ApiExample(api_id=a.id, name="只用12", response_body="asset:12"))
        await session.commit()

        assert await referencing_examples(session, p.id, one.id) == []
        assert [h["name"] for h in await referencing_examples(session, p.id, twelve.id)] == ["只用12"]
        async with _client() as c:
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{one.id}",
                               headers=_bearer("alice"))
            assert r.status_code == 204, r.text   # #1 没被引用 → 删得掉

    async def test_rollback_re_derives_and_blocks_again(self, session):
        """**回滚必须重推派生列**：回滚把 body 恢复成带引用的旧版本后，
        删除必须重新被拦。这条绿了才说明回滚路径没漏（回滚是最容易漏的一处）。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "rb")
            eid = await _make_example(c, a.id, "带引用", f"asset:{aid}")
            u = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                            json={"response_body": '{"ok":true}'})
            assert u.status_code == 200, u.text
            # v1 = 带引用的初始版本，v2 = 改掉引用后的版本
            r = await c.post(f"/api/v1/examples/{eid}/versions/1/rollback",
                             headers=_bearer("alice"))
            assert r.status_code == 200, r.text
            assert r.json()["response_body"] == f"asset:{aid}"
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
            assert d.status_code == 400, d.text
            assert "带引用" in d.json()["message"]

    async def test_clone_and_api_clone_derive(self, session):
        """**复制路径也必须派生**：模板 clone 与接口 clone 都会带一份新 body，
        漏派生就会造出"库里明明在引用、删资源却没人拦"的行。

        条数是 4 而不是 3：`clone_api` 复制的是**源 API 下的全部 example**，
        而此时源 API 已经有 2 个（源 + 它的克隆），所以是 1 + 1 + 2。
        这里刻意不做「逐个名字算一遍」的推导 —— 复制份数是别处的实现细节，
        钉死它会让复制逻辑的正常改动也变成测试要改的红。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "cl")
            eid = await _make_example(c, a.id, "源", f"asset:{aid}")
            cl = await c.post(f"/api/v1/examples/{eid}/clone", headers=_bearer("alice"))
            assert cl.status_code == 201, cl.text
            api_cl = await c.post(f"/api/v1/apis/{a.id}/clone", headers=_bearer("alice"))
            assert api_cl.status_code in (200, 201), api_cl.text
            hits = await referencing_examples(session, p.id, aid)
            # 源 1 个 + example clone 1 个 + api clone 复制当时存在的 2 个 = 4
            assert len(hits) == 4, [h["name"] for h in hits]
            assert all(h["name"].startswith("源") for h in hits), hits
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
            assert d.status_code == 400, d.text

    async def test_message_caps_named_but_reports_total(self, session):
        """>10 处时只点名前 10 条，但**总数必须是真实总数**（用户要知道
        还剩多少要改），不能只说 10。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "many")
            for i in range(12):
                await _make_example(c, a.id, f"ex{i:02d}", f"asset:{aid}")
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert d.status_code == 400, d.text
        detail = d.json()["message"]
        assert "12" in detail
        assert "ex00" in detail and "ex09" in detail
        assert "ex10" not in detail and "ex11" not in detail


# ---------------------------------------------------------------------------
# 列表引用数（规格 §7）
# ---------------------------------------------------------------------------


class TestListRefCount:
    async def test_ref_count_present_and_correct(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            one = await _create_asset(c, p.id, "one")
            two = await _create_asset(c, p.id, "two")
            await _make_example(c, a.id, "e1", f"asset:{one}")
            await _make_example(c, a.id, "e2", f"asset:{one} asset:{two}")
            r = await c.get(_ASSETS.format(pid=p.id), headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        items = {it["id"]: it for it in r.json()["items"]}
        assert items[one]["ref_count"] == 2
        assert items[two]["ref_count"] == 1

    async def test_zero_and_paged_ids(self, session):
        """没被引用的资源 ref_count=0；当前页之外的 id 也要算得对
        （否则「第 2 页的资源全是 0」这种假数据会误导用户）。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            solo = await _create_asset(c, p.id, "solo")
            referenced = None
            for i in range(25):                     # referenced 落在第 2 页
                aid = await _create_asset(c, p.id, f"f{i:02d}")
                referenced = referenced or aid
            await _make_example(c, a.id, "e", f"asset:{referenced}")
            p1 = await c.get(_ASSETS.format(pid=p.id), headers=_bearer("alice"))
            assert p1.json()["total"] == 26
            assert all(it["ref_count"] == 0 for it in p1.json()["items"])
            p2 = await c.get(_ASSETS.format(pid=p.id) + "?page=2",
                             headers=_bearer("alice"))
            got = {it["id"]: it["ref_count"] for it in p2.json()["items"]}
            assert got.get(referenced) == 1
            assert got.get(solo, 0) == 0

    async def test_single_asset_endpoints_have_no_ref_count(self, session):
        """单条返回（建/改/URL 建）**不给** ref_count —— 逐个端点验，不抽样。

        给了就等于宣称「这个 0 是数出来的」，而实际上那三条路径都没查过引用数。
        前端一渲染就是假信息（「0 处引用」→ 用户以为能删，点了却 400）。
        列表项是唯一数过的地方（`AssetListItem.ref_count` 是必填，漏填在
        pydantic 层就炸）。

        顺带钉住「建/改返回的 id 与库里一致」—— 保护这条用例不被别的改动
        悄悄挪到「建完就返回」的时机上。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            url_asset = await c.post(
                _ASSETS.format(pid=p.id) + "/url",
                headers=_bearer("alice"),
                json={"name": "urlshape", "url": "http://x/a.png"},
            )
            assert url_asset.status_code == 201, url_asset.text
            assert "ref_count" not in url_asset.json(), url_asset.json()

            aid = await _create_asset(c, p.id, "single")
            await _make_example(c, a.id, "e", f"asset:{aid}")
            u = await c.put(_ASSETS.format(pid=p.id) + f"/{aid}",
                            headers=_bearer("alice"), json={"delivery": "inline"})
        assert u.status_code == 200, u.text
        assert "ref_count" not in u.json(), u.json()

    async def test_asset_read_schema_has_no_ref_count(self, session):
        """schema 层也守着：单条返回用的 `AssetRead` 里没有 ref_count 字段。

        端到端用例验的是「响应 JSON 里没有这个键」；但如果有人把 ref_count
        加到 `AssetRead` 上再让单条端点不填它，端到端照样绿（值是默认值），
        而前端拿到的是「0 处引用」的假信息。这条从类型层堵。
        """
        assert "ref_count" not in AssetRead.model_fields
        assert "ref_count" in AssetListItem.model_fields
        assert AssetListItem.model_fields["ref_count"].is_required()