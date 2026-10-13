"""0037: 前后置上移Api + 日志步骤段 + 数据源个人授权 + 变量来源 + 写标志

Revision ID: 0037
Revises: 0036

说明：计划原编号 0038（假定 head=0037），实际基线 head=0036，
故顺延为 0037，单文件单链 0036→0037，DDL 内容与计划一致。

upgrade：
1. mockplat_apis 加 pre_steps/post_steps（JSON NULL，Api 级前后置，上限 10
   由应用层保证，见任务 3）。
2. mockplat_request_logs 加 steps_detail（JSON NULL，一行合记步骤执行明细）。
3. mockplat_bank_variables 加 source（VARCHAR(20) 非空，默认'手动'）。
4. mockplat_bank_operations 加 is_write（布尔非空，默认假，见任务 5 写入安全）。
5. mockplat_datasource_presets 加 last_test_ok/last_test_at（联通测试标记）。
6. 新建 mockplat_datasource_user_grants（preset, project, user 三元唯一）。
7. 存量搬迁：同 api 下各模板 pre_steps 按 sort_order 合并去重（按 op_id），
   上限 10，超限截断 + alembic warning；模板无步骤的 api 跳过（列保持 NULL）。

downgrade：逆序删 7 列 + 删 1 张授权表，数据不可逆，故先过破坏性门禁
（约定同 0035：有不可恢复数据就拦下并指引先备份，门禁实现在 downgrade 开头）。
门禁判的是「有内容」而非「非 NULL」——pre_steps/post_steps/steps_detail 都是
裸 Column(JSON)（未开 none_as_null），应用写 Python None → 落库 JSON 字面量
null、写 [] → []，且读路径 `pre_steps or None` 本就把空当未配置：
1. mockplat_apis.pre_steps/post_steps：0037 新增的接口级配置无处可去
   （从模板搬迁来的那部分仍可从 mockplat_api_examples 重新推导）
2. mockplat_request_logs.steps_detail：全部历史步骤执行轨迹，无处可去
3. mockplat_datasource_user_grants 全部授权行（预设→项目→用户授权关系，
   无人能重建）
另 4 列的值也随列丢弃，但**刻意不设门禁**（拦了只徒增摩擦，理由如下）：
- mockplat_bank_variables.source：列默认「手动」，未标注即手动，可派生
- mockplat_bank_operations.is_write：每个操作一个人工勾选标记，丢失后 UI 里
  重勾即可（人工可恢复，但不是自动派生，故在此说明取舍）
- mockplat_datasource_presets.last_test_ok/last_test_at：联通测试标记，
  重跑一次联通测试即再生
模板级 pre_steps（mockplat_api_examples）不在本迁移的列/表范围内，降级不动它。
"""

import json as _j
import logging

from alembic import op
import sqlalchemy as sa


revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

# 门禁谓词：JSON 列的「无数据」字面量形态。跨方言要点（都实测过，别简化）：
# - MySQL 下 `col NOT IN ('null','[]','{}')` **不成立**——字符串字面量按 JSON
#   字符串参与比较，与 JSON 值比恒不等，故三种空形态全被误算成有数据；
#   必须先把 JSON 转成文本再比（TRIM 是标准函数，不挑版本）。
# - 不用 JSON_TYPE（当年为兼容 SQLite 而避开——SQLite 已从应用自身存储退场，
#   但改写会动到已跑过迁移的产物，故保持原样）；
#   不用 JSON_LENGTH（MySQL 下 JSON null 的 JSON_LENGTH = 1，判不出来）。
_EMPTY_JSON_FORMS_SQL = "'null', '[]', '{}'"


def _json_has_content(col: str) -> str:
    """该 JSON 列是否存着真内容（跨方言 SQL 片段）。

    col 取自源码内的字面量元组，非外部输入。真内容含真内容数组/对象；
    SQL NULL 与 'null'/'[]'/'{}' 三种空形态都算「无数据」（应用语义：空=未配置）。
    """
    return (f"({col} IS NOT NULL AND TRIM({col}) NOT IN "
            f"({_EMPTY_JSON_FORMS_SQL}))")


def _parse_steps(raw):
    """脏数据容忍解析：坏 JSON/非列表标量行跳过（warning），不中断整库升级。"""
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            logging.getLogger("alembic").warning("pre_steps 非 utf8 行跳过")
            return []
    if isinstance(raw, str):
        try:
            parsed = _j.loads(raw)
        except ValueError:
            logging.getLogger("alembic").warning("pre_steps 脏 JSON 行跳过: %r", raw[:80])
            return []
        if not isinstance(parsed, list):
            logging.getLogger("alembic").warning("pre_steps 非列表标量行跳过: %r", raw[:80])
            return []
        return parsed
    return []


def _merge_step_fields(st: dict) -> dict:
    """首个模板的步骤字段保留：op_id 必带，required/fallback 有则带上。

    搬迁去重按 op_id，首个模板胜出（含降级配置）；已升级库无法重跑，
    旧库缺 required/fallback 属预期（新库生效）。"""
    out: dict = {"op_id": st.get("op_id")}
    for k in ("required", "fallback"):
        if k in st:
            out[k] = st[k]
    return out


