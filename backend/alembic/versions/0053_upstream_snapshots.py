"""0053: 上游响应快照表 + request_logs.upstream_refs。

Revision ID: 0053
Revises: 0052

**本迁移仅支持 MySQL**（与 0051/0052 同一裁决）：生产即 MySQL（DEPLOY.md 的唯一
DB 要求），SQLite 已不是受支持的迁移目标。dialect 不是 mysql 时显式抛
RuntimeError，不静默跳过 —— 静默跳过会留下 schema 漂移（版本号推进了、表却没建）。

## 这次改什么

1. 新表 `mockplat_upstream_snapshots`：A 的每次成功响应留 30 分钟，供 B 用
   `${upstream.api[<id>].body.x}` / `:upstream.api.<id>.body.x` 引用。
   - 唯一键 `uq_upstream_snapshots_scope (project_id, session_key, api_id, example_id)`
     = "最近一次覆盖"语义（不累积行）。
   - 两条查询索引：按 api / 按 example 各一条（都带 project + session 前缀）。
   - `session_key` 空串 = 调用方没带 `X-Mock-Session`（读取时回落项目内最近一次）。
2. `mockplat_request_logs` 加 `upstream_refs JSON NULL`：本次响应引用到的上游
   快照（kind/id/snapshot_id/at），只记引用关系，不存响应体。

## downgrade

先删列再删表（逆序）。两处都是可逆的：删表会丢掉**临时快照**（30 分钟 TTL 的
数据，没有保留价值）；删列会丢掉引用记录（历史日志的该字段消失，属于已知损失，
与 0052 的 downgrade 同类语义）。不抛错、不静默 no-op —— 迁移链可逆是本仓契约。

## DDL 与三处同步

`app/models/upstream_snapshot.py`（ORM 唯一真源）、本文件、`mockapi_schema.sql`
逐列一致。表名/列名/索引名与模型 `__table_args__` 逐字同构，别只改一处。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

_TBL = "mockplat_upstream_snapshots"
_LOG_TBL = "mockplat_request_logs"


def _require_mysql() -> None:
    name = op.get_bind().dialect.name
    if name != "mysql":
        raise RuntimeError(
            f"迁移 0053 仅支持 MySQL（当前 dialect={name!r}）：SQLite 已不是"
            "受支持的迁移目标（2026-10-13 裁决，生产即 MySQL / DEPLOY.md）。"
            "在 SQLite 上跑全链迁移请钉在 0050；0053 没有 SQLite 分支。"
        )


def upgrade() -> None:
    _require_mysql()
    op.create_table(
        _TBL,
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column(
            "session_key", sa.String(length=64, collation="utf8mb4_bin"),
            nullable=False, server_default="",
        ),
        sa.Column("api_id", sa.Integer(), nullable=False),
        sa.Column("example_id", sa.Integer(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("body", mysql.MEDIUMTEXT(), nullable=True),
        # DATETIME(6)：微秒精度是"最近一次"语义的保证（见 models 注释）
        sa.Column(
            "updated_at", mysql.DATETIME(fsp=6), nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP(6)"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id", "session_key", "api_id", "example_id",
            name="uq_upstream_snapshots_scope",
        ),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_unicode_ci",
    )
    op.create_index(
        "ix_upstream_snapshots_lookup_api",
        _TBL,
        ["project_id", "session_key", "api_id", "updated_at"],
        unique=False,
    )
    op.create_index(
        "ix_upstream_snapshots_lookup_example",
        _TBL,
        ["project_id", "session_key", "example_id", "updated_at"],
        unique=False,
    )
    # 无 session 回落路径（索引前缀不带 session_key）+ 清理路径
    op.create_index(
        "ix_upstream_snapshots_lookup_api_nosession",
        _TBL, ["project_id", "api_id", "updated_at"], unique=False,
    )
    op.create_index(
        "ix_upstream_snapshots_lookup_example_nosession",
        _TBL, ["project_id", "example_id", "updated_at"], unique=False,
    )
    op.create_index(
        "ix_upstream_snapshots_cleanup",
        _TBL, ["project_id", "updated_at"], unique=False,
    )
    # 删接口/模板时按 api_id / example_id 清快照
    op.create_index(
        "ix_upstream_snapshots_api_id", _TBL, ["api_id"], unique=False,
    )
    op.create_index(
        "ix_upstream_snapshots_example_id", _TBL, ["example_id"], unique=False,
    )
    op.add_column(
        _LOG_TBL,
        sa.Column("upstream_refs", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    _require_mysql()
    op.drop_column(_LOG_TBL, "upstream_refs")
    op.drop_index("ix_upstream_snapshots_example_id", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_api_id", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_cleanup", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_lookup_example_nosession", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_lookup_api_nosession", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_lookup_example", table_name=_TBL)
    op.drop_index("ix_upstream_snapshots_lookup_api", table_name=_TBL)
    op.drop_table(_TBL)
