"""SQL 字面量/注释感知 + 未闭合 fail-closed 回归（缺陷 A / B 同源）。

两个缺陷同源：字符串与注释的处理太朴素，于是

A（纵深防御失效，安全向）
    旧 `_strip_strings_and_comments` 把**未闭合**的引号当成"字符串一直延伸到
    结尾"，剥出来的骨架干净、单条 SELECT，闸门放行；**实际送进驱动的是整串**：

        SELECT * FROM t WHERE a=1'; DROP TABLE t --   →  放行（两条闸门都放）

    当前不可利用（pg 走扩展协议、mysql 未开 CLIENT_MULTI_STATEMENTS），但那是
    驱动的巧合，不是闸门的保证——哪天有人把 pg 换成 conn.execute()（简单协议，
    允许多语句）立刻变成注入。口径改为 fail closed：未闭合 = 不知道后面是什么
    = 拒。

B（数据正确性）
    `bind_sql_params` 曾对**原文**做正则替换，字面量里的占位符被静默替换成绑定值：

        SELECT * FROM t WHERE note = ':request.query.foo'  →  note = 'X'

    用户要查的字面量被篡改且不报错——不是"响亮报错"，是悄悄改语义。

两条不变量（对任意输入成立，不靠几个用例碰巧覆盖）：
  I-A  词法扫出"有东西没闭合" ⇒ 只读闸门 / 写闸门 / 绑定替换三处**全部** 400
       （fail closed 绕不过去：新加的调用点若忘了检查，这条立刻红）。
  I-B  绑定替换**只**发生在代码区段里：输入里字面量与注释的逐字内容，在输出里
       原样出现（"挖空再填回"那种近似做法会在护栏里露差异）。

护栏用"穷举字符闭合性"而不是几个挑选用例：引号/反斜杠/注释符的三元组穷举 +
攻击尾巴的**每个前缀**枚举（这批字符的闭合性最容易被一个 off-by-one 打穿）。

用例组织（全循环、不参数化展开）：本仓库每个测试函数都要付一次 MySQL
_init_db（约 0.5s），拆成上百个函数会把套件拖慢几十秒。不可见字符一律 \\uXXXX。
"""

from __future__ import annotations

import re

import pytest

from app.errors import AppError
from app.services import step_runner as sr
from app.services.step_runner import (
    bind_sql_params,
    sql_bind_placeholders,
    validate_readonly_sql,
    validate_write_sql,
)

_CTX = {
    "query": {"id": 1, "jd": 2, "foo": "X", "delete": "D"},
    "headers": {},
    "body": {"a": 2},
    "path": "/u/42",
    "method": "GET",
    "response": {"status": 201, "body": {"ok": 1}},
}


def _protected_text(sql: str) -> str:
    """把 SQL 里"不在任何代码区段内"的文本按顺序拼起来（I-B 的度量口径）。"""
    out: list[str] = []
    pos = 0
    for s, e in sr._lex_sql(sql).code_spans:
        if s > pos:
            out.append(sql[pos:s])
        pos = e
    out.append(sql[pos:])
    return "".join(out)


# ===========================================================================
# 1) B 本体：字面量/注释里的占位符必须逐字不动
# ===========================================================================

# 这些 SQL 里的占位符**全部**在字面量/注释里，所以绑定必须是恒等变换：
# 期望值写的是"整串逐字相等"，不是"没报错"（那太弱）。
LITERAL_IDENTITY = [
    ("SELECT * FROM t WHERE note = ':request.query.foo'", "单引号里的 query 占位"),
    ("SELECT * FROM t WHERE note = ':request.path'", "单引号里的 path 占位"),
    ("SELECT * FROM t WHERE note = ':response.body.ok'", "单引号里的 response 占位"),
    ("SELECT '-- :request.query.delete'", "单引号里的行注释形态"),
    ("SELECT 1 -- :request.query.id", "-- 行注释里的占位"),
    ("SELECT 1 # :request.query.id", "# 行注释里的占位"),
    ("SELECT /* :request.query.id */ 1", "块注释里的占位"),
    ("SELECT /*a*/ ':request.query.id' /*b*/", "注释与字面量混排"),
    ('SELECT "col" FROM t WHERE c = ":request.query.id"', "双引号（ANSI 标识符）"),
    ("SELECT * FROM t WHERE `c` = ':request.query.id'", "反引号标识符"),
    ("SELECT ':request.' FROM t", "残缺前缀也在字面量里"),
    ("SELECT '/**/:request.query.id' FROM t", "字面量里含块注释起始符"),
    # ↓ 双写转义（'' / `` / ""）必须单独钉：扫描器一旦不认双写，'it''s' 会被切成
    # 两个独立字面量夹一段代码，而落在中间的东西（含占位符）就成了"代码"。
    # 这一组是"双写失效"这个变异唯一的抓手——只测 'a''b' 抓不住它（切分点变了，
    # 但两个切分点上的引号都闭合，谁也没暴露）。
    ("SELECT 'it''s :request.query.id' AS v FROM t", "双写引号 + 占位形态"),
    ("SELECT 'a''b''c :request.path' FROM t", "连续双写引号 + 占位形态"),
    ("SELECT `a``b :request.query.id` FROM t", "反引号双写 + 占位形态"),
    ('SELECT "a""b :request.query.id" FROM t', "双引号双写 + 占位形态"),
]


def test_bind_leaves_literals_and_comments_byte_identical():
    """绑定的恒等性：占位符只在字面量/注释里时，SQL 必须逐字不变。

    这是缺陷 B 的反面（用户要查的字面量被换成绑定值）。
    """
    bad: list[str] = []
    for sql, label in LITERAL_IDENTITY:
        try:
            out_sql, params = bind_sql_params(sql, _CTX)
        except AppError as e:
            bad.append(f"{label}：被误杀 -> {e.message!r} <- {sql!r}")
            continue
        if out_sql != sql:
            bad.append(f"{label}：字面量被改写 {out_sql!r} != {sql!r} params={params!r}")
    assert not bad, "字面量里的占位符被替换了（静默篡改用户要查的值）：\n" + "\n".join(bad)


def test_bind_replaces_only_outside_literals():
    """对照组：代码区段里的占位**必须**被绑（别把好端一起堵了）。

    与上一条配对：只测"不动"的话，把替换整个关掉也能全绿。
    """
    sql = "SELECT ':request.query.id' AS lit, a=:request.query.id, b=:request.query.jd"
    out_sql, params = bind_sql_params(sql, _CTX)
    assert out_sql == "SELECT ':request.query.id' AS lit, a=%(rb0)s, b=%(rb1)s"
    assert params == {"rb0": 1, "rb1": 2}
    # 字面量里那个占位符必须还在（这是本条与上一条的分界）
    assert "':request.query.id'" in out_sql
    # 同一段名在字面量与代码各出现一次：只绑代码那一处
    out2, params2 = bind_sql_params(
        "SELECT * FROM t WHERE a=:request.query.id AND b=':request.query.id'",
        _CTX,
    )
    assert out2 == "SELECT * FROM t WHERE a=%(rb0)s AND b=':request.query.id'"
    assert params2 == {"rb0": 1}
    # 注释里的同理
    out3, _ = bind_sql_params(
        "SELECT 1 /* :request.query.id */, a=:request.query.id", _CTX)
    assert out3 == "SELECT 1 /* :request.query.id */, a=%(rb0)s"


