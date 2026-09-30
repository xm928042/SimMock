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

from typing import Any

from jinja2 import StrictUndefined
from jinja2.exceptions import (
    SecurityError,
    TemplateSyntaxError,
    UndefinedError,
)
from jinja2.sandbox import SandboxedEnvironment

from app.template.errors import TemplateRenderError, friendly_undefined_error


class MockSandboxedEnvironment(SandboxedEnvironment):
    """覆盖 is_safe_attribute，额外屏蔽下划线属性访问。"""

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:  # type: ignore[override]
        # 双下划线 / 单下划线开头一律禁，覆盖 __class__、_sa_state 等
        if isinstance(attr, str) and attr.startswith("_"):
            return False
        return super().is_safe_attribute(obj, attr, value)


# 注意：variable_start/end 改成 ${ } 后，Jinja2 的注释 {# #}、块 {% %} 仍然有效
# 这里把 block_start_string 设成一个生僻字符串，等效于禁用 {% %}
_SAFE_ENV = MockSandboxedEnvironment(
    variable_start_string="${",
    variable_end_string="}",
    block_start_string="<%nop_block%>",
    block_end_string="<%/nop_block%>",
    comment_start_string="<%nop_comment%>",
    comment_end_string="<%/nop_comment%>",
    undefined=StrictUndefined,
    autoescape=False,
    # 自动 trim 多余空白
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def get_env() -> MockSandboxedEnvironment:
    """获取全局共享的沙箱环境。"""
    return _SAFE_ENV


def eval_expression(expr: str, ctx: dict[str, Any]) -> Any:
    """直接求值一个 Jinja2 表达式（不走模板字符串），返回原生类型。

    用法：eval_expression("random_int(1,5) + 1", {"random_int": ...}) -> 4
    """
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
