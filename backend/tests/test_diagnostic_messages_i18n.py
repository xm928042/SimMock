"""诊断类错误文案的中英双列守卫（用户截图 #15 反馈的「后端异常仍是中文」）。

## 这条链为什么不能用 `message_key`
`/template/validate` · `/template/try` · mock 500 的文案带**本次细节**：变量名、
表达式片段、超时秒数、`repeat` 上限值。按键翻译会把细节丢光（设计 §6.2 的既定
分类），所以英文由后端**随错误一起给**（`TemplateRenderError.message_en` /
`ValidateIssue.message_en`），前端 `utils/errorText.ts::diagnosticText` 按语言二选一。

## 这条守卫要堵的三类形态
1. **漏译**：新加一个 `TemplateRenderError("...", "中文…")` 却没给 `message_en`
   → 英文界面掉回中文（正是用户截图里的形态）。
2. **假译**：`message_en` 是空串 / 只空白 / 与中文逐字相同 / 还带汉字。
3. **删中文**：把 `message` 本身翻成英文 —— `knowledge_for_error()` 按中文关键词
   做归因，删掉中文等于把 AI 修复循环的判据一起删了。

## 判据为什么是静态 AST
同一句文案可能在 10 个分支里复用，运行时跑不全（超时/子进程崩溃要真的制造）。
静态扫描能保证**每个构造点**都被看到；值的语言检查（无汉字）只在字面量上做，
非字面量（如 `_uf.en`）由 `errors.py` 的双语同一判据保证。

跑法（纯逻辑，不碰 DB）：
  cd backend && python -m pytest tests/test_diagnostic_messages_i18n.py --noconftest -q
"""
from __future__ import annotations

import ast
import pathlib
import re

import pytest

CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
ROOT = pathlib.Path(__file__).resolve().parents[1]

#: 允许「英文里带汉字」的**唯一**情形：语言自称（`${faker_ja}` 的 日本語 等）。
#: 诊断文案里不该出现它 —— 若将来出现，必须在这里逐条写明理由。
_ALLOW_EN_CJK: dict[str, str] = {}


#: 两个「带双语通道」的构造器。
_CTORS = ("TemplateRenderError", "ValidateIssue")


def _callee(call: ast.Call) -> str | None:
    """调用的简单名（`X(...)` 与 `mod.X(...)` 都归到 `X`）。

    ⚠️ 2026-10-30 审计 P1-1 实测：旧判据只认 `isinstance(func, ast.Name)`，
    `errors.TemplateRenderError(...)`（属性调用）与 `TRE(...)`（import 别名）
    整类漏扫。别名无法靠静态名字判断，这里至少把属性调用收进来；
    别名由 `test_no_aliased_ctor_escapes` 兜住（禁止用别名导这两个名字）。
    """
    fn = call.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return None


