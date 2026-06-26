"""alter audit_logs project_id FK to SET NULL

Revision ID: 0008
Revises: 0007
Create Date: 2026-06-26
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.drop_constraint(
            "audit_logs_ibfk_1", type_="foreignkey"
        )  # SQLite FK name
        batch_op.alter_column("project_id", nullable=True)
        batch_op.create_foreign_key(
            "audit_logs_project_id_fkey",
            "projects",
            ["project_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("audit_logs") as batch_op:
        batch_op.drop_constraint(
            "audit_logs_project_id_fkey", type_="foreignkey"
        )
        batch_op.alter_column("project_id", nullable=False)
        batch_op.create_foreign_key(
            "audit_logs_ibfk_1",
            "projects",
            ["project_id"],
            ["id"],
            ondelete="CASCADE",
        )
