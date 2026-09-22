"""0035: AI 配置拍平（一张表两种域，取消预设概念）

Revision ID: 0035
Revises: 0034

设计：docs/superpowers/specs/2026-09-22-ai-config-flatten-design.md（§5）

upgrade 数据搬运（幂等守卫，MySQL/SQLite 双兼容）：
1. 历史 scope='public' 行转为 scope='system'（系统级配置，授权后可用）。
2. 预设行（mockplat_ai_providers）整体搬进 ai_configs scope=system，
   字段映射：name/api_format/base_url/model/timeout←default_timeout_s/
   proxy←default_proxy_url/api_key_enc 直搬/sort_order→priority/remark/
   is_enabled；probe_mode 默认 auto；thinking_meta 置空。
   id 显式延续（INSERT 带 id = 预设 id；与现存 ai_configs id 碰撞时退化为
   自增并记映射表）。授权搬运走映射表，不断链。
 3. 跟随行（scope=project 且 provider 非空 + follow 真，且预设仍存在）：
    前置检查——缺项目授权的跟随行直接中断升级并列出 id（管理员先补授权
    再升，禁止 granted_by=NULL 的无审计补建）；有授权的删行；默认指针
    指向它则置空；thinking_meta 随行丢弃（重探，明示）。
   预设已不存在的跟随行按快照处理（保留，provider 置空——与旧解析
   "预设已删按快照用"一致，不丢数据）。
4. 快照行（provider 非空 + follow 假，含悬空引用）：provider 置空保留。
 5. 授权两表改名搬运（含 granted_by，原样搬运，NULL 由 0036 回填收紧）：
    ai_provider_grants → ai_config_grants（provider_id→system_config_id，
    经 id 映射表），ai_provider_user_grants → ai_config_user_grants；
    只改名，结构不动。
 6. 删 ai_configs.provider_id/follow_preset 列；删 ai_providers 表。

downgrade 代码门禁：先查不可恢复数据——系统域行（0035 搬入的预设/
历史 public 行）或 NULL Key 行（纯模板行）存在时直接 raise，中止降级
并指引从迁移前备份恢复（设计 §5.5：数据回滚靠备份，不藏话）；仅当
两者皆无时才做结构恢复（删新表/恢复列与旧表结构，api_key_enc 恢复
NOT NULL——门禁已保证无 NULL 行，仍先断言再改）。
"""

from alembic import op
import sqlalchemy as sa


revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns_of(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _create_ai_grant_table() -> None:
    op.create_table(
        "mockplat_ai_config_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "system_config_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_ai_configs.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "is_enabled", sa.Boolean(), nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("granted_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "system_config_id", "project_id",
            name="uk_mockplat_ai_config_grants_ref_project",
        ),
    )


def _create_ai_user_grant_table() -> None:
    op.create_table(
        "mockplat_ai_config_user_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "system_config_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_ai_configs.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "granted_by",
            sa.Integer(),
            sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "system_config_id", "project_id", "user_id",
            name="uk_ai_config_user_grants_triple",
        ),
    )


def _set_nullable(table: str, column: str, coltype, nullable: bool) -> None:
    """改列可空性：MySQL 直接 ALTER；SQLite 走 batch 重建表。"""
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(table) as batch:
            batch.alter_column(
                column, existing_type=coltype, nullable=nullable)
    else:
        op.alter_column(
            table, column, existing_type=coltype, nullable=nullable)


