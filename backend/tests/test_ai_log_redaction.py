"""模型原文进日志前必须脱敏（审计 I-2）。

## 洞在哪

`ai_assist` 有 18 处 `logger.warning("...：%.200s", content/text/body/cand)`，
把**模型回复原文**直接写进日志。模型回复不是系统文案：提示词里就带着用户
的问题、接口路径、样例数据，用户可以让模型原样回一段 `api_key=sk-live-...`
或 `https://user:pass@host/`，于是日志变成凭据外泄通道——而日志往往比数据库
更容易被读到（运维面板、SIEM、报障附件）。

换行伪造那一半已由 `app.log_safe.install_log_hygiene()` 全局兜住；**脱敏**
没有全局兜底，必须逐点改，所以本文件同时钉住"每一点都改到了"。

## 三条断言

1. `_log_excerpt` 自身：脱敏 + 单行 + 限长，且不依赖全局 hygiene（单独可用）；
2. 行为：`_parse_reply_object` 失败路径的日志里看不到凭据（真跑一次解析）；
3. 结构：`ai_assist.py` 里凡是把模型/上游原文交给 logger 的地方都套了
   `_log_excerpt`——按变量名穷举，漏一处就红。
"""
from __future__ import annotations

import ast
import logging
import pathlib

import pytest

import app.services.ai_assist as ai_mod

SRC = pathlib.Path(__file__).resolve().parents[1] / "app" / "services" / "ai_assist.py"

#: 在这个模块里代表"模型回复 / 上游响应原文"的变量名。
#: 新增同类变量时把它加进来——这正是本守卫的目的：让"新加一处日志"
#: 必须显式做一次决定，而不是默认裸奔。
_MODEL_TEXT_NAMES = {"body", "text", "content", "cand", "stripped", "last_text"}


def test_log_excerpt_masks_secrets():
    """凭据必须被掩码，host 保留（排障要知道连的是谁）。"""
    raw = (
        "调用失败：api_key=sk-live-ABC123\n"
        "token: zzz-secret\n"
        "https://admin:hunter2@llm.internal/v1/chat"
    )
    out = ai_mod._log_excerpt(raw)
    for leaked in ("sk-live-ABC123", "zzz-secret", "hunter2"):
        assert leaked not in out, f"凭据外泄：{out}"
    assert "***" in out
    assert "llm.internal" in out, "host 保留：没有它排障时无从定位"


def test_log_excerpt_is_single_line_and_bounded():
    """单行 + 限长：不靠全局 hygiene 也必须成立。

    为什么单独断言：`install_log_hygiene()` 只在 app 启动时装；脚本、单测、
    以及任何 `python -c 'import ai_assist'` 的场景都没有它。日志函数本身
    不能依赖"外面某处已经装好了"。
    """
    out = ai_mod._log_excerpt("第一行\n第二行\r\n第三行 第四行", limit=200)
    for bad in ("\n", "\r", " "):
        assert bad not in out, f"仍可断行：{out!r}"
    assert "第一行" in out and "第四行" in out, "单行化不能把内容吃掉"

    long_out = ai_mod._log_excerpt("A" * 5000, limit=200)
    assert len(long_out) < 400, f"限长失效：{len(long_out)}"


def test_log_excerpt_keeps_long_replies_useful():
    """长回复仍要留下可读片段——不能因为"太长"就整条变成 `***`。

    `redact_text` 对 >8KB 输入整段打码，而模板回复动辄上万字符。若先脱敏
    再截断，日志只剩一个 `***`：安全了，但排障价值归零——等于用一个洞换
    另一个洞。这里钉住"先截断再脱敏"的顺序。
    """
    long_body = "前缀说明" + "A" * 20000
    out = ai_mod._log_excerpt(long_body)
    assert out != "'***'", "长回复被整段打码：截断顺序反了"
    assert "前缀说明" in out, f"开头内容丢失：{out[:80]}"
    assert len(out) < 400


def test_log_excerpt_never_raises_on_weird_input():
    """兜底函数自己不许抛：它常在 except 块里调用，抛了会顶掉原异常。"""
    class Boom:
        def __str__(self):
            raise RuntimeError("no str for you")

    assert isinstance(ai_mod._log_excerpt(Boom()), str)
    assert isinstance(ai_mod._log_excerpt(None), str)


