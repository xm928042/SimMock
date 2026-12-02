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
import functools
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from jinja2 import StrictUndefined, pass_environment
from jinja2.exceptions import (
    SecurityError,
    TemplateSyntaxError,
    UndefinedError,
)
from jinja2.runtime import Undefined
from jinja2.sandbox import (
    SandboxedEnvironment,
    SandboxedEscapeFormatter,
    SandboxedFormatter,
)
from markupsafe import Markup

from app.template.errors import TemplateRenderError, en_of, undefined_hint


#: 模板里允许在**可变内建容器**（list / set）上访问的属性：只读的那些。
#:
#: 为什么需要：`_MissingKey` 只对 **Mapping** 生效，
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


_CONCRETE_NON_MAPPING = (str, int, float, bool, list, tuple, set, type(None))
_CONCRETE_NON_MUTABLE_CONTAINER = (dict, str, int, float, bool, tuple, type(None))


def _is_mutable_container(obj: Any) -> bool:
    """list / set（可变内建容器）。同 `_is_mapping`，只碰 `type(obj)`。"""
    t = type(obj)
    if t is list or t is set:
        return True
    if t in _CONCRETE_NON_MUTABLE_CONTAINER:
        return False
    return issubclass(t, (list, set))


def _is_mapping(obj: Any) -> bool:
    """`isinstance(obj, Mapping)` 的**安全**版本。

    走 `type(obj)` 只碰类、不碰实例，对任何自定义 `__getattr__` 都免疫。
    """
    t = type(obj)
    if t is dict:
        return True
    if t in _CONCRETE_NON_MAPPING:
        return False
    return issubclass(t, Mapping)


#: 缺键时**允许**落到真方法的 dict 方法：**只读**的那些。
#:
#: ## 为什么必须收成白名单
#:
#: `_MissingKey.__call__` 的转发本意只有一个：保住手册 §7.2 教的
#: `default(vars.my_ns, {}).get('k', 'N/A')`。但"转发到真方法"会把**可变**方法
#: 一起放进来，于是模板能改 ctx，而且**跨占位符可观察**：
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

        ## 为什么需要

        Jinja 的 `StrictUndefined` 刻意让 `__repr__` 不抛（为了调试可读性），
        但 `str()` 一个**容器**用的是元素的 `repr` —— 于是：

            ${[nope_var]|string} -> '[Undefined]' （静默错值，会进响应体）
            ${nope_var|string} -> 报错 （顶层，正常）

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
                响应头且不记 warning。抛 AttributeError 两个目的都达到：
                `hasattr(proxy, "jinja_pass_arg")` → False（探测照常工作）
                模板里写 `${x.jinja_foo}` → Jinja 回退到 `obj['jinja_foo']` → 抛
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
        `test_sandbox_still_blocks_underscore_access` 仍然全绿；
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
    # 实测：`${request.json.items}` 在请求体真有 `items` 字段时渲染成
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
            # ⚠️ **按宽度分配的字符串方法**要钳上界：
            # `.ljust/.rjust/.zfill/.center/.expandtabs` 是**字符串方法**不是 Jinja 过滤器，
            # 宽度过滤器那套一个都覆盖不到 —— 实测 `'x'.ljust(10**9)` 1e9 字符 / 1002 MB，
            # 而且**只在求值完成后**才撞 `_MAX_OUTPUT_CHARS`（内存早已分配）。
            if isinstance(obj, str):
                cap = _STR_METHOD_WIDTH_LIMITS.get(attribute)
                if cap is not None:
                    return _bounded_str_method(super().getattr(obj, attribute), cap)
            if _is_mutable_container(obj) and attribute not in _READONLY_CONTAINER_ATTRS:
                # 可变容器上只放行只读属性（见 _READONLY_CONTAINER_ATTRS 的说明）
                return _MissingKey(fallback=None, obj=obj, name=attribute)
        return super().getattr(obj, attribute)

    def format_string(
        self,
        s: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        format_func: Any = None,
    ) -> str:
        """保留 Jinja2 SandboxedFormatter 拦截能力，同时限制大宽度格式化（D-1 / D-2）。"""
        formatter: SandboxedFormatter
        if isinstance(s, Markup):
            formatter = _BoundedSandboxedEscapeFormatter(self, escape=s.escape)
        else:
            formatter = _BoundedSandboxedFormatter(self)
        if format_func is not None and getattr(format_func, "__name__", None) == "format_map":
            if len(args) != 1 or kwargs:
                raise TypeError(
                    "format_map() takes exactly one argument"
                    f" {len(args) + (kwargs is not None)} given"
                )
            kwargs = args[0]
            args = ()
        rv = formatter.vformat(s, args, kwargs)
        return type(s)(rv)

    def call_binop(
        self, context: Any, operator: str, left: Any, right: Any
    ) -> Any:
        """拦截 `%` 格式化操作符，拒绝巨大静态/动态 `*` 宽度（D-2）。"""
        if operator == "%" and isinstance(left, str):
            _reject_huge_percent_args(left, right)
        return super().call_binop(context, operator, left, right)

    def getitem(self, obj: Any, argument: Any) -> Any:
        """下标访问 `a[b]`：与 `getattr` 同语义，且**不回退到内建 getattr**。"""
        if (
            isinstance(obj, str)
            and isinstance(argument, str)
            and not argument.startswith("_")
        ):
            cap = _STR_METHOD_WIDTH_LIMITS.get(argument)
            if cap is not None:
                return _bounded_str_method(super().getattr(obj, argument), cap)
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
#: ## 为什么清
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
        于是 `|attr` 成了字段优先的唯一缺口：

            ${request.json|attr('items')} -> '<built-in method items of dict object at 0x...>'

        同一个静默错值，而且 `routers/mock.py::_header_expr_known` 认这段表达式，
        错值（连**堆地址**一起）会**写进真实 HTTP 响应头**——正是本次修复要消灭的那条路径。
        `map(attribute=)` / `selectattr` / `groupby` / `sort(attribute=)` 走的是
        `environment.getattr`，本来就没问题；缺的只有 `do_attr` 这一个函数。

        ⚠️ 与 Jinja 原版的**已知差异**：`environment.getattr`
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