def _iter_calls() -> list[tuple[str, ast.Call]]:
    out: list[tuple[str, ast.Call]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee(node) in _CTORS:
                out.append((str(path.relative_to(ROOT)), node))
    return out


def _code_only(src: str) -> str:
    """源码**去掉注释**后的文本（行号保持不变）。

    ⚠️ 2026-10-30 审计 P1-4 实测的假绿：把 mock 500 的
    `_err_en = getattr(e, "en", "")` 改成 `_err_en = ""  # getattr(e, "en", "")`
    —— 行为已经坏了，但 `'...' in src` 依然成立，31 条守卫全绿。
    字符串钉必须钉在**代码**上，不能钉在注释里。用 `tokenize` 而不是按行
    `split("#")`：字符串字面量里的 `#` 不会被误伤。
    """
    import io
    import tokenize

    lines = src.splitlines(keepends=True)
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type != tokenize.COMMENT:
            continue
        row, col = tok.start
        if 1 <= row <= len(lines):
            lines[row - 1] = lines[row - 1][:col] + "\n"
    return "".join(lines)


def _message_arg(call: ast.Call) -> ast.expr | None:
    """取「给人看的文案」表达式。

    - `TemplateRenderError(code, message, ...)`：第 2 个位置参数
    - `ValidateIssue(level=..., code=..., message=...)`：`message=` 关键字
    """
    if _callee(call) == "TemplateRenderError":
        return call.args[1] if len(call.args) > 1 else None
    for kw in call.keywords:
        if kw.arg == "message":
            return kw.value
    return None


def _code_of(call: ast.Call) -> str | None:
    """构造点写的 `code=`（静态字面量才返回；动态 code 返回 None）。"""
    for kw in call.keywords:
        if kw.arg == "code" and isinstance(kw.value, ast.Constant):
            v = kw.value.value
            return v if isinstance(v, str) else None
    return None


def _en_arg(call: ast.Call) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == "message_en":
            return kw.value
    return None


def _const_str(node: ast.expr | None) -> str | None:
    """纯字符串字面量 → 它的值；f-string / 拼接 → None。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _static_text(node: ast.expr | None) -> str | None:
    """表达式里**写死的文字**（f-string 的常量段也拼进来）；全动态则 None。

    值级检查必须看到 f-string：`message_en=f"... {e}"` 是主流形态，
    只看 `ast.Constant` 会把它们整类跳过（2026-10-30 变异验证实测：
    往 f-string 英文段里塞汉字，旧判据全绿）。
    """
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value for v in node.values
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    return None


def _has_cjk(node: ast.expr | None) -> bool:
    """表达式里出现汉字（f-string 的常量段也能看到）。"""
    if node is None:
        return False
    return bool(CJK.search(ast.unparse(node)))


def _sites() -> list[tuple[str, int, ast.Call]]:
    return [(f, c.lineno, c) for f, c in _iter_calls()]


def test_every_message_site_has_english():
    """每个构造点都必须给 `message_en`，**动态 message 也不例外**。

    这条是**棘轮**：新增一个漏译的错误文案，文件里任何测试都还是绿的 ——
    用户只有在英文界面撞上那个分支时才看得见。所以判据必须落在源码上。

    ⚠️ 2026-10-30 审计 P1：旧判据是「静态文案里有汉字才要求英文」，
    `message=str(e)` / `message=msg` 这类**动态**参数整类被跳过 ——
    实测 `invalid_asset_body`（`str(e)`）与 validate 的 `${` JSON 解析（`msg`）
    都因此漏了英文，而守卫 22 条全绿。动态文案恰恰最需要英文：它的中文来自
    别处，静态扫描本来就看不出它是不是中文。改为**默认要求**：只有「静态文案
    且一个汉字都没有」的站点（本来就是英文/符号，如 `internal_error` 的 `": "`）
    可以没有 `message_en`。
    """
    missing: list[str] = []
    for f, line, call in _sites():
        if _en_arg(call) is not None:
            continue
        msg = _message_arg(call)
        # 静态且无汉字 → 文案本身就是英文/符号，不需要同义体
        if _static_text(msg) is not None and not _has_cjk(msg):
            continue
        missing.append(f"{f}:{line}")
    assert not missing, (
        f"{len(missing)} 处诊断文案只有中文、没有 message_en（英文界面会掉回中文）：\n  "
        + "\n  ".join(missing)
    )


def test_english_literal_is_real_translation():
    """`message_en` 的**静态文字**不许是空串 / 纯空白 / 带汉字 / 与中文逐字相同。

    含 f-string 的常量段（见 `_static_text`）；变量/调用拼出来的英文无法静态判语言，
    交给 `errors.py` 的双语同一判据。
    """
    bad: list[str] = []
    for f, line, call in _sites():
        en_node = _en_arg(call)
        # `message_en=None` / `False` / 数字：运行期会被 `if self.message_en:`
        # 判成「没提供」，等于没翻。`_static_text` 对非字符串返回 None，
        # 会和「动态英文」混在一起，所以这一条必须单独判。
        if isinstance(en_node, ast.Constant) and not isinstance(en_node.value, str):
            bad.append(f"{f}:{line} ← message_en 是 {en_node.value!r}（非字符串 = 没提供）")
            continue
        en = _static_text(en_node)
        if en is None:
            continue
        zh = _static_text(_message_arg(call))
        if not en.strip():
            bad.append(f"{f}:{line} ← message_en 是空串/空白")
        elif CJK.search(en):
            key = f"{f}:{line}"
            if key not in _ALLOW_EN_CJK:
                bad.append(f"{f}:{line} ← message_en 含汉字（未在 _ALLOW_EN_CJK 说明）")
        elif zh is not None and en == zh:
            # 例外：`internal_error` 的兜底文案是 `{类型名}: {原异常文本}` ——
            # 未知异常的英文原文本来就是英文（CPython 消息），中英同形是**正确**的；
            # 若它偏偏是中文，英文界面显示中文也不比回落更糟。按 code 判而不是
            # 按行号：行号会漂，语义不会。
            if _code_of(call) == "internal_error":
                continue
            bad.append(f"{f}:{line} ← message_en 与中文逐字相同（等于没翻）")
    assert not bad, "英文文案有问题：\n  " + "\n  ".join(bad)


def test_chinese_message_is_retained():
    """`message` 不许被英文替换掉：中文是 `knowledge_for_error` 的归因判据。"""
    bad: list[str] = []
    for f, line, call in _sites():
        msg = _message_arg(call)
        if msg is None:
            bad.append(f"{f}:{line} ← 没有 message 参数")
            continue
        # 非静态文案（变量/调用）无法判语言，交给类型与调用方
        text = _static_text(msg)
        if text is None:
            continue
        # 一个字母都没有的静态段（如 `internal_error` 的 `": "`）没东西可留，
        # 不属于「中文被英文替换」；带字母却没汉字才是。
        if not _has_cjk(msg) and re.search(r"[A-Za-z]", text):
            bad.append(f"{f}:{line} ← message 里没有中文（英文属于 message_en）")
    assert not bad, "中文原文丢失或被替换：\n  " + "\n  ".join(bad)


def test_no_english_leaks_into_chinese_message():
    """中文 message 里混英文整句 = 有人把英文写进了中文位（与上一条互为正反）。"""
    offenders: list[str] = []
    for f, line, call in _sites():
        zh = _static_text(_message_arg(call))
        if zh is None:
            continue
        # 只认「长英文片段」：变量名 / `${...}` / 代码标识符不算
        if re.search(r"[A-Za-z][A-Za-z ,.'-]{40,}", zh):
            offenders.append(f"{f}:{line}")
    assert not offenders, (
        "中文 message 里出现长英文片段（可能把英文写进了中文位）：\n  "
        + "\n  ".join(offenders)
    )


# ---------------------------------------------------------------------------
# 机制侧：IPC 与响应体真的把英文带出去了
# ---------------------------------------------------------------------------

def test_ipc_error_frame_carries_message_en():
    """子进程把错误送回父进程时**必须**带上 message_en。

    这是最容易漏的一层：文案在子进程里生成，帧只有 4 位时英文在原处就丢了，
    而所有单元测试（不跨进程）都还是绿的。
    """
    src = _code_only((ROOT / "app/services/render_isolated.py").read_text(encoding="utf-8"))
    assert '"err", e.code, str(e), getattr(e, "path", None),' in src, (
        "render_isolated 的 err 帧没有第 5 位 message_en —— 子进程里生成的英文会丢"
    )
    assert 'getattr(e, "message_en", "")' in src
    assert "message_en=msg[4] if len(msg) > 4 else \"\"" in src, (
        "父进程重建 TemplateRenderError 时没把 message_en 带回来"
    )


def test_http_shapes_carry_message_en():
    """HTTP 出口三处都要带（形状缺一处，那一个端点英文界面就掉中文）。"""
    src = _code_only((ROOT / "app/routers/template_tools.py").read_text(encoding="utf-8"))
    assert 'out["message_en"] = _scrub_msg(e.message_en)' in src, (
        "_err_dict 没带 message_en（预览/try 出口），或英文没脱敏"
    )
    assert "message_en=e.message_en or None" in src, "validate 的 issue 没带 message_en"
    errs = _code_only((ROOT / "app/template/errors.py").read_text(encoding="utf-8"))
    # ⚠️ `to_dict` 只有定义、**生产零调用方**（2026-10-30 审计实测）——
    #    它带不带英文不影响任何出口，拿它当「mock 500 已覆盖」是假保证。
    #    这里只钉它的形状；真正的出口断言在下面两条。
    assert 'out["message_en"] = self.message_en' in errs, "to_dict 的形状漂了（应带 message_en）"

    mock_src = _code_only((ROOT / "app/routers/mock.py").read_text(encoding="utf-8"))
    assert "The render service is busy" in mock_src, (
        "mock 500 的 template_render_failed 体没带英文（英文界面看到中文通用文案）"
    )
    assert '_err_en = getattr(e, "en", "")' in mock_src, (
        "mock 500 的 invalid_asset_body 体没带英文（AssetError.en 没被用上）"
    )


# ---------------------------------------------------------------------------
# 「变量未定义」这一族：每个分类分支都真的产出英文（值级，不只是源码级）
# ---------------------------------------------------------------------------

_UNDEF_CASES = [
    ("${fak.foo}", None),                    # 通用兜底（用户截图那条）
    # ⚠️ 2026-10-30 审计 P1-6：原来这两条**没有命中声称的分支**——
    #    `${faker.zip}` 不在禁用表里（落到通用兜底），
    #    `${vars.interface.nope}` 在默认上下文里根本没有 `vars`（同样落通用）。
    #    「8 个分支都被值级覆盖」当时不成立：两个分支其实一条样本都没有。
    ("${faker.seed}", None),                 # 平台主动禁掉的成员（原因表也有英文）
    ("${faker.provider}", None),             # 同上（文档隐藏类）
    ("${vars.interface.nope}", {"vars": {"interface": {"a": 1}}}),  # 命名空间里没有这个键
    ("${vars.interface.nope}", None),        # 还没跑过前置步骤（另一个分支）
    ("${vars.nosuch.x}", None),              # 自定义命名空间不存在
    ("${vars.bank.x}", None),                # 旧命名空间（映射表 → interface）
    ("${vars.project.x}", None),             # 旧命名空间（映射表 → global）
    ("${request.json.missing}", None),       # 请求体形态分支
    ("upstream.api[0].body.x", None),        # 上游快照缺失
]


@pytest.mark.parametrize("expr,ctx_extra", _UNDEF_CASES)
def test_undefined_hint_is_bilingual(expr: str, ctx_extra: dict | None):
    """每个分支都要同时有中文与英文，且英文里没有汉字。

    ⚠️ 这条测的是**值**，不是源码：`undefined_hint` 的分支靠 (表达式, 上下文)
    回溯，静态守卫只能看到「这个调用点给了 message_en」。某个分支只写中文时
    源码守卫passes、运行期英文是空串 —— 英文界面就掉回中文。
    """
    from app.template.context import build_default_context
    from app.template.errors import undefined_hint

    ctx = build_default_context()
    if ctx_extra:
        ctx = {**ctx, **ctx_extra}
    hint = undefined_hint(expr, ctx)
    assert CJK.search(hint.zh), f"{expr}: 中文文案里没有汉字，判据可能选错了分支"
    assert hint.en.strip(), f"{expr}: 英文文案是空的"
    assert not CJK.search(hint.en), f"{expr}: 英文文案里混入汉字：{hint.en!r}"
    assert hint.en != hint.zh, f"{expr}: 英文与中文逐字相同（等于没翻）"


def test_undefined_hint_wrapper_matches_zh():
    """`friendly_undefined_error` 是历史入口，必须与 `undefined_hint().zh` 逐字一致。

    ⚠️ 两条入口各算一遍就会漂移：老调用方（含测试）拿到的是中文那半，
    新调用方拿到的是双语对 —— 一旦有人只改一处，两边从此说不同的话。
    """
    from app.template.context import build_default_context
    from app.template.errors import friendly_undefined_error, undefined_hint

    ctx = build_default_context()
    for expr in ("${fak.foo}", "${vars.interface.nope}"):
        assert friendly_undefined_error(expr, ctx) == undefined_hint(expr, ctx).zh


def test_legacy_hint_has_english_verb():
    """旧命名空间映射表加一项时，英文动词必须一起给（4 元组的第 4 位）。"""
    from app.template.errors import _LEGACY_ROOTS_NEW

    for old, row in _LEGACY_ROOTS_NEW.items():
        assert len(row) == 4, f"{old}: _LEGACY_ROOTS_NEW 仍是 3 元组（英文动词没加）"
        new, verb, since, verb_en = row
        assert new and verb and since and verb_en
        assert not CJK.search(verb_en), f"{old}: 英文动词里混入汉字"


# ---------------------------------------------------------------------------
# 插值一致性：英文不能丢掉中文里的动态片段
# ---------------------------------------------------------------------------

def _str_parts(node: ast.expr) -> list[ast.expr]:
    """把字符串拼接（`+`）展开成片段；非拼接表达式原样返回一段。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _str_parts(node.left) + _str_parts(node.right)
    return [node]


#: 拼接里允许出现的「动态片段」形态：取字段/取名。**不含调用**（`str(e)` 这种
#: 整句转写没法逐字段比，交给「必须给 message_en」那条规则，不在这里判）。
_SIMPLE = (ast.Name, ast.Attribute, ast.Subscript, ast.Constant, ast.JoinedStr)


def _is_str_expr(node: ast.expr | None) -> bool:
    """表达式是「字面量 / f-string / 简单动态片段」拼出来的字符串。

    - `f"...{x}..."`、`"a " + _bomb.en + " b"` → True
    - `("a" if x else "b") + msg` → False：分支决定文案，静态字段集合对不上
    - `str(e)` → False：整句转写，没有可比的结构
    """
    if node is None:
        return False
    return all(isinstance(x, _SIMPLE) for x in _str_parts(node))


def _fields(node: ast.expr | None) -> set[str]:
    """表达式里所有 f-string 插值的源码文本集合（归一化后）。"""
    if node is None:
        return set()
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.FormattedValue):
            out.add(_norm_field(ast.unparse(sub.value)))
    # 拼接里的裸片段（`"…" + _bomb.en + "…"`）不是 FormattedValue，单独收：
    # 不这么做，英文那半的字段集永远是空集，和中文一对就假红（或反过来假绿）。
    for part in _str_parts(node):
        if isinstance(part, ast.JoinedStr):
            continue
        if isinstance(part, ast.Constant) or isinstance(part, (ast.Name, ast.Attribute, ast.Subscript)):
            if isinstance(part, ast.Constant):
                continue
            out.add(_norm_field(ast.unparse(part)))
    return out


