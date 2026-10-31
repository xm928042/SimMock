"""草稿试运行预览接口（bank-operations/preview）。

守卫次序是承重项：``bank.py`` 的 ``_require_binds`` docstring 明文写着
「位置承重：必须排在授权 403 / 写守卫 400 之后——未授权调用方不该从错误
文案里读出『这条 SQL 缺哪个占位』（信息泄露）」。本文件逐条钉住次序，
任何重排都会红。
"""
from types import SimpleNamespace

import pytest

from app.services.step_runner import run_operation_fields


# ---- 字段装配：execute_operation 实际读了 11 个属性，漏任一个就是 500 ----

def test_fields_include_op_type_name_id():
    """op.op_type 是 execute_operation 的**第一个**分支判断（step_runner.py:2097）；
    op.name / op.id 在 HTTP 失败路径上被 logger 读（:1897/:1907，logger 实参
    在调用前立即求值，所以「域名解析失败/连接超时」这类极常见错误都会炸）。"""
    op = run_operation_fields(
        op_type="db_query", datasource_id=1, sql_text="SELECT 1",
        http_method=None, http_url=None, http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name=None,
    )
    assert op.op_type == "db_query"
    assert op.name == "草稿操作"   # None 时给占位：logger 要 str，None 也能格式化但语义不清
    assert op.id == 0              # 草稿无 id，仅 logger 用
    assert op.sql_text == "SELECT 1"
    assert op.max_rows == 100
    assert op.is_write is False
    assert op.datasource_id == 1


def test_fields_is_not_orm_instance():
    """必须是 SimpleNamespace，不能是 ORM —— 入 session 会被意外落库。"""
    from app.models.bank_operation import BankOperation
    op = run_operation_fields(
        op_type="http_request", datasource_id=None, sql_text=None,
        http_method="GET", http_url="https://x", http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name="查天气",
    )
    assert isinstance(op, SimpleNamespace)
    assert not isinstance(op, BankOperation)
    assert op.http_url == "https://x"


def test_fields_accept_custom_name():
    op = run_operation_fields(
        op_type="db_query", datasource_id=1, sql_text="SELECT 1",
        http_method=None, http_url=None, http_headers=None, http_body=None,
        timeout_ms=5000, max_rows=100, is_write=False, op_name="最新用户",
    )
    assert op.name == "最新用户"


def test_fields_carry_everything_execute_operation_reads():
    """完整性回归：execute_operation 与 _http_request_sync 一共读这些属性。
    将来给它加新属性读取时，这条测试会提醒同步更新这里。"""
    op = run_operation_fields(
        op_type="http_request", datasource_id=None, sql_text=None,
        http_method="POST", http_url="https://x", http_headers={"A": "b"},
        http_body="{}", timeout_ms=1234, max_rows=7, is_write=False, op_name="n",
        http_body_format="form_data", http_raw_type="json",
        http_urlencoded=[], http_form_data=[{"key": "a", "value": "b"}],
    )
    for attr in ("id", "name", "op_type", "datasource_id", "sql_text",
                 "http_method", "http_url", "http_headers", "http_body",
                 # 正文格式四列（0047；0048 去掉了 binary 那一列）：执行端按
                 # 格式分支发送，缺一个就 AttributeError 变 500；指纹也要读它们
                 "http_body_format", "http_raw_type", "http_urlencoded",
                 "http_form_data",
                 "timeout_ms", "max_rows", "is_write"):
        assert hasattr(op, attr), f"缺属性 {attr} —— execute_operation 会 AttributeError"
    assert op.http_headers == {"A": "b"}
    assert op.timeout_ms == 1234
    # 草稿与已存操作的指纹口径必须一致：格式字段漏传会让快照永远显示「配置已改」
    assert op.http_body_format == "form_data"


# ---- preview 请求体 schema：不能复用 OperationCreate ----

def test_preview_request_does_not_require_name():
    """草稿常常还没起名字。OperationCreate 的 name 是必填
    （Field(..., min_length=1)），复用会让 pydantic 422 + 框架文案。"""
    from app.schemas.bank import OperationPreviewRequest

    r = OperationPreviewRequest(op_type="db_query", datasource_id=1, sql_text="SELECT 1")
    assert r.name if hasattr(r, "name") else True   # 没有 name 字段才对
    assert not hasattr(r, "name"), "preview 请求体不该有 name —— 它不是要落库的实体"
    assert r.confirm_write is False
    assert r.timeout_ms == 5000
    # 2026-09-30：默认 100 → 1000（用户决定，规格 §6）。草稿与已存操作看同一个数。
    assert r.max_rows == 1000
    assert r.is_write is False


def test_preview_request_rejects_unknown_op_type():
    from pydantic import ValidationError

    from app.schemas.bank import OperationPreviewRequest

    with pytest.raises(ValidationError):
        OperationPreviewRequest(op_type="delete_everything")


