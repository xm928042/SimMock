"""数据银行接口请求操作新增正文格式五列（0047）。

Revision ID: 0047
Revises: 0046
Create Date: 2026-10-10

为什么需要它
------------
接口请求操作的正文只有 ``http_body`` 一整串 raw。后果是三件事都做不到：

1. ``x-www-form-urlencoded`` 要靠用户手拼 ``a=1&b=2`` 并自己记得写 Content-Type；
2. ``form-data``（文本字段 + 文件）与 ``binary``（整个正文就是一个文件）**无法
   表达** —— 后者尤其致命：``http_body`` 在 MySQL 是 TEXT（64KB），大一点的
   文件连存都存不进去；
3. 「这个请求到底带不带正文」在界面上看不出来，编辑器永远占着三块地方。

于是编辑区改成 Postman 式页签 + 五种格式：``none / urlencoded / raw(json|text|xml)
/ form_data / binary``。binary 与 form-data 的文件部分走**资产库**取字节
（``Asset.content_b64``，单文件 ≤11MB），``http_body`` 不再承担这个职责。

五列，以及 NULL 的语义
----------------------
=========================  ==========================================  ==========================
列                         取值                                          NULL（存量行）
=========================  ==========================================  ==========================
``http_body_format``       none/urlencoded/raw/form_data/binary           ``raw``（改造前唯一形态）
``http_raw_type``          json/text/xml                                  ``json``
``http_urlencoded``        urlencoded 的有序行                           无
``http_form_data``         form-data 的有序行（含 type 与 asset_id）       无
``http_body_asset_id``     binary 正文取自哪个资产                       无
=========================  ==========================================  ==========================

⚠️ ``http_body_format`` 的 NULL **必须**等于 raw：否则升级后每一条存量接口请求
操作的发送行为都会变（这是本次迁移唯一的安全红线）。同理 ``http_raw_type`` 的
NULL 取 ``json`` —— 它只影响编辑器占位与 Content-Type 补全，不改变正文怎么发。

为什么 urlencoded 与 form-data 是**两列**
----------------------------------------
共用一列就要给「urlencoded 模式下出现 ``type:'file'`` 的行」发明规则：静默丢弃
是本仓最该防的那类丢失（用户在一种格式下配的文件，切个格式就没了），改成报错则
用户连预览自己的配置都做不到。分列让错配在结构上不可能，行数徽标与资产删除拦截
的口径也随之唯一。

为什么是**可空、无 server_default**
----------------------------------
1. **不锁表**：MySQL 8.0 的 INSTANT ADD COLUMN 要求新列可空且无默认值（本仓
   目标包含 8.0.28 及更早版本）。``mockplat_bank_operations`` 在有流量的项目上
   会被前后置步骤反复读取，锁表的代价直接落在请求路径上。
2. **不替存量行做决定**：任何默认值都等于把「用户没管过」批量写成某个具体值 ——
   NULL 才是「保持现状」，与 0044/0046 是同一条取舍。
3. 无默认值 ⇒ 每条写入路径都必须显式决定传什么。

安全不变式（不要在后续迁移里"优化"掉）
--------------------------------------
- ``http_body_asset_id`` **不建 ForeignKey**：``mockapi_schema.sql`` 第 4 行明令
  DDL 不建外键约束（与 ``models/asset.py`` 同一口径），删除拦截由
  ``app/services/asset_refs.py`` 的 ``referencing_operations`` 显式负责。
- 该列也不建索引：没有任何「按资产反查操作」的查询（删除拦截按 ``project_id``
  扫），一根绝大多数行为 NULL 的列建索引只是白付写入成本。
- 执行端对 file 行/binary 一律 fail-closed：资产不存在、跨项目、``kind='url'``
  （不存字节）、``content_b64`` 为空或 base64 损坏，都是 400 且**不发请求**。

downgrade 会**真的丢数据**
--------------------------
五列 drop 后，用户配的格式、键值行与资产引用全部消失，正文回落成 ``http_body``
（raw）。这是可逆的——重新设置即可——且回落值是安全的（raw 是改造前的既有形态），
所以直接 drop，不做归档（本仓没有归档列）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0047"
# ⚠️ 排在 0046 之后。编号重号会让 alembic 只发 UserWarning 并**静默跳过**一份
# DDL（本仓 0042/0043 重号踩过一次），所以显式指向 0046。
down_revision = "0046"

_COLUMNS = (
    ("http_body_format", sa.String(length=16)),
    ("http_raw_type", sa.String(length=8)),
    ("http_urlencoded", sa.JSON()),
    ("http_form_data", sa.JSON()),
    ("http_body_asset_id", sa.Integer()),
)


def upgrade() -> None:
    """加五列。可空 + 无默认值 ⇒ INSTANT DDL，不锁表、不回填。

    刻意**不**用 ``server_default``：见模块 docstring——NULL 本身就是
    「改造前的形态」，任何默认值都等于替存量行做决定。
    """
    for name, type_ in _COLUMNS:
        op.add_column(
            "mockplat_bank_operations",
            sa.Column(name, type_, nullable=True),
        )


def downgrade() -> None:
    """删五列。丢掉的是格式配置，正文回落成 http_body（raw，安全且明确）。

    MySQL 的 DROP COLUMN 是 INSTANT（元数据操作），不会拷表。
    """
    for name, _ in reversed(_COLUMNS):
        op.drop_column("mockplat_bank_operations", name)
