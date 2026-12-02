"""基于 orjson 的高性能 FastAPI 默认 JSONResponse。

- 常见 JSON 原生类型走 C/Rust 实现的 orjson，输出与 Starlette JSONResponse 相同的
  紧凑 UTF-8 字节流（无空格分隔符、保留非 ASCII 中文字符）；
- 遇到 orjson 不支持的类型（如超过 64 位整数、Decimal、自定义对象）或未安装
  orjson 时，自动无感回退到 Starlette 标准 JSONResponse.render()。
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

try:
    import orjson as _orjson
except ImportError:  # pragma: no cover —— 运行环境缺 orjson 时平滑回退标准库
    _orjson = None


class FastJSONResponse(JSONResponse):
    """全局默认响应类：优先 orjson 序列化，边界类型回退标准 JSONResponse。"""

    def render(self, content: Any) -> bytes:
        if _orjson is not None:
            try:
                return _orjson.dumps(content, option=_orjson.OPT_NON_STR_KEYS)
            except (TypeError, ValueError):
                pass
        return super().render(content)