def test_bind_preserves_protected_text_for_any_shape():
    """I-B 护栏：无论怎么拼，"非代码区段"的逐字内容在输出里不变。

    判据是度量（受保护文本逐字相等）而不是"没报错"，对穷举出来的每一批输入
    成立。穷举两轮：① 引号/反斜杠/注释符的三元组（这批字符的配对规则最容易被
    一个 off-by-one 打穿）；② 占位符被塞进各种包裹形态。
    """
    alpha = ["'", '"', "`", "\\", "/", "*", "-", "#", "a", " ", "1", ":", "(", ")"]
    bad: list[str] = []
    ctx = {"query": {"id": 1}}
    for a in alpha:
        for b in alpha:
            for c in alpha:
                sql = "SELECT 1 " + a + b + c
                if sr._lex_sql(sql).unterminated is not None:
                    continue  # 未闭合由 I-A 护栏负责，这里只看闭合形态
                before = _protected_text(sql)
                out_sql, _ = bind_sql_params(sql, ctx)
                if _protected_text(out_sql) != before:
                    bad.append(f"{sql!r}：{before!r} -> {_protected_text(out_sql)!r}")
    # {} 一律用 str.format 拼（不用 % 格式化：模板里那些 % 会被当成占位符，
    # 那是另一回事）。E'...' 是 pg 显式转义串的前缀形态，X'...' 是 introducer
    # 形态（sqlite 十六进制字面量 / MySQL 字符集前缀），两者都试一下。
    for wrap in ("'{}'", '"{}"', "`{}`", "-- {}\n", "# {}\n", "/* {} */", "/*{}*/",
                 "'it''{}'", "`a``{}`", '"a""{}"', "'{}' , '{}'", "\\'{}\\'",
                 "X'{}'", "'{}'||'{}'", "E'{}'", "E'{}'x", "X'{}'b"):
        for ph in (":request.query.id", ":request.path", ":response.body.ok",
                   ":request.query.delete", ":request.", ":request.query.id -- x"):
            sql = "SELECT 1 " + wrap.format(ph, ph)
            if sr._lex_sql(sql).unterminated is not None:
                continue
            before = _protected_text(sql)
            out_sql, _ = bind_sql_params(sql, ctx)
            if out_sql != sql or _protected_text(out_sql) != before:
                bad.append(f"{sql!r}：输出 {out_sql!r}（{before!r} -> "
                           f"{_protected_text(out_sql)!r}）")
    assert not bad, "字面量/注释被改写（缺陷 B）：\n" + "\n".join(bad[:10])


def test_placeholder_listing_matches_what_will_be_replaced():
    """清单（sql_bind_placeholders）必须与"实际会被替换的那些"逐个一致。

    两边漂移的两种后果都不轻：清单多报 → 明明没有占位却被要求提供上下文；
    清单漏报 → 上下文没要，坏占位原样进驱动（500）。所以用"解析结果等于上下文
    里同名 key"这种可观测的方式对账，而不是两边都只看"有没有报错"。

    **本条只跑缺省（MySQL）方言**，结构上抓不到两条已知的漂移轴（2026-09-28
    复审 M-6）：清单拿不到数据源类型、固定走 MySQL 口径，而替换走真实方言。
      轴一（`\\` 紧贴引号）：两处都会受影响，但那种 SQL 在 sqlite/pg 下本来
        就被驱动判为语法错误，且执行期三道闸门都按真实方言 fail closed。
      轴二（`#` 注释）：**清单 ≠ 替换**，是唯一会造成 UX 漂移的方向 ——
        `SELECT 1 # :request.query.id` 下清单给 []（MySQL 口径 `#` 是注释，
        占位被藏起来），而 bind_sql_params(..., "sqlite") 会替换它
        （sqlite 口径 `#` 是代码）。后果：错误质量退化（"400 提示要参数"
        → "400 查询执行失败"），**不是**安全口径分裂（执行期会用真实 db_type
        再闸一次）。由 test_hash_comment_dialect_divergence_is_known_and_bounded
        把这条漂移显式钉住。
    """
    bad: list[str] = []
    ctx = {"query": {k: k for k in ("id", "jd", "delete", "n")}}
    corpus = [s for s, _ in LITERAL_IDENTITY] + [
        "SELECT * FROM t WHERE a=:request.query.id",
        "SELECT ':request.query.id' AS lit, a=:request.query.id",
        "SELECT 1 -- :request.query.id\n, a=:request.query.jd",
        "SELECT 1 /* :request.query.id */, a=:request.query.jd",
        'SELECT ":request.query.id", a=:request.query.jd',
    ]
    for sql in corpus:
        # 清单给的是"头.段名"（如 query.id），而参数值是解析后的段名（id）：
        # 比的对象必须对齐到同一层，否则这条护栏测的是"我比较的字符串不同"
        # 而不是"两边口径漂了"。用点号切掉**最后一层**的头（query/body/status…）。
        want = sorted({n.rsplit(".", 1)[-1] for n in sql_bind_placeholders(sql)})
        try:
            _, params = bind_sql_params(sql, ctx)
        except AppError as e:
            bad.append(f"{sql!r}：清单={sql_bind_placeholders(sql)} 但绑定报错 {e.message!r}")
            continue
        got = sorted({v for v in params.values() if isinstance(v, str)})
        if got != want:
            bad.append(f"{sql!r}：清单段名 {want} != 实际绑定 {got}")
    assert not bad, "占位清单与实际替换不一致：\n" + "\n".join(bad)


# ===========================================================================
# 2) A 本体：未闭合的引号/注释一律 400（fail closed）
# ===========================================================================

# (SQL, 是否应放行, 说明)。前八行改之前都被**放行**（骨架被剥成干净的 SELECT）。
UNTERMINATED_VECTORS = [
    ("SELECT * FROM t WHERE a=1'; DROP TABLE t --", False, "单引号未闭合+多语句尾巴"),
    ('SELECT * FROM t WHERE a=1"; DROP TABLE t --', False, "双引号未闭合+多语句尾巴"),
    ("SELECT * FROM t WHERE a=1`; DROP TABLE t --", False, "反引号未闭合+多语句尾巴"),
    # ↓ 这条**闭合**（引号在最后闭合，中间是字符串内容），改之前放行是对的：
    #   实际送进驱动的就是一条干净的 SELECT，值是 `; DROP TABLE t; -- x`。
    #   它证明 fail closed 只针对"没闭合"，不是"看到分号就拒"。
    ("SELECT * FROM t WHERE a=1'; DROP TABLE t; -- x'", True, "引号闭合，内容含分号"),
    ("SELECT * FROM t WHERE a='\\'; DROP TABLE t --", False, "反斜杠吞引号后未闭合"),
    ("SELECT * FROM t WHERE a=1 /* DROP TABLE t", False, "块注释未闭合"),
    ("SELECT * FROM t WHERE a=1 /* c", False, "块注释未闭合（无攻击尾巴）"),
    ("SELECT 'abc", False, "只有字面量开头"),
    ("SELECT * FROM t WHERE a=:request.query.id'; DROP TABLE t --", False,
     "占位符后紧跟引号（任务 13 §8 的洞）"),
    # ↓ 下面这些都**闭合**，必须照旧放行（分寸：只有"未闭合"才 fail closed）
    ("SELECT * FROM t WHERE a=1 -- DROP TABLE t", True, "行注释到行尾（闭合）"),
    ("SELECT * FROM t WHERE a=1 --", True, "行尾正好在 -- 后面（闭合）"),
    ("SELECT * FROM t WHERE a=1 # DROP TABLE t", True, "# 行注释到行尾（闭合）"),
    ("SELECT * FROM t WHERE a=1 /* c */ -- x", True, "块注释闭合"),
    ("SELECT * FROM t WHERE a='1''; DROP TABLE t --'", True,
     "引号双写转义，字符串里带分号与关键字"),
    ("SELECT * FROM t WHERE a=':request.query.id'", True, "字面量里带占位形态"),
]


def test_gates_fail_closed_on_unterminated():
    """未闭合 ⇒ 只读闸门与写闸门都 400；闭合 ⇒ 照旧放行（分寸不许收紧过头）。"""
    bad: list[str] = []
    for sql, should_pass, label in UNTERMINATED_VECTORS:
        for name, fn in (("只读", validate_readonly_sql), ("写", validate_write_sql)):
            try:
                fn(sql)
                got = "放行"
            except AppError as e:
                got = f"拒{e.status}"
            want = "放行" if should_pass else "拒"
            if not got.startswith(want):
                bad.append(f"{name}闸门 {label}：期望{want}，实际{got} <- {sql!r}")
    assert not bad, "fail closed 口径变了：\n" + "\n".join(bad)


