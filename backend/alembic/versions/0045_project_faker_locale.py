"""项目级假数据语言：新增 faker_locale 列。

Revision ID: 0045
Revises: 0044
Create Date: 2026-09-30

⚠️ 为什么排在 0044 之后：0044 是并行会话的下线「图片格式」迁移。
   编号重号会让 alembic 只发 UserWarning 并**静默跳过**一份 DDL
   （仓库历史上 0042/0043 重号踩过一次），所以这里取 0045 并显式指向 0044。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0045"
down_revision = "0044"


def upgrade() -> None:
    """加列并回填。

    分两步（add_column 带 server_default 再改约束）而不是一步到位：
    一步到位时 MySQL 会用隐式默认值填已有行，若那一刻 server_default
    还没生效就会把存量项目写成 ''（falsy → 每次解析都回退 + 打 warning）。
    """
    op.add_column(
        "mockplat_projects",
        sa.Column(
            "faker_locale",
            sa.String(length=10),
            nullable=False,
            server_default="zh_CN",
        ),
    )
    # 显式回填：已经由 server_default 填好，这里再 UPDATE 一次是为了
    # 「万一 default 没生效」的情形下也能收敛到 zh_CN，而不是留空串。
    op.execute(
        "UPDATE mockplat_projects SET faker_locale = 'zh_CN' "
        "WHERE faker_locale IS NULL OR faker_locale = ''"
    )


def downgrade() -> None:
    """可逆：直接删列。

    数据丢失是预期的（这列本来就只存一个默认值，没有不可重建的信息）。
    """
    op.drop_column("mockplat_projects", "faker_locale")