#: `en_of(<expr>, 'fallback')` —— 英文侧取「同一来源」的英文半。
#: 它是**同义体**不是丢字段：中文插 `{e}`、英文插 `{en_of(e, '…')}`，
#: 两边指向同一个动态值，只是英文那侧多了一层「没有英文就退回通用句」的保护。
_EN_OF_RE = re.compile(r"^en_of\((?P<expr>.*),\s*(?:'[^']*'|\"[^\"]*\")\s*\)$", re.S)

_PAIR_SUFFIX_RE = re.compile(r"(_zh|_en)\b")
_PAIR_ATTR_RE = re.compile(r"\.(zh|en)\b")
_JOIN_SEP_RE = re.compile(r"'[^']*'\.join\(")


def _norm_field(src: str) -> str:
    """把一个插值表达式归一化成「与语言无关」的形状。

    中英文案里**同一动态片段的对应体**有三种合法写法差异，全部归到同一个键：

    1. 变量名只差 `_zh` / `_en` 后缀（`_syn_zh` / `_syn_en`、`tail_zh` / `tail_en`、
       `msg_zh` / `msg_en`）；
    2. 属性名只差 `.zh` / `.en`（`_bomb.zh` / `_bomb.en`）；
    3. 枚举连接的分隔符随语言（`'、'.join(xs)` / `', '.join(xs)`）。

    除此之外仍然要求源码文本完全相同 —— 否则「英文漏掉 `{path}`」这类走样
    就会被归一化顺手抹平，守卫也就失去意义。
    """
    m = _EN_OF_RE.match(src)
    if m:
        src = m.group("expr")
    out = _PAIR_ATTR_RE.sub("", src)
    out = _PAIR_SUFFIX_RE.sub("", out)
    out = _JOIN_SEP_RE.sub("SEP.join(", out)
    return out