#: 实测 1.4 s / >1.6 GB，而它同样在一次调用内部、协作式预算查不到）。
_FILTER_WIDTH_LIMITS = {"center": 10_000, "indent": 10_000, "wordwrap": 10_000}

#: **按宽度分配内存的字符串方法** → 宽度上限：`.ljust/.rjust/.zfill/
#: .center/.expandtabs` 是**字符串方法**不是 Jinja 过滤器，`_FILTER_WIDTH_LIMITS` 一个都
#: 覆盖不到 —— 实测 `'x'.ljust(10**9)` 1e9 字符 / 1002 MB，且只在**求值完成后**才撞
#: `_MAX_OUTPUT_CHARS`（内存早已分配）。`.format` 同族（`'{:>1000000000}'.format('x')`）。
_STR_METHOD_WIDTH_LIMITS = {
    "ljust": 10_000, "rjust": 10_000, "zfill": 10_000, "center": 10_000, "expandtabs": 10_000,
}

_MAX_FORMAT_WIDTH = 1_000_000
_FORMAT_SPEC_NUM_RE = re.compile(r"\d+")
_PERCENT_STAR_RE = re.compile(r"%(?:\([^)]+\))?[-+ #0]*(?:\*|\d*\.\*)")

#: 格式串里的**巨大宽度**（`{:>1000000000}` / `{1:>1000000000}` / `%1000000000s` / `%(a)1000000000s`）。
_FORMAT_WIDTH_RE = re.compile(
    r"(?:\{[^}]*:[^{}]*?\d{7,}|%(?:\([^)]+\))?[-+ #0]*(?:\d{7,}|(?:\d*|\*)\.\d{7,}))"
)


def _huge_format_error() -> TemplateRenderError:
    return TemplateRenderError(
        "expression_error",
        "格式串里的宽度太大（上千万级），会一次分配 GB 级字符串，已拒绝。",
        message_en=(
            "The width in the format string is too large (tens of millions); "
            "it would allocate a gigabyte-scale string in one go, so it was rejected."
        ),
    )


def _reject_huge_format(fmt: object) -> None:
    """格式串里有"上千万级"宽度 → 抛结构化错误（`'{:>1000000000}'` / `'%1000000000s'`）。"""
    if _format_width_too_big(fmt):
        raise _huge_format_error()


def _reject_huge_percent_args(fmt: object, args: object, *, kwargs: dict[str, Any] | None = None) -> None:
    """同时拦截 `%` / `|format` 的静态大宽度与 `*` 动态整型宽度（D-2）。"""
    _reject_huge_format(fmt)
    if not isinstance(fmt, str) or not _PERCENT_STAR_RE.search(fmt):
        return
    candidates: list[Any] = []
    if isinstance(args, (tuple, list)):
        candidates.extend(args)
    elif args is not None:
        candidates.append(args)
    if kwargs:
        candidates.extend(kwargs.values())
    for item in candidates:
        if isinstance(item, dict):
            candidates_inner = item.values()
        else:
            candidates_inner = (item,)
        for v in candidates_inner:
            if isinstance(v, int) and not isinstance(v, bool) and abs(v) >= _MAX_FORMAT_WIDTH:
                raise _huge_format_error()


class _BoundedFormatMixin:
    """对 vformat 与最终 format_spec（含嵌套 `{0:>{1}}` 展开后）双重限幅。"""

    def vformat(self, format_string: str, args: Any, kwargs: Any) -> str:
        _reject_huge_format(format_string)
        return super().vformat(format_string, args, kwargs)  # type: ignore[misc]

    def format_field(self, value: Any, format_spec: str) -> str:
        if isinstance(format_spec, str):
            for tok in _FORMAT_SPEC_NUM_RE.findall(format_spec):
                if int(tok) >= _MAX_FORMAT_WIDTH:
                    raise _huge_format_error()
        return super().format_field(value, format_spec)  # type: ignore[misc]


class _BoundedSandboxedFormatter(_BoundedFormatMixin, SandboxedFormatter):
    pass


class _BoundedSandboxedEscapeFormatter(_BoundedFormatMixin, SandboxedEscapeFormatter):
    pass


def _bounded_filter_format(fn):
    """`|format` 的包装，校验格式串宽度及动态 `*` 宽度。"""

    @functools.wraps(fn)
    def _limited(value, *args, **kwargs):
        _reject_huge_percent_args(value, args, kwargs=kwargs or None)
        for a in args:
            _reject_huge_format(a)
        return fn(value, *args, **kwargs)

    return _limited


def _format_width_too_big(fmt: object) -> bool:
    """格式串里有没有"上千万级"的宽度？（`'{:>1000000000}'` / `'%1000000000s'`）"""
    return isinstance(fmt, str) and bool(_FORMAT_WIDTH_RE.search(fmt))


def _bounded_str_method(fn, cap):
    """把字符串宽度方法包一层宽度上界。

        ⚠️ **`fn` 是绑定方法**（`obj.center`，接收者已绑定），所以调用时
        **第一个位置参数就是宽度**，不是接收者。第一版签名写成
        `_limited(value, *args)` 把宽度当成了 `value`，于是 `args` 恒为空、
        `if args:` 永假 → **一次都没钳**。
        而且不传宽度时 `'x'.center()` 会因为缺 `value` 直接抛 TypeError —— 坏了两头。

        正确形态：直接吃 `*args`，`args[0]` 就是宽度。
    """

    @functools.wraps(fn)
    def _limited(*args, **kwargs):
        if args:
            width = args[0]
            if not isinstance(width, int):
                return fn(*args, **kwargs)             # 非整数照旧报错（别静默接受）
            if width > cap:
                args = (cap, *args[1:])
        if "tabsize" in kwargs:
            tabsize = kwargs["tabsize"]
            if not isinstance(tabsize, int):
                return fn(*args, **kwargs)
            if tabsize > cap:
                kwargs = {**kwargs, "tabsize": cap}
        return fn(*args, **kwargs)

    return _limited