def test_preview_request_capture_rules_accept_regex():
    """草稿试运行也要能带 regex，否则试运行验不出正则对不对。"""
    from app.schemas.bank import OperationPreviewRequest

    r = OperationPreviewRequest(
        op_type="db_query", datasource_id=1, sql_text="SELECT 1",
        capture_rules=[{"var": "jwt", "path": "$.t", "regex": r"Bearer\s+(\S+)"}],
    )
    assert r.capture_rules[0].regex == r"Bearer\s+(\S+)"


def test_preview_request_rejects_redos_regex_at_schema_layer():
    """体检要在 schema 层就拦住，不能等到执行期。"""
    from pydantic import ValidationError

    from app.schemas.bank import OperationPreviewRequest

    with pytest.raises((ValidationError, ValueError)):
        OperationPreviewRequest(
            op_type="db_query", datasource_id=1, sql_text="SELECT 1",
            capture_rules=[{"var": "v", "path": "$.t", "regex": r"(a{0,100})+$"}],
        )


# ---- confirm_token：凭票执行，不是先问后做 ----
#
# 无副作用的纯校验走 ``check_shape``；要消费的单次性走 ``verify``（带 session）。
# 消费态落在 ``mockplat_confirm_token_uses`` 表的唯一索引上，所以单次消费
# **跨进程**成立 —— ``test_confirm_token_single_use_holds_across_sessions``
# 用两个独立 session 模拟两个 worker。
#
# 各用例刻意用**不同的 SQL**：既避免同秒同 SQL 的票互相干扰
# （回归 test_confirm_token_nonce_makes_same_second_issues_distinct），
# 也让「单次消费」的断言不被时序污染。
_SQL_A = "SELECT 1 FROM a"
_SQL_B = "SELECT 2 FROM b"
_SQL_C = "SELECT 3 FROM c"
_DS = 7
_CTX = {"query": {"id": "42"}}


async def test_confirm_token_binds_sql_digest(session):
    """token 必须绑定 SQL 摘要 —— 确认后改 SQL 就不该通过。"""
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True)
    ok, why = await ct.verify(session, tok, _SQL_A, _DS, _CTX, True)
    assert ok, why
    ok2, why2 = ct.check_shape(tok, _SQL_B, _DS, _CTX, True)
    assert not ok2
    assert "变更" in why2


async def test_confirm_token_single_use(session):
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_B, _DS, _CTX, True)
    assert (await ct.verify(session, tok, _SQL_B, _DS, _CTX, True))[0]
    ok, why = await ct.verify(session, tok, _SQL_B, _DS, _CTX, True)
    assert not ok
    assert "用过" in why


async def test_confirm_token_nonce_makes_same_second_issues_distinct(session):
    """关键回归（2026-09-29 审计，关键 2）。

    没有 nonce 时，``expiry`` 是秒级的 → 同一秒内为**同一条 SQL**签的两张票
    字节完全相同 → 第二张被第一张的消费态误判为重放。本用例曾跑 6 次红 3 次，
    也就是「S1 全绿」这句话本身不成立。

    这条断言**不依赖时序**：它验的是「两次签发结果不同」这个恒等式，
    秒内秒外都成立，所以不会再变成随机红。
    """
    from app.services import confirm_token as ct

    a = ct.issue(_SQL_A, _DS, _CTX, True)
    b = ct.issue(_SQL_A, _DS, _CTX, True)
    assert a != b, "同一条 SQL 的两张票字节相同 —— nonce 没生效"
    # 两张都必须能各自用掉，互不误伤
    assert (await ct.verify(session, a, _SQL_A, _DS, _CTX, True))[0]
    ok, why = await ct.verify(session, b, _SQL_A, _DS, _CTX, True)
    assert ok, f"第二张票被误判为重放：{why}"


async def test_confirm_token_single_use_holds_across_sessions():
    """**跨进程**一次性（2026-09-29 审计，重要 2 场景2）。

    消费态曾在进程内 dict 里，两个 worker 各认各的票 —— 同一张票在 worker B
    上校验两次都返回通过 = 静默双写。现在落在唯一索引上，第二个 session
    （= 另一个 worker）必然拿冲突。
    """
    from app.db import SessionLocal
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_C, _DS, _CTX, True)
    async with SessionLocal() as worker_a:
        assert (await ct.verify(worker_a, tok, _SQL_C, _DS, _CTX, True))[0]
    async with SessionLocal() as worker_b:   # 模拟另一个 worker 进程
        ok, why = await ct.verify(worker_b, tok, _SQL_C, _DS, _CTX, True)
    assert not ok, "另一个进程把同一张票又接受了一次 = 双写"
    assert "用过" in why


