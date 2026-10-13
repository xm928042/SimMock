"""操作列表的**服务端分页 + 服务端筛选**端点测试（2026-10-12）。

背景：`list_operations` 原先返回**全量数组**、筛选由前端 computed 做。改成服务端
分页（先 count 再 offset/limit）后，筛选必须一起搬进 where —— 前端手里只有当前
这一页，过滤它等于「只在第 1 页里搜」，而 total 还是未筛前的数。本文件逐条钉住
这件事，以及分页端点共有的几条防线。

与 `test_bank.py` 同款 fixture 风格（_seed / _bearer / _client / session）。
跑法：cd backend && python3 -m pytest tests/test_bank_operation_pagination.py -q
"""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.bank_operation import BankOperation
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password

BASE = "/api/v1/projects/{pid}/bank-operations"


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, project_code: str = "opdemo"):
    u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=project_code, name=project_code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


def _op(p, name: str, **kw) -> BankOperation:
    """建一条 db_query 操作。kw 可覆盖 op_type / sql_text / http_url / description。"""
    return BankOperation(
        project_id=p.id,
        name=name,
        op_type=kw.pop("op_type", "db_query"),
        sql_text=kw.pop("sql_text", "SELECT 1"),
        capture_rules=[],
        timeout_ms=5000,
        max_rows=100,
        is_write=False,
        **kw,
    )


# ---------------------------------------------------------------------------
# 信封形状：从 list[OperationRead] 变成 {items,total}
# ---------------------------------------------------------------------------

async def test_envelope_shape(session):
    """响应必须是 {items,total} 而不是裸数组。

    这是**破坏性变更**：两个前端消费者都要读 `.data.items`。把 `.data` 当数组用
    时运行时是个对象，`rows.value = data` 之后表格整个空掉且不报错 —— 最难查的坏。
    """
    _, p = await _seed(session)
    c = _client()
    r = await c.get(BASE.format(pid=p.id), headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, dict), f"期望信封对象，拿到 {type(body).__name__}"
    assert set(body) == {"items", "total"}, body.keys()
    assert body["items"] == []
    assert body["total"] == 0


async def test_pages_cover_all_rows_without_dup_or_gap(session):
    """25 条 / 每页 20：第一页 20 条、第二页 5 条，两页合起来不重不漏。

    排序字段是 `id`（唯一键）—— 分页之间不重不漏正是靠它。若有人把 order_by
    换成非唯一字段，这个用例会开始偶发失败。
    """
    _, p = await _seed(session)
    for i in range(25):
        session.add(_op(p, f"op{i:02d}"))
    await session.commit()

    c = _client()
    r1 = await c.get(BASE.format(pid=p.id), params={"page": 1, "page_size": 20},
                     headers=_bearer("alice"))
    r2 = await c.get(BASE.format(pid=p.id), params={"page": 2, "page_size": 20},
                     headers=_bearer("alice"))
    assert r1.status_code == 200 and r2.status_code == 200
    b1, b2 = r1.json(), r2.json()
    assert b1["total"] == 25 and b2["total"] == 25, "total 是筛选后总数，翻页不变"
    assert len(b1["items"]) == 20 and len(b2["items"]) == 5
    ids = [x["id"] for x in b1["items"]] + [x["id"] for x in b2["items"]]
    assert len(set(ids)) == 25, "翻页之间不允许重复行"
    assert ids == sorted(ids), "次序保持 id 升序（改造前就是这个次序）"


async def test_total_is_filtered_count_not_project_count(session):
    """total 必须是**当前筛选条件下**的命中数，不是项目全量。

    分页器拿 total 算页数：给它未筛前的数，用户搜完看到「共 25 条」却只有 2 条
    可翻，会以为数据丢了。
    """
    _, p = await _seed(session)
    for i in range(20):
        session.add(_op(p, f"db{i}", op_type="db_query"))
    for i in range(5):
        session.add(_op(p, f"http{i}", op_type="http_request", sql_text=None,
                        http_url="https://example.com/x"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"op_type": "http_request"},
                    headers=_bearer("alice"))
    b = r.json()
    assert b["total"] == 5, b["total"]
    assert len(b["items"]) == 5


