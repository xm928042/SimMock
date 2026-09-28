"""绑定占位"部分匹配"回归测试（静默 SQL 损坏 → 可操作的 400）。

缺陷（2026-09-28 父级实测，`bind_sql_params` 直调）：`_BIND_RE` /
`_BIND_RESPONSE_RE` 的段名字符类只认 ASCII，于是

    a=:request.path.用户ID   +  ctx={"path": "/u/42"}

匹配成 `:request.path`、尾巴 `.用户ID` 留在 SQL 文本里，拼出

    SQL='a=%(rb0)s.用户ID'  binds={'rb0': '/u/42'}

**不报任何错**，查询照跑、WHERE 被改成 `a='/u/42.用户ID'` → 可能匹配错行或
返回空集。根因是"部分匹配"（匹配成功但只覆盖了占位符的一部分），非 ASCII
只是最容易触发的形态：任何不在旧字符类里的字符都可能造成部分匹配。

不变量（本文件的核心护栏，不靠几个用例碰巧覆盖）：占位符要么**完整吞掉**、
要么**完全不匹配**——凡匹配成功就必须一直吃到"停止字符"或串尾，绝不允许停在
占位符中间。护栏见 test_match_never_stops_mid_token（对全 Unicode 码点
0x0..0x10FFFF 逐个验证两个方向）。

用例组织：全码点穷举 + 大向量表都放在**单个**测试函数里循环（失败时一次把
所有违规项打全），因为本仓库每个测试函数都要付一次 MySQL _init_db（约
0.5s），按参数拆成上百个函数会把套件拖慢几十秒——那不是这套件该付的代价。
非 ASCII 一律写成 \\uXXXX 转义：不可见字符（零宽/RTL/BOM）粘进源码看不见也
diff 不出来，测试失效时最难查。
"""

from __future__ import annotations

import re

import pytest

from app.errors import AppError
from app.services import step_runner as sr
from app.services.step_runner import (
    _BIND_RE,
    _BIND_RESPONSE_RE,
    bind_sql_params,
    sql_bind_placeholders,
    validate_readonly_sql,
    validate_write_sql,
)

# ---------------------------------------------------------------------------
# 独立抄一份"停止字符"声明：护栏不复用被测模块的常量，否则就成了自证。
# 语义：占位符名字 = 一直到停止字符为止的整段；停止字符 = 全部空白 + 全部
# ASCII 标点，例外三个：`.` 是段分隔符（本来就在名字里）、`-` `@` 是合法名字
# 字符（headers 里 x-token / x@token）。
# ---------------------------------------------------------------------------
_STOP_PUNCT = r"""!"#$%&'()*+,/:;<=>?[\]\\^`{|}~"""
_WS_RE = re.compile(r"\s")
# 空白码点集合只算一次（全码点扫里要查 220 万次，逐个跑正则太贵）
_WS_CHARS = frozenset(chr(c) for c in range(0x110000) if _WS_RE.match(chr(c)))


def _is_stop(ch: str) -> bool:
    return ch in _STOP_PUNCT or ch in _WS_CHARS


def _outcome(sql: str, ctx: dict, db_type: str = "mysql"):
    """跑一遍绑定，返回 ("err", AppError) 或 ("ok", sql, params)。"""
    try:
        return ("ok",) + bind_sql_params(sql, ctx, db_type)
    except AppError as e:  # 400 是可接受结局之一（fail closed）
        return ("err", e)


def _pipeline(sql: str, ctx: dict, *, write: bool = False) -> None:
    """闸门 + 绑定全链路（任一处 fail closed 即可）。"""
    cleaned = validate_write_sql(sql) if write else validate_readonly_sql(sql)
    bind_sql_params(cleaned, ctx)


_CTX = {"query": {"id": 1, "jd": 2}, "path": "/u/42", "body": {"a": 2, "名字": 3},
        "response": {"status": 201, "body": {"ok": 1}}}


# ===========================================================================
# 1) 护栏：占位符绝不"部分匹配"（对全 Unicode 码点穷举）
# ===========================================================================