def test_unterminated_message_points_at_the_spot():
    """报错要能定位：带行列号，且不把整段 SQL 倾倒出来。"""
    cases = [
        # (SQL, 期望行, 期望列)——列号 1-based，指向记号的**起始**位置。
        # "SELECT * FROM t WHERE a=" 是 24 个字符，所以 `'` 在第 25 列。
        ("SELECT * FROM t\nWHERE a = 1 /* 没关", 2, 13),
        # 列号 1-based，指向记号起始位置（"SELECT * FROM t WHERE a=" 正好 24 字符，
        # 所以第 25 列才是那个引号——这里写死数字而不是"重新算一遍"，免得护栏
        # 在改坏计算公式时跟着一起算错）
        ("SELECT * FROM t WHERE a='x", 1, 25),
        ("SELECT * FROM t WHERE a=\"x", 1, 25),
        ("SELECT * FROM t WHERE a=`x", 1, 25),
    ]
    for fn in (validate_readonly_sql, validate_write_sql):
        for sql, want_line, want_col in cases:
            with pytest.raises(AppError) as ei:
                fn(sql)
            assert ei.value.status == 400
            assert "未闭合" in ei.value.message
            assert f"第 {want_line} 行第 {want_col} 列" in ei.value.message, (
                f"行列号不对：{ei.value.message!r}"
            )
            assert "DROP" not in ei.value.message
            assert len(ei.value.message) < 120, f"文案过长：{ei.value.message!r}"


def test_unterminated_is_rejected_by_every_exit_on_every_prefix():
    """I-A 护栏：穷举这批字符的闭合性，扫描器说未闭合 ⇒ 三个出口**全部** 400。

    两轮穷举：① 攻击尾巴的**每个前缀**（含空尾巴）——未闭合只可能在这里出现；
    ② 三元组穷举（引号/反斜杠/注释符/撇号邻接）——配对规则的 off-by-one 只有
    在这种闭包里才暴露。判据是"扫描器说未闭合"这一位，护栏盯的是**三个出口
    都没漏掉它**（fail closed 必须绕不过去：新加调用点忘了检查就红）。
    """
    tails = [
        "'; DROP TABLE t --", "'; DROP TABLE t; -- x'", "\\'; DROP TABLE t --",
        '"; DROP TABLE t --', "`; DROP TABLE t --", "/* DROP TABLE t",
        "/* a /* b", "/*/*", "SELECT 'a\\'", "'", "''", "'''", "a'", "`", '"',
    ]
    alpha = ["'", '"', "`", "\\", "/", "*", "-", "#", "a", " ", "1", ":", "!"]
    corpus = ["SELECT * FROM t WHERE a=" + t[:cut] for t in tails for cut in range(len(t) + 1)]
    corpus += ["SELECT 1 " + a + b + c for a in alpha for b in alpha for c in alpha]
    # ③ 四元组：专门覆盖"双写引号 + 紧邻的注释起始符"——双写规则失效时
    #    `'a''b` 会让第二个引号去开一个新字符串，于是后面整段代码/注释被吞进
    #    字面量（false negative：看起来干净、实际后面全是藏的）。三元组里
    #    凑不出这个形态。
    quad = ["'", "a", "/", "*", "\\"]
    corpus += ["SELECT 1 " + a + b + c + d
               for a in quad for b in quad for c in quad for d in quad]
    unterminated = 0
    bad: list[str] = []
    for sql in corpus:
        if sr._lex_sql(sql).unterminated is None:
            continue
        unterminated += 1
        for name, fn in (("只读", validate_readonly_sql), ("写", validate_write_sql)):
            try:
                fn(sql)
                bad.append(f"{name}闸门放行了未闭合的 {sql!r}")
            except AppError as e:
                if e.status != 400 or "未闭合" not in e.message:
                    bad.append(f"{name}闸门的拒绝理由不对：{e.message!r} <- {sql!r}")
        try:
            bind_sql_params(sql, _CTX)
            bad.append(f"绑定放行了未闭合的 {sql!r}")
        except AppError as e:
            if e.status != 400 or "未闭合" not in e.message:
                bad.append(f"绑定的拒绝理由不对：{e.message!r} <- {sql!r}")
    # 护栏自身要有效：穷举里必须真的出现过未闭合形态（否则上面全是空转）
    assert unterminated >= 200, f"穷举语料里未闭合形态太少（{unterminated}），护栏空转"
    assert not bad, "I-A 不变式被打破：\n" + "\n".join(bad[:12])


# 双写引号（'' 转义）的语义只在**未闭合位置**上可观测，这一组就是它的护栏。
# MySQL 实测：SELECT 'a''  是一个含 `a'` 的未闭合字符串（`''` 是转义，不是"两个
# 空串"），未闭合起点是**第一个**引号。不认双写时，前半段会先闭合、末尾那个
# 引号另起一段 → 报出的位置从第 8 列挪到第 11 列。位置是可观测的结构差异，
# 闭包里其余形态（引号个数为偶、后面还有配对引号）在两种读法下结构完全相同。
DOUBLING_UNTERMINATED = [
    ("SELECT 'a''", 8),
    ("SELECT '''a", 8),
    ("SELECT a'''", 9),
    ("SELECT `a``", 8),
    ('SELECT "a""', 8),
]


def test_doubled_quote_is_an_escape_not_two_empty_strings():
    """`''` 是一个转义引号：未闭合起点必须是**第一个**引号（MySQL 实测口径）。

    这条护栏的作用面要说清楚：双写规则的**唯一**可观测差异就是未闭合的起点位置。
    三个不带双写的向量（`'a''b'`、`'a''b', 'c'`、占位符塞在双写串里）证明不了
    任何东西——两种读法下它们切出的代码区段完全相同（穷举验证过，见报告），
    它们只覆盖"不误杀"，不覆盖"规则对不对"。所以这里用位置当判据。
    """
    bad: list[str] = []
    for sql, want_col in DOUBLING_UNTERMINATED:
        for dialect in (None, "mysql"):
            lex = sr._lex_sql(sql, dialect)
            if lex.unterminated is None:
                bad.append(f"{sql!r}（{dialect}）：没报未闭合")
                continue
            _, _, pos = lex.unterminated
            got_col = pos + 1
            if got_col != want_col:
                bad.append(
                    f"{sql!r}（{dialect}）：未闭合在第 {got_col} 列，应为 {want_col} 列"
                    f"（`''` 被当成了两个空串而不是转义）"
                )
    # 反向：sqlite 不认反斜杠转义，双写仍然有效（sqlite 实测 SELECT 'a''b' → a'b）
    assert sr._lex_sql("SELECT 'a''b'", "sqlite").unterminated is None
    assert not bad, "双写转义语义变了：\n" + "\n".join(bad)


# ===========================================================================
# 3) 零误杀：正常 SQL 里的引号/注释组合必须照旧放行
# ===========================================================================

# 这些都配对闭合，是真实会在生产里写的形态；任何一条被拒都是回归。
LEGIT_SQL = [
    "SELECT 'it\\'s' AS v FROM t",
    "SELECT 'a''b' AS v FROM t",
    "SELECT 'C:\\\\path\\\\x' AS v FROM t",
    "SELECT 'a;b' AS v FROM t",
    "SELECT \"weird col\" FROM t",
    "SELECT `order` FROM t",
    "SELECT `a``b` FROM t",
    "SELECT 1 -- DROP TABLE t",
    "SELECT 1 # DROP TABLE t",
    "SELECT 1 /* 历史: INTO OUTFILE 已废弃 */",
    "SELECT '/* not a comment */' AS v FROM t",
    "SELECT '-- not a comment' AS v FROM t",
    "SELECT 'it''s -- ok' AS v FROM t",
    "SELECT * FROM t WHERE a=:request.query.id /* 尾注 */ AND b=:request.query.jd",
    "SELECT * FROM t WHERE a=:request.query.id -- 尾注\nAND b=1",
    "SELECT '用户' AS 名字 FROM t WHERE id=:request.query.id",
    "SELECT :memory: FROM t",
    "SELECT id::text FROM t",
    "SELECT * FROM t WHERE ts > '2026-09-28 12:30:00' ORDER BY ts",
    "SELECT '12:30.00' AS v",
    "SELECT 1 -- 结尾在行尾",
    "SELECT * FROM t WHERE a=1 /* c1 */ AND b=2 # c2\nAND c=3",
    "SELECT * FROM t WHERE a=1 -- c1\nAND b=2 /* c2 */ AND c=3",
    # ↓ -- 的"后须空白/行尾才算注释"这条规则（MySQL 语义：SELECT 1--2 = 1-(-2)）
    "SELECT 1--2",
    "SELECT 1-- 2",
    "SELECT 1--",
    "SELECT 1--/*c*/",
]

