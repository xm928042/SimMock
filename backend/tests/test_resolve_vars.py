"""`POST /api/v1/template/resolve-vars`（2026-11-12 var-syntax Task 7）。

表单字段的批量变量解析端点：输入是 `(key, text)` 对，输出是每项的渲染结果
（成功给 `text`，失败给 `text=null` + `missing/bad_expr/truncated`）。
解析复用单一真源 `app.services.var_refs.render_refs`，变量桶复用
`app.services.bank_vars.load_bank_vars`（与真跑同一谓词 / coercion）——
本文件**不测 render_refs 本身**（它的扫描语义在 var_refs 专属测试里），
只测端点的形状、限额、权限与空桶语义。

判别力自证（反向改动会让哪条红）：
- 摘掉 `off_loop.run_long`（改回事件循环直跑）→ `test_batch_render_runs_off_loop` 红
- 删掉重复 key 的 `model_validator` → `test_duplicate_keys_rejected_422` 红
- 删掉 item 数 ≤128 校验 → `test_too_many_items_rejected_422` 红
- 权限拒绝改成 403 → `test_non_member_gets_missing_not_403` 红
- 忽略 api_id 的分支改成真读表 → `test_api_id_without_project_id_is_ignored` 红
- 响应失败项回退部分渲染文本 → `test_missing_ref_returns_null_text` 红
- 删掉 `load_bank_vars` 的 `api_id is None` 早返回（interface 桶不再置空）→
  `test_load_bank_vars_none_api_id_keeps_interface_empty` 与
  `test_resolve_vars_without_api_id_interface_ref_is_missing` 红（整支评审 P1-1）
"""

from __future__ import annotations

import json
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.bank_variable import BankVariable
from app.models.project import Project, ProjectMember
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.bank_vars import load_bank_vars