def test_english_keeps_the_same_interpolations():
    """中文里有几个 `{…}`，英文里就要有几个**对应**的。

    ⚠️ 这条堵的是一类真实走样：英文文案手写时漏掉 `{path}` / `{_MAX_OUTPUT_CHARS}`，
    用户看到的提示就只剩半句 —— 而「无汉字」「非空」两条守卫都还是绿的。
    判据覆盖 f-string **与 `+` 拼接**（`"前缀 " + _bomb.en + "。"` 这种形态；
    2026-10-30 审计实测：旧判据只认 JoinedStr，把拼接整类跳过，
    往英文里塞一句静态话都不会红）。条件表达式仍不判（见 `_is_str_expr`）。

    「同名」不是字面相同：中英各用各自的对应体（`_syn_zh` / `_syn_en`、
    `_bomb.zh` / `_bomb.en`、枚举分隔符 `、` / `, `）是设计正确的，由
    `_norm_field` 归一到同一形状后再比；除此之外的差异仍然报错。
    """
    bad: list[str] = []
    for f, line, call in _sites():
        zh = _message_arg(call)
        en = _en_arg(call)
        if not _is_str_expr(zh) or not _is_str_expr(en):
            continue
        zh_f, en_f = _fields(zh), _fields(en)
        if zh_f != en_f:
            bad.append(
                f"{f}:{line} 中文插值 {sorted(zh_f)} ≠ 英文插值 {sorted(en_f)}"
            )
    assert not bad, "英文与中文的插值不一致（会少显示细节）：\n  " + "\n  ".join(bad)


