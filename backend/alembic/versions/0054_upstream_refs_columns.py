"""0054: 上游引用保存时计算（api_examples / bank_operations 加 upstream_refs）。

Revision ID: 0054
Revises: 0053

**仅 MySQL**（与 0051-0053 同一裁决）。

## 为什么加这两列

0053 首版在**每个 mock 请求**里扫描模板正文/响应头/步骤 SQL 来算"引用了哪些
上游快照"。扫描是免认证热路径上的 CPU 放大源（第 13 轮审计反复报 P2：
0.8MB 模板 23ms、20×256KB SQL 531ms、64×64KB 头 300ms+）。改成**保存时算一次**
（ORM before_insert/before_update 事件写入本列），运行时只读列。

- `mockplat_api_examples.upstream_refs`：`[{"kind":"api","id":12}, ...]`
- `mockplat_bank_operations.upstream_refs`：同上

存量行在迁移里 best-effort 回填；回填失败/漏掉的行走运行时回退扫描并回写。
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

_EXAMPLE = "mockplat_api_examples"
_OP = "mockplat_bank_operations"


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0054 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决）。"
        )


def _backfill() -> None:
    """best-effort 回填存量行的引用列（失败只跳过该行）。"""
    from app.services.upstream_snapshots import (
        refs_for_save_sql,
        refs_for_save_template,
    )

    conn = op.get_bind()

    def _json(refs) -> str:
        items = sorted(refs or (), key=lambda x: (x[0], x[1]))[:64]
        return json.dumps(
            [{"kind": k, "id": i} for k, i in items], ensure_ascii=False
        )

    # keyset 分批（每批 500）：一次性 .all() 会把全表 MEDIUMTEXT 读进内存，
    # 大库迁移有 OOM / 长事务风险（第 14 轮 P3）。
    last_id = 0
    while True:
        rows = conn.execute(sa.text(
            f"SELECT id, response_body, response_headers FROM {_EXAMPLE} "
            "WHERE id > :last ORDER BY id LIMIT 500"
        ), {"last": last_id}).mappings().all()
        if not rows:
            break
        for row in rows:
            last_id = row["id"]
            try:
                headers = row["response_headers"]
                if isinstance(headers, str):
                    headers = json.loads(headers)
                refs = refs_for_save_template(row["response_body"], headers)
                conn.execute(
                    sa.text(f"UPDATE {_EXAMPLE} SET upstream_refs=:v WHERE id=:i"),
                    {"v": _json(refs), "i": row["id"]},
                )
            except Exception:  # noqa: BLE001
                continue

    last_id = 0
    while True:
        rows = conn.execute(sa.text(
            f"SELECT id, sql_text FROM {_OP} "
            "WHERE id > :last ORDER BY id LIMIT 500"
        ), {"last": last_id}).mappings().all()
        if not rows:
            break
        for row in rows:
            last_id = row["id"]
            try:
                refs = refs_for_save_sql(row["sql_text"])
                conn.execute(
                    sa.text(f"UPDATE {_OP} SET upstream_refs=:v WHERE id=:i"),
                    {"v": _json(refs), "i": row["id"]},
                )
            except Exception:  # noqa: BLE001
                continue


def upgrade() -> None:
    _require_mysql()
    op.add_column(_EXAMPLE, sa.Column("upstream_refs", sa.JSON(), nullable=True))
    op.add_column(_OP, sa.Column("upstream_refs", sa.JSON(), nullable=True))
    _backfill()


def downgrade() -> None:
    _require_mysql()
    op.drop_column(_OP, "upstream_refs")
    op.drop_column(_EXAMPLE, "upstream_refs")