def test_parse_failure_log_does_not_leak_credentials(caplog):
    """真跑一次失败解析：模型回一段带凭据的非 JSON，日志里必须已掩码。"""
    body = '抱歉，我无法回答。配置是 api_key=sk-live-ABC123，地址 https://admin:hunter2@llm.internal/v1'
    with caplog.at_level(logging.WARNING, logger="app.services.ai_assist"):
        with pytest.raises(ai_mod.ReplyParseError):
            ai_mod._parse_reply_object(body)

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert text, "解析失败必须留日志，否则排障无据"
    for leaked in ("sk-live-ABC123", "hunter2"):
        assert leaked not in text, f"日志泄露凭据：{text}"


def _is_model_text(node: ast.AST) -> bool:
    """这个表达式是不是"模型/上游原文"本身（未经 _log_excerpt）。"""
    return (
        isinstance(node, ast.Name) and node.id in _MODEL_TEXT_NAMES
    ) or (
        isinstance(node, ast.Attribute) and node.attr == "text"
    )


def _is_wrapped(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "_log_excerpt")


def _log_payloads(call: ast.Call):
    """一次 logger 调用里**所有可能落到日志里**的表达式。

    四种写法都要覆盖，否则守卫只防住了最老实的那一种（对抗实测：
    只查位置参数时，f-string / `%` 预格式化 / `extra=` 三种写法全漏）：

    - `logger.warning("…%s", body)`        → 位置参数
    - `logger.warning(f"…{body}")`         → 格式串里的 FormattedValue
    - `logger.warning("…%s" % body)`       → BinOp(Mod) 的右操作数
    - `logger.warning("…", extra={"r": body})` → 关键字参数的值
    """
    for arg in call.args[1:]:
        yield arg
    if call.args and isinstance(call.args[0], ast.JoinedStr):
        for part in call.args[0].values:
            if isinstance(part, ast.FormattedValue):
                yield part.value
    if (call.args and isinstance(call.args[0], ast.BinOp)
            and isinstance(call.args[0].op, ast.Mod)):
        yield call.args[0].right
    for kw in call.keywords:
        if kw.value is None:
            continue
        # `extra={"raw": content}` 的 kw.value 是 Dict 节点，直接 yield 它
        # 只会得到一个 Dict —— 必须下钻到值，否则这条写法整类漏掉
        # （自证用例实测过：只 yield Dict 时 extra 分支永远是空的）。
        if isinstance(kw.value, ast.Dict):
            for value in kw.value.values:
                if value is not None:
                    yield value
        else:
            yield kw.value


def _scan_log_calls(tree: ast.AST) -> tuple[int, list]:
    """扫一棵 AST：返回 (已包装处数, 裸落模型原文的位置)。"""
    wrapped, bare = 0, []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id == "logger"):
            continue
        for payload in _log_payloads(node):
            # 已包装的先认领：`_log_excerpt(body)` 是 Call，若不先判，
            # 下面的 Name/Attribute 判定永远不命中 —— 守卫会以"0 处已包装"
            # 的形式永远绿（这正是本文件要防的假绿）。
            if _is_wrapped(payload):
                wrapped += 1
                continue
            if _is_model_text(payload):
                bare.append((node.lineno, ast.unparse(payload)))
    return wrapped, bare


def test_every_model_text_log_arg_is_wrapped():
    """结构守卫：模型/上游原文交给 logger 时，必须经过 `_log_excerpt`。

    按**变量名**穷举而不是按行号：行号会漂，变量名不会。命中 < 10 也判红——
    那说明变量名表与实现脱节了，守卫已经失效（"0 处命中"与"真没问题"输出一样）。

    **已知盲区（无法用名称分析堵住）**：先把原文赋给别的名字再打日志，
    例如 `m = content; logger.warning("…%s", m)`。这条守卫按名字认人，
    改名就认不出。真要堵它得改成"凡是 logger 参数里出现 str 类型变量就要求
    包装"，误报会淹掉真信号。所以这里选择**记录**盲区而不是假装没有。
    """
    wrapped, bare = _scan_log_calls(ast.parse(SRC.read_text(encoding="utf-8")))
    assert wrapped >= 10, f"只找到 {wrapped} 处已包装，变量名表可能已脱节"
    assert not bare, f"这些日志仍直接落模型原文：{bare}"