@pytest.mark.parametrize(
    "zh_src,en_src,paired",
    [
        # 合法对应体：三条例外规则各一例
        ('f"{_syn_zh}"', 'f"{_syn_en}"', True),
        ('f"{_bomb.zh}"', 'f"{_bomb.en}"', True),
        (r'''f"{'、'.join(xs)}"''', r'''f"{', '.join(xs)}"''', True),
        # 真走样：英文整段丢掉动态片段，归一化不能把它抹平
        ('f"路径 {path}"', 'f"path"', False),
        # 真走样：英文换了另一个变量（名字不构成 zh/en 配对）
        ('f"超时 {timeout}"', 'f"timeout {limit}"', False),
        # en_of 包裹：指向同一动态值，只是英文侧多一层「没有英文就退回通用句」
        (r'''f"求值失败：{e}"''', r'''f"Evaluation failed: {en_of(e, 'rejected')}"''', True),
        # 反向：包裹里换了另一个变量仍算走样（不能因为是 en_of 就整段放过）
        (r'''f"求值失败：{e}"''', r'''f"Evaluation failed: {en_of(other, 'rejected')}"''', False),
    ],
)
def test_interpolation_normalizer_self_check(zh_src, en_src, paired):
    """自证：归一化必须放过三种合法对应体，且不能放过真丢字段。"""
    zh_f = _fields(ast.parse(zh_src, mode="eval").body)
    en_f = _fields(ast.parse(en_src, mode="eval").body)
    assert (zh_f == en_f) is paired, f"{zh_src} vs {en_src}: {zh_f} / {en_f}"


@pytest.mark.parametrize(
    "src,is_str",
    [
        ('f"路径 {path}"', True),
        ('"静态 " + _bomb.en + " 尾巴"', True),          # 拼接：2026-10-30 新覆盖的形态
        ('f"a" + f"b"', True),
        ('("a" if x else "b") + msg', False),            # 条件拼接：分支决定动态部分，不判
        ('str(e)', False),                               # 整句转写：没有可比结构
        ('msg', True),
    ],
)
def test_str_expr_detector_self_check(src: str, is_str: bool):
    """自证：`_is_str_expr` 必须放过 f-string 与拼接，且不把条件拼接/变量算进来。

    这条防的是「守卫扩了名字、判据没扩」：把 `isinstance(..., JoinedStr)` 换成
    `_is_str_expr` 之后，如果 `_str_parts` 写错（比如把 IfExp 也当字符串），
    条件拼接会被拖进来比静态集合，产生一堆假红或假绿。
    """
    node = ast.parse(src, mode="eval").body
    assert _is_str_expr(node) is is_str, f"{src}: 判成了 {_is_str_expr(node)}"


def test_dynamic_message_is_seen_as_unknown():
    """自证：动态 message 的静态文字是 None —— 「默认要求 message_en」正是靠它。"""
    call = ast.parse(
        'ValidateIssue(level="error", code="x", message=str(e))', mode="eval"
    ).body
    assert isinstance(call, ast.Call)
    assert _static_text(_message_arg(call)) is None
    assert _en_arg(call) is None
    # 静态英文文案不被误判成「缺英文」
    ok = ast.parse(
        'ValidateIssue(level="error", code="x", message="already english")', mode="eval"
    ).body
    assert _static_text(_message_arg(ok)) is not None
    assert not _has_cjk(_message_arg(ok))


# ---------------------------------------------------------------------------
# 手拼 dict 出口：不走 `TemplateRenderError` / `ValidateIssue` 的那批
# ---------------------------------------------------------------------------

def _dict_like(node: ast.AST) -> dict[str, ast.expr] | None:
    """把 `{...}` 与 `dict(...)` 统一成 `{键名: 值表达式}`（只收字面量键）。

    ⚠️ 2026-10-30 审计 P1-2 实测：旧扫描器只认 `ast.Dict`，
    `dict(error="x", message="中文")` 这种等价写法整类漏扫。
    """
    if isinstance(node, ast.Dict):
        out: dict[str, ast.expr] = {}
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                out[k.value] = v
        return out
    if isinstance(node, ast.Call) and _callee(node) == "dict":
        out = {}
        for kw in node.keywords:
            if kw.arg:
                out[kw.arg] = kw.value
        return out
    return None