# `--` 的"后须 ASCII 空白/控制符/行尾才算注释"这条规则（MySQL 语义：
# SELECT 1--2 是 1-(-2)）的**反向**向量——必须被拒。判定一旦放宽（无空白也当
# 注释），下面几条的攻击尾巴会被当注释整体藏起来，骨架变干净 → 闸门放行。
# 后接非 ASCII 空白（NBSP / U+0085）：MySQL 不认其为注释分隔符，Python isspace
# 却认（第五轮评审实测向量）。不可见字符一律 \uXXXX 写死。
DASH_DASH_MUST_REJECT = [
    "SELECT 1--\u00a0UNION SELECT LOAD_FILE('/etc/h')",
    "SELECT 1--\u0085 UNION SELECT 'x' INTO OUTFILE '/tmp/p'",
    "SELECT 1--\u00a0; DROP TABLE t",
    "SELECT 1--x; DROP TABLE t",
]


def test_legit_quotes_and_comments_are_never_killed():
    """含引号/注释的正常 SQL 零误杀：闸门放行、占位替换、其余逐字不变。"""
    bad: list[str] = []
    for sql in LEGIT_SQL:
        try:
            validate_readonly_sql(sql)
        except AppError as e:
            bad.append(f"只读闸门误杀 {sql!r} -> {e.message!r}")
            continue
        if sr._lex_sql(sql).unterminated is not None:
            bad.append(f"合法 SQL 被判未闭合 {sql!r}")
            continue
        names = sql_bind_placeholders(sql)
        out_sql, params = bind_sql_params(sql, _CTX)
        if out_sql.count("%(rb") != len(params):
            bad.append(f"参数个数对不上 {out_sql!r} {params!r} <- {sql!r}")
        if any(n in out_sql for n in names):
            bad.append(f"清单里的占位没被替换 {names} <- {out_sql!r}")
        # 把参数占位还原成原名后应与原文逐字相同（本语料里占位符互不重复）
        if len(names) == sql.count(":request.") + sql.count(":response."):
            restored = out_sql
            for idx, name in enumerate(names):
                restored = restored.replace(f"%(rb{idx})s", name)
            if restored != sql:
                bad.append(f"非占位部分被改了 {restored!r} != {sql!r}")
    # ↓ 反向：-- 注释判定一旦放宽，这几条会被当注释藏起来 → 必须仍被拒
    for sql in DASH_DASH_MUST_REJECT:
        try:
            validate_readonly_sql(sql)
            bad.append(f"只读闸门放行了藏在 -- 里的攻击尾巴 {sql!r}")
        except AppError:
            pass
    assert not bad, "误杀/改写：\n" + "\n".join(bad)


def test_write_gate_accepts_matching_literals_and_comments():
    """写闸门同样零误杀（UPDATE 里带 `'o''b'` / `'o\\'b'` / 三类注释）。"""
    for sql in (
        "UPDATE t SET a='o''b' WHERE id=1",
        "UPDATE t SET a='o\\'b' WHERE id=1",
        "UPDATE t SET a=1 /* c */ WHERE id=2",
        "UPDATE t SET a=1 # c\nWHERE id=2",
        "UPDATE t SET a=1 -- c\nWHERE id=2",
        "UPDATE t SET a=:request.query.x WHERE b=:request.path",
    ):
        assert validate_write_sql(sql), sql


# ===========================================================================
# 4) 跨边界的匹配（名字粘进 `--`）：不许部分替换
# ===========================================================================

# 段名类故意不停 `-`（headers 的 x-token），于是 `:request.path--` 的名字会把
# `--` 一起吞进去，匹配**跨过**了注释边界。正确处置是"报出坏占位符"：既不能把
# 一部分替换回 SQL（那就是静默损坏），也不能原样留给驱动（500）。
#
# `_sub` 判的是**段名头**（query/headers/body/path/method），所以下面第一组
# （头合法、名字带尾巴）才是真正的判别向量：只有走"跨界 → 触发既有 400"这条路
# 才会红；把跨界匹配当普通匹配去替换，红的也是它。
OVERLAP_VECTORS = [
    # (SQL, ctx, 期望被点名的名字)
    ("SELECT * FROM t WHERE a=:request.path-- x", _CTX, ":request.path--"),
    ("SELECT * FROM t WHERE a=:request.path--\n", _CTX, ":request.path--"),
    ("SELECT * FROM t WHERE a=:request.query.id-- x", _CTX, ":request.query.id--"),
    # 头合法 + 名字带 -- 尾巴：ctx 里**真有** id-- 这个 key 时，"当普通匹配替换"
    # 会成功绑上（无错），而正确处置必须仍然 400——否则 `--` 就成了攻击者的
    # 藏字点：把分号与 DROP 藏进"段名"里，闸门看不到、替换也不报错。
    (
        "SELECT * FROM t WHERE a=:request.query.id-- ; DROP TABLE t --",
        {"query": {"id--": 7}},
        ":request.query.id--",
    ),
    (
        "UPDATE t SET a=:request.query.id-- WHERE 1=1; DROP TABLE t",
        {"query": {"id--": 7}},
        ":request.query.id--",
    ),
]


def test_overlapping_match_is_reported_not_partially_replaced():
    """跨界匹配：必须 400 点名完整占位符，且不许出现"半截替换"。"""
    for sql, ctx, named in OVERLAP_VECTORS:
        with pytest.raises(AppError) as ei:
            bind_sql_params(sql, ctx)
        assert ei.value.status == 400
        assert named in ei.value.message, f"没点名 {named}：{ei.value.message!r}"


def test_overlapping_match_is_not_listed_as_a_placeholder():
    """跨界匹配不进占位清单（它不在代码区段里），替换那一步必须报错。

    任务 13 的"绝不部分匹配"不变量（正则本身）没动，穷举护栏仍在
    tests/test_step_bind_partial.py；这里只钉跨边界那一侧。
    """
    for sql, ctx, _ in OVERLAP_VECTORS:
        names = sql_bind_placeholders(sql)
        assert all(not n.endswith("--") for n in names), f"跨界匹配进了清单：{names} <- {sql!r}"
        with pytest.raises(AppError):
            bind_sql_params(sql, ctx)


# ===========================================================================
# 5) 方言口径：反斜杠转义与 `#` 注释只在 MySQL 成立（实测，见报告）
# ===========================================================================


def test_dialect_readings_of_backslash_and_hash():
    """同一条 SQL 在不同方言下必须给出**不同**的结论（口径随数据源走）。

    实测（MySQL 8.0 / sqlite3，见报告 §方言）：
      SELECT 'it\\'s'  MySQL → it's（反斜杠是转义）；sqlite → 语法错误
      SELECT 1 # c    MySQL → # 行注释
    闸门缺省（保存期 lint 拿不到数据源类型）按 MySQL 口径，保证"写给 MySQL 的
    好端"不会被自己的闸门拒掉；执行期按真实数据源类型走。
    """
    mysql_only = "SELECT 'it\\'s' AS v FROM t"
    assert validate_readonly_sql(mysql_only, "mysql")
    assert validate_readonly_sql(mysql_only)          # 缺省 = MySQL 口径
    for dialect in ("sqlite", "postgres"):
        with pytest.raises(AppError) as ei:
            validate_readonly_sql(mysql_only, dialect)
        assert "未闭合" in ei.value.message

    attack = "SELECT 1 # DROP TABLE t"
    assert validate_readonly_sql(attack, "mysql")     # # 后面是注释
    for dialect in ("sqlite", "postgres"):
        with pytest.raises(AppError):                  # # 后面是代码，看得见 DROP
            validate_readonly_sql(attack, dialect)


