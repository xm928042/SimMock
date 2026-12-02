"""names-only 端点：补全数据源。四条不变式——
   1) 只吐名字不吐 value（value 常存 token，掩码口径）
   2) 项目隔离（A 的变量不出现在 B 的名册里）
   3) 不分页也不截断（补全要的是全集，>200 也不能墙）
   4) 非成员 403（与 list_variables 的 require_member 口径一致）

服务对象是模板编辑器：用户输入 ``${vars.global.`` 时联想变量名与说明。
既然只是联想名字，value 就没有任何理由出现在响应体里 —— 变量里常存
登录态 token / 口令，列表页默认还是掩码口径，补全浮层更不该漏。

判别力自证（反向改动会让哪条变红）：
- 端点改用 ``VariableRead`` 当 response_model → 第 1 条红（value 字段出现）
- 端点漏掉 ``where(BankVariable.project_id == ...)`` → 第 2 条红
- 端点复用 ``list_variables`` 的分页/limit → 第 3 条红（205 只回 200）
- 端点不挂 ``ProjectDep``（require_member）→ 第 4 条红（非成员拿到 200）
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _make_user(session, code: str) -> User:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _make_project(session, code: str, owner: User) -> Project:
    p = Project(code=code, name=code, owner_id=owner.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _make_var(
    session, project, name: str, value: str, description: str | None = None
) -> BankVariable:
    v = BankVariable(
        project_id=project.id,
        name=name,
        value=value,
        scope="project",
        description=description,
    )
    session.add(v)
    await session.commit()
    await session.refresh(v)
    return v


@pytest.mark.asyncio
async def test_names_endpoint_omits_value_and_keeps_description(session):
    """1) 响应里没有 value，值原文不出现在响应文本里；名字/说明/source 在。"""
    owner = await _make_user(session, "names-owner")
    p = await _make_project(session, "names-desc", owner)
    await _make_var(
        session, p, "auth_token", "sk-SECRET-SHOULD-NEVER-LEAK", description="登录态 token"
    )

    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables/names",
            headers=_bearer(owner.username),
        )
    assert r.status_code == 200, r.text
    body = r.json()

    # 1) value 不在响应里（这是本端点存在的全部理由）
    assert "value" not in body["items"][0]
    assert "sk-SECRET" not in r.text

    # 名字与说明在，补全浮层要靠它们
    item = body["items"][0]
    assert item["name"] == "auth_token"
    assert item["description"] == "登录态 token"
    assert item["source"] in {"手动", "自动写入"}


@pytest.mark.asyncio
async def test_names_endpoint_is_project_scoped(session):
    """2) 项目隔离：A 的变量不出现在 B 的名册里。"""
    ua = await _make_user(session, "names-owner-a")
    ub = await _make_user(session, "names-owner-b")
    pa = await _make_project(session, "names-scope-a", ua)
    pb = await _make_project(session, "names-scope-b", ub)
    await _make_var(session, pa, "only_in_a", "1")
    await _make_var(session, pb, "in_b", "2")

    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{pb.id}/bank-variables/names",
            headers=_bearer(ub.username),
        )
    assert r.status_code == 200, r.text
    names = [i["name"] for i in r.json()["items"]]
    assert "only_in_a" not in names
    assert names == ["in_b"]


@pytest.mark.asyncio
async def test_names_endpoint_returns_full_set_beyond_page_cap(session):
    """3) 落库 205 个：list_variables 的 page_size 上限是 200，会被墙；
    names 端点服务于补全，必须一把全给。"""
    owner = await _make_user(session, "names-bulk")
    p = await _make_project(session, "names-bulk", owner)
    # 批量 add 后一次性 commit：逐条 commit 是 205 次事务，测试会很难看
    session.add_all(
        [
            BankVariable(project_id=p.id, name=f"v{i:03d}", value="x", scope="project")
            for i in range(205)
        ]
    )
    await session.commit()

    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables/names",
            headers=_bearer(owner.username),
        )
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 205


@pytest.mark.asyncio
async def test_names_endpoint_requires_member(session):
    """4) 非成员 403（与 list_variables 的 require_member 口径一致）。"""
    owner = await _make_user(session, "names-owner-guard")
    outsider = await _make_user(session, "names-outsider")
    p = await _make_project(session, "names-guard", owner)

    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects/{p.id}/bank-variables/names",
            headers=_bearer(outsider.username),
        )
    assert r.status_code == 403, f"非成员应 403：{r.status_code} {r.text[:200]}"


def test_variable_name_length_limit_is_consistent_in_all_three_places():
    """变量名长度上限必须在**三处一致**：DB 列宽 / schema / 运行期捕获校验。

    ⚠️ 2026-10-16 全局审计：`CaptureRule.var` 原来**只有 pattern、没有 max_length** ——
    101 个字符的名字能过校验，走到写回时被 DB 拒（`DataError 1406`），而写回是
    best-effort（重试后 `except Exception` 放弃、只留服务端 warning）→
    **变量静默丢失、调用方按"已写入"汇报**。同一个列、两条写入路径、两套约束。

    这条守卫**机械对账三处**：ORM 列宽 == schema 常量 == 运行期上限，
    并且三处对「刚好 100」与「101」的判定必须一致。
    """
    import pydantic
    import pytest

    from app.errors import AppError
    from app.models.bank_variable import BankVariable
    from app.schemas.bank import _VAR_NAME_MAX, CaptureRule, VariableBase
    from app.services.step_runner import capture_values

    col_len = BankVariable.__table__.c.name.type.length
    assert col_len is not None, "ORM 列宽未声明，守卫失去判别力"
    assert _VAR_NAME_MAX == col_len, (
        f"schema 的上限 {_VAR_NAME_MAX} 与 DB 列宽 {col_len} 不一致 —— "
        "超长名字会在写回时被 DB 拒并静默丢失"
    )

    ok, too_long = "a" * col_len, "a" * (col_len + 1)
    # schema 两处都必须拦
    VariableBase(name=ok)
    CaptureRule(var=ok)
    for cls, field in ((VariableBase, "name"), (CaptureRule, "var")):
        with pytest.raises(pydantic.ValidationError):
            cls(**{field: too_long})
    # 运行期（给**存量规则**兜的那道）也必须拦
    capture_values({"a": 1}, [{"var": ok, "path": "$.a"}])
    with pytest.raises(AppError):
        capture_values({"a": 1}, [{"var": too_long, "path": "$.a"}])
