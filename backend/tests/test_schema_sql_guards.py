"""``mockapi_schema.sql`` 自洽性护栏（2026-10-25 DDL 审计整改）。

审计（docs/audit/2026-10-25-ddl-deploy/）发现的三类阻塞问题，成因都是
**同一件事没人自动检查**：全量 DDL 与迁移链、与文件头承诺各说各话。

1. DROP 清单漏一张表 → 脚本重跑 1050 中断，且 admin 种子行执行不到，
   重部署后登录不了（当时漏的是 mockplat_project_tokens）。
2. 文件头写"不创建外键"，实际有 7 条 FOREIGN KEY → 无 REFERENCES 权限的
   共享库账号建库中断，27 张表只建出 16 张。
3. 脚本不写 alembic_version → 全新部署的库跑 `alembic upgrade head` 从 0001
   重放，立刻 1050，运维只能手工 stamp。

这些断言全部是**纯文本解析**，不需要 MySQL，也不碰任何库：它们守的是
"脚本自己前后一致"和"脚本与迁移链一致"，与运行时结构无关（运行时结构由
test_migrations.py 那套真建库的用例覆盖）。

护栏自身也曾有三种失效模式（challenger 2026-10-25 实测），本版逐条修掉：

* **真空绿**：正则只认 ``CREATE TABLE x (`` 的裸表名，一旦有人写成 alembic
  autogenerate 风格的 ``CREATE TABLE `x` (``，``_created_tables`` /
  ``_table_blocks`` 就退化成空集，DROP 覆盖与 ENGINE/COLLATE 两个断言同时
  静默 PASS。现在正则容忍 `` ` `` / ``"`` 引号，且每条断言先检查"解析出的
  表数 >= 27"——解析失败就报错，而不是"没找到问题"。
* **漏检**：外键匹配原来要求大写且同一行，``foreign key (a) references t (id)``
  （小写）、``FOREIGN KEY (a)\\n REFERENCES``（跨行）、``CONSTRAINT fk1\\n
  FOREIGN KEY (...)`` 全部漏检。现在先剥掉 ``--`` 注释、转小写，再用跨行正则。
* **误报**：``ENGINE = InnoDB``（等号带空格，MySQL 合法写法）原来被判缺 ENGINE。
* **无作用域写入**：脚本结尾对 ``alembic_version`` 的清理必须带
  ``WHERE version_num REGEXP``，否则共享库里会把别的应用的版本戳一起抹掉。

注意：所有解析都先经过 :func:`_executable_sql` 把 ``--`` 行注释抹成等长空格
（保持字符偏移不变，便于切块）。因此"注释里提到 FOREIGN KEY / 无条件 DELETE"
不会造成误判——只检查真正可执行的语句。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCHEMA_PATH = BACKEND_DIR.parent / "mockapi_schema.sql"
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"

# 脚本用 CREATE TABLE IF NOT EXISTS 建的系统表：不在 DROP 清单里（不能删，
# 删了会把 alembic 的版本记录一起清掉），断言时单独放行。
_SYSTEM_TABLES = {"alembic_version"}

# 27 张 mockplat_* 业务表（alembic head 0068）。低于这个数说明**解析器**没跟上
# 建表语句的写法，不是"脚本里表变少了"——护栏必须为此报错而不是空集 PASS。
_MIN_BUSINESS_TABLES = 27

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
_ALEMBIC_DELETE_RE = re.compile(
    r"\bDELETE\s+FROM\s+[`\"]?alembic_version[`\"]?", re.IGNORECASE
)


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


def _alembic_version_deletes(sql: str) -> list[str]:
    """取出所有针对 alembic_version 的 DELETE 语句（含到分号为止的整条）。"""
    code = _executable_sql(sql)
    stmts: list[str] = []
    for m in _ALEMBIC_DELETE_RE.finditer(code):
        end = code.find(";", m.end())
        stmts.append(code[m.start() : end + 1 if end != -1 else len(code)])
    return stmts


@pytest.fixture(scope="module")
def schema_sql() -> str:
    assert SCHEMA_PATH.exists(), f"找不到 {SCHEMA_PATH}"
    return SCHEMA_PATH.read_text(encoding="utf-8")


def test_drop_list_covers_every_created_table(schema_sql: str) -> None:
    """DROP 清单必须覆盖脚本建出的每一张业务表，否则重跑必 1050。"""
    created = _created_tables(schema_sql)
    dropped = _dropped_tables(schema_sql)

    # 防空集真空绿：解析失败时 created 为空，下面的差集会"通过"。
    # 注意这是**解析器健康度**断言，不是"业务表数不得变化"：真删表时请连同
    # _MIN_BUSINESS_TABLES 一起改（改常量=一次显式复核，正是这条断言的目的）。
    assert len(created) >= _MIN_BUSINESS_TABLES, (
        f"只从 mockapi_schema.sql 解析出 {len(created)} 张 CREATE TABLE，"
        f"少于 {_MIN_BUSINESS_TABLES} 张。这说明**护栏正则没跟上建表语句的写法**"
        "（反引号/双引号表名、大小写、换行），不是脚本没问题：解析成空集会让"
        f"DROP 覆盖断言静默 PASS。实际解析到：{sorted(created)}"
    )

    missing = created - dropped - _SYSTEM_TABLES
    assert not missing, (
        "以下表在脚本里 CREATE 但不在 DROP 清单里，重跑 `mysql < mockapi_schema.sql` "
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
    # 下面的 bad 列表就恒为空、断言静默 PASS。
    assert len(blocks) >= _MIN_BUSINESS_TABLES, (
        f"只切出 {len(blocks)} 个建表语句块，少于 {_MIN_BUSINESS_TABLES} 个。"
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


def test_alembic_version_stamp_matches_head(schema_sql: str) -> None:
    """脚本末尾写的版本戳必须等于 alembic 当前 head，否则新库一升级就重放。"""
    m = re.search(
        r"INSERT INTO alembic_version \(version_num\) VALUES \('(\w+)'\)", schema_sql
    )
    assert m, "脚本末尾缺少 alembic_version 版本戳写入（新库将无法被 alembic 接管）"

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert m.group(1) == head, (
        f"mockapi_schema.sql 的版本戳是 {m.group(1)!r}，而 alembic head 是 {head!r}。"
        "新增迁移后请同步改脚本末尾的 INSERT（否则新库 upgrade 会从旧版本重放）。"
    )


def test_alembic_version_write_is_scoped(schema_sql: str) -> None:
    """对 alembic_version 的清理必须带 WHERE 限定，否则会抹掉共库其它应用的版本戳。

    ``alembic_version`` 是 alembic 的**默认** version_table：共享库里别的应用
    也用默认表名时，一条裸 ``DELETE FROM alembic_version;`` 会把对方的版本记录
    一起删掉（实测对方下次 upgrade 从 base 重放）。本脚本只允许清掉自己形态的
    版本戳（4 位数字，含 0007a），即 ``WHERE version_num REGEXP '^[0-9]{4}a?$'``。
    """
    deletes = _alembic_version_deletes(schema_sql)
    assert deletes, (
        "脚本里找不到对 alembic_version 的清理语句。重跑脚本时 INSERT 会撞主键"
        "（1062），版本戳写不进去，新库仍无法被 alembic 接管。"
    )

    unscoped: list[str] = []
    for stmt in deletes:
        flat = " ".join(stmt.split()).lower().rstrip(";")
        if not re.search(r"\bwhere\b", flat):
            unscoped.append(stmt)
            continue
        m = re.search(
            r"\bwhere\b\s+`?version_num`?\s+regexp\s+(['\"])([^'\"]*)\1", flat
        )
        # 只认「按 version_num 且锚定两端」的正则：没有 WHERE、WHERE 在别的列上、
        # 或模式不带 ^...$ 都会匹配到别的应用的版本戳。
        if not m or not m.group(2).startswith("^") or not m.group(2).endswith("$"):
            unscoped.append(stmt)

    assert not unscoped, (
        "以下 DELETE 没有把范围限定在「本应用的版本戳」上"
        "（要求 `WHERE version_num REGEXP '^…$'`）："
        + repr([" ".join(s.split()) for s in unscoped])
        + "。共享库里这样写会把别的应用的 alembic 版本记录一起抹掉。"
    )


def test_ai_actions_conversation_nullable_matches_model(schema_sql: str) -> None:
    """删项目动作会把 conversation_id 置空（0071）：脚本必须允许 NULL。

    两侧都断：脚本的建表块、ORM 模型声明。只查一侧会漏掉「模型改了、
    脚本没改」的漂移——按脚本新建的库上，删项目会在置空这一步 1048 → 500。
    """
    block = _table_blocks(schema_sql)["mockplat_ai_actions"]
    m = re.search(
        r"\bconversation_id\s+INT\s+(NOT\s+NULL|NULL)\b", block, re.IGNORECASE)
    assert m, "找不到 mockplat_ai_actions.conversation_id 的列定义"
    assert "NOT" not in m.group(1).upper(), (
        "mockapi_schema.sql 的 conversation_id 仍是 NOT NULL；"
        "删项目动作写 NULL 会 1048 → 500")

    from app.models.ai_action import AIAction

    assert AIAction.__table__.c.conversation_id.nullable is True, (
        "模型侧 conversation_id 不是可空，与代码里删项目置空的写法矛盾")
