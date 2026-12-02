"""变量值超尺寸的三个洞（2026-09-30，A1/A2/A3）。

背景：`simmock_bank_variables.value` 是 MySQL **TEXT**，列上限 65535 **字节**
（表 utf8mb4：汉字 3 字节、emoji 4 字节）。用户明确不改列型（不升 MEDIUMTEXT），
所以这三条全靠**行为**兜：

- **A1** 手动建/改变量值超限 → 一句中文 **400**，不是 500 逃逸
  （实测驱动抛 ``DataError(1406)``，它**不是** ``IntegrityError`` 子类，
  原来只 ``except IntegrityError`` 拦不住）。
- **A2** 请求期写回超限被静默跳过 → 用户在**调用日志的步骤明细**里看到
  「变量 X 因值过大未写回（字符数 / 字节数 / 上限）」，而不是"变量就是没出来"。
- **A3** 上限按**字节**判，不按字符：旧闸门 60000 **字符**对中文是假闸门
  （实测 21846 个汉字 = 21846 字符 / 65538 字节能过闸门，insert 时才 500）。

判别力自证（反向改动会让哪些变红）：
- 把 `_upsert_project_writes` 的字节判定改回字符判定 → A3 的三条
  （多字节手动 400、emoji 写回、多字节写回）+ 写回边界那条变红。
- 去掉 ``_reject_oversize_value`` / ``except DataError`` → A1 的三条变红。
- 去掉 details 明细行 → A2 两条变红（端到端 + 重试去重）。
"""

from __future__ import annotations

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import or_, select
from sqlalchemy.exc import DataError

from app.db import SessionLocal
from app.main import app
from app.models.api import Api
from app.models.bank_operation import BankOperation
from app.models.bank_variable import (
    VALUE_MAX_BYTES,
    BankVariable,
    utf8_size,
    value_fits_column,
    value_size_facts,
    value_size_message,
)
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.routers import mock as mock_mod
from app.security import create_access_token, hash_password
from app.services.secret_box import encrypt_secret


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


async def _make_var(session, project, name: str, value: str = "v") -> BankVariable:
    v = BankVariable(project_id=project.id, name=name, value=value, scope="project")
    session.add(v)
    await session.commit()
    await session.refresh(v)
    return v


async def _var_map(session, project) -> dict:
    """本项目**项目级**变量的 名→值 映射（接口级行不算）。

    ⚠️ scope 谓词是 2026-10-14 二期 Task 8 补的：本文件断的是「被拒的写入
    不得留下半行」这类落库事实，而接口级行与项目级行同名共存是合法的
    （唯一约束三元）。不加谓词时，任何顺手造的接口级行都会让
    `assert await _var_map(...) == {}` 变成「多出来一个键」的假红。
    判据与读端 `_project_scope_clause` 同源。
    """
    rows = (await session.execute(
        select(BankVariable).where(
            BankVariable.project_id == project.id,
            or_(BankVariable.scope == "global", BankVariable.api_id.is_(None)),
        )
    )).scalars().all()
    return {v.name: v.value for v in rows}


async def _last_log(session) -> RequestLog:
    rows = (await session.execute(
        select(RequestLog).order_by(RequestLog.id.desc()))).scalars().all()
    assert rows, "应有一条调用日志"
    return rows[0]


async def _seed_writeback_api(session, project, op_id_of=None):
    """建一个带 post_steps 的 Api + 默认 example（操作由调用方先建好）。"""
    api = Api(project_id=project.id, method="GET", path="/v", match_type="exact",
              post_steps=[{"op_id": op_id_of}])
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="默认", is_default=True,
                    response_format="json", response_body='{"ok": true}')
    session.add(ex)
    await session.commit()
    return api


