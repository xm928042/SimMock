"""确认票据的消费记录（一次性消费的跨进程载体）。

为什么需要这张表（2026-09-29 审计，双进程实测）：进程内 ``dict`` 记消费态时，
两个 worker 各自只认自己那张票 —— 同一张票在 worker B 上校验两次都返回
``(True, '')``，**静默双写**。这比「另一个进程验不过」更糟（后者只是功能不可用）。

改成唯一索引 + 插入冲突即 409 后，「一次性」由数据库保证，与进程数无关。
签名密钥的跨副本共享由 ``docker-entrypoint.sh`` 落 ``/app/data/confirm_secret``
解决（与 ``jwt_secret`` 同一 volume、同一套逻辑）。

时间列刻意用 **BIGINT 存 epoch 秒**而不是 DATETIME：
消费态只做「按时间窗批量删过期行」，用整数比较在 MySQL / SQLite 上逐字一致 ——
AGENTS.md 已实证过 datetime 在双库下的方言差异（``NULLS LAST``、``is_(True)``），
这里不给自己挖坑。
"""

from __future__ import annotations

import time

from sqlalchemy import BigInteger, Column, Index, Integer, String

from app.db import Base


def _now() -> int:
    return int(time.time())


class ConfirmTokenUse(Base):
    """已消费的写操作确认票据。

    生命周期极短（TTL 600s，GC 窗口 660s），表始终只有个位数的行。
    无外键：票据不属于任何项目/用户，``mockapi_schema.sql`` 第 4 行也明文
    「本脚本不创建外键约束」，两侧口径一致。
    """

    __tablename__ = "mockplat_confirm_token_uses"

    id = Column(Integer, primary_key=True)
    # 票据原文（<sql摘要>.<上下文摘要>.<过期秒>.<nonce>.<sig>，约 140 字符）。
    # 存原文而不是摘要：唯一索引要的是"同一张票"这个身份，摘要也能做，
    # 但原文让排障时能直接看出是哪张票，且长度可控（200 上限，schema 层同款）。
    token = Column(String(200), nullable=False)
    # epoch 秒，见模块 docstring 为什么不用 DATETIME
    consumed_at = Column(BigInteger, nullable=False, default=_now, index=True)

    # 显式命名，与 0041 迁移 / mockapi_schema.sql 三处同名（AGENTS.md 强制同步）。
    # 声明成 Index(unique=True) 而不是 UniqueConstraint：MySQL 里两者是同一个
    # 对象，但只有 Index 能让模型生成的索引名与迁移脚本逐字一致。
    __table_args__ = (
        Index("uq_mockplat_confirm_token_uses_token", "token", unique=True),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ConfirmTokenUse({self.id}, {self.consumed_at})>"