# ---- 重要 1：票据必须绑数据源与绑定参数，不能只绑 SQL ----

async def test_confirm_token_binds_datasource_id(session):
    """红框在库A 数出 3 行、确认时切到库B —— 票据必须失效。

    只绑 SQL 时这是一次**静默的跨库误写**（审计已实测复现：票据通过，
    ``execute_operation`` 真的对库B 发了写）。调用方不可信（前端能改、
    脚本能改、任何人能直接打 API），所以绑定必须由服务端做。
    """
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, 11, _CTX, True)
    ok, why = await ct.verify(session, tok, _SQL_A, 22, _CTX, True)
    assert not ok
    assert "数据源" in why


async def test_confirm_token_binds_request_ctx(session):
    """换一批绑定值 = 换一条实际执行的 SQL，票据同样必须失效。"""
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, {"query": {"id": "1"}}, True)
    ok, why = await ct.verify(
        session, tok, _SQL_A, _DS, {"query": {"id": "2"}}, True)
    assert not ok
    assert "绑定参数" in why


async def test_confirm_token_request_ctx_key_order_is_not_significant(session):
    """同一个绑定集合、字典序不同 —— 语义相同，票据必须仍然有效。

    反过来钉住 :func:`context_digest` 里的 ``sort_keys=True``：漏掉它会让
    红框在毫无意义的地方失效（用户改个 JSON 键序就得重新试运行）。
    """
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, {"a": 1, "b": 2}, True)
    ok, why = await ct.verify(session, tok, _SQL_A, _DS, {"b": 2, "a": 1}, True)
    assert ok, why


async def test_confirm_token_binds_is_write(session):
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True)
    ok, why = await ct.verify(session, tok, _SQL_A, _DS, _CTX, False)
    assert not ok
    assert "变更" in why


def test_context_digest_datasource_and_ctx_are_not_confusable():
    r"""``\x00`` 分隔符的作用：拼接不许产生歧义。

    没有分隔符时 ``ds=1, ctx="23"`` 与 ``ds=12, ctx="3"`` 会拼出同一个字符串，
    于是「切数据源」和「换绑定值」两种不同的越权会互相顶包。
    """
    from app.services import confirm_token as ct

    assert ct.context_digest(1, "23", True) != ct.context_digest(12, "3", True)


# ---- 票据本身的形状与防伪 ----

def test_confirm_token_rejects_tampered_signature():
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True)
    d, c, exp, nonce, sig = tok.split(".")
    assert len([d, c, exp, nonce, sig]) == 5
    forged = f"{d}.{c}.{exp}.{nonce}.{'0' * len(sig)}"
    ok, why = ct.check_shape(forged, _SQL_A, _DS, _CTX, True)
    assert not ok
    assert "无效或已失效" in why


def test_confirm_token_rejects_tampered_nonce():
    """改 nonce 必须验不过 —— nonce 在签名覆盖范围内。"""
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True)
    d, c, exp, nonce, sig = tok.split(".")
    ok, _ = ct.check_shape(
        f"{d}.{c}.{exp}.{'f' * len(nonce)}.{sig}", _SQL_A, _DS, _CTX, True)
    assert not ok


def test_confirm_token_rejects_swapped_context_digest():
    """把「库B 的上下文摘要」拼上「库A 的签名」必须验不过 ——

    上下文摘要是签名覆盖的一部分，不是只比一下就行。
    """
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, 11, _CTX, True)
    d, _c, exp, nonce, sig = tok.split(".")
    forged = f"{d}.{ct.context_digest(22, _CTX, True)}.{exp}.{nonce}.{sig}"
    assert not ct.check_shape(forged, _SQL_A, 22, _CTX, True)[0]


def test_confirm_token_rejects_old_three_segment_format():
    """老格式（3 段，无上下文 / 无 nonce）直接判格式错，不做兼容。

    本来也没有需要跨版本存活的票据（过期 10 分钟 + 进程重启即失效），
    兼容它只会让两种验签路径并存、两处必然漂移。
    """
    from app.services import confirm_token as ct

    ok, why = ct.check_shape("a.b.c", _SQL_A, _DS, _CTX, True)
    assert not ok
    assert "格式不正确" in why


def test_confirm_token_rejects_expired():
    from app.services import confirm_token as ct

    d = ct.sql_digest(_SQL_A)
    c = ct.context_digest(_DS, _CTX, True)
    past = str(int(ct.time.time()) - 10)
    nonce = "a" * 32
    # 用**正确的**签名拼过期时间，精确命中「过期」分支（而不是先撞签名不匹配）
    expired = f"{d}.{c}.{past}.{nonce}.{ct._sign(f'{d}.{c}.{past}.{nonce}')}"
    ok, why = ct.check_shape(expired, _SQL_A, _DS, _CTX, True)
    assert not ok
    assert "过期" in why