async def _make_capture_op(session, project, name="回写员"):
    """建一个 scope=global 捕获的 sqlite 操作（不真连，测试会桩掉执行器）。"""
    ds = DataSource(project_id=project.id, name="ds", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(
        project_id=project.id, name=name, op_type="db_query", datasource_id=ds.id,
        sql_text="SELECT 1",
        capture_rules=[{"var": "tok", "path": "$.rows[0].v", "scope": "global"}],
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op


# ---------------------------------------------------------------------------
# 纯函数：常量与文案（不碰 DB，最快的护栏）
# ---------------------------------------------------------------------------


def test_value_max_bytes_is_text_limit():
    """上限常量必须等于 MySQL TEXT 的 65535 字节 —— 改列型时这里第一个红。"""
    assert VALUE_MAX_BYTES == 65_535


def test_writeback_gate_shares_the_same_constant():
    """写回闸门与手动路径**共用**一个上限常量（不许各写一个魔数）。"""
    assert mock_mod.MAX_WRITE_VALUE_BYTES == VALUE_MAX_BYTES


def test_value_size_message_is_chinese_vendor_neutral():
    """文案：点名变量 / 字符数 / 字节数 / 上限，且**不含任何数据库原文**。

    不许出现 "Data too long" / "column" / "MySQL" / "SQLSTATE" ——
    那是驱动内部措辞，透给用户既泄露实现，换驱动换库又失真。
    """
    msg = value_size_message("头像图", "中" * 25000, action="的值超长")
    assert "头像图" in msg
    assert "25000" in msg and "75000" in msg      # 字符数与字节数都报
    assert str(VALUE_MAX_BYTES) in msg
    for leaked in ("Data too long", "column", "MySQL", "SQLSTATE", "1406"):
        assert leaked not in msg, f"文案泄露了数据库原文：{leaked}"


def test_value_size_facts_counts_bytes_not_chars():
    """同一个字符串，字符数与字节数必须分别报对（这是 A3 的判据本体）。"""
    assert value_size_facts("中") == "有 1 个字符、3 字节"
    assert value_size_facts("a") == "有 1 个字符、1 字节"
    assert value_size_facts("\U0001f600") == "有 1 个字符、4 字节"


def test_size_judgement_never_raises_on_lone_surrogate():
    """判据函数**永不抛**：孤立代理（U+D800）能活着进到应用里。

    challenger 审计实测：uvicorn 按 UTF-8 解 body，解不出的字节在 Python 里
    就是孤立代理，pydantic 不拦（合法 str）。若判据里裸调 ``.encode("utf-8")``，
    这个 UnicodeEncodeError 就是**本次新增的 500 逃逸口**。
    """
    bad = "ab\ud800cd"
    assert utf8_size(bad) is None
    assert value_fits_column(bad) is False
    assert "孤立代理" in value_size_facts(bad)
    assert "存不进数据库" in value_size_facts(bad)


@pytest.mark.asyncio
async def test_surrogate_value_is_400_not_500(session):
    """含孤立代理的值 → 中文 400，**不是** UnicodeEncodeError 500。"""
    u, p = await _seed(session, "surrogate")
    async with _client() as c:
        # 用真实的 body 字节（U+D800 的 UTF-8 形式 \xed\xa0\x80）而不是 str：
        # 证明这条路径真能从 HTTP 进来
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers={**_bearer(u.username), "Content-Type": "application/json"},
            content=b'{"name": "bad", "value": "ab\xed\xa0\x80cd"}',
        )
    assert r.status_code == 400, f"孤立代理应转 400：{r.status_code} {r.text[:200]}"
    assert "孤立代理" in r.json()["message"]
    assert await _var_map(session, p) == {}


@pytest.mark.asyncio
async def test_surrogate_writeback_skipped_with_notice_not_crash(session):
    """写回侧同样：含孤立代理的捕获值 → 跳过 + 明细行，**不抛**。

    旧写法在这里会抛 UnicodeEncodeError，被 _upsert 的宽 except 吞掉 →
    写回整体放弃、只有一条 warning（用户完全看不到）。
    """
    _, p = await _seed(session, "wbsurrogate")
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id, {"bad": {"value": "ab\ud800cd", "source": "回写员"}},
            details=details,
        )
    assert await _var_map(session, p) == {}
    assert len(details) == 1
    assert "孤立代理" in details[0]["error"]


