"""BankOperationCaptureCache ORM —— 前置步骤捕获值的「上次快照」（2026-10-02）。

痛点（用户原话）
    「为什么不在库里存一个最新的试一试或其余调用方式的值？……后续都不需要再点击
    试一试，后续若再试一试或者调用只用更新这个值就行了」

之前响应模板的**实时预览**不执行前置步骤（每敲一个键就打一次库不可行），
于是预览上下文里的 ``vars.global`` 恒空：一个「已经被别人调用过」的前置步骤操作，
在编辑器里写 ``${vars.global.latest_user_id}`` 仍然报「变量未定义」。
本表把「最近一次捕获到的形状」落一行，让预览能渲染出来。

**B 方案：只存结构，不存真实值。**
    ``captures`` 每项是 ``{var, type, sample}``：
    - ``var``    变量名（引用它必须有）
    - ``type``   类型名（int / str / list / dict / None …，决定模板里的写法）
    - ``sample`` **截断 + 掩码后的**片段，不是真值

    之所以不落真值：这张表是给编辑器当"样例"用的，而样例只需要形状；
    真值已经在 ``mockplat_request_logs`` 与 ``vars.global`` 的正常链路里，
    再落一份等于把生产数据复制到一个**任何人打开编辑器都会看到**的地方。
    变量名像敏感信息的（token/secret/password/…），``sample`` 连片段都不给，
    直接存掩码。

时间列
    ``captured_at`` 用 **BIGINT 存 epoch 秒**而不是 DATETIME，与
    ``mockplat_confirm_token_uses.consumed_at`` 同一口径：节流窗口要做
    ``now - captured_at < 60`` 的整数比较，DATETIME 在 MySQL / SQLite 下的
    tz / 方言差异会凭空造一类坑（AGENTS.md 已实证过 datetime 双库差异）。
    ``updated_at`` 是常规审计列，沿用全站 DATETIME 口径。

无外键
    ``mockapi_schema.sql`` 第 4 行明文「本脚本不创建外键约束」，迁移与 DDL
    两侧必须长得一样。删项目 / 删操作的清理走应用层（``cascade.py``）。
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    JSON,
    PrimaryKeyConstraint,
    String,
)
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _epoch_now() -> int:
    return int(time.time())


class BankOperationCaptureCache(Base):
    """一个银行操作一行的捕获快照（不是每次调用插一行）。

    主键 ``(project_id, operation_id)`` 就是「一个变量存一次、做一次 update」
    这条要求的落点（用户 2026-10-02 拍定）。行数上界 = 项目操作数，恒不增长。
    """

    __tablename__ = "mockplat_bank_operation_capture_cache"

    project_id = Column(Integer, primary_key=True)
    operation_id = Column(Integer, primary_key=True)

    # [{var, type, sample}, ...] —— 见模块 docstring 的 B 方案
    captures = Column(JSON, nullable=False)
    # epoch 秒；节流窗口与新鲜度标注都读它
    captured_at = Column(BigInteger, nullable=False, default=_epoch_now)
    # 操作配置指纹（sql_text / http_url / capture_rules 的哈希）；
    # 预览侧拿当前配置重算一次，对不上就显示「配置已改」
    config_fp = Column(String(64), nullable=False)
    updated_at = Column(UTCDateTime, default=_utcnow, onupdate=_utcnow)

    __table_args__ = (
        # 显式声明：复合主键在模型侧写出来，迁移/建表脚本才有一份可对齐的名字
        PrimaryKeyConstraint("project_id", "operation_id", name="pk_capture_cache"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<BankOperationCaptureCache(p={self.project_id}, "
            f"op={self.operation_id}, at={self.captured_at})>"
        )