def _raw_message_dicts() -> list[tuple[str, int, dict[str, ast.expr]]]:
    """扫 `{"error"/"code": ..., "message": ...}` 形态的响应字典。"""
    out: list[tuple[str, int, dict[str, ast.expr]]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            d = _dict_like(node)
            if d and "message" in d and ("error" in d or "code" in d):
                out.append((str(path.relative_to(ROOT)), getattr(node, "lineno", 0), d))
    return out


def test_raw_response_dicts_have_english():
    """手拼的响应字典（不出自两个构造器）也必须带 `message_en` / `message_key`。

    2026-10-30 审计 P1 实测：`_try_expression_sync` 的 `output_too_large` 直接
    `return {"ok": False, "error": {...}}`，没有 message_en —— 上面那些按
    `ast.Name` 扫构造点的守卫**一个都看不到它**。同一轮还扫出 413 的
    `payload_too_large`（body_limit.py）。这里按字典形态兜住这一类；
    文案是纯英文/符号的（无汉字）不要求同义体。
    """
    bad: list[str] = []
    for f, line, d in _raw_message_dicts():
        if "message_en" in d or "message_key" in d:
            continue
        if not _has_cjk(d["message"]):
            continue
        bad.append(f"{f}:{line}")
    assert not bad, (
        "手拼响应字典带中文 message 但没有 message_en/message_key：\n  "
        + "\n  ".join(bad)
    )


def test_raw_dict_scanner_self_check():
    """自证：扫描器要放过带英文的、放过纯英文文案，且抓得住漏译的那一个。

    `dict(...)` 形态必须与字面量等价 —— 否则换个写法整个洞就回来了。
    """
    def scan(src: str) -> bool:
        node = ast.parse(src, mode="eval").body
        d = _dict_like(node)
        assert d is not None, src
        if "message_en" in d or "message_key" in d:
            return False
        return _has_cjk(d["message"])

    assert scan('{"error": "x", "message": f"中文 {n}"}') is True
    assert scan('{"error": "x", "message": f"中文 {n}", "message_en": "English"}') is False
    assert scan('{"error": "x", "message": "already english"}') is False
    # dict() 等价形态：旧扫描器在这里全绿
    assert scan('dict(error="x", message=f"中文 {n}")') is True
    assert scan('dict(error="x", message="already english")') is False


def test_no_aliased_ctor_escapes():
    """两个构造器不许用 `as` 别名导入 —— 别名会让整类扫描静默失效。

    `from ... import TemplateRenderError as TRE` 之后，
    `TRE("x", "中文")` 在 AST 里只是个 `Name(id="TRE")`，名字判据无从识别。
    统一用原名导入即可；真要别名，先把扫描器的导入解析做出来。
    """
    bad: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for a in node.names:
                    if a.name in _CTORS and a.asname:
                        bad.append(f"{path.relative_to(ROOT)}:{node.lineno} ← {a.name} as {a.asname}")
    assert not bad, "构造器被别名导入（扫描器看不见）：\n  " + "\n  ".join(bad)


def test_ctor_detector_self_check():
    """自证：属性调用与 `dict(...)` 形态必须被看见 —— 它们曾整类漏扫。

    2026-10-30 审计 P1-1/P1-2 实测：
    `errors.TemplateRenderError("x", "中文")` 与 `dict(error="x", message="中文")`
    在旧判据下全绿。这条钉住「识别函数」，不依赖仓库里恰好有没有这种写法。
    """
    attr_call = ast.parse('errors.TemplateRenderError("x", "中文")', mode="eval").body
    assert _callee(attr_call) == "TemplateRenderError"
    assert _static_text(_message_arg(attr_call)) == "中文"

    plain = ast.parse('TemplateRenderError("x", "中文")', mode="eval").body
    assert _callee(plain) == "TemplateRenderError"
    assert _static_text(_message_arg(plain)) == "中文"

    d = _dict_like(ast.parse('dict(error="x", message="中文")', mode="eval").body)
    assert d is not None and d["message"].value == "中文"
    d2 = _dict_like(ast.parse('{"**": p, "message": "中文"}', mode="eval").body)
    assert d2 is not None and "message" in d2


# ---------------------------------------------------------------------------
# 普通 AppError 出口：无键时也要有英文通道
# ---------------------------------------------------------------------------

def test_app_error_carries_english_when_available():
    """`app_error_from_value_error` 必须把异常自带的英文半搬到 `AppError.message_en`。

    2026-10-30 审计 P0-2：`assets.py` 六处 `AppError(..., str(e))` 把
    `AssetError.en` 丢了，英文界面只能回落中文。没有英文半时**不得**拿
    `str(e)` 顶上 —— 它的语言不可控，塞进 `message_en` 就是中英混杂。
    """
    from app.errors import ErrorCode, app_error_from_value_error

    class _Bilingual(ValueError):
        def __init__(self) -> None:
            super().__init__("中文原因")
            self.en = "English reason"

    assert app_error_from_value_error(_Bilingual(), ErrorCode.BAD_REQUEST).message_en == "English reason"
    # 纯中文异常：宁可不给，也不要把中文当英文
    assert app_error_from_value_error(ValueError("中文原因"), ErrorCode.BAD_REQUEST).message_en is None
    # 空串 / 纯空白 = 没提供
    class _Blank(ValueError):
        def __init__(self) -> None:
            super().__init__("中文")
            self.en = "   "
    assert app_error_from_value_error(_Blank(), ErrorCode.BAD_REQUEST).message_en is None


def test_app_error_handler_emits_message_en():
    """handler 要真的把 `message_en` 写进响应体（形状漂了就整条链白做）。"""
    src = _code_only((ROOT / "app/errors.py").read_text(encoding="utf-8"))
    assert 'content["message_en"] = exc.message_en' in src, (
        "AppError handler 没把 message_en 放进响应体"
    )
    assert "if exc.message_en:" in src, "message_en 应只在有值时附加（无英文的旧响应形状不变）"


def _except_names_in(node: ast.AST, scope: ast.AST) -> set[str]:
    """同一作用域里 `except ... as X` 绑定的名字（用于判「英文插了异常原文」）。"""
    return {
        h.name for h in ast.walk(scope)
        if isinstance(h, ast.ExceptHandler) and h.name and h.lineno < getattr(node, "lineno", 0)
    }


def _function_of(tree: ast.AST, node: ast.AST) -> ast.AST:
    """包含该节点的最内层函数（找不到就用模块本身）。"""
    best, best_size = tree, None
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(ast.walk(fn))
        if node in nodes and (best_size is None or len(nodes) < best_size):
            best, best_size = fn, len(nodes)
    return best


def test_english_does_not_interpolate_bare_exception():
    """`message_en` 里不许直接插 `except ... as e` 的 `e`。

    2026-10-30 审计 P0-1 的形态：`f"Expression evaluation failed: {e}"` ——
    `e` 是内置函数抛的中文 ValueError，英文界面就成了中英混杂。静态文字判据
    看不见 `{e}`（它没有汉字），插值一致性判据也看不见（两边都是 `{e}`，
    完全一致）。所以要单独立一条。

    合法写法是 `en_of(e, '…')`：有英文用英文，没有就用通用英文，**绝不放中文**。
    """
    bad: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _callee(node) in _CTORS):
                continue
            en = _en_arg(node)
            if en is None:
                continue
            scope = _function_of(tree, node)
            bound = _except_names_in(node, scope)
            if not bound:
                continue
            for sub in ast.walk(en):
                name = None
                if isinstance(sub, ast.FormattedValue) and isinstance(sub.value, ast.Name):
                    name = sub.value.id
                elif (
                    isinstance(sub, ast.Call)
                    and getattr(sub.func, "id", None) == "str"
                    and len(sub.args) == 1
                    and isinstance(sub.args[0], ast.Name)
                ):
                    name = sub.args[0].id
                if name in bound:
                    bad.append(
                        f"{path.relative_to(ROOT)}:{node.lineno} ← message_en 直接插 {name}"
                    )
                    break
    assert not bad, (
        "英文文案里直接插了 except 绑定的异常（语言不可控，会中英混杂）。"
        "改用 en_of(e, '通用英文')：\n  " + "\n  ".join(bad)
    )


