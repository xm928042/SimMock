"""随机数 / 抽样相关函数。"""

from __future__ import annotations

import random
import string
from typing import Any, Sequence

from app.template.func_errors import FuncError


# ⚠️ 参数名用**手册/提示词教的公开名**（`random_int(min, max)`），不是内部的
# `min_value`/`max_value`：教了就得能用，否则 `${random_int(min=1, max=5)}`
# 直接 `unexpected keyword argument`（2026-10-16 实测）。
def random_int(min: int, max: int) -> int:
    """[min, max] 闭区间随机整数。"""
    if min > max:
        raise FuncError("random_int 的 min 不能大于 max",
                        "random_int: min cannot be greater than max")
    return random.randint(min, max)


def random_float(min: float, max: float, precision: int = 2) -> float:
    """[min, max] 随机浮点数，按 precision 四舍五入。"""
    if min > max:
        raise FuncError("random_float 的 min 不能大于 max",
                        "random_float: min cannot be greater than max")
    if precision < 0:
        raise FuncError("precision 必须 >= 0", "precision must be >= 0")
    return round(random.uniform(min, max), precision)


_ALPHABET = string.ascii_letters + string.digits


#: `random_str` 的长度上界（2026-10-17 第 13 轮审计 P1-5）：实测
#: `random_str(100000000)` 14.5 s / 894 MB —— 成本在**一次调用内部**，协作式预算查不到。
#: 与 `faker.text()` / `faker.binary()` 同口径：**钳上界**（随机串的长度是提示不是契约）。
_RANDOM_STR_MAX = 10000


def random_str(length: int, charset: str = _ALPHABET) -> str:
    """生成指定长度的随机字符串（长度**钳到** `_RANDOM_STR_MAX`）。"""
    if length < 0:
        raise FuncError("length 必须 >= 0", "length must be >= 0")
    if length > _RANDOM_STR_MAX:
        length = _RANDOM_STR_MAX
    if not charset:
        raise FuncError("charset 不能为空", "charset cannot be empty")
    return "".join(random.choice(charset) for _ in range(length))


def random_choice(items: Sequence[Any]) -> Any:
    """从序列里随机取一个元素。"""
    if not items:
        raise FuncError("random_choice 的序列不能为空",
                        "random_choice: the sequence cannot be empty")
    return random.choice(items)


def random_sample(items: Sequence[Any], n: int) -> list[Any]:
    """无重复随机抽取 n 个元素，n 不能超过总数。"""
    if n < 0:
        raise FuncError("n 必须 >= 0", "n must be >= 0")
    if n > len(items):
        raise FuncError("n 超过了序列长度", "n exceeds the sequence length")
    return random.sample(list(items), n)


def random_bool(true_prob: float = 0.5) -> bool:
    """按概率返回 True/False。"""
    if not 0.0 <= true_prob <= 1.0:
        raise FuncError("true_prob 必须在 [0,1]", "true_prob must be within [0, 1]")
    return random.random() < true_prob


def random_weighted(items: Sequence[Any], weights: Sequence[float]) -> Any:
    """带权重抽样：items 与 weights 长度必须一致。"""
    if not items or not weights:
        raise FuncError("items / weights 不能为空",
                        "items / weights cannot be empty")
    if len(items) != len(weights):
        raise FuncError("items 与 weights 长度必须一致",
                        "items and weights must have the same length")
    return random.choices(list(items), weights=list(weights), k=1)[0]


def export() -> dict[str, object]:
    return {
        "random_int": random_int,
        "random_float": random_float,
        "random_str": random_str,
        "random_choice": random_choice,
        "random_sample": random_sample,
        "random_bool": random_bool,
        "random_weighted": random_weighted,
    }