@pytest.mark.asyncio
async def test_multibyte_exact_column_boundary_multibyte(session):
    """多字节的**精确列边界**：21845 个汉字 = 65535 字节（实测刚好装得下），
    21846 个汉字 = 65538 字节（超 3 字节）。

    这是 utf8mb4 下最刁的一格：按字符判完全看不出差别，按字节判才准。
    """
    u, p = await _seed(session, "cnedge")
    async with _client() as c:
        ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username), json={"name": "ok21845", "value": "中" * 21845},
        )
        over = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username), json={"name": "no21846", "value": "中" * 21846},
        )
    assert ok.status_code == 201, f"65535 字节应入库：{ok.text[:200]}"
    assert over.status_code == 400, f"65538 字节应被拒：{over.text[:200]}"
    assert "65538" in over.json()["message"]
    assert set(await _var_map(session, p)) == {"ok21845"}


@pytest.mark.asyncio
async def test_null_value_still_allowed(session):
    """`value: null` 照旧允许（列是 nullable）——尺寸检查不许误伤空值。"""
    u, p = await _seed(session, "nullval")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username), json={"name": "empty", "value": None},
        )
    assert r.status_code == 201, r.text[:200]
    assert await _var_map(session, p) == {"empty": None}


@pytest.mark.asyncio
async def test_duplicate_name_wins_over_size_check(session):
    """重名 + 超大值 → 409（重名更可操作，先报它）。

    钉住优先级顺序是**有意的**：用户先看到「已存在，请直接编辑」，
    改完名字再撞上尺寸问题时才报尺寸。
    """
    u, p = await _seed(session, "dupwins")
    await _make_var(session, p, "dup", "a")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "dup", "value": "x" * 70000},
        )
    assert r.status_code == 409, r.text[:200]


@pytest.mark.asyncio
async def test_writeback_structured_value_measured_after_serialization(session):
    """结构化捕获（dict/list）先序列化成 JSON 再判字节——判的是**真要落库的那串**。

    钉住 `_serialize_write_value` 与尺寸判据的先后：漏了就等于给结构化值开了个
    绕过口（dict 序列化后往往比原值大不少）。
    """
    _, p = await _seed(session, "wbjson")
    details: list = []
    # {"k": "中"*22000} 序列化成 JSON 是 7 + 66000 + 2 = 66009 字节 > 65535
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id,
            {"blob": {"value": {"k": "中" * 22000}, "source": "回写员"}},
            details=details,
        )
    assert await _var_map(session, p) == {}, "JSON 化后超限的 dict 不该落库"
    assert len(details) == 1
    assert "blob" in details[0]["error"] and "66009" in details[0]["error"]


@pytest.mark.asyncio
async def test_writeback_structured_value_under_limit_is_written(session):
    """反向护栏：同样形态但 JSON 化后 60009 字节（< 65535）→ 照常落库。"""
    _, p = await _seed(session, "wbjsonok")
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id,
            {"blob": {"value": {"k": "中" * 20000}, "source": "回写员"}},
            details=details,
        )
    assert details == []
    stored = await _var_map(session, p)
    assert stored["blob"].startswith('{"k": "中中中')


@pytest.mark.asyncio
async def test_notice_does_not_leak_the_oversized_value(session):
    """降级行只报**大小**，绝不把值本身抄进日志（口令/大 payload 都可能在里面）。"""
    _, p = await _seed(session, "wbleak")
    secretish = "SECRET-TOKEN-" + "x" * (VALUE_MAX_BYTES)
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id, {"tok": {"value": secretish, "source": "回写员"}}, details=details,
        )
    blob = repr(details)
    assert "SECRET-TOKEN" not in blob, "步骤明细里不得出现值的原文"
    assert "tok" in details[0]["error"]


