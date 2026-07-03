"""M17: example 延迟策略 - api_examples 增加 delay_strategy / delay_min / delay_max

Revision ID: 0007
Revises: 0006
Create Date: 2026-06-26

这次迁移把原来的"固定数字延迟"扩展为 5 种策略：
- none           不延迟（等价于 response_delay=0）
- fixed          固定 N ms（沿用原 response_delay 语义）
- random_max    0~N ms 之间均匀随机
- random_range  min~max ms 之间均匀随机
- weak_network  弱网模拟，预设 800~3000 ms 随机

字段拆分：
- delay_strategy VARCHAR(20)，NOT NULL，default 'none'，存策略枚举
- delay_min      INTEGER 可空，存范围下限（毫秒）
- delay_max      INTEGER 可空，存范围上限（毫秒）
  fixed 时也写到 delay_min（与 response_delay 同步），方便单点查询；
  random_max 时只写 delay_max；
  weak_network 不要求填，运行时按 800/3000 兜底。

response_delay 列保留：
- 旧客户端/api 仍可写老字段；后端在创建/更新时根据 delay_strategy 反推
- 数据回填：response_delay > 0 → strategy='fixed', delay_min=delay_max=response_delay
"""
from alembic import op
import sqlalchemy as sa


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # delay_strategy：枚举字符串，默认 none
    op.add_column(
        "mockplat_api_examples",
        sa.Column(
            "delay_strategy",
            sa.String(20),
            nullable=False,
            server_default="none",
        ),
    )
    # delay_min / delay_max：可空整型，单位 ms
    op.add_column(
        "mockplat_api_examples",
        sa.Column("delay_min", sa.Integer(), nullable=True),
    )
    op.add_column(
        "mockplat_api_examples",
        sa.Column("delay_max", sa.Integer(), nullable=True),
    )

    # 历史数据回填：response_delay > 0 视为 fixed
    op.execute(
        "UPDATE mockplat_api_examples "
        "SET delay_strategy='fixed', delay_min=response_delay, delay_max=response_delay "
        "WHERE response_delay > 0"
    )


def downgrade() -> None:
    op.drop_column("mockplat_api_examples", "delay_max")
    op.drop_column("mockplat_api_examples", "delay_min")
    op.drop_column("mockplat_api_examples", "delay_strategy")
