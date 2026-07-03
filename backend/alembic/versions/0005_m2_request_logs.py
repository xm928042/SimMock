"""M2-F: add request_logs table

Revision ID: 0005
Revises: 0004
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import INTEGER as SQLITE_INTEGER

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mockplat_request_logs",
        # 关键：在 SQLite 上必须用 INTEGER PRIMARY KEY 才能成为 rowid 别名、
        # 自动获得自增；BIGINT PRIMARY KEY 在 SQLite 里只是普通列，
        # INSERT 时 id 为 NULL 会触发 NOT NULL 约束。
        # MySQL / Postgres 仍走 BIGINT。
        sa.Column(
            "id",
            sa.BigInteger().with_variant(SQLITE_INTEGER(), "sqlite"),
            primary_key=True,
            autoincrement=True,
        ),
        sa.Column("project_id", sa.Integer, nullable=True),
        sa.Column("api_id", sa.Integer, nullable=True),
        sa.Column("example_id", sa.Integer, nullable=True),
        sa.Column("request_method", sa.String(10), nullable=True),
        sa.Column("request_path", sa.String(255), nullable=True),
        sa.Column("request_headers", sa.JSON, nullable=True),
        sa.Column("request_query", sa.JSON, nullable=True),
        sa.Column("request_body", sa.Text, nullable=True),
        sa.Column("response_status", sa.Integer, nullable=True),
        sa.Column("response_headers", sa.JSON, nullable=True),
        sa.Column("response_body", sa.Text, nullable=True),
        sa.Column("latency_ms", sa.Integer, nullable=True),
        sa.Column("client_ip", sa.String(50), nullable=True),
        sa.Column("matched_rule", sa.String(100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "idx_project_created", "mockplat_request_logs", ["project_id", "created_at"]
    )
    op.create_index(
        "idx_api_created", "mockplat_request_logs", ["api_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("idx_api_created", table_name="mockplat_request_logs")
    op.drop_index("idx_project_created", table_name="mockplat_request_logs")
    op.drop_table("mockplat_request_logs")
