"""``simmock_schema.sql`` 自洽性与 ORM 一致性护栏（SimMock v1.0）。

断言分为两层：
1. 纯文本静态解析：DROP 覆盖全部 41 张业务表、零外键约束、ENGINE/COLLATE 钉死、
   表名与列集合与 ORM 模型两处同步、无任何 Alembic 或历史版本残留。
2. 真 MySQL 临时库实跑：两次执行 ``simmock_schema.sql`` 验证可重复重建、无 41 张之外的
   系统表/外键、分区与自增契约、UTF-8mb4 管理员种子数据，以及 MySQL information_schema
   列定义与 ORM 模型一致。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCHEMA_PATH = BACKEND_DIR.parent / "simmock_schema.sql"

# schema 里 CREATE TABLE 的精确条数（41 张 simmock_* 业务表）。
# 少了 = 解析器没跟上建表写法（后面的 DROP 覆盖断言会在空集上静默 PASS）；
# 多了 = 新增表却没复核 DROP 清单。两种情况都必须让维护者显式改这个数。
_EXPECTED_TABLES = 41

# 表名允许可选的反引号/双引号（MySQL 默认 `` ` ``，ANSI_QUOTES 下是 ``"``）。
_TABLE_REF = r"[`\"]?(?P<name>[A-Za-z_][A-Za-z0-9_$]*)[`\"]?"

_CREATE_RE = re.compile(
    r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?" + _TABLE_REF + r"\s*\(",
    re.IGNORECASE,
)
_DROP_RE = re.compile(
    r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?" + _TABLE_REF,
    re.IGNORECASE,
)
# 跨行、大小写不敏感；用 [^;] 限死在**同一条语句**内，避免一条 FK 一路吃到
# 后面另一张表的 REFERENCES。
_FK_RE = re.compile(
    r"\bforeign\s+key\b(?:\s*\([^)]*\))?[^;]{0,400}?\breferences\s+"
    r"[`\"]?(?P<ref>[A-Za-z_][A-Za-z0-9_$]*)",
    re.DOTALL,
)
_ENGINE_RE = re.compile(r"\bENGINE\s*=\s*InnoDB\b", re.IGNORECASE)
_COLLATE_RE = re.compile(r"\bCOLLATE\s*=\s*utf8mb4_unicode_ci\b", re.IGNORECASE)


def _executable_sql(sql: str) -> str:
    """把 ``--`` 行注释抹成等长空格（保留换行与字符偏移）。

    只做这一件事：护栏检查的是**可执行语句**。脚本文件头/表注释里出现过
    "不创建外键"、"无条件 DELETE"这类字眼，直接拿原文匹配会自伤。
    用空格替换而不是删除，是为了让 ``_table_blocks`` 的切片偏移仍然有效。
    """
    lines: list[str] = []
    for line in sql.splitlines(keepends=True):
        body, newline = line, ""
        for nl in ("\r\n", "\n", "\r"):
            if body.endswith(nl):
                body, newline = body[: -len(nl)], nl
                break
        pos = body.find("--")
        if pos != -1:
            body = body[:pos] + " " * (len(body) - pos)
        lines.append(body + newline)
    return "".join(lines)


def _created_tables(sql: str) -> set[str]:
    return {m.group("name") for m in _CREATE_RE.finditer(_executable_sql(sql))}


def _dropped_tables(sql: str) -> set[str]:
    return {m.group("name") for m in _DROP_RE.finditer(_executable_sql(sql))}


def _table_blocks(sql: str) -> dict[str, str]:
    """把脚本切成 {表名: 建表语句块}，用于逐表检查表尾选项。"""
    code = _executable_sql(sql)
    blocks: dict[str, str] = {}
    for m in _CREATE_RE.finditer(code):
        start = m.start()
        end = code.find(";\n", m.end())
        blocks[m.group("name")] = code[start : end if end != -1 else len(code)]
    return blocks


_COLUMN_STOP_WORDS = {
    "PRIMARY", "KEY", "UNIQUE", "INDEX", "CONSTRAINT",
    "FOREIGN", "FULLTEXT", "SPATIAL", "CHECK",
}


def _column_definitions(block: str) -> set[str]:
    """从建表语句块里取出**列名**集合（不含索引/约束/分区子句）。

    只解析首个顶格 ``)`` 之前的列定义区：``simmock_request_logs`` 的
    ``PARTITION BY RANGE COLUMNS(...)`` 子句在 ``ENGINE=`` 之后，若不截断，
    ``PARTITION``/``/*!50100``/``(`` 会被误当成列名。

    裸标识符按关键字排除（``KEY ix_...`` / ``PRIMARY KEY``）；**反引号包裹的
    一定是列名**——``simmock_system_settings`` 的列就叫 ``key``，按大写关键字
    排除会把它误删（2026-11-17 实测的假阴性）。
    """
    columns: set[str] = set()
    for line in block.splitlines()[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if stripped.startswith(")"):
            break
        if stripped.startswith("`"):
            name = stripped[1:].split("`")[0]
        else:
            name = stripped.split()[0].rstrip(",")
            if name.upper() in _COLUMN_STOP_WORDS:
                continue
        columns.add(name.lower())
    return columns


def test_table_names_match_models(schema_sql: str) -> None:
    """脚本建表键集必须与 ORM 元数据逐一对账（AGENTS.md 两处同步之一）。"""
    from app.db import Base
    import app.models  # noqa: F401 — 触发全部模型注册

    script_tables = set(_table_blocks(schema_sql))
    model_tables = set(Base.metadata.tables)
    assert script_tables == model_tables, (
        f"脚本独有: {sorted(script_tables - model_tables)}\n"
        f"模型独有: {sorted(model_tables - script_tables)}"
    )


def test_schema_columns_match_models(schema_sql: str) -> None:
    """列级两处同步：每张表的 schema 列集合必须与 ORM 完全相等。

    两个方向都查：模型有而 schema 缺（新列漏同步）、schema 有而模型无
    （删列后脚本残留）。只查一个方向会让另一类漂移继续静默。
    """
    from app.db import Base
    import app.models  # noqa: F401 — 触发全部模型注册

    blocks = _table_blocks(schema_sql)
    mismatches: list[str] = []
    for table, orm_table in Base.metadata.tables.items():
        block = blocks.get(table)
        if block is None:
            mismatches.append(f"{table}: schema 缺少建表语句块")
            continue
        script_cols = _column_definitions(block)
        # 防空集真空绿：解析器退化成空集时，下面会报"模型独有全部列"；
        # 这里再显式钉一条，避免未来改成只报单侧时静默 PASS。
        assert script_cols, f"{table}: 未能从 schema 表块解析出任何列定义"
        model_cols = {c.name.lower() for c in orm_table.columns}
        if script_cols != model_cols:
            mismatches.append(
                f"{table}: 模型独有 {sorted(model_cols - script_cols)}；"
                f"schema 独有 {sorted(script_cols - model_cols)}"
            )

    assert not mismatches, (
        "simmock_schema.sql 与 ORM 的列不一致（AGENTS.md 两处同步：ORM / "
        "simmock_schema.sql）。新增或调整列时请同步改脚本：\n"
        + "\n".join(mismatches)
    )


def test_drop_list_covers_every_created_table(schema_sql: str) -> None:
    """DROP 清单必须覆盖脚本建出的每一张业务表，否则重跑必 1050。"""
    created = _created_tables(schema_sql)
    dropped = _dropped_tables(schema_sql)

    # 防空集真空绿：解析失败时 created 为空，下面的差集会"通过"。
    # 精确相等而不是 >=：少了说明解析器漏表，多了说明新增表没复核 DROP 清单。
    assert len(created) == _EXPECTED_TABLES, (
        f"从 simmock_schema.sql 解析出 {len(created)} 张 CREATE TABLE，"
        f"期望恰好 {_EXPECTED_TABLES} 张。少了解析器没跟上建表写法"
        "（反引号/双引号表名、大小写、换行），DROP 覆盖断言会在空集上静默 PASS；"
        "多了请连同 _EXPECTED_TABLES 一起显式复核 DROP 清单。"
        f"实际解析到：{sorted(created)}"
    )

    missing = created - dropped
    assert not missing, (
        "以下表在脚本里 CREATE 但不在 DROP 清单里，重跑 `mysql < simmock_schema.sql` "
        f"会因 1050 中断并丢掉 admin 种子行：{sorted(missing)}"
    )


def test_script_creates_no_foreign_keys(schema_sql: str) -> None:
    """文件头承诺"不创建外键"，就必须真的一条都没有（共享库账号无 REFERENCES 权限）。"""
    code = _executable_sql(schema_sql).lower()
    fks = [m.group("ref") for m in _FK_RE.finditer(code)]
    assert not fks, (
        "脚本声明不创建外键（见文件头「为兼容无 REFERENCES 权限的共享库账号」），"
        f"但实际有 {len(fks)} 条 FOREIGN KEY → 指向 {sorted(set(fks))}。"
        "无 REFERENCES 权限的账号会在建表中途被 1142 打断，留下残缺库。"
        "（匹配已覆盖小写、跨行、CONSTRAINT 前缀三种写法。）"
    )


def test_every_table_pins_engine_and_collation(schema_sql: str) -> None:
    """每张表都要显式 ENGINE/COLLATE，否则排序规则随建库参数漂移（跨表 JOIN 1267）。"""
    blocks = _table_blocks(schema_sql)
    # 防空集真空绿：切块正则一旦没跟上（表名引号/换行），blocks 会退化成空集，
    # 下面的 bad 列表就恒为空、断言静默 PASS。与 CREATE 计数同口径，必须精确相等。
    assert len(blocks) == _EXPECTED_TABLES, (
        f"只切出 {len(blocks)} 个建表语句块，期望恰好 {_EXPECTED_TABLES} 个。"
        "先怀疑护栏正则（表名引号/大小写/换行），否则 ENGINE/COLLATE 检查会在空集上"
        f"静默 PASS。实际解析到：{sorted(blocks)}"
    )
    bad = [
        name
        for name, block in blocks.items()
        if not _ENGINE_RE.search(block) or not _COLLATE_RE.search(block)
    ]
    assert not bad, (
        "以下表缺少 ENGINE=InnoDB / COLLATE=utf8mb4_unicode_ci 表尾选项"
        f"（容忍 `ENGINE = InnoDB` 这种带空格的合法写法）：{sorted(bad)}"
    )


@pytest.fixture(scope="module")
def schema_sql() -> str:
    assert SCHEMA_PATH.exists(), f"找不到 {SCHEMA_PATH}"
    return SCHEMA_PATH.read_text(encoding="utf-8")


def test_no_alembic_or_legacy_version_artifacts(schema_sql: str) -> None:
    """v1.0 建表脚本不得残留 alembic / alembic_version 或旧迁移编号注释。"""
    lower = schema_sql.lower()
    assert "alembic" not in lower, "simmock_schema.sql 不得残留 alembic / alembic_version"
    assert "simmock_ai_config_grants" not in lower, "simmock_schema.sql 不得残留已废弃旧表 DROP"
    legacy_comments = [
        (i, line.strip())
        for i, line in enumerate(schema_sql.splitlines(), 1)
        if line.lstrip().startswith("--")
        and re.search(r"\b(?:00\d{2}|010\d)\b", line)
    ]
    assert not legacy_comments, f"simmock_schema.sql 注释中不得残留历史迁移号: {legacy_comments}"


def test_user_ai_permissions_table_is_closed_by_default_and_has_no_fk(
    schema_sql: str,
) -> None:
    """四项开关必须 default 0，且主键不自增、零外键。"""
    block = _table_blocks(schema_sql)["simmock_user_ai_permissions"]
    assert re.search(
        r"\buser_id\s+INT\s+NOT\s+NULL\b", block, re.IGNORECASE
    ), "找不到 user_id INT NOT NULL"
    assert "AUTO_INCREMENT" not in block.upper(), "user_id 是外部 users.id，不得自增"
    assert re.search(
        r"\bPRIMARY\s+KEY\s*\(\s*`?user_id`?\s*\)", block, re.IGNORECASE
    ), "user_id 必须是主键"
    for flag in (
        "allow_create", "allow_update", "allow_delete", "allow_datasource_query",
    ):
        assert re.search(
            rf"\b{flag}\s+TINYINT\(1\)\s+NOT\s+NULL\s+DEFAULT\s+0\b",
            block, re.IGNORECASE,
        ), f"{flag} 必须是 TINYINT(1) NOT NULL DEFAULT 0"
    assert re.search(
        r"\bupdated_at\s+DATETIME\s+NOT\s+NULL\s+DEFAULT\s+CURRENT_TIMESTAMP\s+ON\s+UPDATE\s+CURRENT_TIMESTAMP\b",
        block, re.IGNORECASE,
    ), "updated_at 必须是 NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"
    assert not _FK_RE.search(_executable_sql(block).lower()), (
        "simmock_user_ai_permissions 必须零外键"
    )


def test_user_ai_permissions_model_matches_mysql_contract() -> None:
    """ORM 模型侧与 DDL 一致：4 个开关默认 0，user_id 不自增。"""
    import sqlalchemy as sa
    from sqlalchemy.dialects import mysql as mysql_dialect
    from app.models.user_ai_permissions import UserAIPermission

    dialect = mysql_dialect.dialect()
    for flag in ("allow_create", "allow_update", "allow_delete", "allow_datasource_query"):
        col = UserAIPermission.__table__.c[flag]
        assert col.nullable is False
        assert str(col.server_default.arg) == "0"
        assert col.type.compile(dialect=dialect).upper() in {"BOOL", "TINYINT(1)"}

    pk = UserAIPermission.__table__.c.user_id
    assert pk.autoincrement is False, "user_id 是外部 users.id，必须显式禁自增"
    compiled = str(sa.schema.CreateTable(UserAIPermission.__table__).compile(dialect=dialect))
    assert "AUTO_INCREMENT" not in compiled.upper(), compiled


def test_ai_actions_conversation_nullable_matches_model(schema_sql: str) -> None:
    """删项目动作会把 conversation_id 置空：脚本必须允许 NULL。

    两侧都断：脚本的建表块、ORM 模型声明。只查一侧会漏掉「模型改了、
    脚本没改」的漂移——按脚本新建的库上，删项目会在置空这一步 1048 → 500。
    """
    block = _table_blocks(schema_sql)["simmock_ai_actions"]
    m = re.search(
        r"\bconversation_id\s+INT\s+(NOT\s+NULL|NULL)\b", block, re.IGNORECASE)
    assert m, "找不到 simmock_ai_actions.conversation_id 的列定义"
    assert "NOT" not in m.group(1).upper(), (
        "simmock_schema.sql 的 conversation_id 仍是 NOT NULL；"
        "删项目动作写 NULL 会 1048 → 500")

    from app.models.ai_action import AIAction

    assert AIAction.__table__.c.conversation_id.nullable is True, (
        "模型侧 conversation_id 不是可空，与代码里删项目置空的写法矛盾")


def test_schema_sql_executes_cleanly_on_mysql_and_matches_orm() -> None:
    """真 MySQL 临时库实跑 simmock_schema.sql（连续执行两次验证幂等重建），
    校验表清单、零外键、分区与自增契约、UTF-8mb4 管理员种子数据，以及列定义与 ORM 一致。"""
    from tests import _mysql_probe

    if not _mysql_probe.mysql_reachable():
        pytest.skip(
            f"本机 MySQL 不可达（{_mysql_probe.MYSQL_HOST}:{_mysql_probe.MYSQL_PORT}）"
            "——simmock_schema.sql 真库实跑未执行"
        )

    import sqlalchemy as sa
    from sqlalchemy import text
    from app.db import Base
    import app.models  # noqa: F401

    db = "simmock_schema_v1tmp"
    asyncio.run(_mysql_probe._recreate_mysql_db(db))
    _, sync_url = _mysql_probe._mysql_urls(db)
    try:
        # 连续导入两次，验证 DROP + CREATE 重建链路干净无残留冲突
        _mysql_probe._apply_schema_sql(sync_url, SCHEMA_PATH)
        _mysql_probe._apply_schema_sql(sync_url, SCHEMA_PATH)

        engine = sa.create_engine(sync_url)
        try:
            with engine.connect() as conn:
                tables = set(
                    conn.execute(
                        text(
                            "SELECT TABLE_NAME FROM information_schema.TABLES "
                            "WHERE TABLE_SCHEMA = DATABASE()"
                        )
                    ).scalars().all()
                )
                assert "alembic_version" not in tables
                assert tables == set(Base.metadata.tables), (
                    f"MySQL 实际表与 ORM 不一致: {sorted(tables ^ set(Base.metadata.tables))}"
                )
                assert len(tables) == _EXPECTED_TABLES

                fk_count = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND CONSTRAINT_TYPE = 'FOREIGN KEY'"
                    )
                ).scalar_one()
                assert fk_count == 0, f"预期 0 条外键，实际 {fk_count}"

                # simmock_request_logs 分区 & BIGINT AUTO_INCREMENT 主键校验
                part_count = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.PARTITIONS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'simmock_request_logs' "
                        "AND PARTITION_NAME IS NOT NULL"
                    )
                ).scalar_one()
                assert part_count >= 12
                req_id = conn.execute(
                    text(
                        "SELECT DATA_TYPE, EXTRA FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'simmock_request_logs' "
                        "AND COLUMN_NAME = 'id'"
                    )
                ).one()
                assert req_id[0].lower() == "bigint"
                assert "auto_increment" in req_id[1].lower()

                # simmock_user_ai_permissions.user_id 不自增
                perm_pk = conn.execute(
                    text(
                        "SELECT EXTRA FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "AND TABLE_NAME = 'simmock_user_ai_permissions' "
                        "AND COLUMN_NAME = 'user_id'"
                    )
                ).scalar_one()
                assert "auto_increment" not in perm_pk.lower()

                # UTF-8mb4 种子管理员校验
                admin = conn.execute(
                    text(
                        "SELECT display_name, is_admin FROM simmock_users "
                        "WHERE username = 'admin'"
                    )
                ).one()
                assert admin[0] == "管理员" and int(admin[1]) == 1

                # information_schema 列集合与可空性与 ORM 逐表校验
                rows = conn.execute(
                    text(
                        "SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE "
                        "FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE()"
                    )
                ).all()
                db_cols: dict[str, dict[str, bool]] = {}
                for tbl, col, is_null in rows:
                    db_cols.setdefault(tbl, {})[col.lower()] = is_null.upper() == "YES"
                for tbl, orm_table in Base.metadata.tables.items():
                    orm_cols = {c.name.lower(): bool(c.nullable) for c in orm_table.columns}
                    assert db_cols.get(tbl) == orm_cols, (
                        f"MySQL 实际列与 ORM 不一致 ({tbl}): "
                        f"db={db_cols.get(tbl)} vs orm={orm_cols}"
                    )
        finally:
            engine.dispose()
    finally:
        asyncio.run(_mysql_probe._drop_mysql_db(db))


def test_drop_statements_unique_and_inside_fk_guard(schema_sql: str) -> None:
    """DROP TABLE 语句必须去重且全部位于顶部的 SET FOREIGN_KEY_CHECKS = 0 ... 1 内。"""
    code = _executable_sql(schema_sql)
    fk_off = re.search(r"\bSET\s+FOREIGN_KEY_CHECKS\s*=\s*0\s*;", code, re.IGNORECASE)
    fk_on = re.search(r"\bSET\s+FOREIGN_KEY_CHECKS\s*=\s*1\s*;", code, re.IGNORECASE)
    assert fk_off and fk_on and fk_off.end() < fk_on.start(), (
        "simmock_schema.sql 缺少顶部 SET FOREIGN_KEY_CHECKS = 0 ... 1 护栏"
    )

    seen: dict[str, int] = {}
    duplicates: list[str] = []
    outside: list[str] = []
    for m in _DROP_RE.finditer(code):
        name = m.group("name").lower()
        if name in seen:
            duplicates.append(name)
        seen[name] = m.start()
        if not (fk_off.end() <= m.start() and m.end() <= fk_on.start()):
            outside.append(name)

    assert not duplicates, f"simmock_schema.sql 存在重复的 DROP TABLE 语句: {sorted(set(duplicates))}"
    assert not outside, (
        f"以下 DROP TABLE 语句不在顶部 SET FOREIGN_KEY_CHECKS = 0 ... 1 护栏内: {sorted(set(outside))}"
    )