# ---------------------------------------------------------------------------
# 服务端筛选：keyword 四字段 OR、op_type 等值、两者 AND
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field,kwargs", [
    ("name", {"name": "登录拿token", "sql_text": "SELECT 1"}),
    ("sql_text", {"name": "x", "sql_text": "SELECT * FROM t_token"}),
    ("http_url", {"name": "x", "op_type": "http_request", "sql_text": None,
                  "http_url": "https://api.example.com/token"}),
    ("description", {"name": "x", "description": "从登录态里取 token"}),
])
async def test_keyword_matches_each_of_four_fields(session, field, kwargs):
    """「搜一个词」在用户心里是哪儿出现都算：name/sql_text/http_url/description 四字段 OR。

    备注列是可见列（2026-10-10 用户要求补的），用户容易以为能搜，placeholder 也
    声明了「搜索名称 / SQL / URL / 备注」—— 四个都得中，少一个就是承诺了没做到。
    """
    _, p = await _seed(session)
    session.add(_op(p, **kwargs))
    session.add(_op(p, "无关的操作", sql_text="SELECT 2", description="别的"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"keyword": "token"},
                    headers=_bearer("alice"))
    b = r.json()
    assert b["total"] == 1, f"{field} 未命中：{b}"
    assert b["items"][0]["name"] == kwargs["name"]


async def test_keyword_and_op_type_are_and(session):
    """两个条件是 AND 不是 OR：「搜名字带 token 的**接口请求**」是一句话。"""
    _, p = await _seed(session)
    session.add(_op(p, "token查询", op_type="db_query"))
    session.add(_op(p, "token接口", op_type="http_request", sql_text=None,
                    http_url="https://x.example.com"))
    session.add(_op(p, "无关", op_type="http_request", sql_text=None,
                    http_url="https://y.example.com"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id),
                    params={"keyword": "token", "op_type": "http_request"},
                    headers=_bearer("alice"))
    b = r.json()
    assert b["total"] == 1, b
    assert b["items"][0]["name"] == "token接口"


async def test_keyword_is_case_insensitive(session):
    """大小写不敏感（MySQL 默认 collation 即 ci；与前端原先的 toLowerCase 口径一致）。"""
    _, p = await _seed(session)
    session.add(_op(p, "LoginFlow", sql_text="SELECT 1"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"keyword": "loginflow"},
                    headers=_bearer("alice"))
    assert r.json()["total"] == 1


async def test_like_wildcards_are_escaped(session):
    """`%` / `_` 必须按**字面**匹配，不能当通配符。

    不转义时 `LIKE '%%%'` 匹配全部行 —— 用户在搜索框里敲一个百分号，看到「所有
    操作都搜出来了」，而他真正要找的是那个百分号。转义走全仓唯一一份 like.py。
    """
    _, p = await _seed(session)
    session.add(_op(p, "含百分号a%b"))
    session.add(_op(p, "不含通配符axb"))
    session.add(_op(p, "下划线a_b"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"keyword": "%"},
                    headers=_bearer("alice"))
    b = r.json()
    assert b["total"] == 1, f"搜 % 只该命中名字里真有 % 的那条，拿到 {b}"
    assert b["items"][0]["name"] == "含百分号a%b"

    r2 = await c.get(BASE.format(pid=p.id), params={"keyword": "_"},
                     headers=_bearer("alice"))
    b2 = r2.json()
    assert b2["total"] == 1, f"搜 _ 只该命中名字里真有 _ 的那条，拿到 {b2}"
    assert b2["items"][0]["name"] == "下划线a_b"