def test_match_never_stops_mid_token():
    """两条正则都必须满足：匹配要么完整吞掉名字，要么完全不匹配。

    逐码点验证（0x0..0x10FFFF，含代理区 0xD800-0xDFFF）：
    - 该字符不是停止字符 → 必须匹配且把它吞掉（不许停在它前面）
    - 该字符是停止字符   → 要么完全不匹配，要么正好停在名字末尾（第 base_len 位）
    任一码点不满足即说明存在"部分匹配"，也就是静默损坏的口子。
    `.` 也在"必须吞掉"那一侧：它是段分隔符，本就属于段名的一部分。
    """
    offenders: list[str] = []
    for rx, prefix in ((_BIND_RE, ":request."), (_BIND_RESPONSE_RE, ":response.")):
        base = f"{prefix}query.a"
        base_len = len(base)
        for cp in range(0x110000):
            ch = chr(cp)  # 含代理项：Python str 允许，反序列化层真能拿到
            probe = base + ch
            m = rx.search(probe)
            if _is_stop(ch):
                ok = m is None or m.end() == base_len
                if not ok:
                    offenders.append(f"{prefix} U+{cp:04X} 停在 {m and m.end()} != {base_len}")
            else:
                ok = m is not None and m.end() == len(probe)
                if not ok:
                    offenders.append(f"{prefix} U+{cp:04X} 吞掉={ok}")
    assert not offenders, "存在部分匹配（静默 SQL 损坏）：" + "; ".join(offenders[:10])


def test_stop_set_and_class_shape_are_pinned():
    """段名类必须由 _BIND_SEG_STOP_PUNCT 拼出来（排除式），不能是枚举式白名单。

    枚举式白名单（[A-Za-z0-9_@-] 这种）就是本次缺陷的根因：漏掉的字符一律
    变成"部分匹配"。钉成"排除式"是让下一次改这里的人绕不过去的护栏。
    两条正则还必须共用同一个段名类，否则又是一改一漏的半修。
    """
    assert getattr(sr, "_BIND_SEG_STOP_PUNCT", None) == _STOP_PUNCT, (
        f"段名停止字符集合变了：{getattr(sr, '_BIND_SEG_STOP_PUNCT', None)!r}"
    )
    assert getattr(sr, "_BIND_SEG", None) == f"[^\\s{_STOP_PUNCT}]", (
        f"段名类不是排除式：{getattr(sr, '_BIND_SEG', None)!r}"
    )
    cls = re.search(r"\(\[(.*?)\]\*", sr._BIND_RE.pattern)
    assert cls is not None, f"无法从 _BIND_RE 解析出段名类：{sr._BIND_RE.pattern}"
    for name in ("_BIND_RE", "_BIND_RESPONSE_RE"):
        assert f"[{cls.group(1)}]*" in getattr(sr, name).pattern, (
            f"{name} 没有用同一个段名类：{getattr(sr, name).pattern}"
        )


# ---------------------------------------------------------------------------
# 2) Unicode 各类边界：逐类点名，验证"完整吞掉"（而不是"报不报错"）
# ---------------------------------------------------------------------------

# (标签, 占位符名字的那一段) —— 覆盖父级点名的每一类 Unicode 边界
UNICODE_SEGMENTS = [
    ("ASCII", "userId"),
    ("ASCII含-与@", "x-token@2"),
    ("CJK", "用户ID"),
    ("CJK-扩展B", "\U00020000字"),
    ("CJK-兼容表意文字", "１３４"),
    ("日文假名", "ユーザー"),
    ("谚文", "사용자"),
    ("泰文-元音符号", "ผู้ใช้"),
    ("天城文", "उपयोगकर्ता"),
    ("阿拉伯文", "مستخدم"),
    ("希伯来文", "משתמש"),
    ("西里尔文", "пользователь"),
    ("希腊文", "χρήστης"),
    ("全角标点", "用户，姓名"),  # U+FF0C 全角逗号：非空白，属名字
    ("全角字母", "ｕｉｄ"),
    ("半角片假名", "ﾕｰｻｰ"),
    ("组合字符", "uidé"),  # e + U+0301
    ("组合字符-叠字", "Å"),  # A + U+030A
    ("emoji-单码点", "用户\U0001f600"),
    ("emoji-ZWJ序列", "\U0001f468‍\U0001f469‍\U0001f466"),
    ("emoji-变体选择符", "❤︎"),
    ("emoji-肤色修饰", "\U0001f44d\U0001f3fd"),
    ("emoji-旗帜序列", "\U0001f1e8\U0001f1f3"),
    ("RTL-左右标记", "‏user‬"),
    ("RTL-嵌入", "‮user‬"),
    ("零宽-连接符", "us‍er"),
    ("零宽-非连接符", "us‌er"),
    ("零宽-BOM", "﻿user"),
    ("代理对(emoji)", "\U0001f600"),
    ("代理对(单独高位)", "\ud83d"),
    ("代理对(单独低位)", "\ude00"),
    ("私用区", "user"),
    ("数学字母", "\U0001d400user"),
]


