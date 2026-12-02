"""users.locale 两处 DDL 一致性校验：ORM 模型 / simmock_schema.sql。"""

from __future__ import annotations

import re
from pathlib import Path

from app.models.user import User

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent


def _ddl_users_block(sql: str) -> str:
    m = re.search(r"CREATE TABLE simmock_users \((.*?)\) ENGINE", sql, re.S)
    assert m, "simmock_schema.sql 里找不到 simmock_users 建表块"
    return m.group(1)


def test_users_ddl_has_locale_column():
    sql = (REPO / "simmock_schema.sql").read_text(encoding="utf-8")
    block = _ddl_users_block(sql)
    assert re.search(r"\blocale\s+VARCHAR\(16\)\s+NULL\b", block, re.I), block


def test_user_model_has_locale_column():
    cols = User.__table__.c
    assert "locale" in cols
    assert cols["locale"].nullable is True
    assert cols["locale"].type.length == 16
