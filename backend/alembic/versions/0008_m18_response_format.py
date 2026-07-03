"""M18: example 增加 response_format 字段

Revision ID: 0008
Revises: 0007a
Create Date: 2026-06-26

背景：
- 之前 example 的"返回格式"只通过 response_headers.Content-Type 间接表达，
  一旦用户在响应头里漏写或写错 key（例如写成 "Content"），后端就会回退到
  默认的 application/json，造成"模板里选了 XML，请求后却拿到 JSON"的疑惑。
- 这次把"返回格式"作为 example 的一等公民字段持久化，后端组装响应时优先
  按"显式 Content-Type > response_format 派发 > application/json 兜底"
  的顺序确定 Content-Type，前端切格式时同步写入这个字段即可。

字段：
- response_format VARCHAR(16)，可空，取值 json/xml/html/text；NULL 表示未指定
  （兼容老数据，运行时仍走原来 headers/兜底逻辑）。

兼容性：
- 老 example 行 response_format = NULL，行为不变；
- 新 example / 用户在 UI 切过格式的 example 会写入具体值。
"""
from alembic import op
import sqlalchemy as sa


revision = "0008"
down_revision = "0007a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 新字段：可空字符串，无默认值（让"未指定"和"指定 json"区分开）
    op.add_column(
        "mockplat_api_examples",
        sa.Column("response_format", sa.String(length=16), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mockplat_api_examples", "response_format")
