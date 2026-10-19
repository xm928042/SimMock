"""日志安全：单行化 + 限长，防"换行伪造日志行"。

## 为什么有两层

1. **全局兜底** `install_log_hygiene()`：在 `LogRecord` 工厂层把 `msg` 与 `args`
   里的 `\\r`/`\\n` 转义。一次覆盖**所有** logger（含未来新增），包括
   `logger.warning("... %s", 用户输入)` 这种最普通的写法 —— 第 53 轮审计 K
   实测这类点还有 40+ 处（ai_assist 27 处、step_runner 的 target、mock 的
   `_safe_exc_detail` 兜底行…），逐点改不可收敛。
2. **显式** `log_safe(value, limit)`：调用方需要**限长**时用它（SQL/路径/异常原文
   动辄上千字符），顺带把值变成 `repr`（非字符串也安全）。

全局兜底只转义、不截断：截断会丢诊断信息，应由调用方按场景决定长度。

## 攻击面

`/mock` 是未认证入口：项目成员写入一次含换行的 header 名 / 操作名 / SQL，
任意匿名请求命中即写日志；若日志未转义，攻击者可以伪造出一整行
`2026-10-19 ... ERROR ...` 冒充平台日志。
"""

from __future__ import annotations

import logging
from typing import Any

_installed = False


def _escape(text: str) -> str:
    """把换行/回车/ANSI 转义成可见文本（保留其余字符原样，含中文）。

    只转义这三类：它们能伪造日志行（\\r\\n）或污染终端（\\x1b 序列）。
    其余控制字符（如 \\x00）保留 —— 审计 K 的 P3 只要求"不能伪造行 / 不能刷终端"，
    过度转义会牺牲诊断可读性。
    """
    return (
        text.replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\x1b", "\\x1b")
    )


def log_safe(value: Any, limit: int = 200) -> str:
    """返回单行、输入截到 ``limit`` 字符的 ``repr`` 片段，可直接用于 ``%s``。

    注意：``limit`` 限制的是**输入**字符数；``repr`` 的转义会放大输出长度
    （例如 200 个 NUL → 约 800 字符）。需要严格上限时调用方自行再截一次。

    ``__str__`` 抛异常的异常对象会被降级成占位符 —— 本函数常在 ``except``
    块里调用，绝不能让它自己再抛（否则原异常被顶掉、错误处理分支永远走不到）。
    """
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:  # noqa: BLE001 —— 兜底函数自身不许抛
        return f"<{type(value).__name__} 的 str() 不可用>"
    try:
        return repr(text[:limit])
    except Exception:  # noqa: BLE001
        return f"<{type(value).__name__} 的 repr() 不可用>"


def install_log_hygiene() -> None:
    """安装全局日志单行化（幂等，可重复调用）。

    在 ``LogRecord`` 工厂层转义 ``msg`` 与 ``args``：不依赖任何具体 logger/handler，
    也不依赖 handler 在何时被添加（uvicorn 的 handler 晚于 import 也没关系）。
    """
    global _installed
    if _installed:
        return
    _installed = True

    previous = logging.getLogRecordFactory()

    def _factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        if isinstance(record.msg, str):
            record.msg = _escape(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (_escape(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _escape(a) if isinstance(a, str) else a for a in record.args
                )
        return record

    logging.setLogRecordFactory(_factory)