def test_unicode_segments_are_swallowed_whole():
    """非 ASCII 段名必须被完整吞掉 → 400 点名完整占位符，绝不静默拼坏 SQL。

    判据是"吞掉 + 点名完整占位符"，不是"报不报错"：`:request.path.<seg>` 走
    的是 path 分支的 else（path 后面只允许裸 path），名字完整了文案才完整。
    """
    bad: list[str] = []
    for label, seg in UNICODE_SEGMENTS:
        for prefix in (":request.path", ":response.body"):
            placeholder = f"{prefix}.{seg}"
            # 1) 绑定出口：要么 400 且点名完整占位符，要么名字完整地没入 SQL
            kind, *rest = _outcome(f"a={placeholder}", _CTX)
            if kind != "err":
                bad.append(f"{label}/{prefix}: 没有报错，SQL={rest!r}")
            else:
                if rest[0].status != 400:
                    bad.append(f"{label}/{prefix}: 非 400（{rest[0].status}）")
                if placeholder not in rest[0].message:
                    bad.append(
                        f"{label}/{prefix}: 400 文案没点名完整占位符 {rest[0].message!r}"
                    )
            # 2) 占位符清单（行数预览用）也不能给截断名，否则会指向另一个占位符
            got = sql_bind_placeholders(f"a={placeholder}")
            if got != [placeholder]:
                bad.append(f"{label}/{prefix}: 清单给的是 {got!r}，应为 [{placeholder!r}]")
    assert not bad, "非 ASCII 段名未被完整吞掉：\n" + "\n".join(bad)


def test_non_ascii_segment_that_actually_exists_now_binds():
    """对照组：非 ASCII 段名**存在**时必须真的绑上，不是一条条都 400。

    段名放宽是双向收益：响应 body 的 key 叫「用户ID」时
    `:response.body.用户ID` 从此可用（改之前是静默截断成 :response.body）。
    """
    ctx = {"response": {"body": {"用户ID": 42}}}
    sql, params = bind_sql_params("SELECT :response.body.用户ID", ctx)
    assert sql == "SELECT %(rb0)s"
    assert params == {"rb0": 42}


# 停止字符一侧同样要钉：名字必须**恰好**停在这里，不能越界吞掉后面的 SQL 文本。
# 一律用 \uXXXX 写死：不可见字符直接粘进源码，测试失效时最难查。
STOP_CHARS = [
    ("半角空格", " "), ("制表", "\t"), ("换行", "\n"), ("回车", "\r"),
    ("竖直制表", "\x0b"), ("换页", "\x0c"), ("NEL", "\x85"),
    ("不换行空格", " "), ("全角空格", "　"), ("EN-QUAD", " "),
    ("行分隔", " "), ("段分隔", " "), ("OGHAM 空格", " "),
    ("信息分隔符", ""), ("文件分隔符", ""),
    ("逗号", ","), ("右括号", ")"), ("左括号", "("), ("单引号", "'"),
    ("双引号", '"'), ("反引号", "`"), ("等号", "="), ("小于", "<"), ("大于", ">"),
    ("叹号", "!"), ("加号", "+"), ("星号", "*"), ("斜杠", "/"), ("百分号", "%"),
    ("问号", "?"), ("美元", "$"), ("井号", "#"), ("反斜杠", "\\"),
    ("与", "&"), ("竖线", "|"), ("脱字符", "^"), ("波浪", "~"),
    ("花括号", "{"), ("方括号", "["), ("冒号", ":"),
]

# 控制符（NUL/BEL/DEL 等）没有 SQL 语法含义，不属于"停止字符"：它们是作者写进
# 名字里的垃圾，按名字文本吞掉 → 400 点名完整占位符。反过来把它们当停止字符，
# 就等于把控制符留在 SQL 文本里，又回到 500 那条老路。
CONTROL_CHARS = [("NUL", "\x00"), ("SOH", "\x01"), ("BEL", "\x07"),
                 ("BS", "\x08"), ("SO", "\x0e"), ("DEL", "\x7f")]