#: 独立测试库环境变量在 pytest 命令行给（SIMMOCK_TEST_DB_URL=…simmock_test_ctrl7），
#: conftest 只认 `SIMMOCK_TEST_DB_URL`，与其他并行会话的测试库互不踩。
ENDPOINT = "/api/v1/template/resolve-vars"


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _seed_user(session, code: str) -> User:
    u = User(username=f"rv-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    return u


async def _seed_project(session, code: str, owner_id: int, is_public: bool = False) -> Project:
    p = Project(code=code, name=code, owner_id=owner_id, is_public=is_public)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _seed_api(session, project: Project, path: str = "/v") -> Api:
    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api


async def _seed_var(session, project_id: int, api_id, name: str, value: str) -> BankVariable:
    row = BankVariable(
        project_id=project_id, api_id=api_id,
        scope="global" if api_id is None else "interface",
        name=name, value=value,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _post(session, user, payload: dict) -> AsyncClient:
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(user.username), json=payload)
    assert r.status_code == 200, r.text
    return r


# ---------------------------------------------------------------------------
# ① brief Step 1 的两条：渲染成功 + 缺失失败
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resolve_vars_returns_rendered_and_missing(session):
    """owner 的请求：已定义引用渲染出值，未定义引用 text=null + missing。"""
    u = await _seed_user(session, "owner")
    p = await _seed_project(session, "rv-owner", u.id)
    api = await _seed_api(session, p)
    await _seed_var(session, p.id, None, "uid", "7")          # global 桶
    await _seed_var(session, p.id, api.id, "tok", "abc")      # interface 桶

    r = await _post(session, u, {
        "project_id": p.id, "api_id": api.id,
        "items": [
            {"key": "path", "text": "/u/${vars.global.uid}"},
            {"key": "iface", "text": "${vars.interface.tok}"},
            {"key": "body", "text": "${vars.global.nope}"},
        ],
    })
    items = {i["key"]: i for i in r.json()["items"]}
    assert items["path"]["text"] == "/u/7"
    assert items["path"]["missing"] == []
    assert items["path"]["bad_expr"] == []
    assert items["path"]["truncated"] is False
    assert items["iface"]["text"] == "abc"
    assert items["body"]["text"] is None
    assert items["body"]["missing"] == ["vars.global.nope"]


@pytest.mark.asyncio
async def test_missing_ref_returns_null_text(session):
    """失败项**绝不**回退部分渲染文本（裁定 #5：`text=None`，不带半渲染结果）。"""
    u = await _seed_user(session, "owner")
    p = await _seed_project(session, "rv-partial", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "mixed", "text": "/u/${vars.global.uid}/${vars.global.gone}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    # 半渲染会给出 "/u/7/${vars.global.gone}" —— 两种缺失形态都不许出现。
    assert item["text"] != "/u/7/${vars.global.gone}"
    assert "vars.global.uid" not in (item["missing"])


@pytest.mark.asyncio
async def test_non_member_gets_missing_not_403(session):
    """非成员：恒 200、两桶全空、所有引用进 missing（裁定 #3：不 403、不泄漏存在性）。"""
    owner = await _seed_user(session, "p-owner")
    p = await _seed_project(session, "rv-private", owner.id, is_public=False)
    await _seed_var(session, p.id, None, "uid", "secret-7")
    intruder = await _seed_user(session, "intruder")

    r = await _post(session, intruder, {
        "project_id": p.id,
        "items": [{"key": "a", "text": "${vars.global.uid}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.global.uid"]


@pytest.mark.asyncio
async def test_member_reads_both_buckets(session):
    """成员：global 桶（api_id IS NULL）+ interface 桶（本接口行）都要读进来。"""
    owner = await _seed_user(session, "m-owner")
    p = await _seed_project(session, "rv-member", owner.id)
    api = await _seed_api(session, p)
    await _seed_var(session, p.id, None, "g", "gv")
    await _seed_var(session, p.id, api.id, "i", "iv")
    member = await _seed_user(session, "m-member")
    session.add(ProjectMember(project_id=p.id, user_id=member.id))
    await session.commit()

    r = await _post(session, member, {
        "project_id": p.id, "api_id": api.id,
        "items": [
            {"key": "g", "text": "${vars.global.g}"},
            {"key": "i", "text": "${vars.interface.i}"},
        ],
    })
    items = {i["key"]: i for i in r.json()["items"]}
    assert items["g"]["text"] == "gv"
    assert items["i"]["text"] == "iv"


@pytest.mark.asyncio
async def test_load_bank_vars_none_api_id_keeps_interface_empty(session):
    """`api_id=None`：只读项目级行，interface 桶必须为空（整支评审 P1-1 回归）。

    直接钉服务层的分桶：项目内同时有项目级行与接口行时，
    `load_bank_vars(..., None)` 的第二桶不得把项目级行再装一遍。旧实现
    `v.api_id == api_id` 在 api_id=None 时退化成 `None == None`，对同一批
    项目级行恒真 → `vars.interface` 被灌入 `vars.global` 的全部行。
    """
    u = await _seed_user(session, "bucket-owner")
    p = await _seed_project(session, "rv-buckets", u.id)
    api = await _seed_api(session, p)
    await _seed_var(session, p.id, None, "g", "gv")
    await _seed_var(session, p.id, api.id, "i", "iv")

    g, i = await load_bank_vars(session, p.id, None)
    assert g == {"g": "gv"}
    assert i == {}, f"api_id=None 时 interface 桶必须为空，实际 {i!r}"


@pytest.mark.asyncio
async def test_resolve_vars_without_api_id_interface_ref_is_missing(session):
    """project_id 有值、api_id 缺省：`${vars.interface.g}` 必须判 missing。

    与 `/template/try` 同口径：没有 api 上下文就没有 interface 命名空间。
    旧实现会把项目级行同时装进 interface 桶，静默返回 global 同名值
    （整支评审 P1-1 的端到端表现）。
    """
    u = await _seed_user(session, "noid-owner")
    p = await _seed_project(session, "rv-noid", u.id)
    await _seed_var(session, p.id, None, "g", "global-secret")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [
            {"key": "g", "text": "${vars.global.g}"},
            {"key": "i", "text": "${vars.interface.g}"},
        ],
    })
    items = {i["key"]: i for i in r.json()["items"]}
    assert items["g"]["text"] == "global-secret"
    assert items["i"]["text"] is None
    assert items["i"]["missing"] == ["vars.interface.g"]


@pytest.mark.asyncio
async def test_public_project_readable_by_non_member(session):
    """公开项目：`_may_read_project_vars` 放行非成员（与 require_member 同口径）。"""
    owner = await _seed_user(session, "pub-owner")
    p = await _seed_project(session, "rv-public", owner.id, is_public=True)
    await _seed_var(session, p.id, None, "pub", "pv")
    other = await _seed_user(session, "pub-other")

    r = await _post(session, other, {
        "project_id": p.id,
        "items": [{"key": "a", "text": "${vars.global.pub}"}],
    })
    assert r.json()["items"][0]["text"] == "pv"


@pytest.mark.asyncio
async def test_other_api_interface_var_not_visible(session):
    """跨接口隔离：读的是 `api_id == 传入值` 的槽位，别的接口行不进桶。"""
    owner = await _seed_user(session, "iso-owner")
    p = await _seed_project(session, "rv-iso", owner.id)
    api_a = await _seed_api(session, p, "/a")
    api_b = await _seed_api(session, p, "/b")
    await _seed_var(session, p.id, api_a.id, "x", "a-value")

    r = await _post(session, owner, {
        "project_id": p.id, "api_id": api_b.id,
        "items": [{"key": "x", "text": "${vars.interface.x}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.interface.x"]


@pytest.mark.asyncio
async def test_escaped_dollar_rendered(session):
    """`$${...}` 是转义：丢第一个 `$`，其余原样保留（render_refs 单一语义）。"""
    u = await _seed_user(session, "esc-owner")
    p = await _seed_project(session, "rv-esc", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "e", "text": "cost $${vars.global.uid} = ${vars.global.uid}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] == "cost ${vars.global.uid} = 7"
    assert item["missing"] == []


# ---------------------------------------------------------------------------
# ② 请求形状：裁定 #1/7 的限额与校验
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_duplicate_keys_rejected_422(session):
    """重复 key 会让前端 map 歧义 → 422（Pydantic v2 model_validator(mode='after')）。"""
    u = await _seed_user(session, "dup-owner")
    p = await _seed_project(session, "rv-dup", u.id)
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(u.username), json={
            "project_id": p.id,
            "items": [
                {"key": "a", "text": "x"},
                {"key": "a", "text": "y"},
            ],
        })
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_too_many_items_rejected_422(session):
    """item 数 ≤128（裁定 #7 的 item cap）。"""
    u = await _seed_user(session, "many-owner")
    p = await _seed_project(session, "rv-many", u.id)
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(u.username), json={
            "project_id": p.id,
            "items": [{"key": f"k{i}", "text": "x"} for i in range(129)],
        })
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_total_char_budget_rejected_422(session):
    """sum(len(key)+len(text)) ≤ 262144：128 项各塞 2100 字符就超预算 → 422。"""
    u = await _seed_user(session, "big-owner")
    p = await _seed_project(session, "rv-big", u.id)
    items = [{"key": f"k{i}", "text": "x" * 2100} for i in range(128)]
    assert sum(len(i["key"]) + len(i["text"]) for i in items) > 262144
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(u.username), json={
            "project_id": p.id, "items": items,
        })
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_key_over_max_length_rejected_422(session):
    """`key` max_length=128：129 字符的 key → 422。"""
    u = await _seed_user(session, "keylen-owner")
    p = await _seed_project(session, "rv-keylen", u.id)
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(u.username), json={
            "project_id": p.id,
            "items": [{"key": "k" * 129, "text": "x"}],
        })
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_text_over_max_length_rejected_422(session):
    """`text` max_length=65536：65537 字符的 text → 422。"""
    u = await _seed_user(session, "txtlen-owner")
    p = await _seed_project(session, "rv-txtlen", u.id)
    async with _client() as c:
        r = await c.post(ENDPOINT, headers=_bearer(u.username), json={
            "project_id": p.id,
            "items": [{"key": "k", "text": "x" * 65_537}],
        })
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_api_id_without_project_id_is_ignored(session):
    """`api_id` 无 `project_id` → 忽略 api_id（裁定 #7）：不读表、两桶空、无新错误键。

    判据：请求照常 200，引用判 missing（空桶语义），**绝不**按 api_id 单独读表。
    """
    u = await _seed_user(session, "apionly-owner")
    p = await _seed_project(session, "rv-apionly", u.id)
    api = await _seed_api(session, p)
    await _seed_var(session, p.id, api.id, "tok", "abc")  # 接口级行存在

    r = await _post(session, u, {
        "api_id": api.id,  # 无 project_id
        "items": [{"key": "t", "text": "${vars.interface.tok}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.interface.tok"]


@pytest.mark.asyncio
async def test_no_project_id_and_no_vars_still_200(session):
    """两桶都空（连 project_id 都没传）也要 200 + missing，绝不 500/403。"""
    u = await _seed_user(session, "bare-owner")
    r = await _post(session, u, {
        "items": [{"key": "a", "text": "${vars.global.anything}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.global.anything"]


@pytest.mark.asyncio
async def test_unknown_project_id_act_as_no_permission(session):
    """project_id 指向不存在的项目：`_may_read_project_vars` 返回 False → 空桶。"""
    u = await _seed_user(session, "ghost-owner")
    r = await _post(session, u, {
        "project_id": 999999,
        "items": [{"key": "a", "text": "${vars.global.g}"}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.global.g"]


@pytest.mark.asyncio
async def test_unauthenticated_rejected(session):
    """登录闸：未带 token → 401（沿用 get_current_user）。"""
    async with _client() as c:
        r = await c.post(ENDPOINT, json={"items": [{"key": "a", "text": "x"}]})
    assert r.status_code == 401, r.text


# ---------------------------------------------------------------------------
# ③ off_loop 隔离（裁定 #8/#9：整个批量渲染进 run_long，隔离事件循环 CPU）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_batch_render_runs_off_loop(session, monkeypatch):
    """整批 render_refs 必须在 `off_loop.run_long` 的 worker 线程里跑（裁定 #9）。

    证据方式：monkeypatch `template_tools.run_long`，把传给它的 fn 包一层
    「记录执行线程」的壳。fn 的执行线程 ≠ 事件循环线程才通过 —— 摘除
    run_long（改回事件循环直跑）时 fn 与测试跑在同一线程，这条必红。
    """
    import threading

    from app.routers import template_tools as tt

    u = await _seed_user(session, "offloop-owner")
    p = await _seed_project(session, "rv-offloop", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    seen_threads: list[int] = []
    real_run_long = tt.run_long

    async def spy_run_long(fn, *args, **kwargs):
        def probe_fn(*a, **kw):
            seen_threads.append(threading.get_ident())
            return fn(*a, **kw)
        return await real_run_long(probe_fn, *args, **kwargs)

    monkeypatch.setattr(tt, "run_long", spy_run_long)

    loop_thread_id = threading.get_ident()
    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "path", "text": "/u/${vars.global.uid}"}],
    })
    assert r.json()["items"][0]["text"] == "/u/7"

    assert seen_threads, "run_long 未被调用 —— 整批渲染没走 off_loop（裁定 #9）"
    for tid in seen_threads:
        assert tid != loop_thread_id, "批量渲染跑在事件循环线程上 —— run_long 被摘除？"


@pytest.mark.asyncio
async def test_batch_render_uses_long_pool(session, monkeypatch):
    """渲染走的是 `_long_pool`（长任务池），不是热路径 `_pool`（裁定 #8：off_loop.run_long）。

    热路径池混进秒级 CPU 任务会让 /mock 排队 —— 这正是 off_loop 拆两个池的理由。
    变异方向：把实现改成 `off_loop.run`（热路径池）→ fn 落在 _pool 的 worker 里、
    不在 _long_pool._threads → 红。
    """
    import threading

    from app.routers import template_tools as tt
    from app.services import off_loop

    u = await _seed_user(session, "pool-owner")
    p = await _seed_project(session, "rv-pool", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    seen: list[int] = []
    real_run_long = tt.run_long

    async def spy_run_long(fn, *args, **kwargs):
        def probe_fn(*a, **kw):
            seen.append(threading.get_ident())
            return fn(*a, **kw)
        return await real_run_long(probe_fn, *args, **kwargs)

    monkeypatch.setattr(tt, "run_long", spy_run_long)
    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "path", "text": "/u/${vars.global.uid}"}],
    })
    assert r.json()["items"][0]["text"] == "/u/7"
    assert seen, "run_long 未被调用"
    # ThreadPoolExecutor 的 worker 线程是惰性创建的：跑完一次后必须在池里。
    pool_thread_ids = {t.ident for t in off_loop._long_pool._threads}
    assert seen[0] in pool_thread_ids, (
        f"批量渲染没有落在 off_loop._long_pool 的 worker 里"
        f"（fn 执行线程 {seen[0]}，池里 {pool_thread_ids}）"
    )


# ---------------------------------------------------------------------------
# ④ truncated 端到端透传（评审补钉：6144 字符稠密未闭合 `${` 在形状闸内
#    即耗尽重扫预算 —— 引擎预算公式 n + min(8M, max(32n, 1M))，n=6144 时
#    实测 ~0.07s 触发；此前报告「形状闸内塞不下触发文本」的说法已被推翻）
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_truncated_passes_through_end_to_end(session):
    """扫描预算耗尽 → 该 item `truncated=true` 且 `text=null`，逐 item 透传。

    稠密未闭合 `${`（每 4 字符一个）在 6144 字符（远小于单 item 65536 上限、
    远小于整批 262144 预算）就触发引擎重扫预算耗尽。这个信号必须原样给到
    HTTP 响应：前端拿到 `truncated=true` 当字段级阻断，不能当成功渲染。
    """
    u = await _seed_user(session, "trunc-owner")
    p = await _seed_project(session, "rv-trunc", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    dense_unclosed = "${a" * 1024          # 3072 字符：实测稳定触发（余量 4 倍）
    assert len(dense_unclosed) <= 65_536
    r = await _post(session, u, {
        "project_id": p.id,
        "items": [
            {"key": "benign", "text": "/u/${vars.global.uid}"},
            {"key": "pathological", "text": dense_unclosed},
        ],
    })
    items = {i["key"]: i for i in r.json()["items"]}
    # 病态项：truncated 透传 + 失败形状（text=null，无部分渲染）
    assert items["pathological"]["truncated"] is True
    assert items["pathological"]["text"] is None
    # 同批良性项不受影响（逐 item 隔离，不被病态项拖成失败）
    assert items["benign"]["text"] == "/u/7"
    assert items["benign"]["truncated"] is False


# ---------------------------------------------------------------------------
# ③ round2 P1-3：kind="json"（解析 → 逐字符串叶子渲染 → 重新序列化）
#
# 判别力自证（反向改动会让哪条红）：
# - 把 json 分支并入 render_refs 直替换 → `test_json_kind_escapes_quotes…` 红
#   （变量值里的 `"` / 换行会产出非法 JSON）
# - json.loads 失败回退部分渲染文本 → `test_json_kind_invalid_json…` 红
# - 叶子缺失当成功返回 → `test_json_kind_missing_ref…` 红
# - 只支持对象顶层（数组/标量当非法）→ `test_json_kind_accepts_array_and_scalar_toplevel` 红
# - kind 默认值改成 json → `test_kind_defaults_to_text_does_not_parse_json` 红
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_json_kind_renders_leaves_and_reserializes(session):
    """kind=json：整段按 JSON 处理，字符串叶子渲染，其余类型原样保留。"""
    u = await _seed_user(session, "json-owner")
    p = await _seed_project(session, "rv-json", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{
            "key": "body", "kind": "json",
            "text": '{"id":"${vars.global.uid}","n":3,"ok":true,"xs":["${vars.global.uid}"]}',
        }],
    })
    item = r.json()["items"][0]
    assert item["text"] is not None
    assert json.loads(item["text"]) == {"id": "7", "n": 3, "ok": True, "xs": ["7"]}
    # 紧凑序列化：重排后仍是同一份结构，不引入多余空白
    assert " " not in item["text"]


@pytest.mark.asyncio
async def test_json_kind_escapes_quotes_from_variable_value(session):
    """变量值里的引号/换行必须被转义成合法 JSON —— 字符串直替换会弄坏结构。"""
    u = await _seed_user(session, "json-quote")
    p = await _seed_project(session, "rv-json-quote", u.id)
    await _seed_var(session, p.id, None, "evil", 'a"b\nc\\d')

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "body", "kind": "json", "text": '{"v":"${vars.global.evil}"}'}],
    })
    item = r.json()["items"][0]
    assert item["text"] is not None
    assert json.loads(item["text"]) == {"v": 'a"b\nc\\d'}


@pytest.mark.asyncio
async def test_json_kind_invalid_json_returns_bad_expr(session):
    """半截 JSON → text=null + bad_expr 标记，绝不整段文本替换后回传。"""
    u = await _seed_user(session, "json-bad")
    p = await _seed_project(session, "rv-json-bad", u.id)

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "body", "kind": "json", "text": '{"v": '}],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["bad_expr"] == ["(invalid JSON)"]


