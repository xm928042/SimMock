"""模板引擎专用异常。

TemplateRenderError 是所有渲染期错误的基类，承载：
- code：错误代码（template_syntax_error / undefined_variable / function_error 等）
- message：用户可读消息
- path：错误发生位置（在 JSON 模板里是 JSON Pointer 风格）
"""

from __future__ import annotations


class TemplateRenderError(Exception):
    """模板渲染失败。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        path: str | None = None,
        original: Exception | None = None,
    ):
        self.code = code
        self.message = message
        self.path = path
        self.original = original
        super().__init__(message)

    def to_dict(self) -> dict[str, str | None]:
        """转字典，方便 mock 路由直接序列化成 500 响应体。"""
        return {
            "error": "template_render_failed",
            "code": self.code,
            "message": self.message,
            "path": self.path,
        }