# ---------------------------------------------------------------------------
# A1：手动路径 → 中文 400（不是 500）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_variable_70kb_value_is_400_not_500(session):
    """粘贴 70KB 的值 → 400 + 中文文案，**且一行都没落库**。

    70KB ASCII 是今天就能在变量表单里踩到的形态：Pydantic 的 value 原来
    没有 max_length，MySQL 严格模式抛 DataError(1406) → 500 逃逸。
    """
    u, p = await _seed(session, "bigvalue")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "img", "value": "x" * 70000},
        )
    assert r.status_code == 400, f"应为中文 400，实际 {r.status_code}：{r.text[:300]}"
    body = r.json()
    assert body["error"] == "bad_request"
    assert body["message"] == (
        "变量「img」的值超长：值有 70000 个字符、70000 字节，"
        "超过单值上限 65535 字节"
    )
    for leaked in ("Data too long", "column", "MySQL"):
        assert leaked not in body["message"]
    assert await _var_map(session, p) == {}, "被拒的值不得留下半行"


@pytest.mark.asyncio
async def test_update_variable_70kb_value_is_400_and_keeps_old(session):
    """改值超限 → 400，**且原值保持不变**（不能先写后报错）。"""
    u, p = await _seed(session, "bigupdate")
    var = await _make_var(session, p, "img", "原值")
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-variables/{var.id}",
            headers=_bearer(u.username),
            json={"value": "x" * 70000},
        )
    assert r.status_code == 400, r.text[:300]
    assert "70000" in r.json()["message"] and "65535" in r.json()["message"]
    assert await _var_map(session, p) == {"img": "原值"}, "被拒的更新不得落库"


@pytest.mark.asyncio
async def test_multibyte_value_over_bytes_but_under_chars_is_400(session):
    """A1×A3：25000 个汉字 = 25000 **字符**（远低于旧 60000 字符线）
    但 75000 **字节** > 65535。

    旧代码两条路都漏：pydantic 没限、闸门只数字符 → 一路走到 INSERT 才 500。
    """
    u, p = await _seed(session, "multibyte")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "bigcn", "value": "中" * 25000},
        )
    assert r.status_code == 400, f"25000 汉字应被按字节拦下：{r.text[:200]}"
    assert "25000" in r.json()["message"] and "75000" in r.json()["message"]
    assert await _var_map(session, p) == {}


@pytest.mark.asyncio
async def test_value_exactly_at_byte_limit_is_accepted(session):
    """边界**下沿**：正好 65535 字节必须放行（列装得下就别拦）。

    防"闸门收得过紧"——把合法的大值也拒掉，是另一种数据丢失。
    """
    u, p = await _seed(session, "edgeok")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "edge", "value": "a" * VALUE_MAX_BYTES},
        )
    assert r.status_code == 201, f"正好 65535 字节应入库：{r.text[:200]}"
    row = (await session.execute(
        select(BankVariable).where(BankVariable.project_id == p.id,
                                   BankVariable.name == "edge"))).scalar_one()
    assert len(row.value.encode("utf-8")) == VALUE_MAX_BYTES


@pytest.mark.asyncio
async def test_value_one_byte_over_limit_is_400(session):
    """边界**上沿**：65536 字节 → 400（不多不少卡在列容量上）。"""
    u, p = await _seed(session, "edgeover")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "edge", "value": "a" * (VALUE_MAX_BYTES + 1)},
        )
    assert r.status_code == 400, r.text[:200]
    assert "65536" in r.json()["message"]