def _wrap_width_limited(name: str, fn):
    """把"按宽度分配"的过滤器包一层宽度上界（钳制，不报错 —— 与 text/binary 同口径）。

        ⚠️ 包装**必须按 `jinja_pass_arg` 分两种**：Jinja 这版里
        `center` / `indent` **不是** env-passing（签名就是 `(value, width)`），而 `wordwrap` 是。
        第一版一律用 `@pass_environment` 包 → 多塞了一个 env 参数 → `do_center() takes from 1
        to 2 positional arguments but 3 were given`，把 `|center` 整个弄坏了。
    """
    cap = _FILTER_WIDTH_LIMITS[name]
    pass_arg = getattr(fn, "jinja_pass_arg", None)

    def _shrink(value):
        # ⚠️ **不做 int() 强转**：第一版 `min(int(v), cap)` 把
        # `|center(20.7)` / `|center('20')` 从"响亮的报错"变成"静默截断"（基线是报错）。
        # 只钳**本来就是整数**的值，其余原样传给原函数（该报错就报错）。
        return cap if isinstance(value, int) and value > cap else value

    def _clamp(args, kwargs):
        # ⚠️ **kwargs 也要钳**：第一版只处理位置参数，于是
        # `'x'|center(width=10**9)` 直通 —— 实测 16.5 s / 1920 MB（基线 3883 MB）。
        if args:
            args = (_shrink(args[0]), *args[1:])
        for key in ("width", "length", "size"):
            if key in kwargs:
                kwargs = {**kwargs, key: _shrink(kwargs[key])}
        return args, kwargs

    if pass_arg:

        @pass_environment
        def _limited(env, value, *args, **kwargs):
            args, kwargs = _clamp(args, kwargs)
            return fn(env, value, *args, **kwargs)

    else:

        def _limited(value, *args, **kwargs):
            args, kwargs = _clamp(args, kwargs)
            return fn(value, *args, **kwargs)

    _limited.__name__ = getattr(fn, "__name__", name)
    return _limited


#: `|format` 单独处理：它的"宽度"藏在**格式串**里，不是位置参数。
if _SAFE_ENV.filters.get("format") is not None:
    _SAFE_ENV.filters["format"] = _bounded_filter_format(_SAFE_ENV.filters["format"])

for _fname in _FILTER_WIDTH_LIMITS:
    _orig = _SAFE_ENV.filters.get(_fname)
    if _orig is not None:
        _SAFE_ENV.filters[_fname] = _wrap_width_limited(_fname, _orig)


#: 表达式编译缓存容量。0 = 关闭；默认 4096 条，按表达式文本做 key。
#: 编译产物与 ctx 无关、无状态，可跨请求/线程复用；放在渲染子进程内，
#: 不占主进程内存（见 `render_isolated`）。
def _read_expr_cache_size() -> int:
    raw = os.getenv("SIMMOCK_EXPR_CACHE_SIZE", "4096")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 4096


_EXPR_CACHE_SIZE = _read_expr_cache_size()


@lru_cache(maxsize=max(1, _EXPR_CACHE_SIZE))
def _compile_expression_cached(expr: str):
    """按表达式文本缓存 Jinja 编译产物；语法错误由 lru_cache 自然不缓存。"""
    return _SAFE_ENV.compile_expression(expr, undefined_to_none=False)


def clear_expression_cache() -> None:
    """清空表达式编译缓存（测试/热更新用）。"""
    _compile_expression_cached.cache_clear()


@lru_cache(maxsize=4096)
def find_syntax_error(expr: str) -> tuple[str, str] | None:
    """表达式有没有**语法错**？有则返回 `(中文, 英文)` 文案对，否则 None。

        供**静态校验**用：只 `compile_expression`、**不求值** —— 所以它 sound 且零副作用，
        能让静态侧与引擎的 `template_syntax_error` 同口径。

        ⚠️ **返回二元组而不是单条字符串**：诊断文案要中英双列，且分类判据只写一遍
        （`_pow_bomb_reason` 的病因分幂 / 重复 / 格式串宽度，英文不能另抄一份分类）。
        语法错分支：中文用原有的中文框，英文用 Jinja 的 `e.message` 原文。

        ⚠️ **带缓存**：`compile_expression` 实测约
        0.16 ms/次，而模板里同一个表达式会重复很多次（`faker.name()` 出现在几十个字段），
        312 KB / 2 万个表达式的模板要走 **4.2 s**，而 `/template/validate` 是 `async def`
        → 那几秒里**整个事件循环被占住**（所有用户的请求一起卡）。
        判据是**纯函数**（只依赖表达式文本 + 固定的环境配置），所以缓存安全；
        `maxsize` 有界，避免用任意用户输入把内存撑爆。
    """
    from jinja2.exceptions import TemplateSyntaxError

    # ⚠️ **静态侧也要过闸**：`find_syntax_error` 只
    # `compile_expression`，而 **Jinja 在编译期就对 `**` 做常量折叠** —— 于是同一颗炸弹在
    # `/template/validate`（编辑器每次校验都调）与 `lint_template`（AI 循环）里原样引爆，
    # 而且**一条问题都不报**：实测 `10**10000000` 在 `_walk_validate` 里 14.4 s、
    # `10**100000000` >120 s（渲染路径量到的是 302 s），三处口径还不一致
    # （引擎拒绝 / validate 报 clean / lint 返回 None）。
    # 闸是纯函数且带缓存，这里直接复用 —— 一处修完同时消掉"静态侧卡死"与"三处不一致"。
    _bomb = _pow_bomb_reason(expr)
    if _bomb:
        return f"表达式被拒绝：{_bomb.zh}", f"Expression rejected: {_bomb.en}"

    try:
        _SAFE_ENV.compile_expression(expr)
    except TemplateSyntaxError as e:
        # 中文位保留原有措辞（中文框 + Jinja 原文），英文位只给 Jinja 原文。
        return f"表达式语法错误：{e.message}", e.message
    except Exception:  # noqa: BLE001 —— 编译期的其它异常也算"静态判不了"，不误报
        return None
    return None


