"""`/run` 的 api_id 透传与 4 路径矩阵（2026-10-14 二期）。

## 要钉住的东西

`bank-operations/{id}/run` 的调用方有四条路径，写不写「接口级变量」由**调用方
是否带 api 上下文**决定（spec §5.2 矩阵）：

| 路径 | api_id | 写 interface | 写 global |
|---|---|---|---|
| ExampleEditor ✏️ 弹窗「试运行并写入」 | 有 | 写（自动） | 勾选才写 |
| ExampleEditor「测试这一步」 | 有 | 写 | 不写 |
| DataBankDrawer「运行」（两种挂载） | 透传 | 写 | 不写 |
| WorkbenchView 全局入口 | 无 | 不写（降级预览） | 勾选才写 |

四条路径落到后端只有两个开关：`api_id` 与 `write_project_vars`。所以测试按
**开关组合**覆盖，而不是按组件——组件侧的透传由前端接线守卫钉。

## 承重墙（**变异验证的靶子**）

`test_write_project_vars_still_global_only`：`api_id is None` 时 `_write_project_vars`
**必须滤掉 interface 项**。不滤的话，interface 现在是**缺省 scope**（规则不写
scope 就是 interface），于是"操作里有 interface 规则 + 调用方没带 api 上下文"
这一常见组合会让 interface 项带着 `api_id=None` 走进 `upsert_project_writes`，
撞上 Task 4 加的 loud 守卫（`scope=interface` 且 `api_id is None` → `ValueError`）
→ `/run` 500。**实测**：把 `if api_id is not None` 那层滤除去掉，本条转 500 红。

## 跑法

默认库（MySQL，见 conftest）：
    .venv/bin/pytest tests/test_bank_run_write_interface_vars.py -q
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.data_source import DataSource
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password

# 两个 scope 各一条规则：接口级用缺省（不写 scope 键）—— 那正是缺省语义的现场，
# 也是"不滤 interface 就 500"那条组合的引信。
BOTH_SCOPES = [
    {"var": "itok", "path": "$.rows[0].itok"},
    {"var": "gtok", "path": "$.rows[0].gtok", "scope": "global"},
]
RESULT = {"rows": [{"itok": "I1", "gtok": "G1"}]}


async def _seed(session, code: str):
    """用户 + 项目 + 自建数据源 + 项目内接口，返回 (headers, project, ds_id, api_id)。"""
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.flush()
    ds = DataSource(
        project_id=p.id, name="ds", db_type="sqlite", host="127.0.0.1", port=None,
        database_name=":memory:", username="u", password_enc="ENC", is_enabled=True,
    )
    api = Api(project_id=p.id, method="GET", path=f"/{code}", name=code)
    session.add_all([ds, api])
    await session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(u.username)}"}
    return headers, p, ds.id, api.id


async def _seed_op(session, pid: int, rules: list, ds_id: int) -> int:
    op = BankOperation(
        project_id=pid, name="查用户", op_type="db_query", sql_text="SELECT 1",
        capture_rules=rules, timeout_ms=5000, max_rows=100, is_write=False,
        datasource_id=ds_id,
    )
    session.add(op)
    await session.commit()
    return op.id


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _patch_exec(monkeypatch, result: dict):
    """双处 monkeypatch execute_operation（路由内是函数内 import，见既有同款测试）。"""
    from app.routers import bank as bank_router

    async def _fake_execute(op, ds, binds=None, **kw):
        return result

    monkeypatch.setattr(bank_router, "execute_operation", _fake_execute, raising=False)
    monkeypatch.setattr(
        "app.services.step_runner.execute_operation", _fake_execute, raising=False)


async def _rows(session, pid: int) -> dict[tuple[str, int | None], str | None]:
    rows = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == pid)
    )).scalars().all()
    return {(v.name, v.api_id): v.value for v in rows}


async def test_run_with_api_id_and_write_flag_writes_both(session, monkeypatch):
    """矩阵第 1 行（ExampleEditor ✏️「试运行并写入」）：带 api 上下文 + 勾写入 → 两层都写。

    interface 是**自动**写的（不需要额外开关）：带了 api 上下文等价于"这个捕获
    有所属接口"（spec §5.2）。
    """
    headers, p, ds_id, api_id = await _seed(session, "run_iface_both")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={"api_id": api_id, "write_project_vars": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interface_written_vars"] == {"itok": "I1"}, body
    assert body["written_vars"] == {"gtok": "G1"}, body
    assert body["interface_skipped_vars"] == [] and body["skipped_vars"] == []
    # 落库要分槽：接口行带 api_id、全局行 api_id 必须 NULL（生成列 api_key 靠它分槽）
    assert await _rows(session, p.id) == {
        ("itok", api_id): "I1", ("gtok", None): "G1",
    }


async def test_run_with_api_id_only_writes_interface(session, monkeypatch):
    """矩阵第 2/3 行（「测试这一步」/ DataBankDrawer「运行」）：带 api_id 但**不勾**写入。

    这两条路径只想看结果，不该顺手改项目级共享变量 —— 所以 global 半句必须是
    空的。而 interface 半句**必须有值**：这是本次改造与旧行为的唯一差别
    （旧行为：不勾 = 什么都不落库）。
    """
    headers, p, ds_id, api_id = await _seed(session, "run_iface_only")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={"api_id": api_id},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interface_written_vars"] == {"itok": "I1"}, body
    assert body["written_vars"] == {}, "没勾 write_project_vars 不该写 global"
    assert await _rows(session, p.id) == {("itok", api_id): "I1"}


async def test_run_without_api_id_writes_nothing_interface(session, monkeypatch):
    """矩阵第 4 行（WorkbenchView 全局入口，降级）：不带 api_id 也没有写开关。

    降级预览：两层都不写。`interface_written_vars` 必须是空对象而不是缺键 ——
    前端两版文案靠这个字段判"要不要渲染 interface 半句"。
    """
    headers, p, ds_id, _api_id = await _seed(session, "run_no_api")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interface_written_vars"] == {}, body
    assert body["written_vars"] == {}, body
    assert await _rows(session, p.id) == {}


async def test_write_project_vars_still_global_only(session, monkeypatch):
    """矩阵第 4 行 + 勾写入：只写 global（**原语义保持**）。★承重墙

    这条正是硬约束的现场：操作里有 interface 规则（且是缺省 scope），调用方
    没带 api 上下文却勾了写入。不滤 interface 项 → `upsert_project_writes` 的
    loud 守卫抛 ValueError → `/run` 500。**变异验证**：去掉 `_write_project_vars`
    里 `if api_id is not None` 那层滤除，本条从 200 转 500。
    """
    headers, p, ds_id, _api_id = await _seed(session, "run_global_only")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={"write_project_vars": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["written_vars"] == {"gtok": "G1"}, body
    assert body["interface_written_vars"] == {}, (
        "没带 api 上下文就不该写 interface（写了会撞 Task 4 的 loud 守卫）"
    )
    assert await _rows(session, p.id) == {("gtok", None): "G1"}


async def test_run_api_id_foreign_project_404(session, monkeypatch):
    """归属校验：api_id 不属于本项目 → 404（不是 403、不是静默当没传）。

    静默降级是这类参数最坏的失败形态：界面弹"写入成功"，而接口级变量落到了
    别人的项目里（或压根没落）。宁可不执行。
    """
    headers, p, ds_id, _api_id = await _seed(session, "run_api_own")
    # 另一个项目（同一个用户）的接口
    _h2, p2, _ds2, foreign_api_id = await _seed(session, "run_api_foreign")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={"api_id": foreign_api_id},
        )
    assert r.status_code == 404, r.text
    # 归属校验发生在执行之前：一行都不该落
    assert await _rows(session, p.id) == {}


async def test_run_api_id_nonexistent_404(session, monkeypatch):
    """api_id 指向一个不存在的接口 → 404（同一条判据，不另写分支）。"""
    headers, p, ds_id, _api_id = await _seed(session, "run_api_missing")
    op_id = await _seed_op(session, p.id, BOTH_SCOPES, ds_id)
    _patch_exec(monkeypatch, RESULT)

    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations/{op_id}/run",
            headers=headers, json={"api_id": 999999},
        )
    assert r.status_code == 404, r.text
    assert await _rows(session, p.id) == {}
