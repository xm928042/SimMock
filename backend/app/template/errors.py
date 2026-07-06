"""模板引擎专用异常。

TemplateRenderError 是所有渲染期错误的基类，承载：
- code：错误代码（template_syntax_error / undefined_variable / function_error 等）
- message：用户可读消息
- path：错误发生位置（在 JSON 模板里是 JSON Pointer 风格）
"""

from __future__ import annotations

import json


# 常见 JSON 解析错误（Python json.JSONDecodeError.msg）→ 中文提示。
# 没命中就原样回退 e.msg，至少不会再把英文裸抛给用户。
_JSON_ERR_CN: dict[str, str] = {
    "Expecting value": "缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）",
    "Expecting property name enclosed in double quotes": "属性名必须用双引号包裹",
    "Expecting ',' delimiter": "缺少逗号分隔符",
    "Expecting ':' delimiter": "缺少冒号",
    "Extra data": "JSON 结束后还有多余内容",
    "Unterminated string starting at": "字符串未闭合",
    "Invalid control character": "字符串中含有非法控制字符",
    r"Invalid \escape": "非法的转义字符",
    "No JSON object could be decoded": "无法解析为 JSON 对象",
}


def friendly_json_error(e: json.JSONDecodeError) -> str:
    """把 Python 的英文 JSON 解析错误翻成对用户友好的中文描述（不含行号）。

    行/列由调用方自行放到 issue.line / issue.column 字段，避免消息里重复。
    """
    msg = e.msg or ""
    cn = _JSON_ERR_CN.get(msg)
    if not cn:
        for k, v in _JSON_ERR_CN.items():
            if msg.startswith(k):
                cn = v
                break
    return cn or msg or "JSON 格式错误"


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