@pytest.mark.asyncio
async def test_data_error_from_db_becomes_400_not_500(session, monkeypatch):
    """第二道防线：数据库真的拒收（DataError）时也必须是中文 400。

    显式字节检查是主防线，但它是**代码**判断：列型变更、字符集变更、
    将来新增的写入路径都可能绕过它。DataError 不是 IntegrityError 的子类，
    少这一句 except 就又是 500。

    这里故意让**小值**（3 字节）也走 DataError 分支：证明分支本身生效，
    同时钉住文案**不撒谎**（不说"超过上限"——它根本没超）。
    """
    import app.db as db_mod

    orig_factory = db_mod.SessionLocal

    class _RefusingSession:
        """commit 必抛 DataError 的 session 壳（其余方法透传内层）。"""

        def __init__(self, inner):
            self._inner = inner

        async def __aenter__(self):
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, *exc):
            return await self._inner.__aexit__(*exc)

        def __getattr__(self, item):
            return getattr(self._inner, item)

        async def commit(self):
            raise DataError("INSERT ...", None, Exception("Data too long for column"))

    monkeypatch.setattr(db_mod, "SessionLocal", lambda: _RefusingSession(orig_factory()))

    u, p = await _seed(session, "dberr")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "tiny", "value": "abc"},
        )
    assert r.status_code == 400, f"DataError 必须转 400，实际 {r.status_code}：{r.text[:200]}"
    msg = r.json()["message"]
    assert msg == "变量「tiny」的值没能存进数据库：值有 3 个字符、3 字节，单值上限 65535 字节"
    for leaked in ("Data too long", "column", "MySQL"):
        assert leaked not in msg


@pytest.mark.asyncio
async def test_duplicate_name_still_409_after_size_check(session):
    """回归护栏：加了两道尺寸检查后，重名 409 语义不许被挤掉。"""
    u, p = await _seed(session, "dupname")
    await _make_var(session, p, "dup", "a")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-variables",
            headers=_bearer(u.username),
            json={"name": "dup", "value": "b"},
        )
    assert r.status_code == 409, r.text[:200]


# ---------------------------------------------------------------------------
# A2 + A3：请求期写回 —— 跳过但不打断响应，且跳过要看得见
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_writeback_skipped_is_visible_in_call_log(session, monkeypatch):
    """A2 端到端：写回超限被跳过，但**用户在调用日志里看得到原因**，
    并且 mock 响应**一字未改**（硬约束：写回是增值语义，绝不打断响应）。

    可见性落在 steps_detail（调用日志详情抽屉 →「步骤」页签）：零 DDL、
    零新表、零前端改动，status=skipped + error 是**已有**契约。
    """
    import app.services.step_runner as sr

    big = "x" * (VALUE_MAX_BYTES + 1)

    async def _fake_exec(op, ds, binds=None, *, timeout_ms=None, session=None, **kwargs):
        return {"rows": [{"v": big}]}

    monkeypatch.setattr(sr, "execute_operation", _fake_exec)

    u, p = await _seed(session, "wbskip")
    op = await _make_capture_op(session, p)
    await _seed_writeback_api(session, p, op_id_of=op.id)

    async with _client() as c:
        r = await c.get(f"/mock/{p.code}/v")
    # 硬约束：响应不受写回降级影响
    assert r.status_code == 200, r.text[:200]
    assert r.json() == {"ok": True}, "写回跳过不得改动响应体"

    # 变量确实没落库（"缺失"是原问题）
    assert await _var_map(session, p) == {}

    # 但用户看得到原因
    log = await _last_log(session)
    post = (log.steps_detail or {}).get("post") or []
    notice = [s for s in post if s.get("kind") == "write_skipped"]
    assert len(notice) == 1, f"步骤明细里应恰好有一条写回降级行：{post}"
    n = notice[0]
    assert n["status"] == "skipped"
    assert n["op_name"] == "写回变量「tok」"
    assert n["error"] == (
        f"变量「tok」因值过大未写回：值有 {VALUE_MAX_BYTES + 1} 个字符、"
        f"{VALUE_MAX_BYTES + 1} 字节，超过单值上限 {VALUE_MAX_BYTES} 字节"
    )
    for leaked in ("Data too long", "column", "MySQL"):
        assert leaked not in n["error"]
    # 真实步骤行仍在（"可选步骤降级"那套 skipped 语义不被新增行挤掉）
    assert any(s.get("status") == "ok" and s.get("op_name") == "回写员" for s in post)