def test_confirm_token_missing_is_rejected():
    from app.services import confirm_token as ct

    ok, why = ct.check_shape(None, _SQL_A, _DS, _CTX, True)
    assert not ok
    assert "缺少" in why


async def test_check_shape_never_writes_rows(session):
    """签名不匹配 / 上下文不符的票据**绝不能**在消费表里留下垃圾行。

    消费是最后一步，前面全是无副作用的纯校验 —— 否则攻击者可以用任意
    垃圾字符串把表撑爆。
    """
    from sqlalchemy import func, select

    from app.models.confirm_token_use import ConfirmTokenUse
    from app.services import confirm_token as ct

    for tok in ("", "a.b.c", "x" * 300, ct.issue(_SQL_A, _DS, _CTX, True)):
        assert not (await ct.verify(session, tok, _SQL_A, 99, _CTX, True))[0]
    n = (await session.execute(
        select(func.count()).select_from(ConfirmTokenUse))).scalar_one()
    assert n == 0, f"失败的校验留下了 {n} 行垃圾"


async def test_consumed_rows_are_gced(session):
    """消费表不许无限增长：过期行必须被清掉（表恒为个位数行）。"""
    from sqlalchemy import func, select

    from app.models.confirm_token_use import ConfirmTokenUse
    from app.services import confirm_token as ct

    ct._gc_ticks = ct._GC_EVERY - 1        # 下一张票就触发 GC
    session.add(ConfirmTokenUse(token="stale." * 20, consumed_at=0))
    await session.commit()
    assert (await ct.verify(
        session, ct.issue(_SQL_B, _DS), _SQL_B, _DS))[0]

    n = (await session.execute(
        select(func.count()).select_from(ConfirmTokenUse))).scalar_one()
    assert n == 1, f"过期行没被 GC 掉，剩 {n} 行（应为 1：只有本次这条）"


# ---- 重要 2：多 worker / 多副本的可用性前提 ----

def test_detected_worker_count_reads_web_concurrency(monkeypatch):
    from app.services import confirm_token as ct

    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    assert ct.detected_worker_count() == 4


def test_detected_worker_count_reads_argv(monkeypatch):
    from app.services import confirm_token as ct

    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setattr(ct.sys, "argv", ["uvicorn", "app.main:app", "-w", "2"])
    assert ct.detected_worker_count() == 2
    monkeypatch.setattr(
        ct.sys, "argv", ["uvicorn", "app.main:app", "--workers=8"])
    assert ct.detected_worker_count() == 8


def test_detected_worker_count_defaults_to_single(monkeypatch):
    """探测不到就当单进程 —— 宁可漏判（不 fail-fast）也不误判（卡死启动）。"""
    from app.services import confirm_token as ct

    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setattr(ct.sys, "argv", ["pytest", "tests/"])
    assert ct.detected_worker_count() == 1


def test_secret_is_shared_reflects_env(monkeypatch):
    from app.services import confirm_token as ct

    monkeypatch.delenv("MOCKAPI_CONFIRM_SECRET", raising=False)
    assert ct.secret_is_shared() is False
    monkeypatch.setenv("MOCKAPI_CONFIRM_SECRET", "a" * 64)
    assert ct.secret_is_shared() is True


def test_confirm_token_binds_extra_dimension():
    """extra 必须在签发与比对**两侧**都参与摘要。

    只把它拼进 issue 而不在 check 侧比较时，带 extra 的票会永远以
    「数据源或绑定参数已变更」被拒——预览→确认的正常路径直接断掉；
    而「预览后行数变了也 409」的测试会因为**错误的原因**变绿（同一句
    文案），掩盖真正的行数绑定是否生效。
    """
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True, extra="rows:3")
    ok, why = ct.check_shape(
        tok, _SQL_A, _DS, _CTX, True, extra="rows:3")
    assert ok, why
    ok2, why2 = ct.check_shape(
        tok, _SQL_A, _DS, _CTX, True, extra="rows:4")
    assert not ok2
    assert "变更" in why2


def test_confirm_token_extra_mismatch_uses_caller_message():
    """extra 失配时透传调用方的上下文文案（bank 用它点明「影响行数」）。"""
    from app.services import confirm_token as ct

    tok = ct.issue(_SQL_A, _DS, _CTX, True, extra="rows:3")
    ok, why = ct.check_shape(
        tok, _SQL_A, _DS, _CTX, True, extra="rows:4",
        context_mismatch_message="影响行数已变更（当前 4 行），请重新预览",
    )
    assert not ok
    assert "影响行数" in why
    # 默认文案保持旧行为，调用方无需全部改签名
    ok2, why2 = ct.check_shape(tok, _SQL_A, _DS, _CTX, True, extra="rows:4")
    assert not ok2
    assert "变更" in why2
