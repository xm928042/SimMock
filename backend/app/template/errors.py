"""模板引擎专用异常。

TemplateRenderError 是所有渲染期错误的基类，承载：
- code：错误代码（template_syntax_error / undefined_variable / function_error 等）
- message：用户可读消息
- path：错误发生位置（在 JSON 模板里是 JSON Pointer 风格）
"""

from __future__ import annotations

import inspect
import json
import re
from dataclasses import dataclass
from typing import Any

# Public compatibility re-export: existing modules import this from app.template.errors.
from app.bilingual import en_of as en_of

# ---------------------------------------------------------------------------
# "变量未定义" 的中文文案
# ---------------------------------------------------------------------------
# 背景：响应模板写 ${vars.global.latest_user_id}，
# 实时预览直接甩出 CPython 原文 "'dict object' has no attribute 'global'"。
# 根因有两层：
#   1) 命名空间没保证 global 存在（见 context.build_default_context）
#   2) 文案直接插值 jinja2 的 e.message —— 那是引擎从 AttributeError
#      抄来的英文原文，违反"文案 vendor-neutral"的规矩。
#
# 判据说明（重要，勿改成字符串猜测）：
#   实测 jinja2 抛的 UndefinedError 在"命名空间缺失"与"键缺失"两种情况下
#   **完全无法区分**——类型、mro、属性、__cause__ 全都一致，差别只藏在
#   message 那句英文原文里。所以这里不碰 e.message，改为拿 (表达式, 上下文)
#   自己把变量链走一遍，用结构化结果判断缺的是哪一层。
#
# 沙箱与本模块的"取不到"必须保持同义：下划线开头的属性沙箱本来就禁，
# 走到那里会抛 SecurityError 而不会落到 undefined_variable 分支，故跳过
# 整条链、退回通用文案，避免把"安全拦截"误报成"变量没定义"。

# 受支持的 vars 子命名空间。**interface 与 global 是两个层级，不是新旧关系**：
#   interface —— 当前接口的变量（该接口的持久值 + 本次请求期捕获，本次优先）
#   global    —— 项目级变量（数据银行落库，跨接口共享）
# ⚠️ 这里列的是「保证存在」的集合，不是「只允许这些」：context.build_default_context
#    会原样保留调用方塞进来的其它子字典（自定义命名空间），所以将来加第三种层级
#    只需在此加一项 + context 的保证集合加一项，别处不用动。
# 原 bank 改名 interface——三处必须同步（`context.build_default_context`
#    的保证集合、`routers/mock.py` 的 vars_ctx 键、本集合），漏一处的后果不对称：
#    本集合漏改 → `${vars.interface.x}` 未定义时被当"拼写错误"归因（丢掉"空桶 =
#    还没值、要去试一试"这条正解，把人指向错方向）。
_VARS_ROOTS = ("interface", "global")
# 已删除 / 已改名的旧命名空间 → (新写法, 措辞, 起始日期)。
# 它们不再是受支持的 root（取不到值），但**仍然要认出它们**：只说"没有名为 x 的
# 变量"会让人去查捕获规则，而真正的问题是命名空间写错了 —— 那是拿一个错方向去排查。
#
# ⚠️ 必须是一张**表**，不许在文案里写死：`friendly_undefined_error` 里
#    「命名空间整体缺失」与「链中断」两支曾**各自**硬编码一份 `project → global`，
#    只把新名字加进 _LEGACY_ROOTS 而不建表，就会把 bank 指错成 global
#    （用户被告知一个**错的**改写方向，比不给方向更坏）。两支现在共用
#    `_legacy_root_hint`，取值只此一处。
# ⚠️ 措辞也要逐条给：bank 是**改名**（接口级还在，只是换了个名字），
#    project 是**删除**（那一层没了，合并进 global）。混用会让用户以为层级变了。
# 收口后，**新加的旧名只有这一处要改**：两条分类分支都从这里取值。
_LEGACY_ROOTS_NEW: dict[str, tuple[str, str, str, str]] = {
    # (新写法, 中文措辞, 起始日期, 英文措辞)
    "bank": ("interface", "已改名为", "2026-10-14", "renamed to"),
    "project": ("global", "已删除，统一为", "2026-10-13", "removed and merged into"),
}
_LEGACY_ROOTS = tuple(_LEGACY_ROOTS_NEW)