def test_block_comments_do_not_nest():
    """块注释按"不嵌套"处理（MySQL/sqlite 实测都不嵌套，pg 允许——但 pg 的嵌套
    读法只会让扫描器**多看见**代码，是保守方向，不构成绕过）。

    `/*/x*/` 必须整体是一个注释：结束标记要从 `/*` **之后**开始找（旧实现从
    `/*` 本身开始找，`/*/` 会被误判成已闭合——于是后面的 `1` 被当成注释藏起来，
    而驱动那边它是真代码）。
    """
    # 这条同时钉住"不许把结束标记从 /* 本身开始找"：从 i 找时 `/*/x*/` 会在
    # 下标 1 命中 `*/`（`/*` 的后两字符），于是 `x*/ 1` 全落进注释，骨架只剩
    # "SELECT " —— 闸门看不到后面的代码，而驱动那边它是真代码。
    # 判据用**区间**而不是骨架文本：剥掉一段注释会留下一个空格，骨架文本本身
    # 很容易在改写时碰巧对上，区间（哪一段被判成注释）才是不含歧义的度量。
    lex = sr._lex_sql("SELECT /*/x*/ 1")
    assert lex.unterminated is None
    assert lex.code_spans == ((0, 7), (13, 15)), lex.code_spans
    assert lex.skeleton == "SELECT   1", repr(lex.skeleton)
    assert sr._lex_sql("SELECT /*/ 1").unterminated is not None
    assert sr._lex_sql("SELECT /* /* */ 1 */ 2").skeleton == "SELECT   1 */ 2"
    assert validate_readonly_sql("SELECT /*/x*/ 1")


# 反引号内的反斜杠【不是】转义（MySQL 实测 `a\`b` → 1064；反引号里只有双写才是
# 转义，实测 `a``b` → 1054 "Unknown column `a`b`"，即解析成**一个**标识符 a`b）。
#
# 方向性向量：把 `\` 放在"本该闭合的那个反引号"前面，攻击者就能让扫描器把后面的
# `;` 一起吞进"标识符"——骨架变干净（无分号、无 DROP），闸门放行，而真 MySQL 在
# `;` 处把语句切开（语句2 = DROP TABLE t）。当前不可利用（未开
# CLIENT_MULTI_STATEMENTS ⇒ 1064），但这正是"虚的保证"那一类。
# 判据用**骨架里 `;` 可见**这种可观测结构差异，不用"报不报错"。
BACKTICK_BACKSLASH_VECTORS = [
    "SELECT * FROM t WHERE a=`x\\` WHERE b=1; DROP TABLE t -- `",
    "SELECT * FROM t WHERE a=`x\\`; DROP TABLE t -- `",
    "SELECT * FROM t WHERE a=`x\\` WHERE b=1; DELETE FROM t -- `",
    "SELECT * FROM t WHERE a=`x\\`; UPDATE t SET a=1 -- `",
    "UPDATE t SET a=`x\\` WHERE b=1; DROP TABLE t -- `",
    "SELECT `x\\`, y FROM t WHERE a=1; DROP TABLE t -- `",
    # 下面两条是第一版遗漏的形态：**语句 1 本身语法与语义都合法**（标识符放在
    # 别名位，别名不需要预先存在），所以真 MySQL 会顺利执行它、然后切到语句 2。
    # 前六条里语句 1 会先 1054/1064（列/别名不存在），MySQL 根本走不到语句 2 ——
    # 也就是说前六条只能证明"骨架里有分号"，证不了"真的能删表"。
    "SELECT 1 FROM t AS `x\\`; DROP TABLE t -- `",
    "SELECT 1 AS `x\\` FROM t; DROP TABLE t -- `",
]


def test_backslash_is_not_an_escape_inside_backticks():
    """反引号内 `\\` 不是转义：`;` 必须留在骨架里可见（方向性护栏）。

    判据是骨架（`;` 与写关键字可见）而不是闸门结论：闸门结论会把"因别的原因被拒"
    也算成通过，而骨架这条是**结构**层面的话——扫描器若再把反引号里的 `\\` 当转义，
    它就会把 `;` 吞进标识符，骨架里立刻看不到分号。

    复审复现用的就是向量表最后两条（`SELECT 1 FROM t AS `x\\`; DROP TABLE t -- ``）：
    标识符放在**别名位**，别名不需要预先存在 ⇒ 语句 1 语法语义都合法 ⇒ 真 MySQL
    切到语句 2 时表是真的会被删掉的。实测（开 CLIENT_MULTI_STATEMENTS 验证）：
    修复前"闸门放行 + 表被删"，修复后"闸门 400 + 表还在"。
    """
    bad: list[str] = []
    for sql in BACKTICK_BACKSLASH_VECTORS:
        for dialect in (None, "mysql"):
            lex = sr._lex_sql(sql, dialect)
            # 判据一（结构）：`;` 必须在骨架里可见。反引号在 `\` 之后就闭合了，
            # 后面那整段（含 `;` 与 DROP）都回到代码区段。
            if ";" not in lex.skeleton:
                bad.append(
                    f"[{dialect}] 骨架里看不到分号（`;` 被吞进反引号标识符了）："
                    f"{lex.skeleton!r} <- {sql!r}"
                )
            # 判据二：写关键字必须在骨架里可见（不只是分号）
            if not re.search(r"\b(DROP|DELETE|UPDATE|TRUNCATE)\b", lex.skeleton):
                bad.append(f"[{dialect}] 骨架里看不到写关键字：{lex.skeleton!r} <- {sql!r}")
            # 判据三：两道闸门都必须 400
            for name, fn in (("只读", validate_readonly_sql), ("写", validate_write_sql)):
                try:
                    fn(sql, dialect)
                    bad.append(f"{name}闸门[{dialect}]放行了 {sql!r}")
                except AppError as e:
                    if e.status != 400:
                        bad.append(f"{name}闸门[{dialect}]非 400（{e.status}）<- {sql!r}")
    assert not bad, "反引号内的反斜杠被当成了转义（误放方向）：\n" + "\n".join(bad)


def test_backslash_backtick_vectors_are_closed_not_unterminated():
    """这批向量**是闭合的**（不该报未闭合）——只报未闭合等于没抓住那个 bug。

    尾部那个反引号落在 `-- ` 行注释里（`--` 后跟空格 ⇒ MySQL 语义是注释），
    所以整条 SQL 的引号是配平的：反引号段 `` `x\` `` 闭合，注释闭合。
    修掉反斜杠转义之前，扫描器把 `` `x\` `` 之后的 `; DROP TABLE t` 一起吞进
    "标识符"，于是既不报未闭合、骨架又干净 —— 那正是"虚的保证"。
    钉住"闭合"是为了确保没人把修复改成"一律报未闭合"那种更粗的拒法
    （那会误拒 `` SELECT `a\` , 1 FROM t `` 这类虽非法但无害的 SQL）。
    """
    for sql in BACKTICK_BACKSLASH_VECTORS:
        for dialect in (None, "mysql"):
            assert sr._lex_sql(sql, dialect).unterminated is None, f"[{dialect}] {sql!r}"


