"""``StorageObject`` 表结构（ORM 模型与 ``simmock_schema.sql``）。

这里断的是**结构事实**，不是恒真断言：

- 列类型/可空性/默认值同时来自两条建表路径：测试库的 ``create_all``
  （MySQL）与独立 SQLite 内存库；只测模型属性会漏掉「模型声明了但 DDL
  没落下去」。
- ``source`` 的三值白名单（local|s3|db）由服务层校验：模型层**没有**
  CHECK 约束，DB 层必须能接受白名单外的值（照 ``Asset.kind`` 先例）。
- ``content_b64`` 在 MySQL 上是 MEDIUMTEXT、SQLite 上是 TEXT ——
  ``with_variant`` 只在 MySQL 方言生效，单方言断言盖不住。
- ``sha256`` 是**普通**索引：同一内容在不同后端各存一行是合法状态，
  唯一索引会把它变成静默失败。
"""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, text
from sqlalchemy.dialects import mysql as mysql_dialect
from sqlalchemy.dialects import sqlite as sqlite_dialect

from app.db import Base
from app.models import StorageObject
from app.models.storage_object import StorageObject as DirectStorageObject
from app.models.types import UTCDateTime

TBL = "simmock_storage_objects"
SHA_INDEX = f"ix_{TBL}_sha256"

# (DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE)
_EXPECTED_MYSQL_COLUMNS = {
    "id": ("int", None, "NO"),
    "source": ("varchar", 8, "NO"),
    "storage_key": ("varchar", 500, "YES"),
    "thumb_key": ("varchar", 500, "YES"),
    "content_b64": ("mediumtext", 16777215, "YES"),
    "mime": ("varchar", 100, "NO"),
    "size_bytes": ("bigint", None, "NO"),
    "thumb_size_bytes": ("bigint", None, "NO"),
    "sha256": ("varchar", 64, "NO"),
    "width": ("int", None, "YES"),
    "height": ("int", None, "YES"),
    "created_by": ("int", None, "YES"),
    "created_at": ("datetime", None, "NO"),
}


def test_model_is_exported_and_table_name():
    """``app.models`` 聚合导出 + 表名（Base.metadata 完整注册依赖它）。"""
    assert StorageObject is DirectStorageObject
    assert StorageObject.__tablename__ == TBL
    assert TBL in Base.metadata.tables


def test_model_columns_and_defaults():
    """ORM 声明与 brief 逐字段一致：类型/长度/可空/默认值/无外键。"""
    cols = StorageObject.__table__.c
    assert list(cols.keys()) == list(_EXPECTED_MYSQL_COLUMNS), (
        "列集合或顺序与契约不一致"
    )

    assert isinstance(cols.source.type, sa.String)
    assert cols.source.type.length == 8
    assert cols.source.nullable is False
    assert cols.source.default.arg == "local"
    assert str(cols.source.server_default.arg) in ("'local'", "local")

    assert cols.storage_key.type.length == 500 and cols.storage_key.nullable is True
    assert cols.thumb_key.type.length == 500 and cols.thumb_key.nullable is True
    assert isinstance(cols.content_b64.type, sa.Text)
    assert cols.content_b64.nullable is True
    assert cols.mime.type.length == 100 and cols.mime.nullable is False

    for name in ("size_bytes", "thumb_size_bytes"):
        assert isinstance(cols[name].type, sa.BigInteger), name
        assert cols[name].nullable is False, name
        assert cols[name].default.arg == 0, name
        assert str(cols[name].server_default.arg) == "0", name

    assert cols.sha256.type.length == 64 and cols.sha256.nullable is False
    for name in ("width", "height", "created_by"):
        assert isinstance(cols[name].type, sa.Integer), name
        assert cols[name].nullable is True, name

    assert isinstance(cols.created_at.type, UTCDateTime)
    assert cols.created_at.nullable is False
    assert str(cols.created_at.server_default.arg) == "CURRENT_TIMESTAMP"

    # 零外键契约：模型层不写 ForeignKey（级联由应用层保证）
    assert all(not col.foreign_keys for col in cols), "模型层不应声明外键"
    # 白名单在服务层：模型层不建 CHECK
    assert not [
        c for c in StorageObject.__table__.constraints
        if isinstance(c, CheckConstraint)
    ], "source 白名单应由服务层校验，模型层不建 CHECK"