# 「命名空间普查」：某个命名空间在**变量表里是否至少有一行**。
#
# 为什么需要它：预览（`routers/template_tools._build_ctx_with_vars`）只按**模板
# 引用到的名字**读表，于是「名字拼错了」与「这个命名空间真的空」在 ctx 里长得
# 一模一样 —— 归因给错方向：预览说「命名空间里没有任何变量，去点试一试」，
# 而变量表里明明有 123 个，**试一试也变不出一个拼错的名字**（死循环指路）。
# 真跑读的是全量，天然没有这个歧义，所以只有预览侧会填这一位。
#
# 名字里那个 `-` 是承重的：jinja 标识符不允许 `-`，所以**模板引用不到这个键**
# （`${vars-census}` 会被解析成减法，报的是「变量未定义」）。换成下划线名就变成
# "模板里能读出来的一个 ctx 键"了 —— 内部通道不该有那个口子。
# 取值形状：{命名空间: bool}，只回答"有没有行"，不回答"有哪些名字"（见
# `_namespace_has_rows`：判据只需要一位，取回全部名字的代价高一个数量级）。
_VARS_CENSUS_KEY = "vars-census"

# 变量名在文案里的最大展示长度：够看清拼写错误，又不至于整页倾倒
_MAX_HINT_CHARS = 80

# 变量链：a.b.c / a['b'].c / a.b[0]
_CHAIN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:(?:\.[A-Za-z_][A-Za-z0-9_]*)|(?:\[[^\[\]]*\]))*"
)
#: 变量链的**一段**：`.name` 或 `['key']`。
#:
#: ⚠️ 不能按 `.` 裸切：
#: `_split_chain("vars.global['items'].missing")` 曾切成
#: `['vars', "global['items']", 'missing']` —— 第二段带着方括号，于是文案里
#: 凭空冒出一个**不存在的命名空间名**「vars.global['items']」，
#: 用户被告知去改一个根本不存在的写法（`_CHAIN_RE` 本身是能正确处理方括号的，
#: 只有这一处裸切漏了）。
_SEG_RE = re.compile(r"\.?([A-Za-z_][A-Za-z0-9_]*)|\[\s*(['\"])(.*?)\2\s*\]", re.S)

_NO_VALUE = object()  # 变量链回溯的"取不到"哨兵（区别于值本身就是 None）


def _split_chain(raw: str) -> list[str]:
    """把 'a.b[\'c\'].d' 拆成 ['a','b','c','d']；无法静态确定的段直接放弃。

    按**段**逐段吃掉（`.name` / `['key']`），不是按 `.` 裸切 —— 见 `_SEG_RE` 的说明。
    动态下标（如 `[i]`）静态不可知，整条链弃用（返回空）。
    """
    out: list[str] = []
    pos = 0
    while pos < len(raw):
        m = _SEG_RE.match(raw, pos)
        if not m:
            return []
        out.append(m.group(1) if m.group(1) is not None else m.group(3))
        pos = m.end()
    return out


def _display_path(chain: list[str]) -> str:
    """把变量链还原成**用户能照抄的写法**：不是合法标识符的段用下标。

        ⚠️ 不能直接 `".".join(chain)`：
        `_split_chain` 改成按段切之后，`request.headers['X-Missing']` 会切成
        `['request','headers','X-Missing']`，join 出来是 `request.headers.X-Missing`
        而点号写法对含 `-` 的键**根本不能用**（请求头名字几乎都含 `-`）。
        用户照文案改会拿到另一个错。方括号形式必须原样保留。
    """
    out = chain[0]
    for seg in chain[1:]:
        out += f".{seg}" if seg.isidentifier() else f"['{seg}']"
    return out


