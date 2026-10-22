"""UpstreamSnapshot ORM - 对应 mockplat_upstream_snapshots 表。

上游响应快照（2026-10-21）：把每次 **渲染成功** 的 mock 响应留一份（TTL 30 分钟），
供同项目下的其它接口用 `${upstream.api[<id>].body.xxx}` /
`:upstream.api.<id>.body.xxx` 引用 —— 解决「A 每次随机，B 的 $if 判不了」的问题。

设计要点（详见 docs/superpowers/specs/2026-10-21-upstream-response-reference-design.md）：

- **按 (project_id, session_key, api_id, example_id) 唯一**：同一条链路重复调用
  A 时覆盖旧快照（"最近一次"语义），不累积行。
- `session_key` 来自请求头 `X-Mock-Session`；空串表示调用方没带会话。**它不是
  鉴权**，只是关联键；跨项目由 `project_id` 隔离。
- `body` 是**截断后**的响应体文本（UTF-8 32KB），读取时再尝试 JSON 解析。
  资源（asset）响应与渲染失败的响应**不记录**。
- 快照是**临时**数据：读取时过滤 `updated_at >= now-30min`，写入时按项目节流
  清理过期行。调用日志的清理/保留期与这张表无关。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base
from app.models.types import UTCDateTime6


def _utcnow():
    return datetime.now(timezone.utc)


class UpstreamSnapshot(Base):
    """上游响应快照表。"""

    __tablename__ = "mockplat_upstream_snapshots"

    id = Column(BigInteger(), primary_key=True, autoincrement=True)
    project_id = Column(Integer, nullable=False)
    # 请求头 X-Mock-Session 归一后的值；空串 = 未带会话（读取时回落"项目内最近一次"）。
    # ⚠️ 必须 `utf8mb4_bin`：库默认 `utf8mb4_unicode_ci` 是**大小写不敏感**的，
    # 于是 "ABC" 与 "abc" 会被当成同一个会话 —— 唯一键合并、后写覆盖先写，
    # 隔离边界取决于库 collation（审计 G-1 实测）。二进制比较让"值区分大小写"
    # 成为 schema 层的事实（手册同步写明）。
    session_key = Column(
        String(64, collation="utf8mb4_bin"),
        nullable=False, default="", server_default="",
    )
    api_id = Column(Integer, nullable=False)
    example_id = Column(Integer, nullable=False)
    status_code = Column(Integer, nullable=False)
    # 响应体文本（已按 32KB 截断）；JSON 可解析时读取侧会还原成对象
    body = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # DATETIME(6)（微秒）：秒精度下同一秒内的多次调用 updated_at 相同，
    # ORDER BY updated_at DESC 会取到**最旧**一条（审计 S-3 实测），
    # 而"最近一次"正是本功能的语义核心。三处（模型/迁移/schema.sql）同步。
    updated_at = Column(
        UTCDateTime6(), default=_utcnow, onupdate=_utcnow, nullable=False,
        # 与迁移 / schema.sql 的 DDL 对齐（create_all 建的测试库也带默认值）；
        # 应用恒显式写 UTC，server_default 只是兜底。
        server_default=text("CURRENT_TIMESTAMP(6)"),
    )

    __table_args__ = (
        UniqueConstraint(
            "project_id", "session_key", "api_id", "example_id",
            name="uq_upstream_snapshots_scope",
        ),
        # 两种查询入口（按 api 取最近一次 / 按 example 取最近一次）各一条索引
        Index(
            "ix_upstream_snapshots_lookup_api",
            "project_id", "session_key", "api_id", "updated_at",
        ),
        Index(
            "ix_upstream_snapshots_lookup_example",
            "project_id", "session_key", "example_id", "updated_at",
        ),
        # 无 session 的"项目内最近一次"回落路径（存量脚本的默认形态）：
        # 前缀不能带 session_key，否则索引断在第二列、退化成全项目扫描+filesort
        # （审计 S-2 EXPLAIN 实测 rows=9610）。按 api / example 各一条。
        Index(
            "ix_upstream_snapshots_lookup_api_nosession",
            "project_id", "api_id", "updated_at",
        ),
        Index(
            "ix_upstream_snapshots_lookup_example_nosession",
            "project_id", "example_id", "updated_at",
        ),
        # 清理走 (project_id, updated_at)，避免 DELETE 全表扫描
        Index(
            "ix_upstream_snapshots_cleanup",
            "project_id", "updated_at",
        ),
        # 删接口/模板时按 api_id / example_id 清快照：没有这两条索引就是
        # 全表扫描（10 万行 32.5ms，随全表线性增长，第 13 轮 P3）。
        Index("ix_upstream_snapshots_api_id", "api_id"),
        Index("ix_upstream_snapshots_example_id", "example_id"),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<UpstreamSnapshot({self.id}, project={self.project_id}, "
            f"api={self.api_id}, example={self.example_id})>"
        )


# ---------------------------------------------------------------------------
# 保存时计算引用（0054）：把"每请求扫描模板/SQL"改成"保存时算一次、运行时读列"。
# 扫描是免认证热路径上最大的 CPU 放大源（第 13 轮审计多轮 P2 的根因）。
# ---------------------------------------------------------------------------
from sqlalchemy import event as _event  # noqa: E402
from sqlalchemy import inspect as _sa_inspect  # noqa: E402

from app.models.bank_operation import BankOperation  # noqa: E402
from app.models.example import ApiExample  # noqa: E402


#: 引用列最多存多少个（与 load_snapshots 的 MAX_REFS_PER_REQUEST 一致）。
#: 运行时只加载前 64 个，存全量没有收益，反而让每请求解析 3MB JSON（第 14 轮 P2）。
MAX_REFS_COLUMN = 64


def refs_to_column(refs) -> list[dict]:
    """{(kind,id)} → JSON 列值（稳定排序、最多 MAX_REFS_COLUMN 个）。

    空集写成 `[]`（不是 NULL）：NULL 专门表示"0054 之前的存量行、尚未计算"，
    运行时据此决定是否回退扫描。两者混用会让"没有引用的模板"每次都回退扫描。
    """
    items = sorted(refs or (), key=lambda x: (x[0], x[1]))[:MAX_REFS_COLUMN]
    return [{"kind": k, "id": i} for k, i in items]


def refs_from_column(value) -> set[tuple[str, int]]:
    """JSON 列值 → {(kind,id)}；脏值只丢坏项，绝不抛。"""
    out: set[tuple[str, int]] = set()
    if not isinstance(value, list):
        return out
    for item in value[:MAX_REFS_COLUMN]:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        try:
            ref_id = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if kind in ("api", "example"):
            out.add((kind, ref_id))
    return out


def _attr_changed(target, name: str) -> bool:
    try:
        return _sa_inspect(target).attrs[name].history.has_changes()
    except Exception:  # noqa: BLE001
        return True


def _fill_example_refs(_mapper, _connection, target) -> None:
    from app.services.upstream_snapshots import refs_for_save_template

    # 克隆/恢复：源行引用列原样复制时跳过重扫（零成本，且不会因截断丢引用）
    if getattr(target, "_upstream_refs_precomputed", False):
        return

    # 只在 body/headers 真变化时重算：无关更新（改名/排序）不能把已算好的列
    # 用一次超时/截断的扫描覆盖掉（第 14 轮审计 P2）。
    if target.__dict__.get("id") is not None and not (
        _attr_changed(target, "response_body")
        or _attr_changed(target, "response_headers")
    ):
        return
    _report: list[bool] = []
    _refs = refs_for_save_template(
        target.__dict__.get("response_body"),
        target.__dict__.get("response_headers"),
        report=_report,
    )
    # 截断时写 NULL 而不是残缺引用：NULL 会在运行时回退扫描，残缺列则永久漏引用。
    target.upstream_refs = None if _report else refs_to_column(_refs)


def _fill_operation_refs(_mapper, _connection, target) -> None:
    from app.services.upstream_snapshots import refs_for_save_sql

    if getattr(target, "_upstream_refs_precomputed", False):
        return
    if target.__dict__.get("id") is not None and not _attr_changed(target, "sql_text"):
        return
    target.upstream_refs = refs_to_column(
        refs_for_save_sql(target.__dict__.get("sql_text"))
    )


for _cls, _fn in ((ApiExample, _fill_example_refs), (BankOperation, _fill_operation_refs)):
    _event.listen(_cls, "before_insert", _fn)
    _event.listen(_cls, "before_update", _fn)
