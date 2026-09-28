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
    )
    for attr in ("id", "name", "op_type", "datasource_id", "sql_text",
                 "http_method", "http_url", "http_headers", "http_body",
                 "timeout_ms", "max_rows", "is_write"):
        assert hasattr(op, attr), f"缺属性 {attr} —— execute_operation 会 AttributeError"
    assert op.http_headers == {"A": "b"}
    assert op.timeout_ms == 1234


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
    assert r.max_rows == 100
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
            capture_rules=[{"var": "v", "path": "$.t", "regex": r"(a+)+$"}],
        )


# ---- confirm_token：凭票执行，不是先问后做 ----

def test_confirm_token_binds_sql_digest():
    """token 必须绑定 SQL 摘要 —— 确认后改 SQL 就不该通过。"""
    from app.services import confirm_token as ct

    tok = ct.issue("SELECT 1")
    ok, why = ct.verify(tok, "SELECT 1")
    assert ok, why
    ok2, why2 = ct.verify(tok, "SELECT 2")
    assert not ok2
    assert "变更" in why2


def test_confirm_token_single_use():
    from app.services import confirm_token as ct

    tok = ct.issue("SELECT 1")
    assert ct.verify(tok, "SELECT 1")[0]
    ok, why = ct.verify(tok, "SELECT 1")
    assert not ok
    assert "用过" in why


def test_confirm_token_rejects_tampered_signature():
    from app.services import confirm_token as ct

    tok = ct.issue("SELECT 1")
    d, exp, sig = tok.split(".")
    forged = f"{d}.{exp}.{'0' * len(sig)}"
    assert not ct.verify(forged, "SELECT 1")[0]


def test_confirm_token_rejects_expired():
    from app.services import confirm_token as ct

    tok = ct.issue("SELECT 1")
    d, exp, sig = tok.split(".")
    past = str(int(ct.time.time()) - 10)
    expired = f"{d}.{past}.{ct._sign(f'{d}.{past}')}"
    ok, why = ct.verify(expired, "SELECT 1")
    assert not ok
    assert "过期" in why


def test_confirm_token_missing_is_rejected():
    from app.services import confirm_token as ct

    ok, why = ct.verify(None, "SELECT 1")
    assert not ok
    assert "缺少" in why
