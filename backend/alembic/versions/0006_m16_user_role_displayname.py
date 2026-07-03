"""M16: 用户角色 + 显示名 - users 表追加 display_name / is_admin 列

Revision ID: 0006
Revises: 0005
Create Date: 2026-06-25

这次迁移配合后端引入"管理员角色"：
- display_name(VARCHAR(100), nullable=True)
    用作"姓名"，便于在管理员视图里区分同名账号；不强制要求填写
- is_admin(BOOLEAN, NOT NULL, server_default=0)
    管理员标志位；只有 is_admin=True 的用户能调用 /api/v1/users 类接口

SQLite 在 alembic 里通过 batch_alter_table 才能稳妥地 ADD COLUMN，
这里直接用 op.add_column 是因为现行 alembic 版本支持 SQLite alter add，
和老迁移保持一致风格。
"""
from alembic import op
import sqlalchemy as sa


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 姓名（可空）
    op.add_column(
        "mockplat_users",
        sa.Column("display_name", sa.String(100), nullable=True),
    )
    # 是否管理员；NOT NULL + 默认 0，保证旧数据自动是普通用户
    op.add_column(
        "mockplat_users",
        sa.Column(
            "is_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    # 把原本的 admin 账号自动升级为管理员；如果用户名不是 'admin' 就跳过
    # （生产 / 测试 conftest 都不会跑到这一行 UPDATE 之外，安全）
    op.execute("UPDATE mockplat_users SET is_admin = 1 WHERE username = 'admin'")


def downgrade() -> None:
    op.drop_column("mockplat_users", "is_admin")
    op.drop_column("mockplat_users", "display_name")