async def test_keyword_does_not_match_across_fields(session):
    """四字段是各自匹配再 OR，**不是**先拼成一串再匹配。

    拼成一串时 name=`user` + sql=`SELECT` 会被 haystack 里的空格变成跨字段通配符：
    "user select" 命中 name=user、sql=SELECT **另一列** 的那行。这正是改造前前端
    computed 的分字段 OR 要防的（见 DataBankDrawer 旧注释），搬服务端后必须保持。
    """
    _, p = await _seed(session)
    session.add(_op(p, "user", sql_text="SELECT 1"))
    session.add(_op(p, "select", sql_text="SELECT 1"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"keyword": "user select"},
                    headers=_bearer("alice"))
    assert r.json()["total"] == 0, "跨字段空格不该变成通配符"


# ---------------------------------------------------------------------------
# 入参校验：越界/非法值是 422 或 400，不是静默忽略
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("params", [
    {"page": 0},
    {"page": -1},
    {"page_size": 0},
    {"page_size": 201},
    {"op_type": "delete_everything"},
])
async def test_bad_params_are_422(session, params):
    """越界 page / page_size、非法 op_type 一律 422，不静默返回第一页或空列表。

    「答非所问比报错更坏」：用户点了一个筛选项却看到空列表，他分不清是「真没数据」
    还是「选项坏了」，而这两者的处置完全相反。
    """
    _, p = await _seed(session)
    c = _client()
    r = await c.get(BASE.format(pid=p.id), params=params, headers=_bearer("alice"))
    assert r.status_code == 422, f"{params} 期望 422，拿到 {r.status_code}: {r.text[:200]}"


async def test_huge_page_is_rejected_not_1064(session):
    """超大 page 必须被 Query(le=MAX_PAGE) 挡成 422，不能直达 SQL。

    offset 越界在 MySQL 是 **1064 语法错**（`LIMIT` 的 offset 是无符号 BIGINT），
    而那个异常不在 IntegrityError 里 → 全仓只给 AppError 挂了 handler → **500 逃逸**。
    完整实测表见 app/utils/pagination.py 的模块 docstring。
    """
    _, p = await _seed(session)
    c = _client()
    r = await c.get(BASE.format(pid=p.id), params={"page": 10**18},
                    headers=_bearer("alice"))
    assert r.status_code == 422, r.status_code


async def test_blank_keyword_means_no_filter(session):
    """空串/全空白 keyword = 不限，不是「一条都不返回」。

    前端已把空串转成 undefined，这里是第二道：`if keyword and keyword.strip()`。
    少了 strip 的话，用户从别处粘来一个带尾随空格的关键词就会搜出 0 条。
    """
    _, p = await _seed(session)
    session.add(_op(p, "a"))
    session.add(_op(p, "b"))
    await session.commit()

    c = _client()
    for kw in ("", "   "):
        r = await c.get(BASE.format(pid=p.id), params={"keyword": kw},
                        headers=_bearer("alice"))
        assert r.json()["total"] == 2, f"keyword={kw!r} 应视为不限"


# ---------------------------------------------------------------------------
# 隔离
# ---------------------------------------------------------------------------

async def test_other_project_operations_not_visible(session):
    """只看本项目的操作：分页 + count 都带 project_id，别人的数据一条不漏进来。"""
    _, p = await _seed(session, "opdemo")
    u2 = User(username="bob", password_hash=hash_password("p"), is_admin=True)
    session.add(u2)
    await session.commit()
    await session.refresh(u2)
    p2 = Project(code="other", name="other", owner_id=u2.id)
    session.add(p2)
    await session.commit()
    await session.refresh(p2)
    for i in range(3):
        session.add(_op(p, f"mine{i}"))
    for i in range(7):
        session.add(_op(p2, f"theirs{i}"))
    await session.commit()

    c = _client()
    r = await c.get(BASE.format(pid=p.id), headers=_bearer("alice"))
    b = r.json()
    assert b["total"] == 3, b["total"]
    assert [x["name"] for x in b["items"]] == ["mine0", "mine1", "mine2"]