#: `**` 闸：估算出的**结果规模**上限（位）。
_POW_MAX_RESULT_BITS = 1_000_000
#: `Mult` 折叠的**结果**上界 —— 与 `_FOLD_MAX_ABS`（因子上界）不同，见 `_fold`。
_FOLD_MAX_RESULT = 10**12


class _TooBig:
    """`_fold` 的"折得出、但结果超过 `_FOLD_MAX_RESULT`"哨兵。

        ⚠️ **必须与 `None`（折不动，含未知变量）区分开**：
        闸的判据是"另一侧折不出数字 → 按未知序列拒"，而 `_repeat_reason_loose` 对
        `None` 是 `continue`（放行）。如果超界也返回 `None`，那么**恰好在
        `_FOLD_MAX_RESULT` 之上**的表达式就落进"折不动"分支被放行：
          `'a' * (1000000*1000000)` = 1e12 → 折得出 → 拒
          `'a' * (1000000*1000001)` = 1.000001e12 → 折不出 → **放行**（0.13s 内 >1GB）
        两棵树实测（pre 与我的版本）就是这个悬崖。
    """

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 只为调试可读
        return "<too-big>"


_TOO_BIG = _TooBig()


@dataclass(frozen=True)
class _BigNum:
    """大整数写进文案的**双语安全形式**：一次判据产出两半，英文位不带汉字。"""

    zh: str
    en: str


def _fmt_big(n: int) -> _BigNum:
    """把可能**极大**的整数安全地写进文案。

        ⚠️ CPython 3.11+ 的 int→str 有 **4300 位**上限：`f"{10**10000}"` 会**在报错
        路径里再抛一个 `ValueError`**，而 `_pow_bomb_reason` 的调用在 `eval_expression`
        的 `try` **之外**、`render_body_with_fallback` 只 catch `TemplateRenderError`
        → **裸 500 且 write_log 不执行**。
        `bit_length()` 是 O(1)（只读 size 字段），所以先看位数再决定怎么格式化。

        ⚠️ 返回两半而不是一个字符串：`zh` 半与旧文案逐字一致；`en` 半不能带汉字，用 `about`。
    """
    bits = n.bit_length()
    if bits <= 128:                      # ≤ 39 位十进制，随便 str
        s = str(n)
        return _BigNum(s, s)
    exp = int(bits * 0.30103)
    return _BigNum(f"约 10^{exp}", f"about 10^{exp}")
#: 重复闸：字符串按**字符数**、列表/元组按**元素数**（Jinja 会把字面量重复**常量折叠**
#: 进生成源码，成本 ≈1 KB/元素，比字符串贵约三个数量级 —— 见 `_repeat_reason`）。
_REPEAT_MAX_CHARS = 10_000_000
_REPEAT_MAX_ELEMS = 10_000
#: 常量折叠的规模上限（折叠本身不能变成炸弹）。
_FOLD_MAX_ABS = 10_000

#: 解析失败时的**词法兜底**：`**` / `*` 后面直接跟大数字字面量。
_LEX_POW_RE = re.compile(r"\*\*\s*(\d[\d_]*)")
_LEX_MUL_RE = re.compile(r"(?<!\*)\*\s*(\d[\d_]*)(?!\d)")


def _strip_str_literals(expr: str) -> str:
    """把**字符串字面量的内容**抹掉（引号保留），供"文本层面扫运算符"用。

        ⚠️ 必须有它：词法兜底原来直接 `"**" in expr`，
        于是 `'**' ~ 'x'`（纯字符串拼接）也被当成幂运算拒绝。
    """
    out = list(expr)
    i, n = 0, len(expr)
    while i < n:
        if expr[i] in "\"'":
            quote = expr[i]
            i += 1
            while i < n:
                if expr[i] == "\\":
                    i += 2
                    continue
                if expr[i] == quote:
                    break
                out[i] = " "
                i += 1
        i += 1
    return "".join(out)