def _segment_value(obj: Any, key: str) -> Any:
    """取 obj 上 key 的值；取不到返回 _NO_VALUE。

    非 dict 对象一律用 ``inspect.getattr_static`` —— 它只查类字典与实例
    ``__dict__``，**不触发 property / 描述符**。用普通 getattr 会在"给变量
    链找错"这种纯诊断路径上执行用户代码的属性 getter，副作用不可接受
    （ctx 里就有 _RequestNs 这种带活属性的对象）。
    """
    if isinstance(obj, dict):
        try:
            return obj[key]
        except Exception:  # noqa: BLE001 —— 取不到就是取不到
            return _NO_VALUE
    try:
        return inspect.getattr_static(obj, key)
    except AttributeError:
        return _NO_VALUE
    except Exception:  # noqa: BLE001 —— 畸形对象不许把诊断路径带崩
        return _NO_VALUE


def _first_bad_segment(ctx: dict[str, Any], chain: list[str]) -> int | None:
    """把变量链在 ctx 上走一遍，返回第一段取不到的下标；全通返回 None。"""
    cur: Any = ctx
    for idx, seg in enumerate(chain):
        if seg.startswith("_"):
            return None  # 沙箱禁的属性，交给上层按 SecurityError 归因
        nxt = _segment_value(cur, seg)
        if nxt is _NO_VALUE:
            return idx
        cur = nxt
    return None


def _namespace_state(ctx: dict[str, Any], ns: str) -> str:
    """vars 下某个命名空间的状态：missing / empty / filled。

    「empty / filled」判的是**命名空间里有没有东西**，不是"有没有这个名字"。
    预览侧只按模板引用到的名字读表，所以一个装着 123 个变量的命名空间会因为
    "引用的那个名字拼错了"而看起来是空的 —— 那种情况下预览会带一份普查事实
    （`_VARS_CENSUS_KEY`，见其说明），据此仍判 filled：归因落在"没这个名字"上。
    """
    root = ctx.get("vars")
    if not isinstance(root, dict) or ns not in root:
        return "missing"
    sub = root[ns]
    if not isinstance(sub, dict) or not sub:
        census = ctx.get(_VARS_CENSUS_KEY)
        if isinstance(census, dict) and census.get(ns):
            # 变量表里这个命名空间有行，只是没喂进 ctx（喂的是模板引用到的名字）
            return "filled"
        return "empty"
    return "filled"


@dataclass(frozen=True)
class UndefinedHint:
    """「变量未定义」的**双语文案对**。

        为什么是「同一函数产出两条」而不是「两条并行函数」：分类判据（变量链回溯、
        request.json 形态、命名空间普查、旧命名空间映射）有 10 个分支，写两份就会
        这份仓库已经踩过同类坑（`_LEGACY_ROOTS` 曾有两只各自硬编码的映射）。
    """

    zh: str
    en: str


def _legacy_root_hint(old: str) -> UndefinedHint:
    """旧命名空间的改写指路文案（**两条分类分支共用**，见 _LEGACY_ROOTS_NEW）。"""
    new, verb, since, verb_en = _LEGACY_ROOTS_NEW[old]
    return UndefinedHint(
        zh=(
            f"变量未定义：vars.{old} {verb} vars.{new}（{since} 起旧写法停止支持）。"
            f"请把 ${{vars.{old}.x}} 改成 ${{vars.{new}.x}} 再试。"
        ),
        en=(
            f"Undefined variable: vars.{old} was {verb_en} vars.{new} "
            f"(the old form has not been supported since {since}). "
            f"Rewrite ${{vars.{old}.x}} as ${{vars.{new}.x}} and try again."
        ),
    )


#: 从表达式里抠出一条 `upstream.api[12].body.x` 形态的引用（用于错误文案）。
_UPSTREAM_TOKEN_RE = re.compile(
    r"(?<![\w.])upstream\s*(?:"
    r"\.\s*(?:api|example)\s*(?:\[\s*\d+\s*\]|\.\s*\d+)"
    r"|\[\s*['\"](?:api|example)['\"]\s*\]\s*\[\s*\d+\s*\]"
    r")"
    # 后面的字段路径也带上（`.body.order_id` / `['body']['x']`），错误文案才指得准
    r"(?:\.\s*[A-Za-z_]\w*|\[\s*['\"][^'\"\]]*['\"]\s*\]|\s*\[\s*\d+\s*\])*"
)


