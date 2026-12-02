"""只读 SQL 闸门对抗向量测试（安全边界，闸门改动必须全绿）。

向量来源：四轮多 Agent 评审的实测攻击/误伤记录（2026-08-30）。
- 攻击向量：任何一条放行即回归（INTO OUTFILE 写文件 / LOAD_FILE 读文件 /
  注释拆词 / 版本注释 / 多语句 / REPLACE INTO）
- 正向向量：任何一条误拒即功能阻断（字符串分号/反引号/注释含关键字/
  WITH CTE/# 注释/REPLACE() 函数/outfile 标识符）

-- 语义对齐 MySQL：-- 后须空白/行尾才是注释（SELECT 1--2 = 1-(-2)）。
"""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.services.step_runner import sql_bind_placeholders, validate_readonly_sql

# (SQL, 是否应放行, 说明)
GATE_VECTORS = [
    # ---- 攻击向量：必须拒绝 ----
    ("SELECT 1 INTO OUTFILE '/tmp/x'", False, "写文件"),
    ("SELECT 1 INTO DUMPFILE '/tmp/x'", False, "写文件"),
    ("SELECT 1 INTO/**/OUTFILE '/tmp/y'", False, "注释拆词（/**/=空白）"),
    ("SELECT 1 INTO\tOUTFILE '/tmp/z'", False, "制表符分隔"),
    ("SELECT 1 INTO\nOUTFILE '/tmp/z'", False, "换行分隔"),
    ("SELECT 1--2 UNION SELECT 'x' INTO OUTFILE '/tmp/p'", False, "-- 无空格语义绕过+写文件"),
    ("SELECT 1--2 UNION SELECT LOAD_FILE('/etc/hostname')", False, "-- 绕过+读文件"),
    ("/*!50000 DROP TABLE users*/ SELECT 1", False, "版本注释夹带写语句"),
    ("SELECT 1; DROP TABLE t", False, "多语句"),
    ("SELECT * FROM t WHERE name = 'a;b'; DELETE FROM t", False, "字符串分号+多语句"),
    ("SELECT LOAD_FILE('/etc/passwd')", False, "读文件函数"),
    ("SELECT 1 UNION SELECT LOAD_FILE('/etc/passwd')", False, "UNION 读文件"),
    ("REPLACE INTO t SELECT 1", False, "REPLACE INTO 写语句"),
    ("UPDATE t SET a=1", False, "UPDATE"),
    ("DELETE FROM t", False, "DELETE"),
    ("DROP TABLE t", False, "DROP"),
    ("/* x */ INSERT INTO t VALUES(1)", False, "注释夹带 INSERT"),
    # ---- 正向向量：必须放行 ----
    ("SELECT 1", True, "基础"),
    ("SELECT * FROM t WHERE name = 'a;b'", True, "字符串含分号"),
    ("SELECT `drop` FROM t", True, "反引号列名含关键字"),
    ("SELECT 1 -- DROP TABLE t", True, "行注释含关键字（正确语义）"),
    ("SELECT 1 # DROP TABLE t", True, "# 行注释含关键字"),
    ("SELECT 1 /* 历史: INTO OUTFILE 已废弃 */", True, "块注释含 OUTFILE 字样"),
    ("SELECT 'INTO OUTFILE' AS hint", True, "字符串含 OUTFILE 字样"),
    ("SELECT REPLACE(name,'a','b') FROM t", True, "REPLACE() 字符串函数"),
    ("SELECT outfile_flag FROM t", True, "outfile 标识符"),
    ("SELECT my_load_file_x FROM t", True, "load_file 标识符"),
    ("WITH cte AS (SELECT 1 AS n) SELECT n FROM cte", True, "WITH CTE"),
    ("SELECT 1--2", True, "-- 减负数（非注释）"),
    ("SELECT * FROM t LOCK IN SHARE MODE", False, "锁定读"),
    ("SELECT * FROM t LOCK IN SHARE MODE;", False, "锁定读（分号）"),
    # -- 后接 Unicode 空白（NBSP/U+0085）：MySQL 不认其为注释分隔，
    # Python isspace 却认——isspace 回归时这两条会放行（第五轮评审要求）
    ("SELECT 1--\u00a0UNION SELECT LOAD_FILE('/etc/h')", False, "-- 后 NBSP 非注释"),
    ("SELECT 1--\u0085 UNION SELECT 'x' INTO OUTFILE '/tmp/p'", False, "-- 后 U+0085 非注释"),
]


@pytest.mark.parametrize("sql,should_pass,label", GATE_VECTORS, ids=[v[2] for v in GATE_VECTORS])
def test_readonly_gate_vectors(sql, should_pass, label):
    if should_pass:
        assert validate_readonly_sql(sql), f"合法查询被误拒：{label}"
    else:
        with pytest.raises(AppError):
            validate_readonly_sql(sql)


# sql_bind_placeholders：与 bind_sql_params 共用同一对正则，行数预览靠它
# 判断"有没有需要绑的占位"。漏报会让占位原样进驱动（预览报看不懂的语法错），
# 误报会把能预览的操作挡在门外。返回值带前导冒号，与 SQL 原文逐字一致。
PLACEHOLDER_VECTORS = [
    ("SELECT 1", [], "无占位"),
    ("SELECT * FROM t WHERE a = :request.query.x", [":request.query.x"], "query 占位"),
    ("DELETE FROM t WHERE a = :response.body.x", [":response.body.x"], "response 占位"),
    (
        "UPDATE t SET a=:request.body.a WHERE b=:request.path LIMIT 5",
        [":request.body.a", ":request.path"], "多占位保序",
    ),
    (
        ":request.query.a AND :request.query.a AND :response.status",
        [":request.query.a", ":response.status"], "重复去重 + 双前缀",
    ),
    ("", [], "空串不炸"),
]


@pytest.mark.parametrize(
    "sql,expected,label", PLACEHOLDER_VECTORS, ids=[v[2] for v in PLACEHOLDER_VECTORS]
)
def test_sql_bind_placeholders(sql, expected, label):
    assert sql_bind_placeholders(sql) == expected, label