def upgrade() -> None:
    tables = _tables()
    if "mockplat_ai_configs" not in tables:
        return
    conn = op.get_bind()

    # 前置检查（任何数据搬运前）：预设仍存在的跟随行必须已有项目授权，
    # 缺授权直接中断并列出 id——管理员补授权后再升，禁止无审计补建。
    cols = _columns_of("mockplat_ai_configs")
    has_ref = "provider_id" in cols and "follow_preset" in cols
    if has_ref and "mockplat_ai_providers" in tables:
        follows = conn.execute(sa.text(
            "SELECT id, project_id, provider_id FROM mockplat_ai_configs "
            "WHERE scope='project' AND provider_id IS NOT NULL "
            "AND follow_preset=1"
        )).mappings().all()
        live_prov_ids = {
            int(r[0]) for r in conn.execute(
                sa.text("SELECT id FROM mockplat_ai_providers")).fetchall()
        }
        if "mockplat_ai_provider_grants" in tables:
            granted_pairs = {
                (int(r[0]), int(r[1])) for r in conn.execute(sa.text(
                    "SELECT provider_id, project_id "
                    "FROM mockplat_ai_provider_grants")).fetchall()
            }
        else:
            granted_pairs = set()
        missing = [
            int(fr["id"]) for fr in follows
            if int(fr["provider_id"]) in live_prov_ids
            and (int(fr["provider_id"]), int(fr["project_id"]))
            not in granted_pairs
        ]
        if missing:
            raise RuntimeError(
                "0035 中断："
                f"{len(missing)} 个跟随行缺少项目授权（预设仍存在，删行将断链），"
                f"配置 ids={sorted(missing)}。"
                "请管理员先补授权（ai_provider_grants）再升，"
                "禁止 granted_by=NULL 的无审计补建。"
            )

    # 0. 系统域 Key 可空（纯模板行 api_key_enc=NULL）：先放行可空性
    _set_nullable("mockplat_ai_configs", "api_key_enc", sa.Text(), True)

    # 1. 历史 public 行转为 system（授权后可用；Key 随行变托管）
    if "mockplat_ai_providers" in tables:
        conn.execute(sa.text(
            "UPDATE mockplat_ai_configs SET scope='system' "
            "WHERE scope='public'"
        ))

    # 2. 预设行搬系统域（id 显式延续；碰撞退化自增，映射表保证授权不断链）
    id_map: dict[int, int] = {}
    if "mockplat_ai_providers" in tables:
        existing_ids = {
            int(r[0]) for r in conn.execute(
                sa.text("SELECT id FROM mockplat_ai_configs")).fetchall()
        }
        provs = conn.execute(sa.text(
            "SELECT id, name, api_format, base_url, model, "
            "default_timeout_s, default_proxy_url, api_key_enc, "
            "is_enabled, sort_order, remark "
            "FROM mockplat_ai_providers ORDER BY id"
        )).mappings().all()
        for pr in provs:
            pid = int(pr["id"])
            params = {
                "name": pr["name"],
                "base_url": pr["base_url"],
                "api_key_enc": pr["api_key_enc"],
                "model": pr["model"],
                "timeout_s": pr["default_timeout_s"]
                if pr["default_timeout_s"] is not None else 60,
                "api_format": pr["api_format"] or "openai_chat",
                "proxy_url": pr["default_proxy_url"],
                "priority": pr["sort_order"]
                if pr["sort_order"] is not None else 0,
                "is_enabled": pr["is_enabled"],
                "remark": pr["remark"],
            }
            if pid not in existing_ids:
                params["id"] = pid
                conn.execute(
                    sa.text(
                        "INSERT INTO mockplat_ai_configs "
                        "(id, scope, project_id, name, base_url, api_key_enc, "
                        "model, timeout_s, probe_mode, api_format, proxy_url, "
                        "is_active, priority, is_enabled, remark, "
                        "thinking_meta) "
                        "VALUES (:id, 'system', NULL, :name, :base_url, "
                        ":api_key_enc, :model, :timeout_s, 'auto', "
                        ":api_format, :proxy_url, 0, :priority, :is_enabled, "
                        ":remark, NULL)"
                    ),
                    params,
                )
                rid = pid
                existing_ids.add(pid)
            else:
                # 碰撞（现存绑定行占用该 id）：退化自增，映射表记新 id。
                rid = conn.execute(
                    sa.text(
                        "INSERT INTO mockplat_ai_configs "
                        "(scope, project_id, name, base_url, api_key_enc, "
                        "model, timeout_s, probe_mode, api_format, proxy_url, "
                        "is_active, priority, is_enabled, remark, "
                        "thinking_meta) "
                        "VALUES ('system', NULL, :name, :base_url, "
                        ":api_key_enc, :model, :timeout_s, 'auto', "
                        ":api_format, :proxy_url, 0, :priority, :is_enabled, "
                        ":remark, NULL)"
                    ),
                    params,
                ).lastrowid
                existing_ids.add(int(rid))
            id_map[pid] = int(rid)

    # 3/4. 跟随行删（授权经前置检查必已存在，直接删）/快照行置空；
    # 默认指针同步置空
    deleted_ids: list[int] = []
    if has_ref:
        follows = conn.execute(sa.text(
            "SELECT id, project_id, provider_id FROM mockplat_ai_configs "
            "WHERE scope='project' AND provider_id IS NOT NULL "
            "AND follow_preset=1"
        )).mappings().all()
        for fr in follows:
            fid, pid, provid = int(fr["id"]), int(fr["project_id"]), int(fr["provider_id"])
            if provid not in id_map:
                continue  # 预设已删的跟随行：按下步快照处理（保留）
            # 授权必已存在（前置检查保证），直接删行，不断链。
            deleted_ids.append(fid)
        if deleted_ids:
            placeholders = ", ".join(str(i) for i in deleted_ids)
            conn.execute(sa.text(
                f"DELETE FROM mockplat_ai_configs WHERE id IN ({placeholders})"
            ))
            if "default_ai_binding_id" in _columns_of("mockplat_projects"):
                conn.execute(sa.text(
                    "UPDATE mockplat_projects SET default_ai_binding_id=NULL "
                    f"WHERE default_ai_binding_id IN ({placeholders})"
                ))
        # 快照行（含预设已删的跟随行）：provider 置空保留，其余不动
        conn.execute(sa.text(
            "UPDATE mockplat_ai_configs SET provider_id=NULL "
            "WHERE provider_id IS NOT NULL"
        ))

    # 5. 授权两表改名搬运（含 granted_by，原样搬运，NULL 由 0036 回填收紧；
    #    悬空引用跳过）
    if "mockplat_ai_config_grants" not in _tables():
        _create_ai_grant_table()
    if "mockplat_ai_config_user_grants" not in _tables():
        _create_ai_user_grant_table()
    if "mockplat_ai_provider_grants" in _tables():
        old_g = conn.execute(sa.text(
            "SELECT provider_id, project_id, is_enabled, granted_by, created_at "
            "FROM mockplat_ai_provider_grants"
        )).mappings().all()
        for g in old_g:
            if int(g["provider_id"]) not in id_map:
                continue
            exists = conn.execute(
                sa.text(
                    "SELECT id FROM mockplat_ai_config_grants "
                    "WHERE system_config_id=:s AND project_id=:j LIMIT 1"
                ),
                {"s": id_map[int(g["provider_id"])], "j": int(g["project_id"])},
            ).scalar()
            if exists is None:
                conn.execute(
                    sa.text(
                        "INSERT INTO mockplat_ai_config_grants "
                        "(system_config_id, project_id, is_enabled, granted_by, "
                        "created_at) "
                        "VALUES (:s, :j, :e, :b, :c)"
                    ),
                    {"s": id_map[int(g["provider_id"])],
                     "j": int(g["project_id"]), "e": g["is_enabled"],
                     "b": g["granted_by"], "c": g["created_at"]},
                )
    if "mockplat_ai_provider_user_grants" in _tables():
        old_u = conn.execute(sa.text(
            "SELECT provider_id, project_id, user_id, granted_by, created_at "
            "FROM mockplat_ai_provider_user_grants"
        )).mappings().all()
        for g in old_u:
            if int(g["provider_id"]) not in id_map:
                continue
            exists = conn.execute(
                sa.text(
                    "SELECT id FROM mockplat_ai_config_user_grants "
                    "WHERE system_config_id=:s AND project_id=:j "
                    "AND user_id=:u LIMIT 1"
                ),
                {"s": id_map[int(g["provider_id"])],
                 "j": int(g["project_id"]), "u": int(g["user_id"])},
            ).scalar()
            if exists is None:
                conn.execute(
                    sa.text(
                        "INSERT INTO mockplat_ai_config_user_grants "
                        "(system_config_id, project_id, user_id, granted_by, "
                        "created_at) "
                        "VALUES (:s, :j, :u, :b, :c)"
                    ),
                    {"s": id_map[int(g["provider_id"])],
                     "j": int(g["project_id"]), "u": int(g["user_id"]),
                     "b": g["granted_by"], "c": g["created_at"]},
                )
    if "mockplat_ai_provider_grants" in _tables():
        op.drop_table("mockplat_ai_provider_grants")
    if "mockplat_ai_provider_user_grants" in _tables():
        op.drop_table("mockplat_ai_provider_user_grants")

    # 6. 删引用列 + 预设表（先确认 ORM/路由已无引用，见 0035 说明）
    cols = _columns_of("mockplat_ai_configs")
    if "provider_id" in cols:
        try:
            op.drop_constraint("fk_ai_configs_provider_id",
                               "mockplat_ai_configs", type_="foreignkey")
        except Exception:
            pass
        try:
            op.drop_index("ix_mockplat_ai_configs_provider_id",
                          table_name="mockplat_ai_configs")
        except Exception:
            pass
        op.drop_column("mockplat_ai_configs", "provider_id")
    if "follow_preset" in _columns_of("mockplat_ai_configs"):
        op.drop_column("mockplat_ai_configs", "follow_preset")
    if "mockplat_ai_providers" in _tables():
        op.drop_table("mockplat_ai_providers")