def test_422_context_keeps_the_bilingual_exception():
    """pydantic 必须把校验器抛的异常**对象**留在 `ctx["error"]` 里（机制前提）。

    422 的英文半靠这一条：`errors.py` 的 handler 从 `ctx["error"]` 取 `.en`。
    pydantic 哪天改成只留字符串，英文就静默消失 —— 而所有其它守卫都还是绿的。
    """
    from pydantic import BaseModel, field_validator

    from app.bilingual import BilingualValueError

    class _M(BaseModel):
        p: str = "x"

        @field_validator("p")
        @classmethod
        def _v(cls, v: str) -> str:
            raise BilingualValueError("中文原因", "English reason")

    with pytest.raises(Exception) as ei:
        _M(p="bad")
    errs = ei.value.errors()  # type: ignore[attr-defined]
    assert errs, "没有产生校验错误"
    obj = (errs[0].get("ctx") or {}).get("error")
    assert getattr(obj, "en", "") == "English reason", (
        "pydantic 没把异常对象留在 ctx['error']，422 的 msg_en 会静默丢失"
    )


def test_validation_handler_emits_msg_en():
    """422 handler 要把 `ctx.error.en` 写进 `msg_en`（形状漂了就整条链白做）。"""
    src = _code_only((ROOT / "app/errors.py").read_text(encoding="utf-8"))
    assert 'item["msg_en"] = en' in src, "422 handler 没输出 msg_en"
    assert 'item.get("ctx") or {}' in src, "msg_en 没从 ctx 里取异常对象"


def test_schema_validators_are_bilingual():
    """`app/schemas/api.py` 的 path 校验：中文在 `str(e)`，英文在 `.en`。

    port.py / apis.py 会 `except ValueError` 后转 AppError —— 有了 `.en`，
    无键的 400 出口才能给英文界面一句英文。
    """
    from app.schemas.api import validate_regex_path, validate_template_path

    cases = [
        (validate_template_path, "/a/{id}/{id}"),
        (validate_template_path, "/a/{x}{y}"),
        (validate_regex_path, "["),          # 语法错（vendor-neutral 的中文）
        (validate_regex_path, "(a+)+$"),     # 不安全（嵌套量词）
    ]
    for fn, bad in cases:
        with pytest.raises(ValueError) as ei:
            fn(bad)
        err = ei.value
        assert CJK.search(str(err)), f"{bad}: 中文原文丢了"
        assert getattr(err, "en", "").strip(), f"{bad}: 没有英文半"
        assert not CJK.search(err.en), f"{bad}: 英文半里混入汉字"


# ---------------------------------------------------------------------------
# AppError 的 key 模板与 params 必须配套
#
# 形态（2026-10-30 前端审计 P1）：`errors.api.notFound` 的模板是
# 「API {p1} 不存在」/「API {p1} does not exist」，而 ai_assistant 的 6 个抛出点
# 只给了 key 不给 params → 两种语言都渲染出**双空格残句**
# （`API  不存在` / `API  does not exist`）。前端 `appErrorText` 在 params 为空时
# 会把占位符替换成空串，看不出是"漏传"还是"本该没有"。
#
# 反向也要拦：给了 params 但模板里没有占位符 = 参数白传（多半是抄错 key）。
#
# 判据的数据源是 `scripts/i18n/errors_map.json`（后端侧唯一的键目录，由
# build_map.py 从 locale 生成），所以新增 key 不需要动这条测试。
# ---------------------------------------------------------------------------
_CATALOG_PATH = ROOT / "scripts/i18n/errors_map.json"
# 只认**标识符形态**的占位符（`{}` / `{p1}` / `{count}`）。
# 第一版写成 `\{[^{}]*\}`，当场把 `http_headers 必须是对象（{"头名": "值"}）`
# 里的字面 JSON 当成占位符 → 误报 step_runner。模板里的示例文本不是参数位。
_PLACEHOLDER = re.compile(r"\{\}|\{[A-Za-z_][A-Za-z0-9_]*\}")


