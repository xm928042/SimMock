"""沙箱化的 Jinja2 表达式求值。

设计要点：
- 用 SandboxedEnvironment 禁用模板里的危险属性访问（__class__/__globals__/...）
- 自定义 variable_start_string='${', variable_end_string='}'，匹配设计文档语法
- 关掉 block 语法（{% if %}）：本平台只需要表达式，避免用户被 Jinja2 完整 DSL 拽走
- 表达式失败时把 jinja2 异常包装成 TemplateRenderError，统一对外异常类型

import / open / 子进程等危险接口由 SandboxedEnvironment 默认就禁了，
这里再覆盖 unsafe_callable / is_safe_attribute 提升保险度。
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from jinja2 import StrictUndefined, pass_environment
from jinja2.exceptions import (
    SecurityError,
    TemplateSyntaxError,
    UndefinedError,
)
from jinja2.sandbox import SandboxedEnvironment

from app.template.errors import TemplateRenderError, friendly_undefined_error


#: 模板里允许在**可变内建容器**（list / set）上访问的属性：只读的那些。
#:
#: 为什么需要（2026-10-16 对抗验证实测）：`_MissingKey` 只对 **Mapping** 生效，
#: list 不是 Mapping → 走 `SandboxedEnvironment.getattr` → 直接拿到**真绑定方法**，
#: 于是「模板不许改 ctx」这条不变量被绕过，而且跨占位符可观察：
#:
#:     ${request.json.pop()}|${request.json}   ->  '3|[1, 2]'   （请求体是 JSON 数组）
#:     ${request.json.sort()}                 ->  原地排序
#:     ${request.json.append(9)}              ->  ctx 被改
#:
#: mock 链路是同一个 ctx（先渲染响应头、再渲染 body），所以写在响应头里就能
#: 静默清空 body 的数据 —— 与 dict 那条**同一个后果**，只是入口换成 list。
#: 用**白名单**而不是黑名单：这一轮修的就是「名单漏一个名字」的毛病。
_READONLY_CONTAINER_ATTRS = frozenset({"count", "index", "copy"})


def _is_mutable_container(obj: Any) -> bool:
    """list / set（可变内建容器）。同 `_is_mapping`，只碰 `type(obj)`。

    ⚠️ 已知边界：`bytearray` / `deque` / `array.array` 也是可变的，但不在判据里。
    当前**不可达**（它们进不了 ctx：`vars` 来自 DB JSON、`$set` 造不出、
    faker 不返回、`request.*` 全来自 JSON 解析），所以没有实际缺口；
    记在这里是为了下次有人扩展 ctx 来源时知道这里要跟着看（2026-10-16 全局审计）。
    """
    return issubclass(type(obj), (list, set))


def _is_mapping(obj: Any) -> bool:
    """`isinstance(obj, Mapping)` 的**安全**版本。

    ⚠️ 不能直接写 `isinstance(obj, Mapping)`：`ABCMeta.__instancecheck__` 会读
    `instance.__class__`（为了支持伪装成别的类的代理对象），而
    `faker_fns._FakerNamespace.__getattr__` 对未知名字（含 `__class__`）抛
    AttributeError —— 于是判据本身把 AttributeError 抛了出去，实测打挂
    344 条 faker 文档测试（`test_faker_doc.py`）。

    走 `type(obj)` 只碰类、不碰实例，对任何自定义 `__getattr__` 都免疫。
    """
    return issubclass(type(obj), Mapping)


#: 缺键时**允许**落到真方法的 dict 方法：**只读**的那些。
#:
#: ## 为什么必须收成白名单
#:
#: `_MissingKey.__call__` 的转发本意只有一个：保住手册 §7.2 教的
#: `default(vars.my_ns, {}).get('k', 'N/A')`。但"转发到真方法"会把**可变**方法
#: 一起放进来，于是模板能改 ctx，而且**跨占位符可观察**（2026-10-16 对抗验证实测）：
#:
#:     ${request.json.pop('a')}|${request.json}   ->  '1|{"items": "FIELD", "b": 2}'
#:     ${request.json.clear()}                   ->  ctx 的 request.json 变空
#:
#: 平台本来有 `$set` 专门表达"改 ctx"（`json_ast` 要求它必须是第一个键），
#: 这条路径**绕过了 `$set`**。实测后果：mock 链路先渲染响应头、再渲染 body 且**同一个 ctx**，
#: 于是 `${request.json.clear()}` 写在响应头里，会把 body 的数据静默清空。
#:
#: ## 为什么收紧的代价是 0
#:
#: 全仓扫描所有 `${...}` 表达式里对 dict 方法的属性调用：**只有 `.get(...)`**
#: （`clear` / `pop` / `popitem` / `update` / `setdefault` 各 0 处，含手册、文档、
#: 前端与全部测试）。被挡掉的写法一律变成**大声**报错（`undefined_variable`），不是静默。
_READONLY_FALLBACKS = frozenset({"get", "keys", "values", "items", "copy"})


class _LoudUndefined(StrictUndefined):
    """`StrictUndefined` + **`__repr__` 也抛**。

    ## 为什么需要（2026-10-16 审计实测）

    Jinja 的 `StrictUndefined` 刻意让 `__repr__` 不抛（为了调试可读性），
    但 `str()` 一个**容器**用的是元素的 `repr` —— 于是：

        ${[nope_var]|string}   ->  '[Undefined]'   （静默错值，会进响应体）
        ${nope_var|string}     ->  报错            （顶层，正常）

    它**同时绕过**两道防线：`eval_expression` 顶层的 `isinstance(result, Undefined)`
    检查（结果已经是 `str` 了），以及 `dumps_safe` 的序列化兜底。
    做成"取值 / 判真 / 比较 / **repr** 一律抛"。

    ⚠️ 代价：调试时 `repr(ctx)` 遇到未定义值会抛而不是打印 `Undefined`。
    这是**有意的取舍** —— 静默错值进响应体比调试时少一个可读的 repr 严重得多，
    而且 `friendly_undefined_error` 的报错文案不依赖 repr。
    """

    def __repr__(self) -> str:
        self._fail_with_undefined_error()


class _MissingKey(_LoudUndefined):
    """Mapping 上「键不存在」的返回值：**当值用就大声，当函数调用就落到真方法**。

    ## 为什么不能简单二选一

    缺键时有两种合理写法，都**有文档、有守卫**，必须同时成立：

    - `${request.json.items}`（字段缺失）→ 必须**大声**，且 `default()` 要能兜住。
      返回绑定方法（第一版 `_FieldFirstDict` 的行为）会静默渲染成
      `<built-in method items ...>`，而 `default()` 只认 `Undefined`
      （`utils_fns.default` 判 `isinstance(value, Undefined)`），兜不住。
    - `${default(vars.my_ns, {}).get('k', 'N/A')}`（手册 §7.2 教的写法，
      `test_manual_consistency.py` 有测试钉死）→ 必须能调到 **dict 的 `.get`**。
      一律返回 Undefined 会把这条文档化的用法打断。

    只有"看调用点"能同时满足：`a.b` 取值 → 未定义；`a.b(...)` → 调真方法。
    本类因此继承 `StrictUndefined`（取值/判真/比较一律抛），只把 `__call__`
    重定向到真正的绑定方法。

    ⚠️ 探测名（`jinja_*`）走 `AttributeError` 而不是返回 None —— 见 `__getattr__` 的说明。

    ## 为什么必须显式给出 `unsafe_callable` / `alters_data`

    沙箱的 `is_safe_callable` 读的是 `getattr(obj, "unsafe_callable", False)`，
    而 `Undefined.__getattr__` 对任何未知名字都抛——不定义这两个类属性的话，
    "调用"这条路在沙箱检查那一步就断了（实测报
    `'dict object' has no attribute 'unsafe_callable'`）。
    置 False 是安全的：真正被调用的仍是容器自己的方法，语义没变宽。
    """

    #: 沙箱 is_safe_callable 会读这两个属性（见 docstring）
    unsafe_callable = False
    alters_data = False

    def __init__(self, fallback: Any = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._fallback = fallback

    def __getattr__(self, name: str) -> Any:
        """`jinja_*` 探测名抛 **`AttributeError`**，其余交给 `Undefined`。

        ## 为什么要特殊对待 `jinja_*`

        `_PassArg.from_obj()` 用 `hasattr(obj, "jinja_pass_arg")` 判断要不要注入
        context，而 `Undefined.__getattr__` 抛的是 `UndefinedError` —— `hasattr`
        只吞 `AttributeError`，于是探测本身把异常抛了出去（实测报
        `'dict object' has no attribute 'jinja_pass_arg'`），调用这条路走不到 `__call__`。

        ## 为什么抛 AttributeError，而不是"返回 None"

        返回 None 能让探测通过，但会把 `jinja_*` 变成**模板可达的静默 `null`**：
        实测 `${request.json.zzz.jinja_foo}` 渲染成 `'null'`，而且能写进真实 HTTP
        响应头且不记 warning（2026-10-16 对抗验证 R2）。抛 AttributeError 两个目的都达到：
        - `hasattr(proxy, "jinja_pass_arg")` → False（探测照常工作）
        - 模板里写 `${x.jinja_foo}` → Jinja 回退到 `obj['jinja_foo']` → 抛
          `UndefinedError` → **大声**
        """
        if name.startswith("jinja_"):
            raise AttributeError(name)
        return super().__getattr__(name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        fb = self._fallback
        # 只转发**只读**方法（见 `_READONLY_FALLBACKS`）：可变方法会让模板静默改 ctx。
        if callable(fb) and getattr(fb, "__name__", None) in _READONLY_FALLBACKS:
            return fb(*args, **kwargs)
        return super().__call__(*args, **kwargs)


class MockSandboxedEnvironment(SandboxedEnvironment):
    """沙箱环境：在 Jinja 的 `SandboxedEnvironment` 之上补"字段优先"求值（见下方钩子）。

    ⚠️ 这里覆盖的 `is_safe_attribute` **没有"额外"效果**：基类
    `SandboxedEnvironment.is_safe_attribute` 本来就是
    `not (attr.startswith("_") or is_internal_attribute(...))` —— 我们的覆盖只是把
    前半条写得更直白。**别把它当第二道防线**：实测把覆盖层那半条删掉，
    `test_sandbox_still_blocks_underscore_access` 仍然全绿（2026-10-17 守卫质量审计）；
    真正拦住下划线访问的是基类。
    """

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:  # type: ignore[override]
        # 双下划线 / 单下划线开头一律禁，覆盖 __class__、_sa_state 等
        if isinstance(attr, str) and attr.startswith("_"):
            return False
        return super().is_safe_attribute(obj, attr, value)

    # ------------------------------------------------------------------
    # 字段优先：`a.b` / `a[b]` 在 Mapping 上一律先当**键**取
    # ------------------------------------------------------------------
    #
    # ## 为什么做在这一层，而不是把 dict 子类化
    #
    # 2026-10-16 实测：`${request.json.items}` 在请求体真有 `items` 字段时渲染成
    # `<built-in method items of dict object>`——**静默给错值、不报错**。这是模板面
    # 一次未过的头号模式（Deepseek/GLM 两轮 11 次里 4 次）。
    #
    # 第一版修法在 `context.py` 里造了 `_FieldFirstDict(dict)`，用 `__getattribute__`
    # 优先取键。**它违反 dict 契约，必然踩雷**：CPython 的 json C 编码器内部走
    # `PyMapping_Items` → 调 `d.items()`，`copy`/`pickle` 同理。于是只要对象里有
    # `items` 键，`${request.json}`（整包回显）、`${json_dumps(request.json)}`、
    # `copy.deepcopy(ctx)` 全部崩成**裸 TypeError**——而 mock 路由只 catch
    # `TemplateRenderError`，异常逃出请求处理函数（实测 `isinstance(e, TemplateRenderError)
    # == False`），响应退化成 internal_error 通用体且**不写调用日志**。
    # 也就是说：修好了"字段名撞方法"，却把"回显一个含 items 的对象"从正常变成 500。
    #
    # **根因是层次错了**："字段优先"是**模板语言的语义**，不是 Python 对象的语义。
    # 用户写 `${a.items}` 时想表达的是"取 a 的 items 字段"；而 Python 代码里
    # `d.items` 就该是方法。这两件事本来就该在不同的层解决——放在求值层，
    # Python 侧一个字节都不用改，json/copy/pickle 的雷自然不存在。
    #
    # ## 为什么 getattr 和 getitem 都要覆盖
    #
    # Jinja2 的 `SandboxedEnvironment.getitem`（3.1.4）在 `obj[arg]` 抛 LookupError 后，
    # 回退用的是**内建 `getattr`**，不走本类的 `getattr` 钩子。只覆盖 `getattr` 的话
    # `${request.json['items']}`（下标写法）在缺键时**照样**拿到方法对象——实测过，
    # 18 条语料全部漏网。
    #
    # ## 缺键时返回 Undefined，而不是回退到方法
    #
    # 取不到就返回 Undefined（`StrictUndefined` 会大声报错，`default()` 能兜住）。
    # 回退到方法会让 `${default(request.json.items, 0)}` 这种**手册推荐的兜底写法**
    # 拿到方法对象（非 None、非空，`default()` 原样返回）——静默错值。
    #
    # 代价（已测量，可接受）：模板里不能再写 `d.keys()` / `d.get('k')` 这种
    # **dict 方法的属性调用**。全仓库 grep 过：**0 处**模板这么写
    # （手册教的取值写法一律是 `d['k']` 与 `default(...)`）。
    #
    # 下划线开头的名字一律交回 `super()`——沙箱的 `is_safe_attribute` 才是防线，
    # 这里不能开后门。
    def getattr(self, obj: Any, attribute: str) -> Any:
        """属性访问 `a.b`：Mapping 上先按键取，取不到即未定义。"""
        if not attribute.startswith("_"):
            if _is_mapping(obj):
                try:
                    return obj[attribute]
                except (KeyError, TypeError, LookupError):
                    return _MissingKey(
                        fallback=getattr(obj, attribute, None), obj=obj, name=attribute
                    )
            if _is_mutable_container(obj) and attribute not in _READONLY_CONTAINER_ATTRS:
                # 可变容器上只放行只读属性（见 _READONLY_CONTAINER_ATTRS 的说明）
                return _MissingKey(fallback=None, obj=obj, name=attribute)
        return super().getattr(obj, attribute)

    def getitem(self, obj: Any, argument: Any) -> Any:
        """下标访问 `a[b]`：与 `getattr` 同语义，且**不回退到内建 getattr**。"""
        if _is_mapping(obj) and not (
            isinstance(argument, str) and argument.startswith("_")
        ):
            try:
                return obj[argument]
            except (KeyError, TypeError, LookupError):
                return _MissingKey(
                    fallback=getattr(obj, argument, None) if isinstance(argument, str) else None,
                    obj=obj,
                    name=argument,
                )
        return super().getitem(obj, argument)


# 注意：variable_start/end 改成 ${ } 后，Jinja2 的注释 {# #}、块 {% %} 仍然有效
# 这里把 block_start_string 设成一个生僻字符串，等效于禁用 {% %}
_SAFE_ENV = MockSandboxedEnvironment(
    variable_start_string="${",
    variable_end_string="}",
    block_start_string="<%nop_block%>",
    block_end_string="<%/nop_block%>",
    comment_start_string="<%nop_comment%>",
    comment_end_string="<%/nop_comment%>",
    # 用 _LoudUndefined 而非 StrictUndefined：见那边的说明（`__repr__` 也要抛）
    undefined=_LoudUndefined,
    autoescape=False,
    # 自动 trim 多余空白
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


#: Jinja 默认塞进 `env.globals` 的模板全局名（`range` 除外 —— 那是**平台自己**注册的，
#: 手册里有）。这些一律清掉。
#:
#: ## 为什么清（2026-10-16 审计）
#:
#: 它们**可达但没有任何文档**：`${dict(a=1)}`、`${lipsum(2)}`、`${cycler}`、
#: `${joiner}`、`${namespace()}` 全都能渲染，而手册、AI 系统提示词、前端补全、
#: 全部测试里**一处都没提**（全仓 grep 0 处）。留着就是"能写、查不到、也不知道
#: 以后还会不会变"的暗面 —— 用户/模型只能靠猜，而猜错不报错。
#:
#: 平台对外的模板语言只认手册里教的名字（函数库面板 + `${request.*}` / `${vars.*}`
#: / `${path*}` 这几套命名空间），这是"手册即契约"的必然要求。
#:
#: ⚠️ 清掉是**能力移除**（loud 而非静默）：写 `${dict(a=1)}` 现在会报「变量未定义」。
#: 替代写法：造对象用 `$set`，造假文本用 `${faker.text()}`。
_JINJA_DEFAULT_GLOBALS = ("cycler", "dict", "joiner", "lipsum", "namespace")

for _g in _JINJA_DEFAULT_GLOBALS:
    _SAFE_ENV.globals.pop(_g, None)


def get_env() -> MockSandboxedEnvironment:
    """获取全局共享的沙箱环境。"""
    return _SAFE_ENV


@pass_environment
def _do_attr(environment: "MockSandboxedEnvironment", obj: Any, name: Any) -> Any:
    """`|attr('x')` 与 `a.x` **同语义**（Mapping 上字段优先）。

    ⚠️ Jinja 自带的 `do_attr` 用的是**内建 `getattr`**，不走 `environment.getattr`，
    于是 `|attr` 成了字段优先的唯一缺口（2026-10-16 对抗验证实测）：

        ${request.json|attr('items')}  ->  '<built-in method items of dict object at 0x...>'

    同一个静默错值，而且 `routers/mock.py::_header_expr_known` 认这段表达式，
    错值（连**堆地址**一起）会**写进真实 HTTP 响应头**——正是本次修复要消灭的那条路径。
    `map(attribute=)` / `selectattr` / `groupby` / `sort(attribute=)` 走的是
    `environment.getattr`，本来就没问题；缺的只有 `do_attr` 这一个函数。

    ⚠️ 与 Jinja 原版的**已知差异**（2026-10-16 对抗验证实测）：`environment.getattr`
    对 `_` 开头的名字走 `SandboxedEnvironment.getattr`，而它有一条 `obj[attribute]`
    回退、**不做** `is_safe_attribute` 检查，于是 `request.json|attr('_priv')` 会拿到
    键值（Jinja 原版 `do_attr` 给的是 undefined）。dunder 仍被拦（`|attr('__class__')`
    → sandbox_violation）。净效果是 `|attr` 与 `.` / `[]` **一致**（后两者基线就返回键值），
    不构成新逃逸，但「没有放宽」这个说法不成立，如实记在这里。
    """
    try:
        name = str(name)
    except UnicodeError:
        return environment.undefined(obj=obj, name=name)
    return environment.getattr(obj, name)


#: 覆盖 Jinja 自带的 `attr` 过滤器（`do_attr`）。理由见 `_do_attr` 的 docstring。
_SAFE_ENV.filters["attr"] = _do_attr


@lru_cache(maxsize=4096)
def find_syntax_error(expr: str) -> str | None:
    """表达式有没有**语法错**？有则返回 jinja 的消息，否则 None。

    供**静态校验**用：只 `compile_expression`、**不求值** —— 所以它 sound 且零副作用，
    能让静态侧与引擎的 `template_syntax_error` 同口径（2026-10-17 审计：
    引擎会报语法错而 lint/validate 一条都不报）。

    ⚠️ **带缓存**（2026-10-17 第 5 轮审计 N-9）：`compile_expression` 实测约
    0.16 ms/次，而模板里同一个表达式会重复很多次（`faker.name()` 出现在几十个字段），
    312 KB / 2 万个表达式的模板要走 **4.2 s**，而 `/template/validate` 是 `async def`
    → 那几秒里**整个事件循环被占住**（所有用户的请求一起卡）。
    判据是**纯函数**（只依赖表达式文本 + 固定的环境配置），所以缓存安全；
    `maxsize` 有界，避免用任意用户输入把内存撑爆。
    """
    from jinja2.exceptions import TemplateSyntaxError

    try:
        _SAFE_ENV.compile_expression(expr)
    except TemplateSyntaxError as e:
        return e.message
    except Exception:  # noqa: BLE001 —— 编译期的其它异常也算"静态判不了"，不误报
        return None
    return None


#: `**` 闸：常量指数的绝对值上限（见 `_pow_bomb_reason` 的说明）。
_POW_MAX_LITERAL_EXP = 100_000

#: 重复闸：`"x" * N` / `[0] * N` 里**常量** N 的上限（见 `_pow_bomb_reason` 的说明）。
#:
#: ⚠️ 取值必须**高于平台自己的输出上限** `engine._MAX_OUTPUT_CHARS`（1_000_000）——
#: 否则会把"平台本来就允许算、由输出上限兜住"的模板改成另一个错误码：实测
#: `'x' * 2000000` 原先报 `output_too_large`，我第一版把闸设成 10 万，它变成
#: `expression_error`，`tests/test_engine_guard.py::test_output_capped` 当场变红。
#: 10M 字符的计算只要 ~50 ms，之后的 `output_too_large` 照旧生效；而真正的炸弹
#: （`10**8` 以上）会被这里立刻拒绝。
_REPEAT_MAX_LITERAL = 10_000_000


def _literal_sequence(node: ast.AST) -> str | bytes | list | None:
    """AST 节点若是一个**字面序列**（字符串/字节串/**列表/元组字面量**），返回一个代表值。

    ⚠️ 必须含列表/元组（2026-10-17 第 12 轮自查）：第一版只认 str/bytes，于是
    `[0]*10**8` 从闸里漏过去 —— 我自己的探针真跑了一次，800 MB 内存把进程 OOM 掉了
    （exit 137）。元素本身是不是常量不重要，只关心"重复一个已知长度的字面序列"。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [0] * len(node.elts)
    return None


def _literal_number(node: ast.AST) -> int | float | None:
    """AST 节点若是一个**字面数字**，返回它的值（含负号）。

    ⚠️ 必须折叠 `-999999999` / `(-1)` 这种 `UnaryOp(USub, Constant)` 形态
    （2026-10-17 第 12 轮自查：第一版只认 `ast.Constant`，于是 `10**-999999999`
    和 `(-1)**999999999` 被误判成"非常量指数"而误伤）。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
    ):
        return -node.operand.value
    return None


@lru_cache(maxsize=4096)
def _pow_bomb_reason(expr: str) -> str | None:
    """表达式里有没有"会算很久**且持有 GIL**"的幂运算？有则返回原因。

    ⚠️ 为什么必须有这道闸（2026-10-17 第 12 轮审计 F1 实测）：`budget.check_budget()`
    是**协作式**的，只在渲染循环里检查 —— **单条表达式内部没有检查点**。
    `{"a": "${10**100000000}"}` 的全部成本在 CPython `long_pow` 这一次 C 调用里：
    预算一次都不触发，而且**持有 GIL** → 事件循环、所有线程、所有用户一起冻住。实测：

        10**5000000      3.3 s（4300 位整数转字符串上限）
        10**20000000    29.6 s
        10**100000000  302.5 s        ← 预算 5 s，实际 302 s

    而 `/mock/...` 是**免认证公开**端点、模板来自用户可控的 `response_body`
    → 一个匿名请求就能全站冻结几分钟（位数再加一位进入小时级）。

    判据（保守，只拦"必然爆炸"的形状）：
    - 常量指数且 `abs > _POW_MAX_LITERAL_EXP` → 拦（`10**100000000`）
    - 常量底数 `abs > 1` 且指数**不是**小常量 → 拦（`10**request.json.n`）
    其余放行（`2**10` / `request.json.n ** 2` 这类正常用法不受影响）。
    """
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None                      # 不是 Python 语法 → 交给 jinja 自己报错
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow)):
            continue
        exp = _literal_number(node.right)
        base = _literal_number(node.left)
        if exp is not None and isinstance(exp, int):
            # 只有**底数确实会增长**时才是炸弹：`1**10**9` 结果是 1、`0.5**10**9` 是 0.0
            # （浮点溢出与指数无关，很快）、`10**-10**9` 是 0 —— 都无害
            # （第一版只看指数大小，把这三类全误伤了，被双向用例抓到）。
            _base_grows = base is None or (isinstance(base, int) and abs(base) > 1)
            if exp > _POW_MAX_LITERAL_EXP and _base_grows:
                return f"指数 {exp} 太大（上限 {_POW_MAX_LITERAL_EXP}）"
            continue
        # ⚠️ 只拦**整数**底数：浮点幂会迅速溢出成 `inf`（`2.0**10**8` 立刻返回 inf，
        # 耗时与指数无关），所以 `2.0 ** request.json.n` 是无害的，不能误伤
        # （第一版把 float 也拦了，被自己的双向用例当场抓到）。
        if base is not None and isinstance(base, int) and abs(base) > 1:
            return f"整数底数 {base} 配非常量指数，可能算出天文数字"
        # 注意：`2 ** request.json.n`（小整数底数 + 变量指数）**也**会被拦 —— 这是
        # 有意的保守取舍：`2**10**8` 是 3000 万位的大数、同样会冻住服务，而静态阶段
        # 拿不到 n 的值。代价是"算 2 的 n 次方"这种用法被禁（罕见，可用字符串/查表替代）。
    for node in ast.walk(tree):
        # 重复：`"x" * N` / `[0] * N` —— 同类的"单步就很大"（一次 C 级分配，持 GIL）。
        # 实测 `"a"*10**9` 7.4 s、`[0]*10**8` 3.2 s，预算同样一次都不触发。
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult)):
            continue
        for seq_node, n_node in ((node.left, node.right), (node.right, node.left)):
            seq = _literal_sequence(seq_node)
            n = _literal_number(n_node)
            if seq is not None and n is not None and n > _REPEAT_MAX_LITERAL:
                return f"把 {len(seq)} 个字符的元素重复 {n} 次太大（上限 {_REPEAT_MAX_LITERAL}）"
        # ⚠️ 已知残留：乘数是**变量**时（`"x" * request.json.n`）拦不住 —— 那是常见的
        # padding 写法，静态阶段拿不到 n 的值，拦它会误伤正常模板。要在运行时兜住只能
        # 在子进程里跑（能 kill），属更大的改动。
    return None


def eval_expression(expr: str, ctx: dict[str, Any]) -> Any:
    """直接求值一个 Jinja2 表达式（不走模板字符串），返回原生类型。

    用法：eval_expression("random_int(1,5) + 1", {"random_int": ...}) -> 4
    """
    _bomb = _pow_bomb_reason(expr)
    if _bomb:
        raise TemplateRenderError(
            "expression_error",
            f"表达式里的幂运算被拒绝：{_bomb}。"
            "（超大幂会在一次 C 调用里算很久并**占住整个服务**，所以直接拒绝；"
            "确实需要大数请改用字符串/查表。）",
        )
    try:
        compiled = _SAFE_ENV.compile_expression(expr, undefined_to_none=False)
        result = compiled(**ctx)
    except TemplateSyntaxError as e:
        message = f"表达式语法错误：{e.message}"
        # 高频误用引导：$if / $switch 分支的条件里误包了 ${...}
        # （${} 只用于"值"位置；指令条件处直接写表达式本身）
        if expr.lstrip().startswith("$"):
            message += "；条件表达式里不要再包 ${...}——直接写表达式本身，"
            message += "例如 \"$if\": \"request.query.plan == 'pro'\""
        raise TemplateRenderError(
            "template_syntax_error",
            message,
            original=e,
        ) from e
    except UndefinedError as e:
        raise TemplateRenderError(
            "undefined_variable",
            friendly_undefined_error(expr, ctx),
            original=e,
        ) from e
    except SecurityError as e:
        raise TemplateRenderError(
            "sandbox_violation",
            f"沙箱拦截了不安全的访问：{e}",
            original=e,
        ) from e
    except Exception as e:  # 调用内置函数时的 ValueError / TypeError 等
        raise TemplateRenderError(
            "expression_error",
            f"表达式求值失败：{e}",
            original=e,
        ) from e

    # compile_expression 返回的 Undefined 对象只有在被访问 / 转字符串时才报错；
    # 主动触发一次，让"未定义变量"提前抛出，避免上层拿到 Undefined 继续处理
    from jinja2.runtime import Undefined

    if isinstance(result, Undefined):
        try:
            # 任何强制操作都会触发 UndefinedError
            str(result)
        except UndefinedError as e:
            raise TemplateRenderError(
                "undefined_variable",
                friendly_undefined_error(expr, ctx),
                original=e,
            ) from e
        except SecurityError as e:
            raise TemplateRenderError(
                "sandbox_violation",
                f"沙箱拦截了不安全的访问：{e}",
                original=e,
            ) from e
    return result
