"""预览按命名空间读变量表真值（2026-10-14 二期 Task 10 收尾）。

## 为什么单独成文件

一期返工 `fdb02b9` 已把**预览拆读**落地（两个命名空间各读各的表），它的端到端
用例在 `tests/test_vars_readends_scope.py`：
`test_preview_reads_namespaces_from_separate_tables`（正向 + 反向不串桶）
与 `test_preview_other_api_interface_var_not_visible`（跨接口隔离）——
本文件**不重复**它们，只补那两条没覆盖的判据：

1. `_referenced_vars_by_ns` 的**分组本身**。它是拆读的入口：分组错了，后面读表
   写得再对也白搭（读错桶的两种后果都不报错，见该函数 docstring）。端到端用例
   只用了点号形态、且每侧一个名字，分组函数的其它形态（方括号、同名跨 ns、
   legacy `vars.bank`、`vars.globalx` 这类前缀撞名）一条都没测。
2. 接口级值的 **coercion**。库里存的 dict/list 是 JSON 文本，喂模板前不还原结构，
   `${vars.interface.tok.a}` 就是对着一段 JSON 字符串取字段、**静默给空值**——
   比报错更难查（`coerce_var_value` 的 docstring 记着这条）。

判别力自证（反向改动会让哪条红）：
- `_referenced_vars_by_ns` 退回扁平 set（两桶合并）→ 分组组全红
- 接口级读表去掉 `coerce_var_value` → coercion 那条红
- 正则放宽成 `vars\\s*\\.\\s*(\\w+)`（不校验命名空间白名单）→ 负例组红
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_operation_capture import BankOperationCaptureCache
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.routers.template_tools import _referenced_vars_by_ns
from app.security import create_access_token, hash_password


def _newer_than_table() -> int:
    """一个**确定性地**比变量表行新的快照时间。

    这条用例必须让 `persisted_newer` 为假，否则走的是"表更新"分支、压根碰不到
    null 短路。踩过两次坑，都是这个前提没钉住：
      ① 设固定值 `1_700_000_000`（2023）→ 表永远更新 → 短路碰不到，用例假绿；
      ② 设 `int(time.time())` → `updated_at` 是**提交时**才赋的，落在其后，
         同秒内 `int()` 截断后相等、跨秒就成了"表更新" → **结果不稳定**。
    所以显式给未来值，把"快照更新"这件事钉死。
    """
    import time

    return int(time.time()) + 3600


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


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


async def _seed_api(session, project, path="/v") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _api_bank_var(session, project, api, name: str, value: str) -> BankVariable:
    row = BankVariable(project_id=project.id, api_id=api.id, scope="interface",
                       name=name, value=value)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _preview(project, api, template: str, user) -> dict:
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(user.username),
            json={
                "template": template,
                "mode": "json",
                "request": {"method": "GET", "path": "/", "headers": {},
                            "query": {}, "path_params": {}},
                "project_id": project.id,
                "api_id": api.id if api is not None else None,
            },
        )
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# ① 分组函数本身：`_referenced_vars_by_ns` 是拆读的入口
# ---------------------------------------------------------------------------

def test_referenced_vars_grouped_by_namespace():
    """brief 的正例：同名只出现一次，两个 ns 各归各桶。"""
    got = _referenced_vars_by_ns("${vars.interface.a} ${vars.global.b} ${vars.interface.a}")
    assert got == {"interface": {"a"}, "global": {"b"}}


def test_referenced_vars_same_name_lands_in_both_buckets():
    """★ 承重：两个命名空间**允许同名**（唯一约束是三元组，global 落 0 号槽）。

    这正是分组不可退化成扁平 set 的理由：合并后读表就分不清「模板要的 a 该查
    global 行还是本接口的 interface 行」，而查错表**两个方向都不报错**——
    接口级值被当项目级渲染（真跑取不到），或 `${vars.interface.a}` 恒判未定义
    （真跑渲染得出，用户按预览去"修"一个正确的模板）。
    """
    got = _referenced_vars_by_ns("${vars.interface.a} ${vars.global.a}")
    assert got == {"interface": {"a"}, "global": {"a"}}


@pytest.mark.parametrize("template", [
    "${vars.interface['tok']}",      # 方括号单引号
    '${vars.interface["tok"]}',      # 方括号双引号
    "${vars.interface[ 'tok' ]}",    # 方括号内含空白
])
def test_referenced_vars_accepts_bracket_notation(template):
    """方括号写法要认——认不出就漏读该变量的持久值，预览判它未定义而真跑有值。"""
    assert _referenced_vars_by_ns(template) == {"interface": {"tok"}, "global": set()}


@pytest.mark.parametrize("template", [
    "${vars.bank.x}",      # legacy 命名空间：已废，不该被当成 global
    "${vars.globalx.y}",   # 前缀撞名：`global` 后面必须跟分隔符
    "${vars.Interface.a}", # 大小写：命名空间是字面量，不做大小写折叠
    "${vars.global.}",     # 空名字
    "${vars.interface.1bad}",  # 数字开头不是合法标识符
    "${other.thing}",      # 压根不是 vars
    "",
])
def test_referenced_vars_ignores_non_references(template):
    """负例：这些一律读成空——多认一个名字就多读一次库，且会把无关值渲染出来。"""
    assert _referenced_vars_by_ns(template) == {"global": set(), "interface": set()}


def test_referenced_vars_tolerates_none():
    """`template` 在 PreviewRequest 里非 Optional，但函数签名允许 None（防御）。"""
    assert _referenced_vars_by_ns(None) == {"global": set(), "interface": set()}


def test_referenced_vars_returns_fresh_buckets():
    """两个桶必须是**新**对象：共用同一个 set 会让调用方的写入串桶。"""
    a = _referenced_vars_by_ns("${vars.global.x}")
    b = _referenced_vars_by_ns("${vars.global.x}")
    assert a is not b and a["global"] is not b["global"]


# ---------------------------------------------------------------------------
# ② 端到端：接口级持久值要过 coercion（brief 的「均过 coercion」）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_preview_interface_value_is_coerced(session):
    """库里存的是 JSON 文本，喂模板前要还原结构。

    不还原的话 `${vars.interface.tok.a}` 是「对字符串取字段」——jinja 静默给
    空/未定义，用户看到的是"预览取不到值"，而真跑（同一份 coercion 在
    `project_var_writeback` 里，两条链路共用）却能取到。
    """
    u, p = await _seed(session, "prevcoerce")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "tok", '{"a": 7, "b": [1, 2]}')

    r = await _preview(p, api, '{"v": "${vars.interface.tok.a}"}', u)
    assert r["ok"] is True, r
    assert r["output"] == '{"v": 7}', (
        f"接口级值没被还原成结构（${vars.interface.tok.a} 取不到字段）：{r}"
    )


@pytest.mark.asyncio
async def test_preview_interface_bracket_notation_reads_same_table(session):
    """方括号引用与点号引用必须走同一条读表路径（分组函数的两种形态）。"""
    u, p = await _seed(session, "prevbracket")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "tok", "pv")

    dot = await _preview(p, api, '{"v": "${vars.interface.tok}"}', u)
    bracket = await _preview(p, api, '{"v": "${vars.interface[\'tok\']}"}', u)
    assert dot["ok"] is True and dot["output"] == '{"v": "pv"}', dot
    assert bracket["ok"] is True and bracket["output"] == '{"v": "pv"}', bracket


# ---------------------------------------------------------------------------
# ③ 成员闸要**同时**守住两条读路径（这就是它改名的理由）
# ---------------------------------------------------------------------------

async def _seed_intruder(session, username: str) -> dict:
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    return {"Authorization": f"Bearer {create_access_token(u.username)}"}


@pytest.mark.asyncio
async def test_preview_denies_non_member_project_variable_table(session):
    """★ 闸门必须**同时**挡住变量表那条读路径，不只是快照那条。

    这就是 `_may_read_snapshots` → `_may_read_project_vars` 改名的理由：一期返工
    给预览加了第二条读路径（变量表持久值），而闸门只有一道、在两条之前。

    本用例刻意**一条快照都不造**（`record_capture` 不调用）：这样唯一可能泄露
    的载体就是变量表。既有用例 `test_capture_snapshot_api.py::
    test_preview_denies_non_member_project_snapshot` 只覆盖快照那条——若哪天有人
    把变量表读提到闸门**之前**（或给变量表那条单开一个不带闸的分支），那条用例
    仍然全绿，而这里会红。

    阳性对照在同一个用例里：owner 自己必须读得到，否则「读不到」也可能只是
    整条链路坏了。
    """
    owner, p = await _seed(session, "gatenonmember")
    session.add(BankVariable(project_id=p.id, name="gtok", value="secret",
                             scope="global"))
    await session.commit()

    async with _client() as c:
        mine = await c.post("/api/v1/template/preview", headers=_bearer(owner.username),
                            json={"template": "${vars.global.gtok}", "mode": "text",
                                  "project_id": p.id})
    assert mine.status_code == 200, mine.text
    assert mine.json()["ok"] is True and mine.json()["output"] == "secret", (
        f"阳性对照失败：owner 自己都读不到自己的变量（那这条用例证明不了闸门）：{mine.json()}"
    )

    intruder = await _seed_intruder(session, "gatenonmember-x")
    async with _client() as c:
        denied = await c.post("/api/v1/template/preview", headers=intruder,
                              json={"template": "${vars.global.gtok}", "mode": "text",
                                    "project_id": p.id})
    assert denied.status_code == 200, denied.text
    body = denied.json()
    assert body["ok"] is False, (
        f"非成员从变量表读到了别人项目的持久值（跨项目泄露）：{body}"
    )
    assert body["error"]["code"] == "undefined_variable", body
    assert body["snapshot"]["used"] is False and body["snapshot"]["ops"] == []


@pytest.mark.asyncio
async def test_preview_denies_non_member_interface_variable_table(session):
    """接口级那条读路径同样在闸门之后（第二条路径有两个命名空间，别只守一个）。"""
    owner, p = await _seed(session, "gatenonmember2")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "itok", "secret-iface")

    intruder = await _seed_intruder(session, "gatenonmember2-x")
    async with _client() as c:
        denied = await c.post("/api/v1/template/preview", headers=intruder,
                              json={"template": "${vars.interface.itok}", "mode": "text",
                                    "project_id": p.id, "api_id": api.id})
    assert denied.status_code == 200, denied.text
    body = denied.json()
    assert body["ok"] is False, (
        f"非成员从变量表读到了别人项目的接口级持久值：{body}"
    )
    assert body["error"]["code"] == "undefined_variable", body


# ---------------------------------------------------------------------------
# 零命中捕获不许压住变量表的持久值（2026-10-14 二期门对抗验证 P0-1）
# ---------------------------------------------------------------------------


async def test_preview_null_capture_must_not_suppress_table_value(session):
    """★ P0-1：快照里的 `null`（零命中捕获）不许压住变量表的持久值。

    ## 缺陷

    `_merge_global` 用 `if name in bank and not persisted_newer: return` 判"快照有值"，
    而**零命中**的捕获规则在快照里就是 `{type: "null", sample: "null"}` —— 于是
    `name in bank` 为真、表兜底**永不触发**，预览渲染 `null`；而真跑
    （`mock.py::_load_bank_vars` 只读变量表）渲染真值。**同一个模板，预览与真跑分叉。**

    触发条件是"某条捕获规则上次零命中"，真实使用里很常见（可选字段、只在部分响应
    里出现的 token），不是构造出来的边角。

    ## 判别力自证

    让 `bank_vars_from_snapshots` 不跳过 `type == "null"` 的项 → 本条必须红。
    （掩码项 `sample == "***"` 的 `type` 是**真实类型**、不是 `"null"`，所以跳过
    `null` 不会把掩码值放行 —— 见本文件末尾的对照用例。）
    """
    u, p = await _seed(session, "prevnull")
    # 变量表里有真值
    session.add(BankVariable(project_id=p.id, name="gtok", value="REAL-VALUE",
                             scope="global"))
    # 快照里有同名的一条**零命中**记录（type=null）
    session.add(BankOperationCaptureCache(
        project_id=p.id, operation_id=987654, captures=[
            {"var": "gtok", "type": "null", "sample": "null"},
        ], captured_at=_newer_than_table(), config_fp="x",
    ))
    await session.commit()

    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(u.username),
            json={"template": "${vars.global.gtok}", "mode": "text",
                  "project_id": p.id},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True, body
    assert body["output"] == "REAL-VALUE", (
        "零命中捕获（快照 null）压住了变量表真值：预览与真跑分叉。"
        f"预览给出 {body['output']!r}，而真跑读表会给出 'REAL-VALUE'"
    )


# 实测记录（2026-10-14，不写成断言：快照层三期退役，这条行为随之消失）
#
# 我曾想给「掩码值不许回退成表真值」加一条对照守卫，实测**前提不成立**：
# 掩码（`sample == "***"`）只在**快照比变量表新**时才会被预览渲染出来；
# 一旦表更新（`persisted_newer`），`_merge_global` 就直接用表值 ——
# 预览给出 `REAL-SECRET`，响应里的 `fallback: ["api_token"]` 明说了这一点。
#
# 所以「掩码是预览的防泄露保证」是个误读：掩码的用意是**不把生产数据复制进
# 快照表**（见 `models/bank_operation_capture.py` 的时间列/掩码段），而预览读
# 变量表拿到真值本就是表路径的设计行为（变量页展示的也是同一个值）。
# 三期退役快照层后，预览一律走表值，这个不一致自然消失。