def undefined_hint(expr: str, ctx: dict[str, Any] | None) -> UndefinedHint:
    """把 jinja2 的 UndefinedError 换成点名到变量的**双语**文案。

    绝不插值 e.message（那是 CPython 英文原文）。分类依据是 (expr, ctx)
    的结构化回溯，见模块顶部注释。

    ⚠️ 每个分支必须**同时**给出 zh 与 en：分类判据只写一遍，翻译写在旁边。
       另起一个 `friendly_undefined_error_en()` 照抄判据是**另一个缺陷源**——
       两个分支一旦分开，修了中文那支、英文那支就开始指错方向。
    """
    ctx = ctx if isinstance(ctx, dict) else {}
    chain: list[str] = []
    bad: int | None = None
    for m in _CHAIN_RE.finditer(expr or ""):
        cand = _split_chain(m.group(0))
        if not cand:
            continue
        bad_at = _first_bad_segment(ctx, cand)
        if bad_at is not None:
            chain, bad = cand, bad_at
            break

    # 上游响应引用（0053）：`$if` 条件、过滤器、字符串拼接里的未定义，链式回溯
    # 会指到过滤器名/字符串字面量（实测 `... | upper` 报「变量未定义：upper」、
    # `== 'paid'` 报「paid」），把用户/AI 指向完全错误的方向。只要表达式里出现
    # upstream 引用、且正常链没落在 upstream 上，就直接点名那条引用 + 兜底办法。
    _up = _UPSTREAM_TOKEN_RE.search(expr or "")
    # 只在"表达式以 upstream 引用开头"时特判：`missing_var ~ default(upstream...)`
    # 这种真正未定义的是别的变量，不能把用户指向 upstream。
    if _up and (expr or "").lstrip().startswith("upstream") and not (
        chain and chain[0] == "upstream"
    ):
        token = _up.group(0)
        if len(token) > _MAX_HINT_CHARS:
            token = token[:_MAX_HINT_CHARS] + "…"
        return UndefinedHint(
            zh=(
                f"变量未定义：{token}。"
                "上游快照缺失（A 没调过 / 超过 30 分钟 / 会话不同）或字段名写错时"
                "都会报这个错；请先用 default(...) 兜底，或先调用上游接口再调本接口。"
            ),
            en=(
                f"Undefined variable: {token}. "
                "This error appears when the upstream snapshot is missing (the upstream "
                "was never called / it is older than 30 minutes / it belongs to another "
                "session) or when the field name is wrong. Wrap the reference in "
                "default(...), or call the upstream endpoint before this one."
            ),
        )

    # 连一条变量链都识别不出来（或全通）：通用兜底，只报表达式本身
    if not chain or bad is None:
        return UndefinedHint(
            zh=(
                f"变量未定义：{_expr_hint(expr)}。"
                "实时预览用的是一份示例请求，请确认变量名拼写正确、"
                "且在当前请求里确实存在。"
            ),
            en=(
                f"Undefined variable: {_expr_hint(expr)}. "
                "Live preview uses a sample request — check that the variable name is "
                "spelled correctly and really exists in the current request."
            ),
        )

    path = _display_path(chain)
    if len(path) > _MAX_HINT_CHARS:
        path = path[:_MAX_HINT_CHARS] + "…"
    # `request.json` 是 null 时，"请确认变量名拼写"是**指错方向**：字段名再对也取不到，
    # 因为整份请求体根本没解析成对象（空串 / 非 JSON / 表单体）。实测：body 为空时
    # `${request.json.items}` 与 `${request.json.user.id}` 给出的是同一句"拼写错"，
    # 用户/模型会去改字段名，而真正该做的是先看请求体形态。
    if len(chain) >= 2 and chain[0] == "request" and chain[1] in ("json", "body_json"):
        _req = ctx.get("request") if isinstance(ctx, dict) else None
        if getattr(_req, "json", _NO_VALUE) is None:
            if getattr(_req, "_json_state", "") == "null_literal":
                # 请求体**就是合法的 JSON 字面量 `null`**：它没有字段可取，但请求体形态
                # 没问题。上面那句"请确认请求体形态"在这个输入上是在说谎
                return UndefinedHint(
                    zh=(
                        f"变量未定义：{path}。"
                        f"request.{chain[1]} 是合法的 JSON 字面量 `null` —— "
                        "请求体没写成对象，所以没有字段可取。"
                        "要按对象取值，请求体得是 `{...}` 形状。"
                    ),
                    en=(
                        f"Undefined variable: {path}. "
                        f"request.{chain[1]} is the literal JSON `null` — the request body "
                        "is not written as an object, so there are no fields to read. "
                        "To read fields, the body must be shaped like `{...}`."
                    ),
                )
            return UndefinedHint(
                zh=(
                    f"变量未定义：{path}。"
                    f"request.{chain[1]} 是 **null** —— 请求体为空串，或不是合法 JSON"
                    "（例如 application/x-www-form-urlencoded 表单体）。"
                    "表单字段请用 request.form.<name>；"
                    # ⚠️ 建议必须**照做就能解决**。原先写的是
                    # `default(request.json, {})`——实测照做之后拿到的是
                    # `变量未定义：a。请确认变量名拼写正确…`，**绕回本函数要消灭的那句
                    # 误导文案**（模型会去改字段名，白烧一轮修复）。第十五轮实测。
                    f"取字段时用 default(request.{chain[1]}.<字段>, <兜底值>) —— "
                    f"例如 default(request.{chain[1]}.user, '')；"
                    f"直接对 request.{chain[1]} 套 default() 不管用（null 换成 {{}} 后字段照样取不到）。"
                ),
                en=(
                    f"Undefined variable: {path}. "
                    f"request.{chain[1]} is **null** — the request body is an empty string "
                    "or not valid JSON (for example an application/x-www-form-urlencoded "
                    "form body). Use request.form.<name> for form fields; to read a field, "
                    f"write default(request.{chain[1]}.<field>, <fallback>) — for example "
                    f"default(request.{chain[1]}.user, ''). Wrapping request.{chain[1]} "
                    "itself in default() does not help (turning null into {} still leaves "
                    "no fields to read)."
                ),
            )

    # `faker.<被禁成员>` 不是"拼写错"：它是**平台主动禁掉的**（会改实例状态 /
    # 污染全局随机 / 暴露内部对象）。说"请确认变量名拼写正确"会把模型引向
    # **反复换名字**，而正确动作是**换写法** —— 白烧重试。
    if len(chain) >= 2 and chain[0] == "faker":
        from app.template.functions.faker_fns import BLOCKED as _FAKER_BLOCKED
        from app.template.functions.faker_fns import BLOCKED_EN as _FAKER_BLOCKED_EN

        if chain[1] in _FAKER_BLOCKED:
            return UndefinedHint(
                zh=(
                    f"变量未定义：faker.{chain[1]}。"
                    f"这个成员**不能用于模板**：{_FAKER_BLOCKED[chain[1]]}。"
                    "换个写法，不用改名字。"
                ),
                en=(
                    f"Undefined variable: faker.{chain[1]}. "
                    f"This member **cannot be used in templates**: "
                    f"{_FAKER_BLOCKED_EN.get(chain[1], _FAKER_BLOCKED[chain[1]])}. "
                    "Use a different form — renaming will not help."
                ),
            )

    if not chain[0] == "vars":
        return UndefinedHint(
            zh=(
                f"变量未定义：{path}。"
                "实时预览用的是一份示例请求，请确认变量名拼写正确、"
                "且在当前请求里确实存在。"
            ),
            en=(
                f"Undefined variable: {path}. "
                "Live preview uses a sample request — check that the variable name is "
                "spelled correctly and really exists in the current request."
            ),
        )

    # 缺的就是命名空间本身（vars / vars.interface / vars.global）
    if bad <= 1:
        ns = chain[1] if bad == 1 and len(chain) > 1 else ""
        where = f"vars.{ns}" if ns else "vars"
        # 已删除/已改名的旧命名空间整体不存在，点「试一试」也修不好，
        # 药方是改写命名空间而非去跑前置步骤。
        # ⚠️ 只对 _LEGACY_ROOTS 给这句：自定义命名空间缺失不是「被合并」，
        #    给合并药方会把人指向错误的方向（它该做的是先定义这个命名空间）。
        # ⚠️ 新写法**按映射表取**（不是写死 global）：bank 的新名字是 interface。
        if ns and ns in _LEGACY_ROOTS:
            return _legacy_root_hint(ns)
        if ns and ns not in _VARS_ROOTS:
            # ⚠️ 这段是**硬编码**的（不从 _VARS_ROOTS 派生）：命名空间改名时
            #    必须同步改这里，否则用户被告知一个已经不存在的写法。
            return UndefinedHint(
                zh=(
                    f"变量未定义：{where} 命名空间不存在。"
                    "受支持的是 vars.interface（当前接口的变量：本接口的持久值 + "
                    "本次请求期捕获）与 vars.global（项目级变量）；"
                    "自定义命名空间需要调用方显式塞进上下文才能用。"
                ),
                en=(
                    f"Undefined variable: the {where} namespace does not exist. "
                    "Supported namespaces are vars.interface (variables of the current "
                    "endpoint: its persisted values plus anything captured during this "
                    "request) and vars.global (project-level variables). A custom namespace "
                    "only works when the caller explicitly puts it into the context."
                ),
            )
        return UndefinedHint(
            zh=(
                f"变量未定义：{where} 命名空间里没有任何变量。"
                "实时预览不跑前置步骤，要「试一试 → 测试发送」后才有值。"
            ),
            en=(
                f"Undefined variable: the {where} namespace has no variables. "
                "Live preview does not run prerequisite steps — values only exist after "
                "Try it → Send test request."
            ),
        )

    # 命名空间里有东西，只是没这个键
    ns = chain[1] if chain[1] in _VARS_ROOTS else ""
    # 旧命名空间在链中断开时（bad > 1），上面的 bad<=1 分支没接住它。
    # 这里补一刀：仍然给"请改写法"，别让人顺着"捕获规则没命中"白查。
    # ⚠️ 与上面那支**共用同一张映射表**（曾经两处各写死一份 project→global，
    #    只改一处就会把 bank 指错成 global）。
    if not ns and chain[1] in _LEGACY_ROOTS:
        return _legacy_root_hint(chain[1])
    if ns and _namespace_state(ctx, ns) == "empty":
        # 空 = 前置步骤还没跑（或没捕获到任何东西），不是拼错。
        return UndefinedHint(
            zh=(
                f"变量未定义：{path}。"
                "实时预览不跑前置步骤，要「试一试 → 测试发送」后才有值。"
            ),
            en=(
                f"Undefined variable: {path}. "
                "Live preview does not run prerequisite steps — values only exist after "
                "Try it → Send test request."
            ),
        )
    where = f"vars.{ns}" if ns else "vars"
    leaf = _expr_hint(chain[-1])
    return UndefinedHint(
        zh=(
            f"变量未定义：{where} 里没有名为「{leaf}」的变量"
            "——可能是变量名拼错了，或捕获规则没有命中。"
        ),
        en=(
            f'Undefined variable: {where} has no variable named "{leaf}" '
            "— the name may be misspelled, or the capture rule did not match."
        ),
    )


