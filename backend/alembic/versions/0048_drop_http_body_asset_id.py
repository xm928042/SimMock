"""去掉 http_body_asset_id 列（binary 正文格式已取消）。

Revision ID: 0048
Revises: 0047
Create Date: 2026-10-10

为什么需要它
------------
0047 给接口请求操作加了五种正文格式，其中 ``binary`` 是「整个正文就是资产库里的
一个文件」，靠 ``http_body_asset_id`` 指向它。实现完并实测后发现这条路有问题
（编辑器内嵌资产选择器的交互、以及把文件字节塞进请求体这条链路本身），用户拍定
**整块去掉**，所以这一列随之失去唯一的使用者。

本迁移只做一件事：把列删掉。格式字段从五种退回四种
（``none / urlencoded / raw / form_data``），文件能力仍然保留在 ``form-data``
的 file 行里（那些行走 ``http_form_data`` JSON 列里各自的 ``asset_id``，不依赖
本列）。

为什么不「留着但不读」
----------------------
一根没有任何代码路径读写的列比没有列更糟：后来人会以为它还承重，改表单时把它算进
「要同步的地方」，而它其实是死的。本仓对死代码的态度是一贯的——删掉并说清为什么
（参见 0046 前后对死类 ``op-expand-dark`` 的处理）。

数据丢失
--------
``DROP COLUMN`` 会丢掉该列的值。binary 格式**从未发布**（与 0047 同一次未发布的
改动里加的），所以线上/开发库不可能有有意义的存量数据；即便有，回落行为也明确：
格式取值里已经没有 ``binary``，执行端遇到不认识的格式会 400 而不是静默按 raw 发。

安全不变式
----------
删除拦截（``app/services/asset_refs.py::referencing_operations``）只保留 form-data
那一路判定。资产被删/转外链仍然会被拦——理由不变：那会让操作在运行期静默发一个
空 body。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0048"
# ⚠️ 排在 0047 之后。重号会让 alembic 只发 UserWarning 并**静默跳过**一份 DDL
# （本仓 0042/0043 重号踩过一次）。
down_revision = "0047"


def upgrade() -> None:
    """删列。MySQL 的 DROP COLUMN 是 INSTANT（元数据操作），不拷表。"""
    op.drop_column("mockplat_bank_operations", "http_body_asset_id")


def downgrade() -> None:
    """加回列（可空、无默认值、无索引）。

    加回来只为回滚完整，不 resurrect binary 格式——格式取值域在 0048 的 schema
    改动里已经去掉，回滚迁移不会把那段代码改回来。
    """
    op.add_column(
        "mockplat_bank_operations",
        sa.Column("http_body_asset_id", sa.Integer(), nullable=True),
    )