def _fold(node: ast.AST) -> int | float | None:
    """把**常量表达式**折叠成一个数（`2 ** (3-1)` → `2`、`2 ** 0.5` → `0.5`）。

        ⚠️ 必须有这一步：第一版只看"指数是不是 `Constant`
        字面量"，于是 `2 ** 0.5`（开平方）、`2 ** (3-1)`、`2 ** 3 ** 2`、`2 ** (2 ** 10)`
        全被判成"非常量指数"而拦掉 —— 8 条正常写法被误伤。

        ⚠️ 折叠**本身**必须有界：`10**100000000` 折一下就 302 秒。所以 `**` 只在
        `abs(base)` 与 `abs(exp)` 都 ≤ `_FOLD_MAX_ABS` 时才折。
    """
    if isinstance(node, ast.Constant):
        v = node.value
        # ⚠️ bool **不能排除**：`True` 就是 `1`，`True * 100000` = 100000。排除会让
        #    `SEQ * (True * N)` 里的 `(True * N)` 折不出来 → 外层序列乘法落进
        #    `[0] * (True * 10**9)` ≈ 1TB 生成源码；pre 与 a35e6e2 都拒绝）。
        return v if isinstance(v, (int, float)) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _fold(node.operand)
        if v is _TOO_BIG:
            return _TOO_BIG
        if v is None:
            return None
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.BinOp):
        a, b = _fold(node.left), _fold(node.right)
        if a is _TOO_BIG or b is _TOO_BIG:
            # ⚠️ **一律传播哨兵（fail-closed）**。
            # 曾经写成"`- / / // %` 可能让结果变小 → 返回 None"，但 `None` 在所有
            # 调用点都等于**放行**（闸瞎了），于是 `'a' * ((1000000*1000001) // 1)`
            # 放行 → 实测 1.000001e12 字符（1 TB，20 s 未完成）。语义等价的两种写法
            # 判定相反：`'a' * 10000010` 拒 / `'a' * ((1000000*1000001) // 100000)`
            # 代价：`'a' * ((big*big) // (big*big))` 这类极端构造会被误拒 —— 可接受，
            # 闸的立场是"宁可拒一个怪写法，不可放一个 1 TB"。
            return _TOO_BIG
        if a is None or b is None:
            return None
        try:
            if isinstance(node.op, ast.Pow):
                if abs(a) > _FOLD_MAX_ABS or abs(b) > _FOLD_MAX_ABS:
                    return None
                return a**b
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                # ⚠️ 乘法折叠的**成本是 O(1)**（与 `**` 完全不同：`10**100000000`
                #    折一下 302 秒），所以这里**不该**套用 `_FOLD_MAX_ABS`（因子上界）。
                # 实测：`_fold(2 * 50000000)` 因 50000000 > 10000 折不出来
                #    → `_seq_kind_and_len` 看不见 `'a' * (2 * 50000000)` 的规模
                #    → `_repeat_reason` 漏判，只剩 loose 里"内层纯数字被误杀"这条
                #    **偶然**路径兜着；那个误杀一修，整条表达式就放行了
                #    （`render_text("${[0] * (2 * 5000000)}")`：0.000s/48MB 拒绝
                #      → 23.7s/3531MB 才被输出上限拦下，成本已付完）。
                #    判据改成看**结果量级**：折得出就折，量级失控才放弃。
                r = a * b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.Div):
                return a / b
            if isinstance(node.op, ast.FloorDiv):
                # ⚠️ `//` / `%` 原先**没有分支** → 折不出来 → 闸看不见
                #     在 pre/old/new 三棵树**全部放行** >900MB，是存量盲区）。
                r = a // b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.Mod):
                r = a % b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.LShift):
                # ⚠️ 移位**本身**就是炸弹：`1 << 10**9` 要分配 1e9 bit —— 直接
                #    `a << b` 会把 `_fold` 自己变成炸弹。所以**先卡移位量**再算。
                if not isinstance(a, int) or not isinstance(b, int) or b < 0:
                    return None
                if b > 64:              # 2**64 ≈ 1.8e19，早已越过 _FOLD_MAX_RESULT
                    return _TOO_BIG
                r = a << b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.RShift):
                if not isinstance(a, int) or not isinstance(b, int) or b < 0:
                    return None
                return a >> b           # 只会变小，安全
            if isinstance(node.op, ast.BitOr):
                r = a | b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.BitAnd):
                r = a & b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
            if isinstance(node.op, ast.BitXor):
                r = a ^ b
                return r if abs(r) <= _FOLD_MAX_RESULT else _TOO_BIG
        except Exception:  # noqa: BLE001 —— 折叠失败就当折不了
            return None
        # 未识别的二元运算符（Python 将来新增）：两侧都是常量却算不出来 →
        # 保守当"太大"。**不许静默放行** —— 上面每一个 `//` / `%` / `<<` 盲区
        # 都是这么来的（都是"没有分支 → 返回 None → 闸当折不动 → 放行"）。
        return _TOO_BIG
    return None


@dataclass(frozen=True)
class _Reason:
    """规模闸命中的**双语原因**：分类判据只写一遍，`.zh` / `.en` 是同一次判断的两条文案。

    为什么不是两个平行的 `_reason` / `_reason_en` 函数：病因分类有幂 / 序列重复 /
    格式串宽度等多条分支，写两份必然漂移（中文侧修了、英文侧没修）。
    """

    zh: str
    en: str