def friendly_undefined_error(expr: str, ctx: dict[str, Any] | None) -> str:
    """中文文案（历史入口，行为逐字不变）。

    新调用方应改取 `undefined_hint(...)`，把 `en` 一起带给 `TemplateRenderError`
    的 `message_en`：否则英文界面下这条提示会掉回中文。
    """
    return undefined_hint(expr, ctx).zh


def _expr_hint(expr: str) -> str:
    """给变量链/表达式一个可读的短提示（截断防整页倾倒）。"""
    text = (expr or "").strip().replace("\n", " ")
    return text if len(text) <= _MAX_HINT_CHARS else text[:_MAX_HINT_CHARS] + "…"


# 常见 JSON 解析错误（Python json.JSONDecodeError.msg）→ (细分 code, 中文提示)。
# 没命中就回退 (None, e.msg)，至少不会再把英文裸抛给用户。
#
# ★ 为什么要有细分 code：
#   设计文档 §6.3 规定「code 能唯一确定文案的才建键」，而 `json_parse_error`
#   一个 code 对应上面这 9 种中文 —— 前端拿到 code 也不知道该翻哪句，
#   于是英文界面下整条掉回中文。实测用户截图：编辑器里
#   「第 2 行第 9 列：缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）」
#   在 lang=en 下原样显示。
#   所以这里给每种 Python 错误一个稳定 code，前端按 `errors.validate.json_<code>`
#   翻译。code 用 json.JSONDecodeError.msg 的语义命名，不随中文文案改动而变。
_JSON_ERR_CN: dict[str, tuple[str, str]] = {
    "Expecting value": ("expecting_value", "缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）"),
    "Expecting property name enclosed in double quotes": ("property_name_unquoted", "属性名必须用双引号包裹"),
    "Expecting ',' delimiter": ("missing_comma", "缺少逗号分隔符"),
    "Expecting ':' delimiter": ("missing_colon", "缺少冒号"),
    "Extra data": ("extra_data", "JSON 结束后还有多余内容"),
    "Unterminated string starting at": ("unterminated_string", "字符串未闭合"),
    "Invalid control character": ("invalid_control_char", "字符串中含有非法控制字符"),
    r"Invalid \escape": ("invalid_escape", "非法的转义字符"),
    "No JSON object could be decoded": ("not_json_object", "无法解析为 JSON 对象"),
    # ★ Python 3.13 新增的两条。
    #   尾随逗号是用户最常踩的 JSON 错误，而 CPython 3.13.x 把它从
    #   "Expecting value" 改成了独立的 "Illegal trailing comma before end of X"。
    #   不覆盖它 = 最高频的那一类掉回英文 msg（更糟：是 Python 的英文）。
    "Illegal trailing comma before end of object": ("trailing_comma", "最后一项后面多了一个逗号"),
    "Illegal trailing comma before end of array": ("trailing_comma", "最后一项后面多了一个逗号"),
}


