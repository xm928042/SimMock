"""HTTP 头值控制字符策略（前后端同字符集的唯一真源）。

出站请求头（数据银行 ``http_request``）与 mock 响应头（``/mock`` 下发）都存在
「变量渲染后值里带 CR/LF」的注入面。两个判定点必须用**同一套字符集**，否则会
出现「mock 响应头拦、银行请求头放」（或反过来）的判定层分裂。

前端镜像：``frontend/src/utils/tryResolve.ts`` 的 ``HEADER_VALUE_POLICY`` /
``isForbiddenHeaderValueChar``，两边由 ``frontend/scripts/try-resolve-vars.test.mts``
钉住。

只描述**头值**。头名另有规则（不允许空格/冒号，见 ``routers/mock.py``），资源
文件名（``asset_store``）更严（TAB 也不允许），都不复用本模块。
"""

from __future__ import annotations

#: C0 上界（inclusive）：``ord(c) <= 0x1F`` 视为控制字符。
HEADER_VALUE_POLICY = {
    "tab_allowed": True,
    "max_c0": 0x1F,
    "del": 0x7F,
}


def is_forbidden_header_value_char(ch: str) -> bool:
    """单个字符是否禁止出现在出站头值里。

    规则：C0 控制字符（``ord <= 0x1F``）除 TAB 外全部禁止，外加 DEL（0x7F）。
    与前端 ``isForbiddenHeaderValueChar`` 逐码位一致。
    """
    code = ord(ch)
    if code <= HEADER_VALUE_POLICY["max_c0"]:
        return ch != "\t"
    return code == HEADER_VALUE_POLICY["del"]


def has_forbidden_header_value(value: str) -> bool:
    """头值里是否含任一被禁字符（CR / LF / NUL / 其余 C0 / DEL）。"""
    return any(is_forbidden_header_value_char(ch) for ch in str(value))