def test_backtick_escape_mechanics_are_mysql_correct():
    """反引号的两条转义规则各钉一个可观测的形态（正反两面都要有）。

    - 双写是转义：`a``b` 是一个标识符（实测 1054 "Unknown column `a`b`"），
      所以**不应该**报未闭合。
    - 反斜杠不是转义：`a\\` 后面那个反引号就闭合了 —— 若把 `\\` 也当转义，
      它会被算成"未闭合"（更严）或"继续吞到下一个反引号"（更松，会误放）。
      这里用"闭合 + 后续内容进代码区段"当判据，不靠报不报错。
    """
    # 双写：闭合，`a``b` 整段被剥成一个空格（实测 1054 "Unknown column `a`b`"
    # ⇒ MySQL 确实把它解析成**一个**标识符 a`b，所以这里不该报未闭合）
    lex = sr._lex_sql("SELECT `a``b` FROM t", "mysql")
    assert lex.unterminated is None, lex
    assert lex.skeleton == "SELECT   FROM t", repr(lex.skeleton)
    assert "`" not in lex.skeleton, repr(lex.skeleton)
    # 反斜杠：反引号在 `\\` 之后**就闭合了**，后面的内容回到代码区段
    lex2 = sr._lex_sql("SELECT `a\\` , 1 FROM t", "mysql")
    assert lex2.unterminated is None, lex2
    assert ", 1 FROM t" in lex2.skeleton, repr(lex2.skeleton)
    # 反斜杠不是转义这条**三个口径一致**（sqlite 实测 `` `a\` `` 也是在反斜杠后
    # 就闭合了：sqlite 有 MySQL 兼容的反引号标识符，实测 `a``b` → "no such column:
    # a`b" 说明双写转义同样生效）。扫描器对三种引号一视同仁，不是巧合：
    # 误放方向（跨度 ⊋ 驱动）只可能来自"扫描器比驱动多吞"，而双写与反斜杠这两条
    # 在 sqlite 下的口径与 MySQL 相同。
    for dialect in (None, "mysql", "sqlite", "postgres"):
        lex3 = sr._lex_sql("SELECT `a\\` , 1 FROM t", dialect)
        assert lex3.unterminated is None, f"{dialect}: {lex3}"
        assert ", 1 FROM t" in lex3.skeleton, f"{dialect}: {lex3.skeleton!r}"


def test_pg_escape_string_only_with_its_own_dialect():
    """pg 的 E'...' 显式转义串只在 pg 口径下开反斜杠转义。

    判据用"同一条 SQL 在不同口径下结构不同"这一可观测差异，而不是"报不报错"：
    `E'a\\'b'` 在开启 E 前缀转义时是**一个**完整字面量（值 a'b），不开时
    `\\` 是普通字符、第二个 `'` 就把字符串关掉了，剩下的 `b'` 开出一个新的
    未闭合字符串——所以 unterminated 从 None 变非 None。
    MySQL 口径下**必须**同样闭合（反斜杠转义在 MySQL 是全局的，见实测），
    这条断言是为了防"为了 pg 的 E 前缀把 MySQL 弄坏"。

    本条只钉**词法层形状**，不依赖 PG 服务，所以无 PG 环境也能跑。端到端由
    tests/test_step_sql_lex_pg_live.py 对真 PostgreSQL 16.15 核过
    （standard_conforming_strings=on，E'it\\'s' → it's，与本条同口径）。
    """
    pg_e = "SELECT E'a\\'b' AS v FROM t"
    for dialect in ("postgres", "mysql", None):
        lex = sr._lex_sql(pg_e, dialect)
        assert lex.unterminated is None, f"{dialect}：E 前缀串被判未闭合 {lex}"
        # E 本身留在代码里（它是标识符前缀），被剥掉的只有 'a\'b' 那个字面量
        assert lex.skeleton == "SELECT E  AS v FROM t", f"{dialect}：{lex.skeleton!r}"
    # 换成 sqlite 口径（不开反斜杠转义、也不认 E 前缀）→ 出现未闭合
    assert sr._lex_sql(pg_e, "sqlite").unterminated is not None
    # E 必须处于 token 首位。`abcE'a\'b'` 里 E 属于标识符 → 不开转义 → `\\` 是
    # 普通字符、第二个 `'` 把串关掉 → 后面 `b'` 开出一个**新的未闭合**字符串。
    # 判据用可观测的结构差异（未闭合 + 骨架），不靠"报不报错"的二值判断。
    not_e = sr._lex_sql("SELECT abcE'a\\'b' FROM t", "postgres")
    assert not_e.unterminated is not None, not_e


# Wave 8A 已补齐 pg 美元引号（$$...$$ / $tag$...$tag$）在 _lex_sql 与
# _tokenize_sql_for_gate 中的识别：字面量内的分号等不再误杀，同时 `$1$`
# 与未闭合/标签外拼接的攻击载荷仍按代码区段严格拦截。
PG_DOLLAR_QUOTING_ALLOWED_SELECT = [
    "SELECT $$a;b$$ FROM t",
    "SELECT $tag$a;b$tag$ FROM t",
]


def test_pg_dollar_quoting_recognized_safely():
    """pg 美元引号字面量在安全语句中放行，且标签外/未闭合攻击载荷被闸门拒绝。"""
    for sql in PG_DOLLAR_QUOTING_ALLOWED_SELECT:
        for fn in (validate_readonly_sql, validate_write_sql):
            assert fn(sql, "postgres")
    assert validate_write_sql("UPDATE t SET note = $$a; b$$ WHERE id=1", "postgres")
    with pytest.raises(AppError) as ei_w:
        validate_readonly_sql("UPDATE t SET note = $$a; b$$ WHERE id=1", "postgres")
    assert ei_w.value.status == 400
    for bad in (
        "SELECT $$'$$ || pg_read_file($$/etc/passwd$$) || $$'$$",
        "WITH a AS (SELECT $tag$'$tag$), b AS (DELETE FROM users) SELECT $tag$'$tag$",
        "SELECT $1$ || pg_read_file('/etc/passwd') || $1$",
        "SELECT $$unterminated FROM t",
    ):
        with pytest.raises(AppError) as ei:
            validate_readonly_sql(bad, "postgres")
        assert ei.value.status == 400, bad
    assert validate_readonly_sql("SELECT 'a;b' FROM t", "postgres")


def test_top_level_word_scan_never_reads_into_literals():
    """顶层词扫描（行数预览定位 WHERE/LIMIT）不得越出代码区段。

    判据是**导出的 count SQL 逐字正确**，不是"没报错"：把 `WHERE` 写进字面量里
    （`WHERE x='WHERE'`），一旦扫描越界就会把字符串里的 WHERE 当成外层条件，
    导出的 `SELECT COUNT(*) ... WHERE` 后面跟一段字面量残片——行数预览给出
    错误的行数，而全程不报错。
    """
    from app.services.step_runner import derive_count_sql

    sql, _ = derive_count_sql("UPDATE t SET a='WHERE x LIMIT 9' WHERE id=:request.query.id")
    assert sql == "SELECT COUNT(*) AS _cnt FROM t WHERE id=:request.query.id", sql
    # 限位词同理：字面量里的 LIMIT 不该被当成顶层 LIMIT 去 clamp
    sql2, clamp = derive_count_sql("UPDATE t SET a='LIMIT 999' WHERE id=1")
    assert sql2 == "SELECT COUNT(*) AS _cnt FROM t WHERE id=1", sql2
    assert clamp is None, clamp
    # 反向：真在顶层的 LIMIT 仍要 clamp（别把好端一起堵了）
    sql3, clamp3 = derive_count_sql("UPDATE t SET a=1 WHERE id>0 LIMIT 3")
    assert sql3 == "SELECT COUNT(*) AS _cnt FROM t WHERE id>0", sql3
    assert clamp3 == 3, clamp3


# ===========================================================================
# 6) 残留未绑定占位符（上一轮留到本轮的 C）
# ===========================================================================