def _pow_reason(node: ast.BinOp) -> _Reason | None:
    """一次 `a ** b` 的规模估算（按**结果位数上界**，不是指数大小）。

        ⚠️ 消息里**不能插值大整数**：CPython 3.11+ 的
        int→str 有 4300 位上限，`f"{10**100000000}"` 会**在报错路径里再抛一个 ValueError**
        （裸异常逃出 endpoint）。所以消息只报"约多少位"。
    """
    exp, base = _fold(node.right), _fold(node.left)
    if exp is _TOO_BIG or base is _TOO_BIG:
        # 操作数本身就是确凿的大数（如 `(1000000*1000001) ** 2`）→ 直接拒。
        # 不处理的话两者都落不进下面的 `isinstance(..., int)` 分支 → 放行。
        return _Reason(
            "幂运算的操作数是一个超过上限的大数，太大",
            "a power operand is a number beyond the limit, which is too large",
        )
    if exp is not None and isinstance(exp, float):
        # 浮点幂会迅速溢出成 inf（`2.0**10**8` 立刻返回 inf），耗时与指数无关 → 无害
        return None
    if exp is not None and isinstance(exp, int):
        if exp < 0:
            return None                 # 负指数 → 浮点，很快下溢成 0.0（`10**-10**9` 无害）
        if base is None:
            # 底数不是常量（来自请求体）→ 只能按**底数的物理上界**估：JSON 整数上限是
            # CPython 的 4300 位 int→str 限制，即约 14276 bit；再乘指数就是结果位数上界。
            # ⚠️ 阈值必须按这个上界反推：第一版写
            # `exp > 100_000`，而 `request.json.n ** 100000`（n 是 437 字节 JSON 里的
            # 430 位整数）实测 **101.5 s**、`** 10000` 也是 103 s —— 等于没断。
            # 14276 bit × 64 ≈ 91 万 bit，落在 `_POW_MAX_RESULT_BITS`（1e6）之内。
            if exp > 64:
                return _Reason(
                    "指数很大且底数不是常量，可能算出天文数字",
                    "the exponent is large and the base is not a constant; the result could be astronomically large",
                )
            return None
        if isinstance(base, int) and abs(base) > 1:
            bits = exp * base.bit_length()
            if bits > _POW_MAX_RESULT_BITS:
                # `bits` 可能是 10001 位整数（`10 ** (10**10000)`）→ 必须过 `_fmt_big`
                _digits = _fmt_big(bits // 3)
                # 不再写「约 {zh}」：`_fmt_big` 的大数半**自带**「约」
                # （旧文案会渲染成「约 约 10^N 位数字」）。空格配合两半都成立：
                # 精确值 →「的结果 123456 位数字」，大数 →「的结果 约 10^N 位数字」。
                return _Reason(
                    f"幂运算的结果 {_digits.zh} 位数字，太大",
                    f"the power result would have {_digits.en} digits, which is too large",
                )
        return None                     # 底数不增长（1/-1/0/浮点）或指数很小 → 无害
    if base is not None and isinstance(base, int) and abs(base) > 1:
        return _Reason(
            "整数底数配非常量指数，可能算出天文数字",
            "an integer base with a non-constant exponent could produce an astronomically large number",
        )
    return None


def _seq_kind_and_len(node: ast.AST) -> tuple[str, int] | None:
    """字面序列的 `(类型, 长度)`；`a * n` 递归求上界（**不求值**）。

        ⚠️ 必须递归：`[0]*1000000*1000000` 的左操作数是 `BinOp`，
        只看直接子节点就看不见它 —— 实测 1.9 s / >1.6 GB。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        return "str", len(node.value)
    if isinstance(node, (ast.List, ast.Tuple)):
        return "seq", len(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        for seq_node, n_node in ((node.left, node.right), (node.right, node.left)):
            inner = _seq_kind_and_len(seq_node)
            if inner is None:
                continue
            n = _fold(n_node)
            if n is _TOO_BIG:
                return inner[0], 10**13          # 确凿超界 → 直接给上界
            if n is not None and isinstance(n, int) and n > 0:
                kind, length = inner
                if length and n > 10**12 // length:      # 防上界本身溢出
                    return kind, 10**13
                return kind, length * n
    return None


#: "序列 × 大整数"里，非字面量一侧的**最坏长度**估计。
_UNKNOWN_SEQ_WORST = 1000


def _repeat_reason_loose(node: ast.BinOp) -> _Reason | None:
    """`非字面量序列 * 大整数` 的兜底判据。

        ⚠️ `_seq_kind_and_len` 只认字面量 —— 左操作数换成 Call/Filter/Subscript 就看不见：
        实测 `(('a'*1000)|upper)*10**6` 1.8 GB、`(('a'*1000)[0:1000])*10**6` 2.7 GB、
        `('ab'.replace('a','a'*1000))*10**6` 913 MB —— 而纯字面量形态 `'a'*10**9` 被拦。
        同一个语义两种写法两种结论，等于闸可以被"加一层函数调用"绕过。
        判据：另一侧是大整数常量、而这一侧不是**已知的小字面量** → 按最坏情况估（1000 字符）。
    """
    for seq_node, n_node in ((node.left, node.right), (node.right, node.left)):
        n = _fold(n_node)
        if n is _TOO_BIG:
            # 重复次数本身就是确凿的大数（折得出但超界）→ 直接拒。
            return _Reason(
                f"重复次数是一个超过 {_FOLD_MAX_RESULT} 的大数，太大",
                f"the repeat count is a number above {_FOLD_MAX_RESULT}, which is too large",
            )
        if n is None or not isinstance(n, int) or n <= _REPEAT_MAX_ELEMS:
            continue
        # ⚠️ 另一侧折叠出来是**数字**（int/float）→ 这是数值乘法，结果是数字、
        #    规模 O(1)、不分配序列内存。判据原先只看"这一侧是不是**已知的小字面量**"，
        #    没区分"数字"与"序列"，于是纯数字乘法 `10001 * 2` 也被当成
        #    `request.json.amount * 100000` 这类**真未知类型**仍拒，见下方说明）。
        if _fold(seq_node) is not None:
            continue
        inner = _seq_kind_and_len(seq_node)
        if inner is None:
            _count = _fmt_big(n)
            return _Reason(
                f"把一个长度未知的序列重复 {_count.zh} 次，"
                f"太大（上限 {_REPEAT_MAX_ELEMS}）",
                f"repeating a sequence of unknown length {_count.en} times "
                f"is too large (limit {_REPEAT_MAX_ELEMS})",
            )
    return None


def _repeat_reason(node: ast.BinOp) -> _Reason | None:
    """一次 `seq * n` 的规模估算。

        ⚠️ 字符串与列表/元组的**成本模型不同**：Jinja 在 parse 阶段就把
        字面量重复**常量折叠**进生成源码，实测 ≈1 KB/元素、`compile()` 随之变慢
        `[0]*1000000` 是 1.3 s / 929 MB，而 `"x"*9000000` 只要 0.07 s / 83 MB。
        所以列表/元组按**元素数**卡（`_REPEAT_MAX_ELEMS`），字符串按**字符数**卡。
    """
    info = _seq_kind_and_len(node)
    if info is None:
        return None
    kind, total = info
    if kind == "str" and total > _REPEAT_MAX_CHARS:
        return _Reason(
            f"重复出的字符串约 {total} 个字符，太大（上限 {_REPEAT_MAX_CHARS}）",
            f"the repeated string would be about {total} characters, which is too large (limit {_REPEAT_MAX_CHARS})",
        )
    if kind == "seq" and total > _REPEAT_MAX_ELEMS:
        return _Reason(
            f"重复出的列表约 {total} 个元素，太大（上限 {_REPEAT_MAX_ELEMS}）",
            f"the repeated list would be about {total} elements, which is too large (limit {_REPEAT_MAX_ELEMS})",
        )
    return None


def _static_str(node: ast.AST, *, depth: int = 0) -> str | None:
    """Fold constant string literals and simple `+` concatenations safely."""
    if depth > 16:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_str(node.left, depth=depth + 1)
        right = _static_str(node.right, depth=depth + 1)
        if left is not None and right is not None and len(left) + len(right) <= 4096:
            return left + right
    return None


def _mod_width_reason(node: ast.BinOp) -> _Reason | None:
    """Reject large static widths or constant `*` dynamic widths on `%` format ops."""
    fmt_str = _static_str(node.left)
    if fmt_str is None:
        return None
    if _format_width_too_big(fmt_str):
        return _Reason(
            "格式串里的宽度太大",
            "the width in the format string is too large",
        )
    if _PERCENT_STAR_RE.search(fmt_str):
        rhs = node.right
        if isinstance(rhs, (ast.Tuple, ast.List)):
            elts: Any = rhs.elts
        elif isinstance(rhs, ast.Dict):
            elts = rhs.values
        else:
            elts = (rhs,)
        for elem in elts:
            val = _fold(elem)
            if val is _TOO_BIG or (
                isinstance(val, int) and not isinstance(val, bool) and abs(val) >= _MAX_FORMAT_WIDTH
            ):
                return _Reason(
                    "格式串里的动态宽度太大",
                    "the dynamic width in the format string is too large",
                )
    return None


@lru_cache(maxsize=4096)
def _pow_bomb_reason(expr: object) -> _Reason | None:
    r"""表达式里有没有"会算很久**且持有 GIL**"的运算？有则返回 `(中文, 英文)` 原因。

        ⚠️ 为什么必须有这道闸：`budget.check_budget()`
        是**协作式**的，只在渲染循环里检查 —— **单条表达式内部没有检查点**。
        `{"a": "${10**100000000}"}` 的全部成本在 CPython `long_pow` 这一次 C 调用里：
        预算一次都不触发，而且**持有 GIL** → 事件循环、所有线程、所有用户一起冻住（302.5 s）。
        而 `/mock/...` 是**免认证公开**端点、模板来自用户可控的 `response_body`。

        1. **非字符串入参**：`json_ast` 会把 `$if` 的 JSON 值原样传进来（`{"$if": 1}`），
           而 `ast.parse(1)` 抛**裸 `TypeError`** → 逃出 `mock_entry` 的
           `except TemplateRenderError` → 匿名请求可触发裸 500 且不写日志。
        2. **解析失败不能 fail-open**：Jinja 语法不是 Python 子集 —— `~`（拼接）、
           关键字属性名（`.class` / `.global`）都让 `ast.parse` 直接 SyntaxError，于是
           `10**5000000 ~ ""` 整条绕过闸（实测 3.5 s / 30 s+）。这里退回**词法兜底**。
        3. **成本模型**：要按**结果规模上界**判，不是"指数是不是字面量" —— 第一版把
           `2 ** 0.5`（开平方）这类正常写法误伤了一片；也要**递归**看链式 `*`/`**`。
    """
    if not isinstance(expr, str):          # 坑 1：非字符串直接放行（下游照旧按字面量处理）
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, ValueError):
        # 坑 2：**不 fail-open** —— Jinja 语法不是 Python 子集（`~` 拼接、关键字属性名
        # `.class`/`.global` 都让 ast 直接 SyntaxError），而"判不了"绝不能等于"放行"。
        # 这里**只要出现 `**` 就拒**（实测 `10**5000000 ~ ""` 3.5 s、
        # `10 ** request.json.class` >30 s 都是这么绕过去的）；`*` 只看大数字面量。
        # 代价：`2**10 ~ ""` 这种"Jinja 专属语法 + 幂"的写法会被拒（罕见，可拆成两步写）。
        # ⚠️ 判据要**去掉字符串字面量**再扫：第一版直接
        # `"**" in expr`，于是 `'**' ~ 'x'`（字符串拼接）也被拒 —— 实测基线 OK、我这版 ERR。
        if "**" in _strip_str_literals(expr):
            return _Reason(
                "表达式含幂运算且用了模板专属语法，静态判不了规模（已拒绝）",
                "the expression contains exponentiation together with template-only syntax, "
                "so its size cannot be determined statically (rejected)",
            )
        for m in _LEX_MUL_RE.finditer(expr):
            if int(m.group(1).replace("_", "")) > _REPEAT_MAX_CHARS:
                return _Reason(
                    "重复次数太大（词法兜底）",
                    "the repeat count is too large (lexical fallback)",
                )
        if _FORMAT_WIDTH_RE.search(expr):
            return _Reason(
                "格式串里的宽度太大",
                "the width in the format string is too large",
            )
        if "%" in expr and "*" in expr:
            for m in re.finditer(r"\b\d[\d_]{6,}\b", _strip_str_literals(expr)):
                if int(m.group(0).replace("_", "")) >= _MAX_FORMAT_WIDTH:
                    return _Reason(
                        "格式串里的动态宽度太大",
                        "the dynamic width in the format string is too large",
                    )
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp):
            continue
        if isinstance(node.op, ast.Pow):
            reason = _pow_reason(node)
        elif isinstance(node.op, ast.Mult):
            reason = _repeat_reason(node) or _repeat_reason_loose(node)
        elif isinstance(node.op, ast.Mod):
            reason = _mod_width_reason(node)
        else:
            continue
        if reason:
            return reason
    return None


_SIMPLE_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_JINJA_KEYWORDS = frozenset({
    "true", "false", "none", "True", "False", "None",
    "and", "or", "not", "is", "in", "if", "else", "for",
    "loop", "self", "range", "dict", "lipsum", "cycler",
    "joiner", "namespace",
})


def eval_expression(expr: str, ctx: dict[str, Any]) -> Any:
    """直接求值一个 Jinja2 表达式（不走模板字符串），返回原生类型。

    用法：eval_expression("random_int(1,5) + 1", {"random_int": ...}) -> 4
    """
    # ⚠️ 非字符串入参要**结构化报错**，不能让它走到 compile：
    if not isinstance(expr, str):
        expr = str(expr)
    if _EXPR_CACHE_SIZE > 0:
        ident = expr.strip()
        if (
            _SIMPLE_IDENT_RE.fullmatch(ident)
            and ident not in _JINJA_KEYWORDS
            and ident in ctx
        ):
            result = ctx[ident]
            if isinstance(result, Undefined):
                try:
                    str(result)
                except UndefinedError as e:
                    _uf = undefined_hint(expr, ctx)
                    raise TemplateRenderError(
                        "undefined_variable", _uf.zh,
                        message_en=_uf.en, original=e,
                    ) from e
                except SecurityError as e:
                    raise TemplateRenderError(
                        "sandbox_violation",
                        f"沙箱拦截了不安全的访问：{e}",
                        message_en=f"The sandbox blocked an unsafe access: {en_of(e, 'blocked access')}",
                        original=e,
                    ) from e
            return result
    _bomb = _pow_bomb_reason(expr)
    if _bomb:
        raise TemplateRenderError(
            "expression_error",
            f"表达式被拒绝：{_bomb.zh}。"
            "（这类运算会在一次 C 调用里算很久并**占住整个服务**，所以直接拒绝；"
            "确实需要大数请改用字符串/查表。）",
            message_en=(
                "Expression rejected: " + _bomb.en + ". "
                "(Such an operation can run for a very long time inside a single C call and "
                "hold the entire service, so it is rejected outright; if you really need large "
                "numbers, use strings or a lookup table instead.)"
            ),
        )
    try:
        if _EXPR_CACHE_SIZE > 0:
            compiled = _compile_expression_cached(expr)
        else:
            compiled = _SAFE_ENV.compile_expression(expr, undefined_to_none=False)
        result = compiled(ctx)
    except TemplateSyntaxError as e:
        message = f"表达式语法错误：{e.message}"
        message_en = f"Expression syntax error: {e.message}"
        # 高频误用引导：$if / $switch 分支的条件里误包了 ${...}
        # （${} 只用于"值"位置；指令条件处直接写表达式本身）
        if expr.lstrip().startswith("$"):
            message += "；条件表达式里不要再包 ${...}——直接写表达式本身，"
            message += "例如 \"$if\": \"request.query.plan == 'pro'\""
            message_en += "; do not wrap ${...} inside a condition expression — write the expression itself, "
            message_en += "for example \"$if\": \"request.query.plan == 'pro'\""
        raise TemplateRenderError(
            "template_syntax_error",
            message,
            message_en=message_en,
            original=e,
        ) from e
    except UndefinedError as e:
        _uf = undefined_hint(expr, ctx)
        raise TemplateRenderError(
            "undefined_variable", _uf.zh,
            message_en=_uf.en, original=e,
        ) from e
    except SecurityError as e:
        # ⚠️ 英文**不能**直接插 `{e}`：异常文本的语言不由我们决定。
        raise TemplateRenderError(
            "sandbox_violation",
            f"沙箱拦截了不安全的访问：{e}",
            message_en=f"The sandbox blocked an unsafe access: {en_of(e, 'blocked access')}",
            original=e,
        ) from e
    except TemplateRenderError:
        # 内置函数抛出的 typed 错误（`TemplateEffectError` 等）必须原样逃出。
        # 如果落到下面的通用兜底，`template_effect_failed` 会被改写成
        # `expression_error` —— strict 上下文与 JSON 单占位符路径都拿不到
        # typed code。
        raise
    except Exception as e:  # 调用内置函数时的 ValueError / TypeError 等
        # 内置函数抛的是中文 ValueError
        # （`random_int 的 min 不能大于 max`），直接拼进英文句就是中英混杂。
        # 有 `.en` 用 `.en`，异常本身是英文就用原文，都不是就给通用英文。
        raise TemplateRenderError(
            "expression_error",
            f"表达式求值失败：{e}",
            message_en=f"Expression evaluation failed: {en_of(e, 'the function rejected its arguments')}",
            original=e,
        ) from e

    # compile_expression 返回的 Undefined 对象只有在被访问 / 转字符串时才报错；
    # 主动触发一次，让"未定义变量"提前抛出，避免上层拿到 Undefined 继续处理
    if isinstance(result, Undefined):
        try:
            # 任何强制操作都会触发 UndefinedError
            str(result)
        except UndefinedError as e:
            _uf = undefined_hint(expr, ctx)
            raise TemplateRenderError(
                "undefined_variable", _uf.zh,
                message_en=_uf.en, original=e,
            ) from e
        except SecurityError as e:
            raise TemplateRenderError(
                "sandbox_violation",
                f"沙箱拦截了不安全的访问：{e}",
                message_en=f"The sandbox blocked an unsafe access: {en_of(e, 'blocked access')}",
                original=e,
            ) from e
    return result