def test_names_end_exactly_at_stop_or_control_chars():
    """两侧都要钉死：停止字符前**恰好**停住，控制字符**进**名字。

    少吞 = 部分匹配（静默损坏）；多吞 = 把 AND/逗号/引号吞进名字，正常的一行
    SQL 会被误判成不认识的占位符。
    """
    bad: list[str] = []
    for label, ch in STOP_CHARS:
        for prefix in (":request.path", ":response.body"):
            got = sql_bind_placeholders(f"a={prefix}{ch} b")
            if got != [prefix]:
                bad.append(
                    f"停止字符 {label}(U+{ord(ch):04X})：{prefix} 的名字是 {got!r}，"
                    f"应在 U+{ord(ch):04X} 前停住"
                )
    for label, ch in CONTROL_CHARS:
        for prefix in (":request.path", ":response.body"):
            got = sql_bind_placeholders(f"a={prefix}{ch} b")
            if got != [f"{prefix}{ch}"]:
                bad.append(f"控制符 {label}：{prefix} 的名字是 {got!r}，应把控制符并入名字")
            kind, *rest = _outcome(f"a={prefix}{ch}", _CTX)
            if kind != "err" or rest[0].status != 400:
                bad.append(f"控制符 {label}：{prefix} 没有 400（{kind} {rest!r}）")
    assert not bad, "段名边界不精确：\n" + "\n".join(bad)


# ===========================================================================
# 3) 四个具体坏法：红的判据是"SQL 被拼坏"或"没报错"
# ===========================================================================


def test_path_with_non_ascii_suffix_not_silently_corrupted():
    """重点：`:request.path.用户ID` 曾经拼出 `a=%(rb0)s.用户ID` 且不报错。"""
    kind, *rest = _outcome("a=:request.path.用户ID", {"path": "/u/42"})
    if kind == "ok":
        out_sql, out_params = rest
        # 只接受两种结局：报错，或名字被完整吞掉。出现尾巴 = 静默损坏。
        assert "用户ID" not in out_sql, f"SQL 被拼坏（静默）：{out_sql!r} {out_params!r}"
        assert ":request" not in out_sql
    else:
        assert rest[0].status == 400
        assert ":request.path.用户ID" in rest[0].message


def test_unsupported_head_reports_full_placeholder():
    """`:request.变量.x` 曾经匹配不到 → 占位符原样进 SQL → 驱动报错 500。"""
    kind, *rest = _outcome("a=:request.变量.x", {})
    assert kind == "err", f"没有报错，占位符原样留在 SQL：{rest}"
    assert rest[0].status == 400
    assert ":request.变量.x" in rest[0].message, (
        f"400 文案没点名完整占位符：{rest[0].message!r}"
    )


def test_missing_param_error_names_the_placeholder_itself():
    """`:request.query.用户ID` 曾经截断成 `:request.query`，报错点的是另一个占位符。"""
    kind, *rest = _outcome("a=:request.query.用户ID", {"query": {"其他": 1}})
    assert kind == "err"
    assert rest[0].status == 400
    assert ":request.query.用户ID" in rest[0].message, (
        f"报错点名的不是它自己：{rest[0].message!r}"
    )


def test_bare_prefix_and_trailing_dot_are_rejected_not_leftover():
    """`:request.` / `:request.query.`（后面没有段名）曾原样留在 SQL → 驱动 500。"""
    for sql, ctx in (
        ("a=:request. AND b=1", {}),
        ("a=:request. AND b=1", _CTX),
        ("a=:request.query. AND b=1", _CTX),
    ):
        kind, *rest = _outcome(sql, ctx)
        assert kind == "err", f"残缺占位符没被拦下（{sql!r}）：{rest}"
        assert ":request" in rest[0].message, sql


# ===========================================================================
# 4) 端到端：真 sqlite 查询曾"静默给错结果"（不是 500，是错答案）
# ===========================================================================


class _DS:
    """轻量数据源替身（免 DB 落库，直达 run_db_query）。"""

    def __init__(self, database_name: str):
        self.id = 1
        self.db_type = "sqlite"
        self.host = "localhost"
        self.port = None
        self.database_name = database_name
        self.username = "u"
        self.password_enc = "x"