@pytest.mark.asyncio
async def test_json_kind_missing_ref_returns_null_text(session):
    """json 叶子里的未定义引用：missing 逐名回传，text=null（不部分渲染）。"""
    u = await _seed_user(session, "json-miss")
    p = await _seed_project(session, "rv-json-miss", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{
            "key": "body", "kind": "json",
            "text": '{"a":"${vars.global.uid}","b":"${vars.global.gone}"}',
        }],
    })
    item = r.json()["items"][0]
    assert item["text"] is None
    assert item["missing"] == ["vars.global.gone"]


@pytest.mark.asyncio
async def test_json_kind_accepts_array_and_scalar_toplevel(session):
    """顶层是数组或裸字符串也是合法 JSON，不能只支持对象。"""
    u = await _seed_user(session, "json-top")
    p = await _seed_project(session, "rv-json-top", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [
            {"key": "arr", "kind": "json", "text": '[1,"${vars.global.uid}"]'},
            {"key": "scalar", "kind": "json", "text": '"${vars.global.uid}"'},
        ],
    })
    items = {i["key"]: i for i in r.json()["items"]}
    assert json.loads(items["arr"]["text"]) == [1, "7"]
    assert json.loads(items["scalar"]["text"]) == "7"


@pytest.mark.asyncio
async def test_kind_defaults_to_text_does_not_parse_json(session):
    """不传 kind 的存量调用方保持 text 语义：`{` 开头的普通文本不做 JSON 解析。"""
    u = await _seed_user(session, "default-text")
    p = await _seed_project(session, "rv-default-text", u.id)
    await _seed_var(session, p.id, None, "uid", "7")

    r = await _post(session, u, {
        "project_id": p.id,
        "items": [{"key": "raw", "text": '{"v":"${vars.global.uid}"'}],
    })
    item = r.json()["items"][0]
    # 直替换（即使结果不是合法 JSON）仍是 text 语义的成功渲染
    assert item["text"] == '{"v":"7"'
    assert item["bad_expr"] == []
