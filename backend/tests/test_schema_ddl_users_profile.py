"""users 表两处一致：ORM 模型 / simmock_schema.sql。"""

from __future__ import annotations

import re
from pathlib import Path

from app.models.user import User

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent  # simmock_schema.sql 在仓库根


def _ddl_users_block() -> str:
    sql = (REPO / "simmock_schema.sql").read_text(encoding="utf-8")
    m = re.search(r"CREATE TABLE simmock_users \((.*?)\) ENGINE", sql, re.S)
    assert m, "simmock_schema.sql 里找不到 simmock_users 建表块"
    return m.group(1)


def test_users_ddl_has_profile_columns():
    block = _ddl_users_block()
    assert re.search(r"\bemail\s+VARCHAR\(255\)", block, re.I), block
    assert re.search(r"\bavatar_object_id\s+INT\b", block, re.I), block


def test_user_model_has_profile_columns():
    cols = set(User.__table__.c.keys())
    assert "email" in cols
    assert "avatar_object_id" in cols