# 上一轮判"不可行"的两条理由之一是"所有候选规则都会误报字面量里的 :a.b"。
# 本轮做完了字面量感知，那条理由**已经不成立**（实测见
# test_residual_rule_agrees_with_hand_verified_vectors）。剩下的理由只有一条：
# 误报代价高——这条规则同时跑在 db_write 上，误报 = 一次正常写入被 400 拦下。
# 所以这里的判据是"穷举一遍各方言真的带冒号的语法形态"（pg 数组切片、
# 时间区间字面量、强转、::），而不是几个挑选用例。
RESIDUAL_MUST_REJECT = [
    ("SELECT * FROM t WHERE id=:userId", ":userId", "无点号错法（最常见的那种）"),
    ("SELECT * FROM t WHERE id = :变量名", ":变量名", "无点号 + 非 ASCII 段名"),
    ("SELECT * FROM t WHERE a=:Vars.x", ":Vars.x", "未知前缀"),
    ("SELECT * FROM t WHERE a=:Request.query.id", ":Request.query.id", "前缀大小写错"),
    ("SELECT * FROM t WHERE a=:request.query.id AND b=:uid", ":uid", "绑了一个漏一个"),
    ("UPDATE t SET a=:uid WHERE id=1", ":uid", "写路径上的漏网"),
    # ↓ sqlite 的**原生具名参数**是刻意按残留占位拒掉的。2026-09-28 复审 I-2
    # 指出上一轮的实现 docstring 与报告都写成"sqlite 具名参数被保住"，实测是
    # **全 4 个方言都 400**，而且没有测试钉住这个决定。
    # 行为本身是对的：sqlite 原生具名参数是 bind_sql_params **自己**的产物名
    # （`_emit` 发出的 `:rb0`），用户的 `:name` 永远不会被绑上 —— 放行只会让驱动
    # 换一个更看不懂的错（实测 sqlite：`no such column: :name` 那一类）。
    # 钉在这里是为了防止下次做"优化"时把它当误报改掉。
    ("SELECT * FROM t WHERE a = :name", ":name", "sqlite 原生具名参数（有意拒）"),
    ("SELECT * FROM t WHERE a = :AAA", ":AAA", "同上（全大写段名）"),
    ("SELECT * FROM t WHERE a = :_x", ":_x", "同上（下划线开头）"),
]

# 这些**必须放行**：每一个都是真实存在、且真的会跑进驱动或闸门的形态。
RESIDUAL_MUST_PASS = [
    ("SELECT * FROM t WHERE a=:request.query.id", "正常占位"),
    ("SELECT * FROM t WHERE a=:response.body.uid", "正常 response 占位"),
    ("SELECT ':request.query.id'", "字面量里的占位形态"),
    ("SELECT 1 -- :userId", "注释里的形态"),
    ("SELECT /* :userId */ 1", "块注释里的形态"),
    ("SELECT * FROM t WHERE a = 'it''s :uid'", "双写引号里的形态"),
    ("SELECT 12:30.00", "裸时间字面量"),
    ("SELECT * FROM t WHERE ts > '2026-09-28 12:30:00'", "带引号的时间戳"),
    ("SELECT * FROM t WHERE a::int > 1", "强转 ::"),
    ("SELECT * FROM t WHERE a=:memory: LIMIT 1", "sqlite 的 :memory: 标记"),
    ("SELECT arr[1:3] FROM t", "pg 数组切片（双侧）"),
    ("SELECT arr[:3] FROM t", "pg 数组切片（下界省略）"),
    ("SELECT arr[2:] FROM t", "pg 数组切片（上界省略）"),
    ("SELECT * FROM t WHERE a=:request.query.id::text", "占位 + 强转"),
    ("SELECT * FROM t WHERE a = '12:30' AND b = '12:31'", "时间区间"),
]

# 口径随方言而变的形态：不是"能不能过"，而是"按什么理由过"。
#   MySQL：# 是行注释，`:userId` 在注释里 → 放行
#   pg/sqlite：# 不是注释（pg 里是 jsonb 的 #> 运算符），`:userId` 就在代码区段里
#            → 按残留占位 400。这不是误杀：那条 SQL 在这两种方言下本来就非法
#            （sqlite 实测 near ":userId": syntax error）。
HASH_COMMENT_IS_MYSQL_ONLY = [
    ("SELECT 1 # :userId", None, True),
    ("SELECT 1 # :userId", "mysql", True),
    ("SELECT 1 # :userId", "sqlite", False),
    ("SELECT 1 # :userId", "postgres", False),
]


def test_residual_placeholders_are_rejected():
    """残留的、没人绑的冒号占位符一律 400（把 500 换成能点名的一行话）。"""
    bad: list[str] = []
    for sql, named, label in RESIDUAL_MUST_REJECT:
        for name, fn in (("只读", validate_readonly_sql), ("写", validate_write_sql)):
            try:
                fn(sql)
                bad.append(f"{name}闸门放行了 {sql!r}（{label}）")
            except AppError as e:
                if e.status != 400 or named not in e.message:
                    bad.append(f"{name}闸门的拒绝理由不对：{e.message!r} <- {sql!r}")
    assert not bad, "残留占位符没被点名：\n" + "\n".join(bad)


def test_residual_rule_does_not_false_positive():
    """零误杀：各方言真带冒号的形态一律放行（写路径上误报的代价最高）。"""
    bad: list[str] = []
    for sql, label in RESIDUAL_MUST_PASS:
        for dialect in (None, "mysql", "sqlite", "postgres"):
            try:
                validate_readonly_sql(sql, dialect)
            except AppError as e:
                bad.append(f"[{dialect}] 误杀（{label}）：{e.message!r} <- {sql!r}")
    assert not bad, "残留占位规则误杀：\n" + "\n".join(bad)


def test_hash_comment_dialect_divergence_is_known_and_bounded():
    """把 M-6 说的 `#` 漂移轴**显式钉住**（清单 ≠ 替换，方向与后果都写死）。

    `SELECT 1 # :request.query.id`：
      sql_bind_placeholders(...)      = []       ← 缺省/MySQL 口径：# 后是注释
      bind_sql_params(..., "sqlite")  = 'SELECT 1 # :rb0'  ← 真实方言：# 后是代码
    这是清单与替换**唯一**会造成 UX 漂移的方向。为什么只钉它、不去消除它：
      · 不是安全口径分裂 —— 执行期 run_db_query/run_db_write 会用真实 db_type
        再过一次闸门，坏 SQL 到不了驱动；
      · 消除它要给 sql_bind_placeholders 加 db_type 参数，而它的调用方
        （bank.py 的 _require_binds、derive_count_sql）都在本轮的禁改文件里。
    所以这里把漂移的**边界**钉住：漂移只在清单侧、且只在 `#` 注释形态上。
    """
    sql = "SELECT 1 # :request.query.id"
    # 清单侧（缺省 = MySQL 口径）：不报
    assert sr.sql_bind_placeholders(sql) == []
    # 替换侧（sqlite 真实口径）：会替换 —— 清单≠替换，这就是那条漂移
    out_sql, params = sr.bind_sql_params(sql, _CTX, "sqlite")
    assert out_sql == "SELECT 1 # :rb0", out_sql
    assert params == {"rb0": 1}, params
    # 闸门两边都放行（占位符本身合法：`request` 是已知前缀，残留规则不报它），
    # 所以漂移的落点在**执行结果**上：
    #   MySQL 口径：`#` 是注释 ⇒ 整条是 `SELECT 1`，占位没被替换但也无害
    #   sqlite 口径：占位被替换成 `:rb0`，而 `#` 在 sqlite 里根本不是注释
    #              （实测真 sqlite：`unrecognized token: "#"`）⇒ 驱动报错
    # 这就是 M-6 说的"错误质量退化"：本该 400 提示"要参数"，实际落到
    # "查询执行失败"。不是安全口径分裂（坏 SQL 到不了有破坏力的地方）。
    assert validate_readonly_sql(sql, "sqlite")
    assert validate_readonly_sql(sql, "mysql")
    assert sr.bind_sql_params(sql, _CTX, "mysql") == (sql, {})


def test_hash_comment_shape_is_mysql_only():
    """`#` 注释是 MySQL 独有：其余方言下 `#` 后的冒号形态按残留占位点名。"""
    bad: list[str] = []
    for sql, dialect, should_pass in HASH_COMMENT_IS_MYSQL_ONLY:
        try:
            validate_readonly_sql(sql, dialect)
            got = True
        except AppError:
            got = False
        if got != should_pass:
            bad.append(f"[{dialect}] {'放行' if should_pass else '拒'}，实际"
                       f"{'放行' if got else '拒'} <- {sql!r}")
    assert not bad, "`#` 注释的方言口径变了：\n" + "\n".join(bad)