@pytest.mark.asyncio
async def test_writeback_notice_not_duplicated_when_commit_retries(session, monkeypatch):
    """回归护栏：写回重试一次时，同一条降级提示**只记一遍**。

    _apply 在失败后会重跑（并发/死锁兜底）。若在 _apply 里直接 append 明细，
    用户会在同一条日志里看到两条一模一样的"未写回"。
    """
    _, p = await _seed(session, "wbretry")   # 先 seed：下面的 commit 桩是全局的
    calls = {"n": 0}
    orig_commit = SessionLocal.class_.commit

    async def _fake_commit(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("模拟死锁，触发重试")
        await orig_commit(self)

    monkeypatch.setattr(SessionLocal.class_, "commit", _fake_commit)

    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id, {"tok": {"value": "中" * 25000, "source": "回写员"}},
            details=details,
        )
    assert calls["n"] == 2, "本例要求第一次 commit 失败、第二次成功"
    assert len(details) == 1, f"重试不得把降级提示记两遍：{details}"
    assert "25000" in details[0]["error"] and "75000" in details[0]["error"]
    assert await _var_map(session, p) == {}


@pytest.mark.asyncio
async def test_writeback_at_limit_still_written_and_no_notice(session):
    """边界护栏：正好 65535 字节的写回**照常落库**，且不产生任何降级行。

    防"闸门收得过紧"把合法大值也丢掉。
    """
    _, p = await _seed(session, "wbedge")
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id, {"tok": {"value": "a" * VALUE_MAX_BYTES, "source": "回写员"}},
            details=details,
        )
    assert details == [], "未超限不得产生降级行"
    rows = await _var_map(session, p)
    assert len(rows["tok"].encode("utf-8")) == VALUE_MAX_BYTES


@pytest.mark.asyncio
async def test_writeback_emoji_120k_bytes_blocked_by_byte_gate(session):
    """A3 极端形态：30000 个 emoji = 30000 字符 / 120000 字节。

    旧闸门（60000 字符）放行 → INSERT 500；新闸门按字节拦下并留明细行。
    """
    _, p = await _seed(session, "wbemoji")
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(
            s2, p.id,
            {"emoji": {"value": "\U0001f600" * 30000, "source": "回写员"}},
            details=details,
        )
    assert await _var_map(session, p) == {}
    assert len(details) == 1
    assert "30000" in details[0]["error"] and "120000" in details[0]["error"]


@pytest.mark.asyncio
async def test_writeback_skip_does_not_break_other_variables(session):
    """一个超限 + 一个正常 → 只跳过超限那个，正常变量照常落库（存量语义）。"""
    _, p = await _seed(session, "wbmix")
    details: list = []
    async with SessionLocal() as s2:
        await mock_mod._upsert_project_writes(s2, p.id, {
            "big": {"value": "x" * (VALUE_MAX_BYTES + 1), "source": "回写员"},
            "ok": {"value": "v", "source": "回写员"},
        }, details=details)
    assert await _var_map(session, p) == {"ok": "v"}
    assert len(details) == 1 and "big" in details[0]["error"]


@pytest.mark.asyncio
async def test_writeback_without_details_stays_best_effort(session, caplog):
    """details 不传（老调用方）→ 仍然跳过、仍记 warning，只是没有明细行。

    钉住"新增的可选参数不改变既有 best-effort 语义"。
    """
    _, p = await _seed(session, "wbnodetail")
    with caplog.at_level(logging.WARNING, logger="app.routers.mock"):
        async with SessionLocal() as s2:
            await mock_mod._upsert_project_writes(
                s2, p.id,
                {"big": {"value": "x" * (VALUE_MAX_BYTES + 1), "source": "s"}},
            )
    assert "跳过" in caplog.text
    assert await _var_map(session, p) == {}
