"""RequestLog ORM - 对应 request_logs 表。

保留 mock 请求的全量上下文（headers/body/匹配规则等），用于：
- 调试 Mock 配置（看接口被怎么调的）
- 复盘测试用例
- 手动清理（V1 不做自动 TTL）
"""

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    JSON,
    String,
    Text,
)
from app.models.types import UTCDateTime6
from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class RequestLog(Base):
    """请求日志表。

    project_id / api_id / example_id 任一可空：
    - project 命中但没匹配 API：api_id / example_id 都为 None
    - 整个 project_code 都不存在：project_id 也为 None
    """

    __tablename__ = "mockplat_request_logs"

    # 日志量可能很大，用 BIGINT AUTO_INCREMENT。应用自身存储只支持 MySQL
    # （2026-10-13），原先给 SQLite 退回 INTEGER（rowid 自增）的类型变体已删。
    # 复合主键 (id, created_at)：MySQL 的 RANGE 分区要求分区列出现在每个
    # 唯一键里（迁移 0056）。id 仍是 AUTO_INCREMENT 且在主键首列。
    id = Column(BigInteger(), primary_key=True, autoincrement=True)

    project_id = Column(Integer, nullable=True, index=True)
    api_id = Column(Integer, nullable=True, index=True)
    example_id = Column(Integer, nullable=True)
    # 命中时该 stub（example）的名称快照。example 被删除后日志仍可回溯命中的是哪个 stub，
    # 因此写入时即落库，不依赖运行时 join example 表。
    example_name = Column(String(100), nullable=True)
    # 命中时该接口（API）的名称快照。与 example_name 同理，写入时即落库。
    api_name = Column(String(200), nullable=True)

    request_method = Column(String(10), nullable=True)
    request_path = Column(String(255), nullable=True)
    request_headers = Column(JSON, nullable=True)
    request_query = Column(JSON, nullable=True)
    # MEDIUMTEXT：MySQL 的 TEXT 上限 64KB，大响应体会写入失败并打断 mock 请求
    # （SQLite 无长度概念，测试测不出该差异，见 0010 迁移）
    request_body = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)

    response_status = Column(Integer, nullable=True)
    response_headers = Column(JSON, nullable=True)
    response_body = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    # 未脱敏响应体，仅供服务端「录成 Stub」；LogDetail 不暴露该列。
    # 写侧 response_body 是脱敏后的展示副本，不能拿它录制（会把 *** 写进 Stub）。
    response_body_raw = Column(
        Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True
    )

    latency_ms = Column(Integer, nullable=True)
    # REQ-022：人工延迟与总耗时（total = latency + delay）
    delay_ms = Column(Integer, nullable=True)
    total_ms = Column(Integer, nullable=True)
    client_ip = Column(String(50), nullable=True)
    matched_rule = Column(String(100), nullable=True)
    # 步骤执行明细一行合记（0037）：口令/Key/headers 永不进
    steps_detail = Column(JSON, nullable=True)
    # 本次响应引用到的上游快照（0053）：[{"kind":"api"|"example","id":12,
    # "snapshot_id":5,"at":"..."}]。只记**引用关系**，不存上游响应体（那份在
    # mockplat_upstream_snapshots 里，30 分钟过期）。不含 session_key ——
    # 调用日志是项目成员可见的，别的测试者的会话标识没必要外泄。
    upstream_refs = Column(JSON, nullable=True)

    # DATETIME(6)：created_at 现在是复合主键的一部分，必须保留微秒精度。
    # 若用 DATETIME（秒级），Python 默认值带微秒、INSERT 被截断，ORM 的
    # identity key 仍是微秒值 → `session.refresh(log)` 找不到行。
    created_at = Column(
        UTCDateTime6, default=_utcnow, primary_key=True, nullable=False, index=True
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<RequestLog({self.id}, project={self.project_id}, "
            f"api={self.api_id}, status={self.response_status})>"
        )