def downgrade() -> None:
    tables = _tables()
    # 代码门禁（数据变更前）：不可恢复数据存在时直接中断，不做任何结构
    # 变更——已搬入的系统域行 / NULL Key 纯模板行降级后无处可去，downgrade
    # 只恢复结构，数据回滚请从迁移前备份恢复（设计 §5.5）。
    if "mockplat_ai_configs" in tables:
        conn = op.get_bind()
        n_sys = conn.execute(sa.text(
            "SELECT COUNT(*) FROM mockplat_ai_configs WHERE scope='system'"
        )).scalar() or 0
        n_nullkey = conn.execute(sa.text(
            "SELECT COUNT(*) FROM mockplat_ai_configs "
            "WHERE api_key_enc IS NULL"
        )).scalar() or 0
        blockers = []
        if n_sys:
            blockers.append(f"{n_sys} 行系统域配置（0035 搬入，降级无处可去）")
        if n_nullkey:
            blockers.append(f"{n_nullkey} 行 NULL Key（纯模板行，旧结构要求 NOT NULL）")
        if blockers:
            raise RuntimeError(
                "0035 downgrade 中断：存在不可恢复数据——"
                + "；".join(blockers)
                + "。downgrade 仅恢复结构，不恢复数据；"
                "请从迁移前备份恢复，不要强行降级。"
            )
    # 先恢复预设表（授权表的 FK 引用它，MySQL 建表时即检查目标表存在性）
    if "mockplat_ai_providers" not in tables:
        op.create_table(
            "mockplat_ai_providers",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("api_format", sa.String(20), nullable=False,
                      server_default="openai_chat"),
            sa.Column("base_url", sa.String(500), nullable=False),
            sa.Column("model", sa.String(100), nullable=False),
            sa.Column("default_timeout_s", sa.Integer(), nullable=False,
                      server_default="60"),
            sa.Column("default_proxy_url", sa.String(500), nullable=True),
            sa.Column("api_key_enc", sa.Text(), nullable=True),
            sa.Column("is_enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("remark", sa.String(500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        )
        tables = _tables()
    # 恢复旧授权表结构（空表；数据回滚靠迁移前备份）
    if "mockplat_ai_provider_grants" not in tables:
        op.create_table(
            "mockplat_ai_provider_grants",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "provider_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_ai_providers.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "is_enabled", sa.Boolean(), nullable=False,
                server_default=sa.text("1"),
            ),
            sa.Column("granted_by", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "provider_id", "project_id",
                name="uk_mockplat_ai_provider_grants_ref_project",
            ),
        )
    if "mockplat_ai_provider_user_grants" not in tables:
        op.create_table(
            "mockplat_ai_provider_user_grants",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "provider_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_ai_providers.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "granted_by",
                sa.Integer(),
                sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint(
                "provider_id", "project_id", "user_id",
                name="uk_ai_provider_user_grants_triple",
            ),
        )
    if "mockplat_ai_config_user_grants" in tables:
        op.drop_table("mockplat_ai_config_user_grants")
    if "mockplat_ai_config_grants" in tables:
        op.drop_table("mockplat_ai_config_grants")
    # 恢复引用列（预设表已在本函数开头恢复，FK 目标存在）
    cols = _columns_of("mockplat_ai_configs") if "mockplat_ai_configs" in tables else set()
    if "provider_id" not in cols and "mockplat_ai_configs" in tables:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("provider_id", sa.Integer(), nullable=True),
        )
        try:
            op.create_foreign_key(
                "fk_ai_configs_provider_id",
                "mockplat_ai_configs", "mockplat_ai_providers",
                ["provider_id"], ["id"], ondelete="SET NULL",
            )
        except Exception:
            pass
        try:
            op.create_index("ix_mockplat_ai_configs_provider_id",
                            "mockplat_ai_configs", ["provider_id"])
        except Exception:
            pass
    if "follow_preset" not in cols and "mockplat_ai_configs" in tables:
        op.add_column(
            "mockplat_ai_configs",
            sa.Column("follow_preset", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
        )
    # api_key_enc 恢复 NOT NULL（旧结构要求；门禁已保证无 NULL 行，
    # 此处先断言再改，双保险）。
    if "mockplat_ai_configs" in tables:
        n_null = op.get_bind().execute(sa.text(
            "SELECT COUNT(*) FROM mockplat_ai_configs "
            "WHERE api_key_enc IS NULL"
        )).scalar() or 0
        if n_null:
            raise RuntimeError(
                f"0035 downgrade 中断：仍有 {n_null} 行 NULL Key，"
                "旧结构 api_key_enc 要求 NOT NULL；请从迁移前备份恢复，"
                "不要强行降级。"
            )
        key_nullable = next(
            (c.get("nullable", True) for c in sa.inspect(op.get_bind())
             .get_columns("mockplat_ai_configs") if c["name"] == "api_key_enc"),
            True,
        )
        if key_nullable:
            _set_nullable("mockplat_ai_configs", "api_key_enc", sa.Text(), False)