#: `_JSON_ERR_CN` 的英文版，**按细分 code 索引**（不是按中文原文）——
#: 中文措辞改了英文不会失配；`friendly_json_error_en_detail()` 复用同一套分类。
_JSON_ERR_EN: dict[str, str] = {
    "expecting_value": "a value is missing (extra comma, missing content, or an illegal character)",
    "property_name_unquoted": "property names must be wrapped in double quotes",
    "missing_comma": "missing comma separator",
    "missing_colon": "missing colon",
    "extra_data": "extra content after the JSON ends",
    "unterminated_string": "unterminated string",
    "invalid_control_char": "illegal control character inside a string",
    "invalid_escape": "illegal escape sequence",
    "not_json_object": "cannot be parsed as a JSON object",
    "trailing_comma": "trailing comma before the closing bracket",
}


def friendly_json_error_en(e: json.JSONDecodeError) -> str:
    """同 `friendly_json_error` 的英文版：按**同一套分类**取英文，无命中用 CPython 原文。"""
    code, _ = friendly_json_error_detail(e)
    if code:
        return _JSON_ERR_EN.get(code, e.msg or "invalid JSON")
    return e.msg or "invalid JSON"


def friendly_json_error(e: json.JSONDecodeError) -> str:
    """把 Python 的英文 JSON 解析错误翻成对用户友好的中文描述（不含行号）。

    行/列由调用方自行放到 issue.line / issue.column 字段，避免消息里重复。
    """
    return friendly_json_error_detail(e)[1]