def test_content_b64_compiles_per_dialect():
    """MEDIUMTEXT 变体只在 MySQL 生效；SQLite 回落 TEXT。"""
    typ = StorageObject.__table__.c.content_b64.type
    assert typ.compile(dialect=mysql_dialect.dialect()).upper() == "MEDIUMTEXT"
    assert typ.compile(dialect=sqlite_dialect.dialect()).upper() == "TEXT"


def test_sha256_index_is_declared_non_unique():
    """sha256 有索引但不是唯一索引（同内容可跨 source 各一行）。"""
    idx = [
        i for i in StorageObject.__table__.indexes
        if [c.name for c in i.columns] == ["sha256"]
    ]
    assert len(idx) == 1, f"sha256 索引数量异常：{idx}"
    assert idx[0].name == SHA_INDEX
    assert idx[0].unique is False


async def test_mysql_create_all_shape(session):
    """测试库由 ``create_all`` 建：information_schema 里的真实列形状。"""
    rows = (await session.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
        "IS_NULLABLE, COLUMN_DEFAULT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t"
    ), {"t": TBL})).mappings().all()
    actual = {
        r["COLUMN_NAME"]: (
            r["DATA_TYPE"], r["CHARACTER_MAXIMUM_LENGTH"], r["IS_NULLABLE"],
        )
        for r in rows
    }
    assert actual == _EXPECTED_MYSQL_COLUMNS, (
        f"多={sorted(set(actual) - set(_EXPECTED_MYSQL_COLUMNS))} "
        f"缺={sorted(set(_EXPECTED_MYSQL_COLUMNS) - set(actual))} "
        f"不一致={ {k: (actual[k], _EXPECTED_MYSQL_COLUMNS[k]) for k in actual if actual[k] != _EXPECTED_MYSQL_COLUMNS.get(k)} }"
    )

    defaults = {r["COLUMN_NAME"]: r["COLUMN_DEFAULT"] for r in rows}
    assert defaults["source"] == "local", defaults["source"]
    assert defaults["size_bytes"] == "0", defaults["size_bytes"]
    assert defaults["thumb_size_bytes"] == "0", defaults["thumb_size_bytes"]
    assert defaults["created_at"] == "CURRENT_TIMESTAMP", defaults["created_at"]

    n_fk = (await session.execute(text(
        "SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS "
        "WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME=:t"
    ), {"t": TBL})).scalar()
    assert n_fk == 0, "create_all 建出了外键，与零外键契约不一致"

    idx = (await session.execute(text(
        "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t "
        "AND INDEX_NAME=:i"
    ), {"t": TBL, "i": SHA_INDEX})).mappings().all()
    assert len(idx) == 1, idx
    assert idx[0]["COLUMN_NAME"] == "sha256", dict(idx[0])
    assert idx[0]["NON_UNIQUE"] == 1, "sha256 建成了唯一索引 = 跨后端同内容会被拒"


async def test_source_whitelist_is_service_layer_only(session):
    """DB 层不拦白名单外的 source：证明校验只可能在服务层。"""
    await session.execute(text(
        "INSERT INTO simmock_storage_objects (source, mime, sha256) "
        "VALUES ('ftp', 'text/plain', :sha)"
    ), {"sha": "a" * 64})
    got = (await session.execute(text(
        "SELECT source FROM simmock_storage_objects WHERE sha256=:sha"
    ), {"sha": "a" * 64})).scalar()
    assert got == "ftp", "DB 拦住了白名单外的 source —— 模型层不应有 CHECK"