def test_guard_catches_fstring_percent_and_extra_forms():
    """守卫的自证：四种写法都必须抓到，否则"扩展了守卫"只是自我报告。

    对抗实测（2026-10-30）：只查位置参数的版本对这四种里的三种全绿——
    一个能骗过守卫的写法就是一条没被堵住的泄露路径。
    """
    cases = {
        "位置参数": ('logger.warning("x：%s", body)', 0),
        "f-string": ('logger.warning(f"x：{content}")', 0),
        "百分号预格式化": ('logger.warning("x：%s" % body)', 0),
        "extra 关键字": ('logger.warning("x", extra={"raw": content})', 0),
        "logger.log 位置参数": ('logger.log(30, "x：%s", text)', 0),
        "已包装（位置）": ('logger.warning("x：%s", _log_excerpt(body))', 1),
        "已包装（f-string）": ('logger.warning(f"x：{_log_excerpt(content)}")', 1),
        "无关变量": ('logger.warning("x：%s", attempts)', 0),
    }
    for name, (src, expect_wrapped) in cases.items():
        wrapped, bare = _scan_log_calls(ast.parse(src))
        assert wrapped == expect_wrapped, f"{name}: 已包装数 {wrapped} != {expect_wrapped}"
        if expect_wrapped == 0 and "无关变量" not in name:
            assert bare, f"{name}: 裸原文没被守卫抓到 —— 假绿"


def test_parse_error_message_preview_is_redacted():
    """异常消息里的「回复预览」也要脱敏——它和日志是两条出口。

    `_parse_reply_object` 的 not_json 文案会带上模型回复前 120 字，这条消息
    会进 SSE error 帧、历史消息、以及回喂给模型的下一轮提示。只修日志
    等于只堵了一半（审计 I-2 的另一个面）。
    """
    body = '配置 api_key=sk-live-ABC123 后调用 https://admin:hunter2@llm.internal/v1'
    with pytest.raises(ai_mod.ReplyParseError) as ei:
        ai_mod._parse_reply_object(body)
    msg = str(ei.value)
    assert "回复预览" in msg, "预览本身是给用户的诊断信息，不能整段删掉"
    for leaked in ("sk-live-ABC123", "hunter2"):
        assert leaked not in msg, f"异常消息泄露凭据：{msg}"
    assert "***" in msg


def test_parse_error_preview_survives_a_long_reply():
    """长回复的预览仍要可读——顺序反了预览就只剩 `***`。

    与 `_log_excerpt` 同一条教训：`redact_text` 对 >8KB 输入整段打码，
    所以必须**先截断再脱敏**。这条断言是 m3 那个变异的姊妹面（异常消息侧）。
    """
    body = "前缀说明" + "A" * 20000
    with pytest.raises(ai_mod.ReplyParseError) as ei:
        ai_mod._parse_reply_object(body)
    assert "前缀说明" in str(ei.value), f"长回复预览被整段打码：{str(ei.value)[:80]}"


def test_request_sensitive_tokens_mask_model_echo_in_log_exits():
    """R32：表单模式页面缓冲区被模型回显时，日志/错误预览出口统一掩码。"""
    from app.log_safe import (
        clear_request_sensitive_tokens, log_safe,
        mask_request_sensitive, redacted_excerpt,
        request_sensitive_tokens_active, set_request_sensitive_tokens,
    )

    hint = "R32_REQUEST_HINT_abcdef"
    sql = "SELECT 'R32_REQUEST_SQL_abcdef' FROM orders"
    assert not request_sensitive_tokens_active()
    set_request_sensitive_tokens([hint, sql, "short"], tokenize=True)
    try:
        assert request_sensitive_tokens_active()
        echoed = f"解析失败：{hint}；{sql}"
        assert hint not in mask_request_sensitive(echoed)
        assert sql not in mask_request_sensitive(echoed)
        assert "[request-level-redacted]" in redacted_excerpt(echoed)
        assert hint not in redacted_excerpt(echoed)
        assert sql not in redacted_excerpt(echoed)
        assert "R32_REQUEST_SQL_abcdef" not in log_safe(echoed)
        assert "R32_REQUEST_SQL_abcdef" not in redacted_excerpt(echoed)
        with pytest.raises(ai_mod.ReplyParseError) as ei:
            ai_mod._parse_reply_object(echoed)
        assert "回复预览" in str(ei.value)
        assert hint not in str(ei.value) and sql not in str(ei.value)
    finally:
        clear_request_sensitive_tokens()
    assert hint in redacted_excerpt(f"解析失败：{hint}"), "请求结束后不残留掩码状态"
