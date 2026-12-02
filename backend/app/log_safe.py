"""日志安全：单行化 + 限长，防"换行伪造日志行"。

## 为什么有两层

1. **全局兜底** `install_log_hygiene()`：在 `LogRecord` 工厂层把 `msg` 与 `args`
   里的 `\\r`/`\\n` 转义。一次覆盖**所有** logger（含未来新增），包括
   实测这类点还有 40+ 处（ai_assist 27 处、step_runner 的 target、mock 的
   `_safe_exc_detail` 兜底行…），逐点改不可收敛。
2. **显式** `log_safe(value, limit)`：调用方需要**限长**时用它（SQL/路径/异常原文
   动辄上千字符），顺带把值变成 `repr`（非字符串也安全）。

全局兜底只转义、不截断：截断会丢诊断信息，应由调用方按场景决定长度。

## 攻击面

`/mock` 是未认证入口：项目成员写入一次含换行的 header 名 / 操作名 / SQL，
任意匿名请求命中即写日志；若日志未转义，攻击者可以伪造出一整行
`... ERROR ...` 冒充平台日志。
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from typing import Any

from app.utils.redact import redact_text

#: Python `str.splitlines()` 认作行边界的字符 + ANSI 转义。
#: M 实测：只转义 \r\n 时，\x0b/\x0c/\x1c/\x1d/\x1e/\u0085/\u2028/\u2029
#: 仍能让 splitlines() 断成两行（下游 SIEM / 日志页会当成新日志行）。
_ESCAPE_TABLE = str.maketrans(
    {
        "\r": "\\r",
        "\n": "\\n",
        "\x0b": "\\x0b",
        "\x0c": "\\x0c",
        "\x1c": "\\x1c",
        "\x1d": "\\x1d",
        "\x1e": "\\x1e",
        "\x1b": "\\x1b",
        "\u0085": "\\u0085",
        "\u2028": "\\u2028",
        "\u2029": "\\u2029",
    }
)

#: 当前请求里由页面缓冲区带来的敏感片段。
#: 仅表单模式的 runner 在调用生成层前设置；日志出口用它把模型回显的
#: current_sql / generation_hint 换成固定占位，避免请求级载荷经模型原文
#: 落到日志。同一 ContextVar 也供异常文案与解析预览复用。
_request_sensitive_tokens: ContextVar[tuple[str, ...]] = ContextVar(
    "ai_request_sensitive_tokens", default=(),
)


def set_request_sensitive_tokens(
    tokens: tuple[str, ...] | list[str], *, tokenize: bool = False,
) -> None:
    """登记本轮不允许出现在日志/用户错误文案里的原文片段。

    ``tokenize`` 把长文本按空白/标点切成稳定词元，覆盖模型只回显其中的
    标识片段（如 ``R32_SQL_xxx``）而不是整段 SQL 的情况；短于 8 字符的
    词元不登记，避免把普通日志字打成占位符。
    """
    import re as _re

    pieces: list[str] = []
    for token in tokens:
        if not isinstance(token, str):
            continue
        pieces.append(token)
        if tokenize:
            pieces.extend(_re.findall(r"[A-Za-z0-9_\-]{8,}", token))
    bounded = tuple(dict.fromkeys(t for t in pieces if len(t) >= 8))
    _request_sensitive_tokens.set(bounded)


def clear_request_sensitive_tokens() -> None:
    _request_sensitive_tokens.set(())


def request_sensitive_tokens_active() -> bool:
    """本轮是否存在表单模式的请求级片段（供生成链路停止回喂）。"""
    return bool(_request_sensitive_tokens.get())


def mask_request_sensitive(value: Any) -> str:
    """把本轮登记的请求级片段换成固定占位；未登记时仅返回单行文本。"""
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:  # noqa: BLE001 — 日志/错误兜底自己绝不能再抛
        return "<无法转成文本>"
    for token in _request_sensitive_tokens.get():
        text = text.replace(token, "[request-level-redacted]")
    return text


#: `str.translate(dict)` 比 3×replace 慢 23 倍（5.24µs vs 0.23µs），而
#: `re.search` 无命中只要 0.38µs —— 先预检、命中再 translate。
_ESCAPE_NEEDLE = re.compile(r"[\r\n\x0b\x0c\x1c\x1d\x1e\x1b\u0085\u2028\u2029]")


def _escape(text: str) -> str:
    """把换行/回车/ANSI/Unicode 行分隔符转义成可见文本（保留其余字符原样，含中文）。

        `\\r`/`\\n`：能伪造日志行；
        `\\x1b`：ANSI 序列能刷终端；
        `\\u2028`/`\\u2029`/`\\u0085`：部分日志管道（JSON-lines / 某些 syslog 解析器）
          按它们断行，同样能伪造行。

        其余控制字符（如 `\\x00`）保留 —— 过度转义会牺牲诊断可读性。

        非 str 原样返回：自定义 Formatter 返回 None/bytes 时若在这里抛错，
        整条日志会被 handler 吞掉。
    """
    if not isinstance(text, str):
        return text
    if _ESCAPE_NEEDLE.search(text) is None:
        return text
    return text.translate(_ESCAPE_TABLE)


def log_safe(value: Any, limit: int = 200) -> str:
    """返回单行、输入截到 ``limit`` 字符的 ``repr`` 片段，可直接用于 ``%s``。

    注意：``limit`` 限制的是**输入**字符数；``repr`` 的转义会放大输出长度
    （例如 200 个 NUL → 约 800 字符）。需要严格上限时调用方自行再截一次。

    ``__str__`` 抛异常的异常对象会被降级成占位符 —— 本函数常在 ``except``
    块里调用，绝不能让它自己再抛（否则原异常被顶掉、错误处理分支永远走不到）。
    """
    try:
        text = mask_request_sensitive(value)
    except Exception:  # noqa: BLE001 —— 兜底函数自身不许抛
        return f"<{type(value).__name__} 无法转成文本>"
    try:
        return repr(text[:limit])
    except Exception:  # noqa: BLE001
        return f"<{type(value).__name__} 的 repr() 不可用>"


def redacted_excerpt(value: Any, limit: int = 200) -> str:
    """不可信原文进日志前的出口：脱敏 → 单行 → 限长。

        为什么要专门一层：AI 生成链路的日志写的是**模型回复原文**，
        而模型回复带着用户可控的输入（问题、接口路径、样例数据）。用户让模型
        回一段 `api_key=sk-live-...`，日志里就是明文凭据——而日志通常比数据库
        更容易被读到（运维面板、SIEM、报障附件）。

        换行伪造那一半由 `install_log_hygiene()` 全局兜住；**脱敏没有全局兜底**，
        只能逐点收敛到这一个函数。它也必须自己成立：单测、脚本、`python -c`
        场景都没有装全局 hygiene。

        与 `log_safe` 的分工：那个只做单行化 + 限长（`repr`），这个在它之前加
        一层 `redact_text`。
    """
    text = mask_request_sensitive(value)
    # **先截断再脱敏**：`redact_text` 对 >8KB 的输入整段返回 "***"，而模板回复
    # 动辄上万字符——先脱敏会让日志只剩一个 "***"，排障价值归零（等于用一个
    # 洞换另一个洞）。截断点落在凭据中间也不会漏：键值规则掩的是 `key=` 后面
    # 的整个值 token，半截凭据照样被遮。
    text = text[:4096]
    try:
        masked = redact_text(text)
    except Exception:  # noqa: BLE001 —— 脱敏失败宁可整段打码，也不吐原文
        masked = "***"
    return log_safe(masked if masked is not None else "", limit)


def install_log_hygiene() -> None:
    """安装全局日志单行化（幂等，可重复调用）。

        在 ``LogRecord`` 工厂层转义 ``msg`` 与 ``args``：不依赖任何具体 logger/handler，
        也不依赖 handler 在何时被添加（uvicorn 的 handler 晚于 import 也没关系）。

        再在 **`formatMessage` / `formatException` / `formatStack`** 层兜一道：
        （自定义 `__str__`）与 `logger.exception(...)` 的 **traceback** 都绕过工厂，
        仍可伪造日志行（实测 500 兜底日志出现独立的伪造行）。
        `formatMessage` 只转义 `record.message`（模板里的 `%(message)s`），
        因此 uvicorn 的 `%(levelprefix)s` 颜色不受影响；`formatException` 用全量
        转义（traceback 不含 uvicorn 颜色）。
        两层都是幂等的（转义后的文本不含真换行），可以安全叠加。

        注意：`logger.exception` 的物理输出是**两行**（message 一行 + traceback 一行）
        那是 stdlib `format()` 在两者之间插入的格式换行，不是用户数据，不能伪造行。

        幂等判据挂在**被替换的函数对象**上（而不是模块级 bool）：`importlib.reload`
        会把模块级 bool 重置，导致工厂链越套越深。
    """
    mark = "__dsh_log_hygiene__"

    previous = logging.getLogRecordFactory()
    if not getattr(previous, mark, False):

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

        setattr(_factory, mark, True)
        logging.setLogRecordFactory(_factory)

    # 兜底放在 formatMessage / formatException，而不是 format：
    # uvicorn 的 ANSI 颜色是在 formatMessage 里**之后**注入的，若在 format
    # 出现 `\x1b[33m` 字面垃圾）。这两处覆盖同样的两类绕过：
    #   - formatMessage：非 str 实参经 `%` 格式化后的结果；
    #   - formatException：traceback（exc_info）全文。
    previous_format_message = logging.Formatter.formatMessage
    if not getattr(previous_format_message, mark, False):

        def _format_message(self: logging.Formatter, record: logging.LogRecord) -> str:
            # 只转义 record.message（模板里的 %(message)s）：
            # - uvicorn 的颜色在 %(levelprefix)s 里，不受影响；
            # - 非 str 实参的渲染结果（含 ESC/换行）在这里被覆盖。
            msg = getattr(record, "message", None)
            if isinstance(msg, str):
                record.message = _escape(msg)
            return previous_format_message(self, record)

        setattr(_format_message, mark, True)
        logging.Formatter.formatMessage = _format_message  # type: ignore[method-assign]

    previous_format_exception = logging.Formatter.formatException
    if not getattr(previous_format_exception, mark, False):

        def _format_exception(self: logging.Formatter, ei: Any) -> str:
            return _escape(previous_format_exception(self, ei))

        setattr(_format_exception, mark, True)
        logging.Formatter.formatException = _format_exception  # type: ignore[method-assign]

    previous_format_stack = logging.Formatter.formatStack
    if not getattr(previous_format_stack, mark, False):

        def _format_stack(self: logging.Formatter, si: Any) -> str:
            return _escape(previous_format_stack(self, si))

        setattr(_format_stack, mark, True)
        logging.Formatter.formatStack = _format_stack  # type: ignore[method-assign]