def upgrade():
    op.add_column("mockplat_apis", sa.Column("pre_steps", sa.JSON(), nullable=True))
    op.add_column("mockplat_apis", sa.Column("post_steps", sa.JSON(), nullable=True))
    op.add_column("mockplat_request_logs", sa.Column("steps_detail", sa.JSON(), nullable=True))
    op.add_column("mockplat_bank_variables", sa.Column("source", sa.String(20), nullable=False, server_default="手动"))
    op.add_column("mockplat_bank_operations", sa.Column("is_write", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mockplat_datasource_presets", sa.Column("last_test_ok", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mockplat_datasource_presets", sa.Column("last_test_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table("mockplat_datasource_user_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("preset_id", sa.Integer(), sa.ForeignKey("mockplat_datasource_presets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("preset_id", "project_id", "user_id"),
    )
    # 存量搬迁：同api下各模板pre_steps按sort_order合并去重，上限10，超限截断+warning
    # 注：已升级库不受影响（搬迁只在 upgrade 时跑一次），新库生效；
    # 去重保留首个模板的 required/fallback（见 _merge_step_fields）。
    conn = op.get_bind()
    for (api_id,) in conn.execute(sa.text("SELECT id FROM mockplat_apis")).fetchall():
        rows = conn.execute(sa.text("SELECT pre_steps FROM mockplat_api_examples WHERE api_id=:a ORDER BY sort_order, id"), {"a": api_id}).fetchall()
        merged, seen = [], set()
        for (raw,) in rows:
            for st in _parse_steps(raw):
                oid = (st or {}).get("op_id") if isinstance(st, dict) else None
                # 脏数据守卫（契约见 _parse_steps docstring：脏行跳过、不中断整库升级）：
                # op_id 必须是正整数。这里挡掉两类会让升级崩在"DDL 已提交、版本号
                # 未推进"的半迁移状态的值——
                #   1) list/dict：seen 是 set，`oid not in seen` 触发 hash() 抛
                #      TypeError: unhashable，而本循环跑在 7 个 add_column 之后，
                #      MySQL DDL 隐式提交 → 重试直接 Duplicate column，须人工改库；
                #   2) bool / 数字字符串：是 int 的子类/可转数字，MySQL 里
                #      `id = TRUE` 会静默命中 id=1 的操作（执行错步骤），比崩溃更危险。
                # 模板级 pre_steps 声明为 list[dict[str, Any]]，元素零校验，
                # 脏值可由 PUT /examples/{id} 直接写进库，故必须在迁移里兜。
                if oid is not None and (isinstance(oid, bool) or not isinstance(oid, int) or oid <= 0):
                    logging.getLogger("alembic").warning("pre_steps 非法 op_id 跳过: %r", oid)
                    continue
                if oid and oid not in seen:
                    seen.add(oid); merged.append(_merge_step_fields(st))
        if len(merged) > 10:
            logging.getLogger("alembic").warning("api %s pre_steps并集超限截断 %s->10", api_id, len(merged))
            merged = merged[:10]
        if merged:
            conn.execute(sa.text("UPDATE mockplat_apis SET pre_steps=:p WHERE id=:a"), {"p": _j.dumps(merged), "a": api_id})


def downgrade():
    # 代码门禁（任何结构变更之前）：本次会 drop 7 列 + 1 张授权表，其中三类
    # 数据一并永久丢失且无处可去——接口级前后置步骤配置（整个特性的产出）、
    # 日志 steps_detail 全部历史、数据源个人授权全部行（授权关系，无人能重建）。
    # 约定同 0035：downgrade 仅恢复结构，不恢复数据，有数据就拦下并指引先备份。
    # JSON 列按「有内容」判定（谓词见 _json_has_content），空形态放行；
    # 另 4 列刻意不守，取舍与理由见模块 docstring。
    conn = op.get_bind()
    tables = set(sa.inspect(conn).get_table_names())
    blockers = []
    if "mockplat_datasource_user_grants" in tables:
        n_grant = conn.execute(sa.text(
            "SELECT COUNT(*) FROM mockplat_datasource_user_grants")).scalar() or 0
        if n_grant:
            blockers.append(
                f"{n_grant} 行数据源个人授权（授权关系，无人能重建）")
    if "mockplat_apis" in tables:
        api_cols = {c["name"]
                    for c in sa.inspect(conn).get_columns("mockplat_apis")}
        step_cols = [c for c in ("pre_steps", "post_steps") if c in api_cols]
        if step_cols:
            # 按行计（同一 api 两列都配只算 1 行，消息里的「行」数与实际要
            # 备份的 api 数一致）；谓词判真内容，空形态不算
            where = " OR ".join(_json_has_content(c) for c in step_cols)
            n_steps = conn.execute(sa.text(
                f"SELECT COUNT(*) FROM mockplat_apis WHERE {where}"
            )).scalar() or 0
            if n_steps:
                blockers.append(
                    f"{n_steps} 行接口级前后置步骤配置（整个特性的产出，无处备份）")
    if "mockplat_request_logs" in tables:
        log_cols = {c["name"]
                    for c in sa.inspect(conn).get_columns("mockplat_request_logs")}
        if "steps_detail" in log_cols:
            n_log = conn.execute(sa.text(
                "SELECT COUNT(*) FROM mockplat_request_logs WHERE "
                + _json_has_content("steps_detail"))).scalar() or 0
            if n_log:
                blockers.append(
                    f"{n_log} 行请求日志 steps_detail 明细（历史轨迹，无处备份）")
    if blockers:
        raise RuntimeError(
            "0037 downgrade 中断：存在不可恢复数据——"
            + "；".join(blockers)
            + "。downgrade 仅恢复结构，不恢复数据；"
            "请从迁移前备份恢复，不要强行降级。"
        )
    op.drop_column("mockplat_datasource_presets", "last_test_at")
    op.drop_column("mockplat_datasource_presets", "last_test_ok")
    op.drop_table("mockplat_datasource_user_grants")
    op.drop_column("mockplat_bank_operations", "is_write")
    op.drop_column("mockplat_bank_variables", "source")
    op.drop_column("mockplat_request_logs", "steps_detail")
    op.drop_column("mockplat_apis", "post_steps")
    op.drop_column("mockplat_apis", "pre_steps")
