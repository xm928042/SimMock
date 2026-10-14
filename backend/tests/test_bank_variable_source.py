"""变量「来源」收窄为受控枚举（2026-10-12，用户拍定）。

背景：`mockplat_bank_variables.source` 自 0037 起存的是**写入来源**——手动建的是
「手动」，请求期写回存的是**操作名**（截断 20 字符）。那个语义有两个用户可见的后果：

1. 来源列出现「测试」「登录接口」这类值（用户要的是「这东西哪来的」，不是
   「哪个操作写的」）；
2. 「来源」筛选的选项是 `SELECT distinct source` 动态取的，项目里没有接口写回的
   变量时下拉只剩「手动」一项，**筛选等于失效**（用户 2026-10-12 实测报的就是这个）。

本次把 source 收窄成固定两类：手动 / 自动写入。选项恒定，与项目有没有数据无关。

判别力自证（反向改动会让哪些变红）：
- 把 `list_variable_sources` 改回 distinct 查询 → 空库两项 / 顺序 / 不泄操作名
  三条变红。
- 去掉读取层归一（`_variable_read`）→ 存量操作名行两条变红（列表显示回操作名）。
- 把「自动写入」的 where 从 `!= '手动'` 改成等值 → 存量行筛不到那条变红。
- 删掉 `source` 参数的枚举校验 → 未知值 400 那条变红。
- 把 upsert 的 source 改回操作名 → 写回三条变红。

⚠️ 不在本文件测的：尾空格/PAD SPACE 的方言差异（MySQL utf8mb4_unicode_ci 是
PAD SPACE，SQLite 是 BINARY，同一行两种判定）。那条要按
`tests/test_bank_run_write_project_vars.py` 的惯例在 MySQL 独占库上测，混进默认
SQLite 套件是**假绿**。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import or_, select

from app.db import SessionLocal
from app.main import app
from app.models.bank_variable import (
    SOURCE_AUTO,
    SOURCE_MANUAL,
    VARIABLE_SOURCES,
    BankVariable,
    normalize_source,
)
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.project_var_writeback import upsert_project_writes


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str):
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


async def _make_var(session, project, name: str, value: str = "v",
                    source: str | None = None) -> BankVariable:
    v = BankVariable(project_id=project.id, name=name, value=value, scope="global")
    if source is not None:
        v.source = source
    session.add(v)
    await session.commit()
    await session.refresh(v)
    return v


def _select_var(project_id: int, name: str):
    """按名字取**项目级**那一行。

    ⚠️ 必须带 scope 谓词（2026-10-14 二期 Task 8 补）：接口级行与项目级行可以
    同名共存（唯一约束是 (project_id, api_key, name) 三元），只按名字取会在
    将来某条用例顺手建了同名接口级变量时拿到**两行**，`scalar_one()` 直接抛
    MultipleResultsFound —— 报错出现在用例里，看起来像被测代码坏了。
    判据与读端 `_project_scope_clause` 同源（并集：声明 global 或物理槽位 0 号）。
    """
    return select(BankVariable).where(
        BankVariable.project_id == project_id,
        BankVariable.name == name,
        or_(BankVariable.scope == "global", BankVariable.api_id.is_(None)),
    )


async def _sources(c, project_id: int, username: str) -> list[str]:
    r = await c.get(
        f"/api/v1/projects/{project_id}/bank-variables/sources",
        headers=_bearer(username),
    )
    assert r.status_code == 200, r.text
    return r.json()["items"]


# ---------------------------------------------------------------------------
# 枚举自身
# ---------------------------------------------------------------------------

def test_enum_shape_and_column_width():
    """枚举恰两项、顺序固定、且**装得进 VARCHAR(20)**。

    顺序要被钉死：前端「来源」下拉的选项顺序直接来自 `/sources` 的返回数组，
    没有第二次排序，换个顺序用户看到的就是另一份菜单。

    长度护栏是新加的承重墙：写回路径原先有 `[:20]` 截断保护，收窄成常量后那道
    保护没了。谁把常量改成 21 字，MySQL 严格模式会抛 DataError，而写回路径的
    宽 except 会把它当「并发冲突」重试一次再 best-effort 放弃——用户看到的是
    「变量莫名其妙没写回来」，不是报错。

    ## 为什么还要钉字面量（2026-10-12 变异测试补）

    变异测试里唯一存活的变异是「把 `SOURCE_AUTO` 的值改成接口写入」：全套测试
    **全绿**，因为它们都 `from app.models.bank_variable import SOURCE_AUTO` 再比较
    （`row.source == SOURCE_AUTO`），没有一条钉死字面量。于是常量一漂，接口、下拉、
    存量行归一全都跟着悄悄改名，用户看到另一份菜单而测试毫无反应。

    这与「前端不硬编码」不矛盾：这里钉的是**后端唯一真相的取值**，前端照样从
    `/sources` 动态取。要防的是 UX 文案在没有评审的情况下悄悄变掉。
    """
    assert VARIABLE_SOURCES == (SOURCE_MANUAL, SOURCE_AUTO)
    assert (SOURCE_MANUAL, SOURCE_AUTO) == ("手动", "自动写入"), (
        "来源的 UX 文案变了：这是用户 2026-10-12 拍定的命名，改它要连前端下拉、"
        "用户手册一起评审，不该由一次常量重构悄悄带过"
    )
    assert len(VARIABLE_SOURCES) == 2, "加第三类来源要连前端下拉一起评审"
    for s in VARIABLE_SOURCES:
        assert 0 < len(s) <= 20, f"{s!r} 超出 source 列 VARCHAR(20)"


@pytest.mark.parametrize("raw,expected", [
    ("手动", SOURCE_MANUAL),
    ("自动写入", SOURCE_AUTO),
    ("测试", SOURCE_AUTO),          # 存量操作名
    ("回写", SOURCE_AUTO),          # 0037～2026-10-11 的兜底值
    ("登录接口", SOURCE_AUTO),
])
def test_normalize_source_maps_everything(raw, expected):
    """归一化判据是「等不等于手动」，与筛选口径 `!= '手动'` 逐字同解。

    两层必须同解，否则会出现「列表显示手动、按手动筛不到」的自相矛盾。
    """
    assert normalize_source(raw) == expected


# ---------------------------------------------------------------------------
# /sources 端点：恒定两项
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sources_returns_both_on_empty_project(session):
    """**空库也返回两项** —— 用户报的原始 bug。

    改之前这里是 distinct 查询，项目没有接口写回的变量时只剩「手动」，
    来源筛选退化成一个永远筛出全部的假筛选器。
    """
    u, p = await _seed(session, "srcempty")
    async with _client() as c:
        assert await _sources(c, p.id, u.username) == [SOURCE_MANUAL, SOURCE_AUTO]


@pytest.mark.asyncio
async def test_sources_ignores_existing_rows(session):
    """库里只有手动变量时也返回两项（与上一条互为正反：一个有数据一个没有）。"""
    u, p = await _seed(session, "srconlymanual")
    await _make_var(session, p, "a", source=SOURCE_MANUAL)
    await _make_var(session, p, "b", source=SOURCE_MANUAL)
    async with _client() as c:
        assert await _sources(c, p.id, u.username) == [SOURCE_MANUAL, SOURCE_AUTO]


@pytest.mark.asyncio
async def test_sources_does_not_leak_operation_names(session):
    """下拉里**不出现操作名**：存量行 source='测试' 也不能变成第三个选项。"""
    u, p = await _seed(session, "srclegacy")
    await _make_var(session, p, "legacy", source="测试")
    async with _client() as c:
        items = await _sources(c, p.id, u.username)
        assert items == [SOURCE_MANUAL, SOURCE_AUTO]
        assert "测试" not in items


# ---------------------------------------------------------------------------
# 筛选：分类口径
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_filter_auto_hits_legacy_operation_name_rows(session):
    """筛「自动写入」要命中**存量操作名行**。

    这是 `!= '手动'` 而不是等值判的唯一理由：库里还有 2026-10-12 之前写入的行，
    source 是操作名。等值判会漏掉它们，而读取层又把它们显示成「自动写入」——
    显示说它算、筛选说它不算。
    """
    u, p = await _seed(session, "filterlegacy")
    await _make_var(session, p, "legacy", source="查用户")
    await _make_var(session, p, "manual", source=SOURCE_MANUAL)
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            params={"source": SOURCE_AUTO}, headers=_bearer(u.username),
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert [v["name"] for v in body["items"]] == ["legacy"]
        assert body["total"] == 1
        # 列表里那一行的来源也被归一了（读取层），不是原样的「查用户」
        assert body["items"][0]["source"] == SOURCE_AUTO


@pytest.mark.asyncio
async def test_filter_manual_hits_only_manual(session):
    """筛「手动」只回手动行，且 total 与 items 同口径（total 驱动分页器）。"""
    u, p = await _seed(session, "filtermanual")
    await _make_var(session, p, "m1", source=SOURCE_MANUAL)
    await _make_var(session, p, "m2", source=SOURCE_MANUAL)
    await _make_var(session, p, "auto", source="测试")
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            params={"source": SOURCE_MANUAL}, headers=_bearer(u.username),
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert [v["name"] for v in body["items"]] == ["m1", "m2"]
        assert body["total"] == 2


@pytest.mark.asyncio
async def test_filter_unknown_source_is_400_not_empty_list(session):
    """未知来源 → 400，**不是**安静的空列表。

    `page=0` 报错而不是静默回第一页，是同一条立场：用户点了一个筛选项却看到空
    列表，他分不清是「真没数据」还是「选项坏了」，而这两者的处置完全相反。
    """
    u, p = await _seed(session, "filterbogus")
    await _make_var(session, p, "a", source=SOURCE_MANUAL)
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            params={"source": "导入"}, headers=_bearer(u.username),
        )
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert SOURCE_MANUAL in msg and SOURCE_AUTO in msg, msg
    # 文案不得泄露数据库/驱动原文（与值超限那条同一口径）
    for leaked in ("SQLSTATE", "column", "MySQL", "CHECK", "enum"):
        assert leaked not in msg, f"文案泄露了实现细节：{leaked}"


@pytest.mark.asyncio
async def test_filter_empty_string_means_all(session):
    """空串 = 不限（前端把 clearable 的空值转成 undefined，这里是第二道）。

    ⚠️ 曾经这里是坑：空串直接进 SQL 是 `source = ''`，一条都不返回，而用户看到
    的是「筛选条件没生效」。
    """
    u, p = await _seed(session, "filterempty")
    await _make_var(session, p, "a", source=SOURCE_MANUAL)
    await _make_var(session, p, "b", source="测试")
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables",
            params={"source": ""}, headers=_bearer(u.username),
        )
        assert r.status_code == 200, r.text
        assert r.json()["total"] == 2


# ---------------------------------------------------------------------------
# 写回：一律「自动写入」
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_writeback_marks_auto_not_operation_name(session):
    """写回落库 → source 是「自动写入」，**不是**操作名。"""
    _, p = await _seed(session, "wbauto")
    async with SessionLocal() as s2:
        await upsert_project_writes(s2, p.id, {"tk": {"value": "v1"}})
    row = (await session.execute(_select_var(p.id, "tk"))).scalar_one()
    assert row.value == "v1"
    assert row.source == SOURCE_AUTO


@pytest.mark.asyncio
async def test_writeback_overwrites_manual_source(session):
    """手动建的变量被接口写回覆盖 → 来源变成「自动写入」。

    与 0037～2026-10-11「覆盖时改写成操作名」是同一条语义：此刻这个值确实是
    接口写进去的，不是人写的。
    """
    _, p = await _seed(session, "wbover")
    await _make_var(session, p, "tk", value="old", source=SOURCE_MANUAL)
    async with SessionLocal() as s2:
        await upsert_project_writes(s2, p.id, {"tk": {"value": "new"}})
    row = (await session.execute(_select_var(p.id, "tk"))).scalar_one()
    assert row.value == "new"
    assert row.source == SOURCE_AUTO


@pytest.mark.asyncio
async def test_writeback_ignores_stale_source_key(session):
    """入参里残留的 `source` 键被忽略（两个生产者已删，测试/老调用方可能还传）。

    留着「传进去被静默忽略」的字段是漂移源，所以这里钉住：传什么都不影响结果。
    """
    _, p = await _seed(session, "wbstale")
    async with SessionLocal() as s2:
        await upsert_project_writes(
            s2, p.id, {"tk": {"value": "v1", "source": "某个操作名"}},
        )
    row = (await session.execute(_select_var(p.id, "tk"))).scalar_one()
    assert row.source == SOURCE_AUTO


@pytest.mark.asyncio
async def test_writeback_source_never_exceeds_column_width(session):
    """写回的 source 永远装得进 VARCHAR(20)（常量是唯一来源，没有 [:20] 截断了）。"""
    _, p = await _seed(session, "wbwidth")
    async with SessionLocal() as s2:
        await upsert_project_writes(s2, p.id, {"tk": {"value": "v" * 100}})
    row = (await session.execute(_select_var(p.id, "tk"))).scalar_one()
    assert len(row.source) <= 20
