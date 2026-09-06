"""0022: request_logs 加 delay_ms/total_ms（REQ-022 耗时拆分）

Revision ID: 0022
Revises: 0021
"""
from alembic import op
import sqlalchemy as sa


revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def _columns_of(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    cols = _columns_of("mockplat_request_logs")
    if "delay_ms" not in cols:
        op.add_column("mockplat_request_logs", sa.Column("delay_ms", sa.Integer(), nullable=True))
    if "total_ms" not in cols:
        op.add_column("mockplat_request_logs", sa.Column("total_ms", sa.Integer(), nullable=True))
    # 存量回填：total = latency
    op.execute("UPDATE mockplat_request_logs SET delay_ms = 0 WHERE delay_ms IS NULL")
    op.execute("UPDATE mockplat_request_logs SET total_ms = latency_ms WHERE total_ms IS NULL")


def downgrade() -> None:
    cols = _columns_of("mockplat_request_logs")
    if "total_ms" in cols:
        op.drop_column("mockplat_request_logs", "total_ms")
    if "delay_ms" in cols:
        op.drop_column("mockplat_request_logs", "delay_ms")
