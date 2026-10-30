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


def test_every_chinese_message_has_english():
    """每个带中文的构造点都必须给 `message_en`。

    这条是**棘轮**：新增一个漏译的错误文案，文件里任何测试都还是绿的 ——
    用户只有在英文界面撞上那个分支时才看得见。所以判据必须落在源码上。
    """
    missing: list[str] = []
    for f, line, call in _sites():
        msg = _message_arg(call)
        if not _has_cjk(msg):
            continue
        if _en_arg(call) is None:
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
    assert 'out["message_en"] = self.message_en' in errs, "to_dict（mock 500 出口）没带 message_en"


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

def _fields(node: ast.expr | None) -> set[str]:
    """表达式里所有 f-string 插值的源码文本集合（归一化后）。"""
    if node is None:
        return set()
    out: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.FormattedValue):
            out.add(_norm_field(ast.unparse(sub.value)))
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
    只对**两边都是 f-string** 的站点判：英文若是条件拼接（`... + (...) + ...`），
    它的动态部分由条件表达式决定，静态集合对不上，不能拿来当判据。

    「同名」不是字面相同：中英各用各自的对应体（`_syn_zh` / `_syn_en`、
    `_bomb.zh` / `_bomb.en`、枚举分隔符 `、` / `, `）是设计正确的，由
    `_norm_field` 归一到同一形状后再比；除此之外的差异仍然报错。
    """
    bad: list[str] = []
    for f, line, call in _sites():
        zh = _message_arg(call)
        en = _en_arg(call)
        if not isinstance(zh, ast.JoinedStr) or not isinstance(en, ast.JoinedStr):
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
