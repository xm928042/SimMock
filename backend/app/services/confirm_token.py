"""写操作的确认票据：让「用户确认的行数」与「实际执行的语句」绑定。

为什么需要（TOCTOU）：只做「返回计数 → 弹框 → 重发同一请求」时，用户在红框上
看到「将影响 3 行」，点确认前的 100ms 里 SQL 草稿可能被改掉（或另一个成员改了
这条操作），实际执行的是另一条语句。红框的全部价值就是「你确认的那个数字，
就是会执行的那个数字」—— 没有 token 绑定，这个价值在并发 / 多标签 / 自动化
场景下归零。

token 绑定三样东西：
  - ``sql_digest``：草稿 SQL 的摘要 —— 防「确认后改 SQL」
  - 过期时间 —— 防「拿旧红框确认新语句」
  - 一次性消费 —— 防「快速点两下 ▶」= 两次写入

签名用进程级随机密钥：进程重启后旧 token 自动失效。宁可让用户多点一次，
也不要让一张几天前的红框还能用。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass

# 票据有效期：红框要在 10 分钟内有效，够用户看清并确认
TTL_SECONDS = 600

# 已消费 token 的保留时长（略大于 TTL，够覆盖过期后的重放尝试）
_CONSUMED_TTL = TTL_SECONDS + 60

# 已消费 token 集合：token → 消费时刻。进程内即可 —— 重启后全部失效是期望行为。
_consumed: dict[str, float] = {}

_secret_cache: str | None = None


def _secret() -> str:
    global _secret_cache
    if _secret_cache is None:
        _secret_cache = (
            os.environ.get("MOCKAPI_CONFIRM_SECRET") or os.urandom(32).hex()
        )
    return _secret_cache


@dataclass(frozen=True)
class ConfirmTicket:
    sql_digest: str
    expires_at: float


def sql_digest(sql: str) -> str:
    """SQL 摘要。只用于比对「是否被改过」，不需要抗碰撞的秘密性。"""
    return hashlib.sha256((sql or "").encode("utf-8")).hexdigest()[:32]


def _sign(payload: str) -> str:
    return hmac.new(
        _secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]


def issue(sql: str) -> str:
    """签发票据：``<digest>.<expiry>.<sig>``"""
    d = sql_digest(sql)
    exp = str(int(time.time()) + TTL_SECONDS)
    return f"{d}.{exp}.{_sign(f'{d}.{exp}')}"


def verify(token: str | None, sql: str) -> tuple[bool, str]:
    """校验票据。通过则消费它。

    返回 ``(是否通过, 失败原因中文短语)``。失败原因是纯短语，由调用方拼进
    AppError 文案 —— 不含任何英文异常类名（规格 §8 硬性条款）。
    """
    if not token:
        return False, "缺少确认票据"
    parts = token.split(".")
    if len(parts) != 3:
        return False, "确认票据格式不正确"
    d, exp, sig = parts
    if not hmac.compare_digest(sig, _sign(f"{d}.{exp}")):
        return False, "确认票据无效或已失效"
    try:
        exp_i = int(exp)
    except ValueError:
        return False, "确认票据格式不正确"
    if time.time() > exp_i:
        return False, "确认已过期，请重新试运行"
    # 先比 SQL 摘要再查消费态：反过来的话「确认过之后改了 SQL」会报
    # 「已用过」，掩盖了「SQL 已变更」这个更有信息量、也更可操作的原因
    if d != sql_digest(sql):
        return False, "SQL 已变更，请重新试运行"
    _gc()
    if token in _consumed:
        return False, "该确认已用过，请重新试运行"
    _consumed[token] = time.time()
    return True, ""


def _gc() -> None:
    """清掉过期很久的已消费记录，避免字典无限增长。"""
    cutoff = time.time() - _CONSUMED_TTL
    for k in [k for k, v in _consumed.items() if v < cutoff]:
        del _consumed[k]