def friendly_json_error_detail(e: json.JSONDecodeError) -> tuple[str | None, str]:
    """同 `friendly_json_error`，但**同时给出细分 code** 供前端翻译。

    返回 `(code, 中文 message)`；code 为 None 表示这条 Python 错误不在
    上表里（罕见），调用方应继续用外层的大 code（`json_parse_error`），
    前端回退中文 message。

    code 与 message 必须**成对改动**：改文案不影响 code（前端键挂在 code 上），
    加一种 Python 错误就要同时定 code 与中文，否则英文界面又会漏一句。
    """
    msg = e.msg or ""
    hit = _JSON_ERR_CN.get(msg)
    if not hit:
        for k, v in _JSON_ERR_CN.items():
            if msg.startswith(k):
                hit = v
                break
    if not hit:
        return None, msg or "JSON 格式错误"
    return hit


class TemplateRenderError(Exception):
    """模板渲染失败。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        message_en: str = "",
        path: str | None = None,
        original: Exception | None = None,
        origin: str | None = None,
    ):
        self.code = code
        self.message = message
        #: 英文同义文案。**中文 `message` 一个字都不能省**：`knowledge_for_error()`
        #: 按中文关键词做归因，且没有 `message_en` 的老消费者仍只读 `message`。
        #: 空串 = 没提供（前端按当前语言回落中文，与 `description_en` 同一条约定）。
        #:
        #: 为什么是「后端给英文」而不是「message_key + 前端目录」：这条链（
        #: `/template/validate` · `/template/try` · mock 500）的文案带本次的变量名 /
        #: 表达式片段 / 超时秒数，按键翻译会把细节丢掉（设计 §6.2 的既定分类）。
        self.message_en = message_en
        self.path = path
        self.original = original
        #: **结构化的错误来源**（可选）：同一个 `code` 可能来自完全不同的原因，
        #: 而 `knowledge_for_error` 之类的消费者只拿得到文案 —— 靠关键词匹配会随
        #: 文案改动而断。取值约定：
        #: `"startup"` 子进程启动/部署环境、`"timeout"` 超时、`"crash"` 子进程崩溃、
        #: `"payload"` 参数无法跨进程、`"busy"` 池繁忙、`"too_large"` 输出超限。
        #:
        #: ⚠️ **消费者待接**：目前只有
        #: `knowledge_for_error(message, *, origin=None)` 预留了这个参数，**尚未真正接上** ——
        #: AI 修复循环拿的是 `validate_template` 转出来的**字符串**
        #: （`f"[{e.code}] {e}"`），`origin` 在那一步就丢了，仍走关键词兜底。
        #: 让 AI 链真正用上它需要 `validate_template` 传播异常对象（改返回签名），
        #: 当前收益不足（6 个来源的关键词都还在文案里），先记录、不做。
        self.origin = origin
        super().__init__(message)

    def to_dict(self) -> dict[str, str | None]:
        """转字典，方便 mock 路由直接序列化成 500 响应体。"""
        out: dict[str, str | None] = {
            "error": "template_render_failed",
            "code": self.code,
            "message": self.message,
            "path": self.path,
        }
        # 只在有值时出现：没有英文的调用点，响应形状与今天逐字节一致
        if self.message_en:
            out["message_en"] = self.message_en
        return out


class TemplateEffectError(TemplateRenderError):
    """模板运行时副作用失败（``http_require`` / strict 下的 ``http_try``）。

    code 固定为 ``template_effect_failed``：入口按 code 分流（``/mock`` → 500，
    preview → 200 + ``ok=false``），不靠文案关键词。必须继承
    ``TemplateRenderError``，让既有的渲染错误边界继续接住它；同时任何
    ``except TemplateRenderError`` 的通用兜底都必须**原样再抛**，否则 typed
    code 会被包成 ``expression_error``（见 sandbox 的通用兜底）。
    """

    def __init__(
        self,
        message: str,
        *,
        message_en: str = "",
        path: str | None = None,
        original: Exception | None = None,
    ) -> None:
        super().__init__(
            "template_effect_failed",
            message,
            message_en=message_en,
            path=path,
            original=original,
        )