async def test_sqlite_query_reports_bad_placeholder_instead_of_empty_rows(tmp_path):
    """真库实测：坏占位符曾让查询照跑并返回**空集**（用户什么都看不到）。"""
    import aiosqlite

    db_file = str(tmp_path / "bind.db")
    async with aiosqlite.connect(db_file) as db:
        await db.execute("CREATE TABLE u(id INTEGER PRIMARY KEY, name TEXT)")
        await db.execute("INSERT INTO u(id, name) VALUES (42, 'a')")
        await db.commit()
    ds = _DS(db_file)

    with pytest.raises(AppError) as ei:
        await sr.run_db_query(
            ds,
            "SELECT name FROM u WHERE id = :request.path.用户ID",
            timeout_ms=5000,
            max_rows=10,
            binds={"path": "42"},
        )
    assert ei.value.status == 400
    # 对照：名字写对时同一条查询必须照常命中（不是把好端也堵了）
    ok = await sr.run_db_query(
        ds,
        "SELECT name FROM u WHERE id = :request.path",
        timeout_ms=5000,
        max_rows=10,
        binds={"path": "42"},
    )
    assert ok == {"rows": [{"name": "a"}], "row_count": 1}


# ===========================================================================
# 5) 零变化：正常 ASCII 占位 / SQL 字面量不受影响
# ===========================================================================

# (SQL, ctx, 占位符清单, 绑定后的 SQL 形态)
ZERO_CHANGE_OK = [
    ("SELECT * FROM t WHERE a=:request.query.id", {"query": {"id": "42"}}, ["query"]),
    (
        "SELECT * FROM t WHERE a=:request.headers.x-token",
        {"headers": {"x-token": "t"}},
        ["headers 带连字符"],
    ),
    (
        "SELECT * FROM t WHERE a=:request.body.user.id",
        {"body": {"user": {"id": 7}}},
        ["body 多段"],
    ),
    ("SELECT * FROM t WHERE a=:request.path", {"path": "/u/1"}, ["path 裸段"]),
    ("SELECT * FROM t WHERE a=:request.method", {"method": "GET"}, ["method 裸段"]),
    (
        "UPDATE t SET a=:request.query.x WHERE b=:request.path LIMIT 5",
        {"query": {"x": 1}, "path": "/p"},
        ["多占位保序"],
    ),
    ("SELECT :response.status", {"response": {"status": 201}}, ["response.status"]),
    (
        "SELECT :response.body.user.id",
        {"response": {"body": {"user": {"id": 5}}}},
        ["response.body 多段"],
    ),
]


def test_ascii_placeholders_unchanged():
    """正常 ASCII 占位（六个来源 + response）行为零变化。"""
    bad: list[str] = []
    for sql, ctx, label in ZERO_CHANGE_OK:
        names = sql_bind_placeholders(sql)
        kind, *rest = _outcome(sql, ctx)
        if kind != "ok":
            bad.append(f"{label}：合法占位被拒 -> {rest!r}")
            continue
        out_sql, out_params = rest
        if ":request" in out_sql or ":response" in out_sql:
            bad.append(f"{label}：占位没被替换，{out_sql!r}")
        if not out_params:
            bad.append(f"{label}：参数为空 {out_sql!r}")
        if sql.count(":") != len(names):
            bad.append(f"{label}：占位清单 {names} 与 SQL 不符")
    assert not bad, "ASCII 占位行为变了：\n" + "\n".join(bad)


# SQL 字面量：这些都**不是**绑定占位符，行为必须零变化。
# (SQL, 期望的占位符清单, 期望的绑定后 SQL)
SQL_LITERALS = [
    ("SELECT * FROM t WHERE h = '12:30.00'", [], "12:30.00"),
    ("SELECT * FROM t WHERE h = '12:30:00' AND g = 'time: 12:30'", [], None),
    ("SELECT * FROM t WHERE m = ':memory:'", [], ":memory:"),
    ("SELECT id::text FROM t WHERE a=1", [], "::text"),
    ("SELECT * FROM t WHERE ts > '2026-09-28 12:30:00' ORDER BY ts", [], None),
    ("SELECT 12:30.00", [], "12:30.00"),
    ("SELECT :memory: FROM t", [], ":memory:"),
    # 占位后紧跟 SQL 字符：名字必须在这些字符前停住，尾巴原样保留
    (
        "SELECT * FROM t WHERE a=:request.query.id LIMIT 1",
        [":request.query.id"],
        "a=%(rb0)s LIMIT 1",
    ),
    (
        "SELECT * FROM t WHERE a=:request.query.id,b=:request.query.jd",
        [":request.query.id", ":request.query.jd"],
        "a=%(rb0)s,b=%(rb1)s",
    ),
    (
        "SELECT :request.query.id AS id, :request.body.a",
        [":request.query.id", ":request.body.a"],
        "SELECT %(rb0)s AS id, %(rb1)s",
    ),
    ("SELECT * FROM t WHERE a=:request.query.id)", [":request.query.id"], "a=%(rb0)s)"),
    (
        "SELECT * FROM t WHERE a=:request.query.id::text",
        [":request.query.id"],
        "a=%(rb0)s::text",
    ),
]


