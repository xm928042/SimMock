"""模板渲染顶层入口。

目前实现：
- render_text(template, ctx)：文本模式
  - 识别 `${expr}` 表达式插值
  - `$${` 输出字面量 `${`（转义）
  - 当字符串里只有单个 ${...} 且无其他字符 → 保留原始类型转字符串（数字/对象用 json.dumps）
  - 否则强制转字符串拼接

JSON 模式见 app.template.json_ast，本模块只暴露文本模式。

渲染超时：M3 暂不引入线程/信号方案，
靠每个内置函数自带的超时控制（如 http_get(timeout=3)）来防止单次调用阻塞。
如未来需要总超时，可用 asyncio.wait_for 包一层 async render。
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.template.errors import TemplateRenderError
from app.template.sandbox import eval_expression
from jinja2.exceptions import SecurityError, UndefinedError


class RenderTimeout(TemplateRenderError):
    """渲染超时；预留接口，M3 V1 暂未触发。"""

    def __init__(self, message: str = "模板渲染超时"):
        super().__init__("render_timeout", message)


# 占位符匹配：
# - 先匹配转义 $${ → 留给后续替换成字面量
# - 再匹配 ${ ... }，非贪婪到下一个 }
#
# 注意：我们不支持表达式里出现裸 } 字符（业务场景里也基本不需要）。
_PLACEHOLDER_RE = re.compile(r"\$\$\{|\$\{([^}]*)\}")


def _to_string(value: Any) -> str:
    """把任意求值结果转成字符串，方便拼接。

    - None  → "null"（与 JSON 习惯保持一致）
    - bool  → "true"/"false"
    - 字典/列表 → json.dumps
    - 其他 → str()
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render_text(template: str, ctx: dict[str, Any]) -> str:
    """文本模式渲染：返回字符串。

    单 ${expr} 占位且整个 template 没有其他字符时，依然返回字符串
    （文本模式不保留原始类型；如需保留类型请走 JSON 模式）。
    """
    if template is None:
        return ""

    # 用 finditer 顺序扫描，保证错误顺序与位置可定位
    out: list[str] = []
    pos = 0
    for m in _PLACEHOLDER_RE.finditer(template):
        # 先把占位符前面的字面量拷出来
        out.append(template[pos : m.start()])
        if m.group(0) == "$${":
            # 转义：输出字面 ${
            out.append("${")
        else:
            expr = m.group(1).strip()
            value = eval_expression(expr, ctx)
            try:
                out.append(_to_string(value))
            except SecurityError as e:
                raise TemplateRenderError(
                    "sandbox_violation",
                    f"沙箱拦截了不安全的访问：{e}",
                    original=e,
                ) from e
            except UndefinedError as e:
                raise TemplateRenderError(
                    "undefined_variable",
                    f"变量未定义：{e.message}",
                    original=e,
                ) from e
        pos = m.end()
    out.append(template[pos:])
    return "".join(out)


def has_only_single_placeholder(template: str) -> tuple[bool, str | None]:
    """工具：判断 template 是否"整段就是一个 ${expr}"，是的话返回表达式字符串。

    供 JSON 模式判断 "单占位符保留原始类型" 用。
    """
    if template is None:
        return False, None
    matches = list(_PLACEHOLDER_RE.finditer(template))
    if len(matches) != 1:
        return False, None
    m = matches[0]
    if m.group(0) == "$${":
        return False, None
    # 占位符必须覆盖整个字符串
    if m.start() != 0 or m.end() != len(template):
        return False, None
    return True, m.group(1).strip()