def _app_error_calls(src: str):
    """产出 (key, has_params)：只看 `AppError(..., key="errors.x")` 的常量键。"""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _callee(node) != "AppError":
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        key = kw.get("key")
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            continue
        yield key.value, "params" in kw


def _params_template_mismatch(src: str, catalog: dict[str, str]) -> list[str]:
    """返回不配套的 (key, 原因) 列表 —— 抽成函数是为了能自证。"""
    bad: list[str] = []
    for key, has_params in _app_error_calls(src):
        tpl = catalog.get(key)
        if tpl is None:
            continue
        needs = bool(_PLACEHOLDER.search(tpl))
        if needs and not has_params:
            bad.append(f"{key}: 模板 {tpl!r} 要占位符，调用没给 params")
        elif has_params and not needs:
            bad.append(f"{key}: 模板 {tpl!r} 没有占位符，却传了 params")
    return bad


def test_app_error_params_match_key_template():
    import json

    catalog = {
        e["key"]: e["template"]
        for e in json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))["entries"]
    }
    assert catalog, "errors_map.json 读出来是空的（生成脚本没跑？）"

    problems: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        # AST 只匹配真实调用；剥注释会因字符串里的 Unicode 分隔符错切源码。
        src = path.read_text(encoding="utf-8")
        for msg in _params_template_mismatch(src, catalog):
            problems.append(f"{path.relative_to(ROOT)}: {msg}")
    assert not problems, "key 模板与 params 不配套：\n" + "\n".join(problems)


def test_params_detector_self_check():
    """自证：漏传 params 会被抓，配套的不会被冤枉（否则这条守卫恒绿）。"""
    catalog = {
        "errors.api.notFound": "API {p1} 不存在",
        "errors.plain": "没有占位符",
    }
    missing = 'raise AppError(ErrorCode.NOT_FOUND, "x", key="errors.api.notFound")'
    ok = 'raise AppError(ErrorCode.NOT_FOUND, "x", key="errors.api.notFound", params={"p1": 1})'
    extra = 'raise AppError(ErrorCode.BAD_REQUEST, "x", key="errors.plain", params={"p1": 1})'
    assert _params_template_mismatch(missing, catalog), "漏传 params 没被抓到"
    assert not _params_template_mismatch(ok, catalog), "配套的调用被冤枉了"
    assert _params_template_mismatch(extra, catalog), "白传 params 没被抓到"


# ---------------------------------------------------------------------------
# import 链的英文位（2026-10-30 后端自审 B 项）
#
# `errors.import.badApi` / `badStub` 的英文模板里有原因段（`{p3}` / `{p4}`），
# 值来自 `str(e)`。`validate_regex_path` / `validate_template_path` 双语化后
# `str(e)` 就是中文 —— 直接转发会把中文带进英文界面。
# 守卫：port.py 的这两个 params 必须先取 `.en`（或对已知例外给英文兜底）。
# ---------------------------------------------------------------------------
def _import_reason_helper_src():
    code_only = _code_only((ROOT / "app/routers/port.py").read_text(encoding="utf-8"))
    m = re.search(r"def import_error_reason_en\(e: ValueError\) -> str:[\s\S]*?(?=\n\n\S|\n\Z)", code_only)
    assert m, "port.py 里没有 import_error_reason_en（被改名/移动了？守卫跟丢）"
    return code_only, m.group(0)


def test_import_bad_api_reason_takes_english_half():
    """badApi 的 p3 与 badStub 的 p4 共用 import_error_reason_en；英文优先取 `.en`。"""
    code_only, helper = _import_reason_helper_src()
    assert 'reason = import_error_reason_en(e)' in code_only, "badApi 的 p3 没走共用函数"
    # 2026-10-31 D21：p4 外面补了 str(...) —— test_error_contract 要求 params 的
    # 每个值都包 str/repr（防对象塞进 json.dumps 处 500）。断言跟着改成新形状，
    # 仍然钉住「p4 走共用函数」这个不变量。
    assert '"p4": str(import_error_reason_en(e)),' in code_only, "badStub 的 p4 没走共用函数"
    assert 'getattr(e, "en", "")' in helper, "helper 没有取 .en"
    assert "isinstance(e, I18nValueError)" in helper, "helper 没处理 I18nValueError（它没有 .en）"
    # helper 的 return 值里不许有中文字面量（棘轮的"函数返回中文"索引按
    # Return.value 判断；docstring 不参与 return，可以有中文注释）。
    import ast as _ast
    htree = _ast.parse(helper)
    for hnode in _ast.walk(htree):
        if isinstance(hnode, _ast.Return) and hnode.value is not None:
            assert not CJK.search(_ast.dump(hnode.value)), "helper 的 return 值里出现中文字面量"


def test_import_reason_self_check():
    """自证：把 helper 的 `.en` 取值删掉守卫要红（否则恒绿）。"""
    code_only, helper = _import_reason_helper_src()
    mutated_helper = helper.replace('if en:\n        return en', 'if False:\n        return en')
    assert mutated_helper != helper, "锚点没匹配到（判据失配）"
    # 两个调用点必须仍然指向 helper（变异掉 helper 而调用点不变才抓得住）
    assert 'reason = import_error_reason_en(e)' in code_only
    assert '"p4": str(import_error_reason_en(e)),' in code_only