def test_sql_literals_untouched():
    """字面量既不被替换也不被报错（误杀 = 正常 SQL 被打断）。"""
    bad: list[str] = []
    for sql, names, expect in SQL_LITERALS:
        got_names = sql_bind_placeholders(sql)
        if got_names != names:
            bad.append(f"{sql!r}：占位清单 {got_names} != {names}")
        kind, *rest = _outcome(sql, _CTX)
        if kind != "ok":
            bad.append(f"{sql!r}：被误杀 -> {rest[0].message!r}")
            continue
        out_sql = rest[0]
        if expect is None:
            if out_sql != sql:
                bad.append(f"{sql!r}：字面量被改写成 {out_sql!r}")
        elif expect not in out_sql:
            bad.append(f"{sql!r}：{expect!r} 不在结果 {out_sql!r} 里")
        try:
            validate_readonly_sql(sql)
        except AppError as e:
            bad.append(f"{sql!r}：只读闸门误杀 -> {e.message!r}")
    assert not bad, "SQL 字面量行为变了：\n" + "\n".join(bad)


def test_non_ascii_elsewhere_in_sql_untouched():
    """SQL 别处的中文（列别名/字面量/注释）不受占位符改造影响。"""
    sql = "SELECT '用户' AS 名字 FROM t WHERE id=:request.query.id /* 用户表 */"
    assert validate_readonly_sql(sql)
    out_sql, params = bind_sql_params(sql, {"query": {"id": 9}})
    assert params == {"rb0": 9}
    assert "名字" in out_sql and "用户" in out_sql


# ===========================================================================
# 6) 闸门（安全向）：放宽段名类不得把"拒"变成"放"
# ===========================================================================

# 每条都在合法占位后面接一段非 ASCII，验证闸门结论不因段名放宽而反转
GATE_NONASCII_VECTORS = [
    ("SELECT * FROM t WHERE a=:request.query.id用户; DROP TABLE t", False, "分号多语句"),
    ("SELECT * FROM t WHERE a=:request.query.id用户 INTO OUTFILE '/tmp/x'", False, "写文件"),
    (
        "SELECT * FROM t WHERE a=:request.query.id用户 LOAD_FILE('/etc/passwd')",
        False,
        "读文件",
    ),
    (
        "/*!50000 DROP TABLE t*/ SELECT * FROM t WHERE a=:request.query.id用户",
        False,
        "版本注释",
    ),
    ("SELECT * FROM t WHERE a=:request.query.id用户 FOR UPDATE", False, "锁定读"),
    ("SELECT * FROM t WHERE a=:request.query.id用户", False, "非 ASCII 尾巴 fail closed"),
    (
        "SELECT '用户' AS 名 FROM t WHERE a=:request.query.id AND b=:request.path",
        True,
        "带中文别名",
    ),
]

WRITE_GATE_VECTORS = [
    ("UPDATE t SET a=:request.query.id用户 WHERE b=1; DROP TABLE t", False, "写闸门多语句"),
    ("UPDATE t SET a=:request.query.id用户", False, "写闸门非 ASCII 尾巴 fail closed"),
    ("UPDATE t SET a=:request.body.名字 WHERE id=:request.path", True, "写闸门正常放行"),
]


def test_gates_not_relaxed_by_wide_segment_class():
    """只读/写两道闸门都不许因段名放宽而把"拒"变成"放"。

    判据放在全链路（闸门 + 绑定）：非 ASCII 尾巴若被吞进名字，闸门看到的就
    是干净的中性哨兵，真正的兜底是绑定那一步 400 —— 链路必须 fail closed。
    """
    bad: list[str] = []
    for sql, should_pass, label in GATE_NONASCII_VECTORS + WRITE_GATE_VECTORS:
        is_write = any(sql.startswith(p) for p in ("UPDATE", "INSERT", "DELETE"))
        try:
            _pipeline(sql, _CTX, write=is_write)
            got = "放行"
        except AppError as e:
            got = f"拒({e.status})"
        want = "放行" if should_pass else "拒"
        if not got.startswith(want):
            bad.append(f"{label}：期望{want}，实际{got} <- {sql!r}")
    assert not bad, "闸门口径变了：\n" + "\n".join(bad)
