"""正则安全体检：拒绝可能导致指数级回溯（ReDoS）的模式。

为什么必须做（实测，非理论）：CPython 的 ``re`` 对 ``(a+)+$`` 配
``"a"*100 + "!"`` 超过 20 秒未返回 —— **101 个字符就够挂死一个 worker
线程**。而 ``re2``（线性时间引擎）在本项目环境里装不上
（``import re2`` → ModuleNotFoundError，已实测），所以模式静态体检是
唯一的第一道防线，不是可选优化。

为什么不用长度上限兜底：8KB 仍是危险阈值的 80 倍，**长度不是有效的判据**。
真正有效的是**模式结构** —— 嵌套量词与重叠回溯。

代价必须说清：这条正则会被存进 ``capture_rules`` JSON 列，然后在
**真实业务执行路径**上跑（mock 渲染时的前后置步骤），不是只在试运行跑。
所以一次绕过体检的正则 = 一次持久化 DoS，重启才解。

调用点有两处，都在跑正则**之前**：
  - ``capture_values``（step_runner）—— 试运行与真实 mock 渲染都走这里
  - ``test_jsonpath``（bank 路由）—— 保存前验证
"""

from __future__ import annotations

import re

# 单条正则的长度上限
MAX_PATTERN_LEN = 8_000
# 被匹配值的长度上限（兜底）
MAX_VALUE_LEN = 8_000

# 有界重复里 n 的上限：{2000,} 虽然是线性的，但会产生巨量展开
MAX_REPEAT_N = 1000

# 嵌套量词：外层量词里直接套量词，如 (a+)+ (a*)* ([a-z]+)*x
# 刻意**不含** (a|a)+ 这种交替分支形式 —— 它的回溯代价是 O(2^n) 但只在
# 真正失配时爆发，静态判据容易误伤正常写法；下面用独立规则处理。
_NESTED_QUANT = re.compile(r"\([^()]*[+*][^()]*\)\s*[+*]")
# 交替分支里每一支都能匹配同一前缀：(a|a)+ (a|ab)+ 这类同样会指数回溯。
# 判据：顶层 +/* 量词里出现未锚定的交替分支。
_ALT_UNDER_QUANT = re.compile(r"\((?:[^()|]+\|){1,}[^()|]+\)\s*[+*]")
# 有界重复的起始值：{1000} / {1000,} / {1000,5000}
_REPEAT_BOUND = re.compile(r"\{(\d+)(?:,\d*)?\}")


class RegexRejected(ValueError):
    """正则未通过体检。

    ``reason`` 是可直接展示给用户的中文短句，不含任何英文异常类名 ——
    规格 §8 的硬性条款。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def ensure_safe_regex(pattern: str) -> None:
    """通过则返回 None，不通过抛 :class:`RegexRejected`。

    判据刻意保守 —— 宁可误伤也不放过：
      1. 长度超限
      2. 嵌套量词
      3. 有界重复的 n 过大
    """
    if pattern is None:
        raise RegexRejected("正则不能为空")
    if len(pattern) > MAX_PATTERN_LEN:
        raise RegexRejected(
            f"正则长度 {len(pattern)} 超过 {MAX_PATTERN_LEN} 字符上限"
        )
    if _NESTED_QUANT.search(pattern):
        raise RegexRejected("正则有嵌套量词，可能导致长时间卡顿，请简化")
    if _ALT_UNDER_QUANT.search(pattern):
        raise RegexRejected("正则的重复分支有重叠，可能导致长时间卡顿，请简化")
    for m in _REPEAT_BOUND.finditer(pattern):
        if int(m.group(1)) > MAX_REPEAT_N:
            raise RegexRejected(
                f"正则的重复次数上限 {m.group(1)} 过大（最多 {MAX_REPEAT_N}）"
            )