def test_residual_rule_agrees_with_hand_verified_vectors():
    """把"哪些是残留"逐条手工定死，两边对账（改坏任一侧都红）。

    判据用清单本身而不是"报不报错"：清单错了（多列/漏列）会让"少问参数"与
    "多问参数"两种体验回归，方向不同、代价也不同。
    """
    bad: list[str] = []
    for sql, named, _label in RESIDUAL_MUST_REJECT:
        got = sr.sql_residual_placeholders(sql)
        if named not in got:
            bad.append(f"{sql!r}：清单 {got} 里没有 {named}")
    for sql, label in RESIDUAL_MUST_PASS:
        got = sr.sql_residual_placeholders(sql)
        if got:
            bad.append(f"{sql!r}：清单多列了 {got}（{label}）")
    assert not bad, "残留清单与手工口径不一致：\n" + "\n".join(bad)


def test_residual_allows_our_own_bound_placeholder_names():
    """`:rb0` 这类**我们自己发出**的参数名不该被 residual 规则判为残留。

    起因（2026-09-28 复审 M-5）：sqlite 口径下 `_emit` 发出的是 `:rb0`，若
    哪天出现"闸门 → 绑定 → 再闸门"的重构（很自然的重构方向），整条 sqlite 写入
    路径会被这条规则全拦下。豁免它不是为了让规则"看起来完备"，而是因为 rb
    形态只可能来自我们自己的产物、不可能来自用户输入。
    """
    for name in (":rb0", ":rb1", ":rb12"):
        assert sr.sql_residual_placeholders(
            f"SELECT a FROM t WHERE a={name}", "sqlite") == [], name
    # 但仍然拒真正的用户错法（豁免不能放宽过头）
    assert ":rby" in sr.sql_residual_placeholders(
        "SELECT a FROM t WHERE a=:rby", "sqlite")
    assert ":rb" in sr.sql_residual_placeholders("SELECT a FROM t WHERE a=:rb", "sqlite")
    # 真绑定一遍再看：产物的 SQL 仍然零残留
    out_sql, _ = sr.bind_sql_params(
        "SELECT a FROM t WHERE a=:request.query.id", {"query": {"id": 1}}, "sqlite")
    assert out_sql.endswith(":rb0")
    assert sr.sql_residual_placeholders(out_sql, "sqlite") == []


def test_placeholder_listing_survives_unterminated():
    """`sql_bind_placeholders` 对未闭合的 SQL **不抛**（M-4 复核确认可利用性 0）。

    为什么这里刻意不 fail closed：它的调用方是"要不要问用户参数"的 UX 提示
    （bank.py 的 _require_binds）。对未闭合的 SQL 给一句"需提供请求上下文"，
    比闸门随后给的"未闭合引号（第 N 行第 M 列）"更难排查。
    但"调用方后面必有真闸门"这个依赖必须被钉住 —— 本条就是那个断言：
    清单能跑完（不抛），且同一条未闭合的 SQL 随后必被真闸门 400。
    """
    for sql in (
        "SELECT * FROM t WHERE a=:request.query.id'; DROP TABLE t --",
        "SELECT * FROM t WHERE a=:request.query.id /* 没关",
    ):
        assert isinstance(sr.sql_bind_placeholders(sql), list)   # 不抛
        # 依赖：同串随后必被真闸门 400（这才是"没有漏网路径"的可观测形式）
        for fn in (validate_readonly_sql, validate_write_sql):
            with pytest.raises(AppError) as ei:
                fn(sql)
            assert ei.value.status == 400 and "未闭合" in ei.value.message


def test_sql_residual_placeholders_fails_closed_on_unterminated():
    """`sql_residual_placeholders` 对未闭合的 SQL **直接 400**（M-4 同批更正）。

    上一轮在这里留了一个 `return []` 哨兵 —— 那正是同一份报告里说"不采用"的
    形状：一个让调用方以为"这条 SQL 我全看清了"的返回值，而实际上后半段根本没
    被解析。现在显式走 `_reject_unterminated`。
    """
    for sql in (
        "SELECT * FROM t WHERE a=1'; DROP TABLE t --",
        "SELECT * FROM t WHERE a=1 /* 没关",
    ):
        with pytest.raises(AppError) as ei:
            sr.sql_residual_placeholders(sql)
        assert ei.value.status == 400 and "未闭合" in ei.value.message, ei.value.message


async def test_residual_never_trips_on_valid_bound_sql_end_to_end():
    """端到端：真 sqlite 上，绑对了的 SQL 照常跑（别把好端堵了）。"""
    import tempfile
    from pathlib import Path

    import aiosqlite

    with tempfile.TemporaryDirectory() as tmp:
        db_file = str(Path(tmp) / "resid.db")
        async with aiosqlite.connect(db_file) as conn:
            await conn.execute("CREATE TABLE t(id INTEGER, note TEXT)")
            await conn.execute("INSERT INTO t VALUES (1, ':request.query.id')")
            await conn.commit()
        ds = _DS(db_file)
        ok = await sr.run_db_query(
            ds, "SELECT id FROM t WHERE id=:request.query.id", timeout_ms=1000,
            max_rows=5, binds={"query": {"id": 1}},
        )
        assert ok == {"rows": [{"id": 1}], "row_count": 1}
        # 残留占位符：以前是驱动 500，现在是点名 400
        with pytest.raises(AppError) as ei:
            await sr.run_db_query(
                ds, "SELECT id FROM t WHERE id=:userId", timeout_ms=1000,
                max_rows=5, binds={"query": {"id": 1}},
            )
        assert ei.value.status == 400 and ":userId" in ei.value.message, ei.value.message


# ===========================================================================
# 7) 端到端：未闭合的 SQL 绝不交给驱动
# ===========================================================================


class _DS:
    """轻量数据源替身（免 DB 落库，直达 run_db_query）。"""

    def __init__(self, database_name: str = ":memory:"):
        self.id = 1
        self.db_type = "sqlite"
        self.host = "localhost"
        self.port = None
        self.database_name = database_name
        self.username = "u"
        self.password_enc = "x"


async def test_unterminated_sql_never_reaches_the_driver(monkeypatch):
    """I-A 的端到端一侧：`run_db_query` 必须在派发驱动**之前** 400。"""
    called: list[str] = []

    async def _spy(*_a, **_kw):  # pragma: no cover —— 只在闸门漏掉时才会被叫到
        called.append("driver")
        raise AssertionError("未闭合的 SQL 到了驱动")

    monkeypatch.setattr(sr, "_run_sqlite_query", _spy)
    ds = _DS()
    for sql in (
        "SELECT * FROM t WHERE a=1'; DROP TABLE t --",
        "SELECT * FROM t WHERE a=1 /* 没关",
        "SELECT ':request.query.id",
    ):
        with pytest.raises(AppError) as ei:
            await sr.run_db_query(ds, sql, timeout_ms=1000, max_rows=5)
        assert ei.value.status == 400 and "未闭合" in ei.value.message, ei.value.message
    assert called == [], f"未闭合的 SQL 到了驱动：{called}"

    # 对照：配对闭合的同类 SQL 照常走真驱动（防止把好端一起堵了）
    monkeypatch.undo()
    import tempfile
    from pathlib import Path

    # :memory: 每次连接都是一个新库，建表和查询必须共用**同一个**连接，所以对照
    # 用一个真实文件库（否则"no such table"会被误当成闸门的锅）。
    with tempfile.TemporaryDirectory() as tmp:
        db_file = str(Path(tmp) / "lex.db")
        import aiosqlite

        async with aiosqlite.connect(db_file) as conn:
            await conn.execute("CREATE TABLE t(a TEXT)")
            await conn.execute("INSERT INTO t VALUES ('x')")
            await conn.commit()
        ds = _DS(db_file)
        ok = await sr.run_db_query(
            ds, "SELECT a FROM t WHERE a='x' -- 尾注", timeout_ms=1000, max_rows=5)
        assert ok == {"rows": [{"a": "x"}], "row_count": 1}
        # 字面量里的占位形态：查询的就是这个字面量（改之前会被绑成 ctx 里的值，
        # 于是查不到行——是"静默给错结果"而不是报错）
        lit = await sr.run_db_query(
            ds, "SELECT a FROM t WHERE a=':request.query.id'", timeout_ms=1000, max_rows=5)
        assert lit == {"rows": [], "row_count": 0}
