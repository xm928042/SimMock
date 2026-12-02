"""模板引擎包。

对外只暴露两个入口：
- render_text(template: str, ctx: dict) -> str
- render_json(template: str, ctx: dict) -> str

具体子模块（sandbox/json_ast/context/...）属于实现细节，
业务代码应当只 import app.template 顶层 API。
"""

from app.template.engine import render_text, scan_placeholders, RenderTimeout
from app.template.json_ast import render_json
from app.template.errors import TemplateRenderError

__all__ = [
    "render_text",
    "scan_placeholders",
    "render_json",
    "RenderTimeout",
    "TemplateRenderError",
]