async def test_server_defaults_apply_without_explicit_values(session):
    """裸 SQL 不带 source/size/created_at 也要能插入（运维脚本路径）。"""
    await session.execute(text(
        "INSERT INTO simmock_storage_objects (mime, sha256) "
        "VALUES ('image/png', :sha)"
    ), {"sha": "b" * 64})
    row = (await session.execute(text(
        "SELECT source, size_bytes, thumb_size_bytes, "
        "created_at IS NOT NULL FROM simmock_storage_objects WHERE sha256=:sha"
    ), {"sha": "b" * 64})).one()
    assert tuple(row) == ("local", 0, 0, 1)


def test_sqlite_create_all_shape():
    """SQLite 内存库也能 create_all：同一模型在双方言都能建表。"""
    engine = sa.create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine, tables=[StorageObject.__table__])
        insp = sa.inspect(engine)
        cols = {c["name"]: c for c in insp.get_columns(TBL)}
        assert set(cols) == set(_EXPECTED_MYSQL_COLUMNS)
        assert cols["content_b64"]["type"].compile(
            dialect=sqlite_dialect.dialect()).upper() == "TEXT"
        assert cols["source"]["nullable"] is False
        assert cols["mime"]["nullable"] is False
        assert cols["sha256"]["nullable"] is False
        assert insp.get_foreign_keys(TBL) == []
        indexes = insp.get_indexes(TBL)
        assert any(i["column_names"] == ["sha256"] for i in indexes), indexes
    finally:
        engine.dispose()


def test_schema_sql_storage_objects_matches_contract():
    """simmock_schema.sql 中的建表块含 MEDIUMTEXT、sha256 索引且零外键。"""
    import re

    root = Path(__file__).resolve().parents[2]
    schema_sql = (root / "simmock_schema.sql").read_text(encoding="utf-8")
    m = re.search(rf"CREATE TABLE {TBL} \((.*?)\) ENGINE", schema_sql, re.S)
    assert m, f"simmock_schema.sql 中找不到 {TBL} 建表块"
    ddl = m.group(1)
    assert "MEDIUMTEXT" in ddl
    assert SHA_INDEX in ddl
    assert "FOREIGN KEY" not in ddl.upper(), "零外键库不建外键"


_UQ_SOURCE_SHA = f"uq_{TBL}_source_sha256"


def test_source_sha256_unique_constraint_declared():
    """ORM 与 SQLite create_all 声明了 (source, sha256) 联合唯一约束，且 simmock_schema.sql 同步。"""
    uqs = [
        c for c in StorageObject.__table__.constraints
        if isinstance(c, sa.UniqueConstraint) and c.name == _UQ_SOURCE_SHA
    ]
    assert len(uqs) == 1
    assert [col.name for col in uqs[0].columns] == ["source", "sha256"]

    engine = sa.create_engine("sqlite://")
    try:
        Base.metadata.create_all(engine, tables=[StorageObject.__table__])
        insp = sa.inspect(engine)
        sqlite_uqs = insp.get_unique_constraints(TBL)
        assert any(
            u["name"] == _UQ_SOURCE_SHA and u["column_names"] == ["source", "sha256"]
            for u in sqlite_uqs
        ), sqlite_uqs
    finally:
        engine.dispose()

    root = Path(__file__).resolve().parents[2]
    schema_sql = (root / "simmock_schema.sql").read_text(encoding="utf-8")
    assert f"UNIQUE KEY {_UQ_SOURCE_SHA} (source, sha256)" in schema_sql


async def test_mysql_unique_source_sha256_constraint(session):
    """MySQL 测试库也有 (source, sha256) 联合唯一约束且同 source 同 sha256 拒绝重复插入。"""
    rows = (await session.execute(text(
        "SELECT SEQ_IN_INDEX, COLUMN_NAME, NON_UNIQUE "
        "FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:t AND INDEX_NAME=:i "
        "ORDER BY SEQ_IN_INDEX"
    ), {"t": TBL, "i": _UQ_SOURCE_SHA})).mappings().all()
    assert [(r["COLUMN_NAME"], r["NON_UNIQUE"]) for r in rows] == [
        ("source", 0),
        ("sha256", 0),
    ]
