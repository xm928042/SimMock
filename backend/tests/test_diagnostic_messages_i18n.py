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


def _iter_calls() -> list[tuple[str, ast.Call]]:
    out: list[tuple[str, ast.Call]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in ("TemplateRenderError", "ValidateIssue"):
                    out.append((str(path.relative_to(ROOT)), node))
    return out


def _message_arg(call: ast.Call) -> ast.expr | None:
    """取「给人看的文案」表达式。

    - `TemplateRenderError(code, message, ...)`：第 2 个位置参数
    - `ValidateIssue(level=..., code=..., message=...)`：`message=` 关键字
    """
    if isinstance(call.func, ast.Name) and call.func.id == "TemplateRenderError":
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
        en = _static_text(_en_arg(call))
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
    src = (ROOT / "app/services/render_isolated.py").read_text(encoding="utf-8")
    assert '"err", e.code, str(e), getattr(e, "path", None),' in src, (
        "render_isolated 的 err 帧没有第 5 位 message_en —— 子进程里生成的英文会丢"
    )
    assert 'getattr(e, "message_en", "")' in src
    assert "message_en=msg[4] if len(msg) > 4 else \"\"" in src, (
        "父进程重建 TemplateRenderError 时没把 message_en 带回来"
    )


def test_http_shapes_carry_message_en():
    """HTTP 出口三处都要带（形状缺一处，那一个端点英文界面就掉中文）。"""
    src = (ROOT / "app/routers/template_tools.py").read_text(encoding="utf-8")
    assert 'out["message_en"] = _scrub_msg(e.message_en)' in src, (
        "_err_dict 没带 message_en（预览/try 出口），或英文没脱敏"
    )
    assert "message_en=e.message_en or None" in src, "validate 的 issue 没带 message_en"
    errs = (ROOT / "app/template/errors.py").read_text(encoding="utf-8")
    # ⚠️ `to_dict` 只有定义、**生产零调用方**（2026-10-30 审计实测）——
    #    它带不带英文不影响任何出口，拿它当「mock 500 已覆盖」是假保证。
    #    这里只钉它的形状；真正的出口断言在下面两条。
    assert 'out["message_en"] = self.message_en' in errs, "to_dict 的形状漂了（应带 message_en）"

    mock_src = (ROOT / "app/routers/mock.py").read_text(encoding="utf-8")
    assert "The render service is busy" in mock_src, (
        "mock 500 的 template_render_failed 体没带英文（英文界面看到中文通用文案）"
    )
    assert '_err_en = getattr(e, "en", "")' in mock_src, (
        "mock 500 的 invalid_asset_body 体没带英文（AssetError.en 没被用上）"
    )


# ---------------------------------------------------------------------------
# 「变量未定义」这一族：每个分类分支都真的产出英文（值级，不只是源码级）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "expr",
    [
        "${fak.foo}",                  # 通用兜底（用户截图那条）
        "${vars.interface.nope}",      # 命名空间里没有这个键
        "${vars.nosuch.x}",            # 自定义命名空间不存在
        "${vars.bank.x}",              # 旧命名空间（映射表 → interface）
        "${vars.project.x}",           # 旧命名空间（映射表 → global）
        "${faker.zip}",                # 平台主动禁掉的成员（原因表也有英文）
        "${request.json.missing}",     # 请求体形态分支
        "upstream.api[0].body.x",      # 上游快照缺失
    ],
)
def test_undefined_hint_is_bilingual(expr: str):
    """每个分支都要同时有中文与英文，且英文里没有汉字。

    ⚠️ 这条测的是**值**，不是源码：`undefined_hint` 的分支靠 (表达式, 上下文)
    回溯，静态守卫只能看到「这个调用点给了 message_en」。某个分支只写中文时
    源码守卫passes、运行期英文是空串 —— 英文界面就掉回中文。
    """
    from app.template.context import build_default_context
    from app.template.errors import undefined_hint

    hint = undefined_hint(expr, build_default_context())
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

def _raw_message_dicts() -> list[tuple[str, int, ast.Dict]]:
    """扫 `{"error"/"code": ..., "message": ...}` 形态的响应字典。"""
    out: list[tuple[str, int, ast.Dict]] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            keys = {
                k.value for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            if "message" in keys and ("error" in keys or "code" in keys):
                out.append((str(path.relative_to(ROOT)), node.lineno, node))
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
    for f, line, node in _raw_message_dicts():
        keys = {
            k.value for k in node.keys
            if isinstance(k, ast.Constant) and isinstance(k.value, str)
        }
        if "message_en" in keys or "message_key" in keys:
            continue
        msg = None
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == "message":
                msg = v
        if msg is None or not _has_cjk(msg):
            continue
        bad.append(f"{f}:{line}")
    assert not bad, (
        "手拼响应字典带中文 message 但没有 message_en/message_key：\n  "
        + "\n  ".join(bad)
    )


def test_raw_dict_scanner_self_check():
    """自证：扫描器要放过带英文的、放过纯英文文案，且抓得住漏译的那一个。"""
    def scan(src: str) -> bool:
        node = ast.parse(src, mode="eval").body
        assert isinstance(node, ast.Dict)
        keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
        if "message_en" in keys or "message_key" in keys:
            return False
        msg = next(v for k, v in zip(node.keys, node.values)
                   if isinstance(k, ast.Constant) and k.value == "message")
        return _has_cjk(msg)

    assert scan('{"error": "x", "message": f"中文 {n}"}') is True
    assert scan('{"error": "x", "message": f"中文 {n}", "message_en": "English"}') is False
    assert scan('{"error": "x", "message": "already english"}') is False
