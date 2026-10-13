"""资源库表 + example.asset_refs 列

⚠️ **本迁移原为 0042，因 revision id 与 bank 的捕获快照迁移重号而改为 0043。**
两个分支各自从 0041 派生出一个 `revision="0042"`。alembic 对重复 revision id
**只发 UserWarning、不报错**，`heads` 变成 `['0042','0042']`，于是 `upgrade head`
会认为「已应用」而**静默跳过另一份 DDL** —— 不报错、不建表，最难查。

让位方向是唯一的：bank 那份**已经进了开发库**（`alembic current` = 0042 指的就是它），
若改它的号，开发库里的版本标记会指向一个不存在的 revision，alembic 直接报错。
而本份从未应用到任何库，改号零成本。**若将来再撞号：先查哪个 revision 已进目标库，
让已应用的那个保持不动。**


Revision ID: 0042
Revises: 0041

⚠️⚠️ **本文件尚未发布。一旦发布，改这里必须新开 0043。** ⚠️⚠️

「还没发出去所以可以原地改」这句话**只在首次发布前成立**，而过期的判断
是本地改迁移变成生产事故最常见的起点：某个环境已经 `upgrade` 到 0042，
你在这里改掉之后重放迁移不会重跑（alembic_version 已是 0042），于是
「本地跑得通、线上是旧逻辑」，而且没有任何报错 —— 生产库的表结构与代码
期望的长期不一致。

判断依据（2026-10-01 扫过容器内所有带 `alembic_version` 的库，最高是
0041，无一处到 0042）：**以「有没有环境已经记录了 0042」为准**，
不是以「本地有没有跑过」为准 —— 本地跑过不算发布。
发布后的任何修正都必须新开编号并写清楚它替代 0042 的哪一部分。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import MEDIUMTEXT

# MEDIUMTEXT 是 MySQL 专用类型：声明处统一写 Text + with_variant(MEDIUMTEXT(),
# "mysql")（与 app/models 的写法逐字同形），MySQL 上编译为 MEDIUMTEXT。
# 2026-10-13 起应用自身存储只跑 MySQL：早先"双方言跑、裸 mysql.MEDIUMTEXT()
# 会让 SQLite 用例在 CREATE TABLE 处直接炸"的动因已消失，写法保持不变。
_MT = sa.Text().with_variant(MEDIUMTEXT(), "mysql")

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

_TBL = "mockplat_assets"
_EXAMPLES = "mockplat_api_examples"

# backfill 的批大小。**必须分批**：`response_body` 是 MEDIUMTEXT（每行可达
# 16MB），一次性把全表拉进内存在大实例上就是 GB 级峰值。500 行一批在
# 「单行 16MB」时是 8GB 的理论上界，但那要求 500 行都顶格；实际按批的
# 行数×平均 body 大小计，通常在几十 MB 量级。要更保守可以调小。
_BACKFILL_BATCH = 500


def _backfill_asset_refs(bind=None) -> None:
    """把存量 `response_body` 里的静态 `asset:<id>` 回填进派生列。

    **只回填「有引用」的行**：没有引用的行保持 NULL（与运行时「空引用存
    NULL」的口径一致，不是 `[]`）。

    两条方言相关的处理：

    - SQL 预筛用 `LIKE '%asset:%'` 而不是 `REGEXP`。MySQL 的 `REGEXP` 跟
      collation 走**大小写不敏感**，`Asset:12` 会被粗筛捞进来；粗筛宽一点
      无所谓，因为真正的判定在 Python 侧用 `extract_asset_refs` 做，而它
      只认小写。反过来用 `REGEXP` 做**精确**判就会把 `Asset:12` 的行回填成
      `[12]`，与运行时判定不一致。
    - 写入绑 **Python list**，不是 `json.dumps` 出来的字符串：Core 表上的
      `sa.JSON` 类型会自己序列化，传字符串会被**再包一层**（存成 JSON 字符串
      `"[12]"` 而非 JSON 数组），于是反查的 `JSON_CONTAINS` 一个都匹配不上 ——
      回填「成功」了但删除保护依然失效，且没有任何报错。
      （这个坑在别处也踩过一次：`asset_refs=refs` 传字符串同样双重编码。）
    """
    from app.services.asset_refs import extract_asset_refs

    # bind 参数只为可测性存在：正常由 op.get_bind() 给（迁移跑在 run_sync 里，
    # 那是同步 facade）。测试直接传一个同步 Connection，省得在 async 测试里
    # 跟 greenlet 缠。
    bind = bind if bind is not None else op.get_bind()
    t = sa.table(
        _EXAMPLES,
        sa.column("id", sa.Integer),
        sa.column("response_body", _MT),
        sa.column("asset_refs", sa.JSON(none_as_null=True)),
    )
    stmt = (
        sa.update(t)
        .where(t.c.id == sa.bindparam("b_id"))
        .values(asset_refs=sa.bindparam("b_refs"))
    )
    last_id = 0
    filled = 0
    while True:
        rows = bind.execute(
            sa.select(t.c.id, t.c.response_body)
            .where(
                t.c.id > last_id,
                t.c.asset_refs.is_(None),
                t.c.response_body.like("%asset:%"),
            )
            .order_by(t.c.id)
            .limit(_BACKFILL_BATCH)
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        payload = [
            {"b_id": rid, "b_refs": refs}
            for rid, body in rows
            if (refs := extract_asset_refs(body))
        ]
        if payload:
            bind.execute(stmt, payload)
            filled += len(payload)
    if filled:
        print(f"[0042] asset_refs backfill: 回填 {filled} 行")


def upgrade() -> None:
    # 全新表，行数与项目数同量级，CREATE TABLE 代价可忽略。
    #
    # **不建外键**：mockapi_schema.sql 第 3-4 行明文「本脚本不创建外键约束；
    # 级联清理由应用层保证（见 app/services/cascade.py）」，两侧必须一致。
    op.create_table(
        _TBL,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False,
                  server_default="upload"),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        # base64 存 MEDIUMTEXT：原文件 ≤11MB 时 base64 ≤15,379,116 字节，
        # 留 1.4MB 余量（规格 §4 算过 12MB 恰好超限 1 字节）
        sa.Column("content_b64", _MT, nullable=True),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("delivery", sa.String(length=10), nullable=False,
                  server_default="attachment"),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        # server_default 与 mockapi_schema.sql 的 DEFAULT CURRENT_TIMESTAMP 对齐：
        # 不带时序列裸插（运维脚本、数据修复 SQL）在 alembic 建出的库上会失败，
        # 而在 schema.sql 建出的库上能跑——同项目两种建库路径行为分叉。
        # （ON UPDATE CURRENT_TIMESTAMP 同理无法用方言中立的方式表达，
        # 全库 21 张表一律如此，模型侧 onupdate=_utcnow 兜住应用层写入。）
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
    )
    # 项目内名字唯一：撞名给 409 而不是静默覆盖
    op.create_index("uq_mockplat_assets_project_name", _TBL,
                    ["project_id", "name"], unique=True)
    op.create_index("ix_mockplat_assets_project_id", _TBL, ["project_id"])
    # 派生列：body 里静态 asset:<id> 的列表，服务端维护。
    # 不进 example_versions.SNAPSHOT_FIELDS，回滚时重新推导。
    op.add_column(_EXAMPLES,
                sa.Column("asset_refs", sa.JSON(none_as_null=True), nullable=True))
    # ⚠️ **加列之后必须 backfill，否则存量行的删除保护是失效的**。
    #
    # 实测过的破口：列加好之后，`asset_refs` 全是 NULL，而事件只在
    # `response_body` **被赋值**时触发 —— 于是「body 里早就写着 asset:12」的
    # 存量模板既不会被回填，也不会在任何后续写入上被修正（改个无关字段
    # name 也不行）。这些行对应的资源可以照删不误，用户毫不知情。
    #
    # 解析规则**不在这里重写一份**：import 运行时用的同一个
    # `extract_asset_refs`。迁移里另写一份正则，两边就会各自漂移，然后
    # 静默回填出一批与运行时判定不一致的值（这类不一致最难查）。
    # `asset_refs` 模块级不 import app.models，所以这里 import 不会成环。
    _backfill_asset_refs()


def downgrade() -> None:
    # 先删派生列再删表：api_examples 留着，列删掉即回到 0041 结构。
    #
    # **backfill 无需回滚**：它只往刚新建的 asset_refs 列里写值，而这个列
    # 在下一行就被 drop 掉了 —— 回滚后的状态与「从没跑过 backfill 一样」完全
    # 相同（列不存在，response_body 一字未动）。所以 downgrade 是可逆的。
    op.drop_column(_EXAMPLES, "asset_refs")
    op.drop_index("ix_mockplat_assets_project_id", _TBL)
    op.drop_index("uq_mockplat_assets_project_name", _TBL)
    op.drop_table(_TBL)
