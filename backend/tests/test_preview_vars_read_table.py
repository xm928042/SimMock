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
from app.models.bank_variable import BankVariable
from app.models.project import Project
from app.models.user import User
from app.routers.template_tools import _referenced_vars_by_ns
from app.security import create_access_token, hash_password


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
# ③ 成员闸要守住读变量表真值这条路（名字就叫 _may_read_project_vars）
# ---------------------------------------------------------------------------

async def _seed_intruder(session, username: str) -> dict:
    u = User(username=username, password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    return {"Authorization": f"Bearer {create_access_token(u.username)}"}


@pytest.mark.asyncio
async def test_preview_denies_non_member_project_variable_table(session):
    """★ 闸门必须挡住读变量表真值这条路 —— 跨项目泄露的**唯一**守卫。

    `_may_read_project_vars` 这个名字是一期返工给的（原 `_may_read_snapshots`）：
    预览加上了读变量表（spec §5.3 的拆读），而变量表里是**真值**、project_id
    又来自请求体。三期 Task 11 把快照层整个删掉之后，这条路成了**唯一**的读
    路径，这条用例的分量只增不减。

    若哪天有人把读表提到闸门**之前**（或单开一个不带闸的分支），这里会红。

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
# 预览读变量表真值（二期门 P0-1 不变量的内核；三期 Task 11 去掉快照依赖后的形态）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preview_reads_variable_table_true_value(session):
    """★ 预览渲染的必须是变量表里的**真值** —— P0-1 那条不变量的内核。

    ## 背景（2026-10-14 二期门 P0-1 → 三期 Task 11 改写）

    二期对抗验证报出 P0：**同一个模板，预览的输出与「试一试」真跑的输出分叉**。
    成因是预览先读「上次捕获快照」、再拿变量表兜底，而「某条捕获规则上次零命中」
    在快照里是 `{type: "null"}` —— 于是「快照有值」判真、表兜底永不触发：预览
    渲染 `null`，真跑（只读变量表）渲染真值。触发条件是"某条捕获规则上次零命中"，
    真实使用里很常见（可选字段、只在部分响应里出现的 token）。

    三期 Task 11 把快照层整个退役（迁移 0052 同批 DROP 表），预览只剩「读变量表」
    一条路，**分叉的成因随之消失**。本用例是那条不变量的内核，去掉快照依赖后
    仍然成立，且是删完之后唯一还成立的判据：**预览渲染出来的就是变量表里的真值**。

    ## 判别力自证（否定式断言在目标消失时会永真，所以逐条点名反向改动）

    - `_build_ctx_with_vars` 不把读到的 `bank` 并进 `ctx["vars"]["global"]` → 红；
    - 项目级查询漏掉 `api_id IS NULL` 谓词 → 接口行被当项目级值渲染，红；
    - 给预览读表加回 `if value is None: continue`（把 NULL 行滤掉）→ 红
      （2026-10-14 裁决后判据翻面：从「NULL 不许渲染」改成「预览 == 真跑」，
        由下半段的对照一与 `test_preview_null_value_matches_real_run` 钉住）。
    """
    u, p = await _seed(session, "prevtrue")
    api = await _seed_api(session, p)
    # 变量表里的真值（项目级）。名 "gtok" 与二期那条 P0-1 用例同名，便于对照历史。
    session.add(BankVariable(project_id=p.id, name="gtok", value="REAL-VALUE",
                             scope="global"))
    # 同一张表里另有一行**值为 NULL** 的变量。**它要出现在预览里** —— 见下方对照一。
    # 可达性：`schemas/bank.py` 的 `VariableBase.value: str | None = None` 是**非必填**，
    # `POST /bank-variables {"name":"x"}` 直接落 `value IS NULL`（dev 库当前 0 行）。
    #
    # ⚠️ 2026-10-14 裁决（原为待裁决项 P1-2，见 progress.md「三期门审计」）：
    #    这里原先是 `if value is None: continue` 把 NULL 行滤掉 —— 预览报 undefined、
    #    真跑渲染 `null`，两处**分叉**。理由与端到端对照见
    #    `template_tools.py::_build_ctx_with_vars` 那段注释。
    session.add(BankVariable(project_id=p.id, name="gnull", value=None,
                             scope="global"))
    # 接口级真值：确认"真值"这条判据两个命名空间都成立
    await _api_bank_var(session, p, api, "itok", "IFACE-VALUE")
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
        "预览没有渲染出变量表里的真值 —— 真跑读的就是这张表，两者会分叉。"
        f"预览给出 {body['output']!r}，期望 'REAL-VALUE'"
    )

    # 对照一（2026-10-14 翻面）：值为 NULL 的行**要**被渲染出来，与真跑同判据。
    # 翻面理由：真跑 `mock.py::_load_bank_vars` 不过滤 NULL（JSON 模板渲染出 `null`），
    # 预览滤掉就是分叉 —— 判据从「NULL 不许渲染」改成「预览 == 真跑」。
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(u.username),
            json={"template": "${vars.global.gnull}", "mode": "text",
                  "project_id": p.id},
        )
    assert r.status_code == 200, r.text
    null_body = r.json()
    assert null_body["ok"] is True, (
        f"值为 NULL 的变量在预览里报未定义，而真跑会渲染出 null（分叉）：{null_body}"
    )
    assert null_body["output"] == "null", (
        f"NULL 值在文本模式下应渲染成 null（与真跑同一个引擎）：{null_body}"
    )

    # 反向对照二：接口级同样读真值（两个命名空间各读各的表）
    async with _client() as c:
        r = await c.post(
            "/api/v1/template/preview",
            headers=_bearer(u.username),
            json={"template": "${vars.interface.itok}", "mode": "text",
                  "project_id": p.id, "api_id": api.id},
        )
    assert r.status_code == 200, r.text
    iface_body = r.json()
    assert iface_body["ok"] is True and iface_body["output"] == "IFACE-VALUE", (
        f"接口级持久值没被读出来：{iface_body}"
    )


# ---------------------------------------------------------------------------
# ④ 变量不存在时的归因：预览与真跑必须给同一个结论（三期 Task 12 §5c）
# ---------------------------------------------------------------------------
# 修前实测（三期对抗验证）：同一个拼错的名字，两侧归因**相反** ——
#   预览：「vars.global 命名空间里没有任何变量…要「试一试 → 测试发送」后才有值」
#   真跑：「vars.global 里没有名为「X」的变量——可能是变量名拼错了，或捕获规则没命中」
# 成因是预览只把**模板引用到的名字**喂进 ctx（`_referenced_vars_by_ns`），拼错的
# 名字在预览里看起来就是"空命名空间"。而变量表里明明有一堆变量 ——
# **试一试也变不出一个拼错的名字**，那是死循环指路（手册 §7.9 正是教用户按这句话读的）。
#
# 修法：预览读表那步顺带带回「这个命名空间在变量表里有没有行」（`_VARS_CENSUS_KEY`），
# 归因据此选文案。**「命名空间真的空」那一档必须留着** —— 它是真实且有用的一档，
# 所以下面两条成对：一条钉"非空命名空间 + 名字对不上"，一条钉"真空命名空间"。


@pytest.mark.asyncio
async def test_preview_missing_name_in_nonempty_namespace_blames_the_name(session):
    """变量表里**有别的变量**时，预览对「名字不存在」的归因必须与真跑一致。"""
    u, p = await _seed(session, "prevcensus")
    api = await _seed_api(session, p)
    session.add(BankVariable(project_id=p.id, name="gtok", value="V", scope="global"))
    await session.commit()

    r = await _preview(p, api, '{"v": "${vars.global.typo_name}"}', u)
    assert r["ok"] is False, r
    assert r["error"]["code"] == "undefined_variable", r
    msg = r["error"]["message"]
    assert "typo_name" in msg, msg
    assert "拼错" in msg or "捕获规则" in msg, (
        f"命名空间非空（表里有 gtok），归因必须落在「没这个名字」上：{msg}"
    )
    assert "命名空间里没有任何变量" not in msg, (
        f"预览把一个装着变量的命名空间说成空的 —— 用户会去点「试一试」，"
        f"而那变不出一个拼错的名字：{msg}"
    )


@pytest.mark.asyncio
async def test_preview_interface_census_also_blames_the_name(session):
    """接口级那条读路径同样要普查（两个命名空间各读各的表，别只修一侧）。"""
    u, p = await _seed(session, "prevcensusi")
    api = await _seed_api(session, p)
    await _api_bank_var(session, p, api, "itok", "iv")

    r = await _preview(p, api, '{"v": "${vars.interface.typo_name}"}', u)
    assert r["ok"] is False, r
    msg = r["error"]["message"]
    assert "拼错" in msg or "捕获规则" in msg, msg
    assert "命名空间里没有任何变量" not in msg, msg


@pytest.mark.asyncio
async def test_preview_empty_namespace_still_says_go_try(session):
    """反向对照：变量表里这个命名空间**真的一行都没有** → 仍是「去试一试」那一档。

    这一档不能被上一处的修法吃掉：它是**真的**「还没值」，药方就是去跑一次
    （而不是去查变量名拼写）。
    """
    u, p = await _seed(session, "prevempty")
    api = await _seed_api(session, p)

    r = await _preview(p, api, '{"v": "${vars.global.typo_name}"}', u)
    assert r["ok"] is False, r
    msg = r["error"]["message"]
    assert "试一试" in msg, msg
    assert "拼错" not in msg, f"空命名空间不是拼写问题（药方不同）：{msg}"

    # 接口级同理：本接口一行都没有 → 「去试一试」，不是「名字拼错了」
    r2 = await _preview(p, api, '{"v": "${vars.interface.typo_name}"}', u)
    assert r2["ok"] is False, r2
    msg2 = r2["error"]["message"]
    assert "试一试" in msg2 and "拼错" not in msg2, msg2


@pytest.mark.asyncio
async def test_preview_other_api_rows_do_not_make_my_namespace_nonempty(session):
    """普查的谓词必须与读表**同一个**：别的接口的行不算「我的接口级命名空间非空」。

    漏了这个谓词，`${vars.interface.typo}` 会被告知"命名空间里有东西，可能是你拼错了"
    —— 而本接口一行都没有，真正的药方是去跑一次把它写进来。跨接口隔离在读表那一侧
    已经有守卫（test_preview_other_api_interface_var_not_visible），这条守的是**归因**侧。
    """
    u, p = await _seed(session, "prevcensusx")
    mine = await _seed_api(session, p, path="/v")
    other = await _seed_api(session, p, path="/other")
    await _api_bank_var(session, p, other, "itok", "other_v")

    r = await _preview(p, mine, '{"v": "${vars.interface.typo_name}"}', u)
    assert r["ok"] is False, r
    msg = r["error"]["message"]
    assert "试一试" in msg and "拼错" not in msg, (
        f"别的接口的行不该让本接口的命名空间变成「非空」：{msg}"
    )


# ---------------------------------------------------------------------------
# ⑤ 本期核心不变量：**同一模板，预览输出 == 真跑输出**（NULL 值这一处）
# ---------------------------------------------------------------------------
# 2026-10-14 裁决（原待裁决项 P1-2）：两侧统一到「NULL 行是一个值」。
# 这条用例**不钉某个字面量**（钉死 `"null"` 会在引擎换写法时假红），而是把两侧的
# 输出直接对比 —— 判据就是那条不变量本身，也正是本期（快照层退役）的目的。


@pytest.mark.asyncio
async def test_preview_null_value_matches_real_run(session):
    """值为 NULL 的变量：同一模板下预览与真跑必须给同一份输出。"""
    from app.models.example import ApiExample

    u, p = await _seed(session, "prevnull")
    api = await _seed_api(session, p)
    body = '{"v": "${vars.global.gnull}"}'
    session.add(ApiExample(api_id=api.id, name="默认", is_default=True,
                           response_format="json", response_body=body))
    session.add(BankVariable(project_id=p.id, name="gnull", value=None, scope="global"))
    await session.commit()

    async with _client() as c:
        real = await c.get(f"/mock/{p.code}{api.path}")
    assert real.status_code == 200, real.text
    # 自证：真跑确实渲染出了这个变量（不是「两侧都报错所以相等」那种恒真）
    assert "gnull" not in real.text and "undefined" not in real.text, real.text
    assert "v" in real.text, real.text

    prev = await _preview(p, api, body, u)
    assert prev["ok"] is True, prev
    assert prev["output"] == real.text, (
        "预览与真跑分叉 —— 同一模板两侧必须给同一份输出：\n"
        f"  预览 {prev['output']!r}\n  真跑 {real.text!r}"
    )


@pytest.mark.asyncio
async def test_preview_census_counts_null_rows_as_present(session):
    """★P2-1 守卫：命名空间里**只有一行 NULL 值**时，普查必须仍算「有行」。

    变异（给 `_namespace_has_rows` 的查询加 `value IS NOT NULL`）→ 红。
    承重理由：真跑 `mock.py::_load_bank_vars` 不过滤 NULL（NULL 是一个值），
    普查滤掉它，这个命名空间在预览眼里就是**空的** → 用户被指去「试一试」，
    而真跑会说「没这个名字、可能拼错了」—— 两侧归因相反，正是本期要消灭的分叉。
    （这条原先挂起等 P1-2 定 NULL 的语义，2026-10-14 已裁决，故与之一并落地。）
    """
    u, p = await _seed(session, "prevcnul")
    api = await _seed_api(session, p)
    session.add(BankVariable(project_id=p.id, name="gnull", value=None, scope="global"))
    session.add(BankVariable(project_id=p.id, api_id=api.id, scope="interface",
                             name="inull", value=None))
    await session.commit()

    r = await _preview(p, api, '{"v": "${vars.global.typo_name}"}', u)
    assert r["ok"] is False, r
    msg = r["error"]["message"]
    assert "拼错" in msg or "捕获规则" in msg, (
        f"表里有 gnull 一行（值 NULL，真跑算它是值），普查不许说命名空间是空的：{msg}"
    )
    assert "命名空间里没有任何变量" not in msg, msg

    # 接口级同判据（两个命名空间各读各的表，只钉一侧等于把分叉挪个地方）
    r2 = await _preview(p, api, '{"v": "${vars.interface.typo_name}"}', u)
    assert r2["ok"] is False, r2
    msg2 = r2["error"]["message"]
    assert "拼错" in msg2 or "捕获规则" in msg2, msg2
    assert "命名空间里没有任何变量" not in msg2, msg2
