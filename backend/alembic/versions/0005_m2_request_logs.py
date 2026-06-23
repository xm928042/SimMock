"""M2-F: add request_logs table

Revision ID: 0005
Revises: 0004
Create Date: 2026-06-23
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "request_logs",
        sa.Column("id", sa.BigInteger, primary_key=True),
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
        "idx_project_created", "request_logs", ["project_id", "created_at"]
    )
    op.create_index(
        "idx_api_created", "request_logs", ["api_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("idx_api_created", table_name="request_logs")
    op.drop_index("idx_project_created", table_name="request_logs")
    op.drop_table("request_logs")
