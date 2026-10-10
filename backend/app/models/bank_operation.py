"""BankOperation ORM - 对应 mockplat_bank_operations 表。

数据银行的「操作」资产（2026-08-29 产品澄清）：
- op_type = db_query      数据库查询（引用 datasource_id；MVP 只读 SELECT）
- op_type = http_request  接口请求（复用 mock 引擎的 SSRF 防护）
操作产出 JSON 后按 capture_rules 用 JSONPath 提取值存入银行变量
（请求期上下文 ${vars.bank.*}；试运行接口可直接调试）。
"""

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)

from sqlalchemy.dialects.mysql import MEDIUMTEXT

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class BankOperation(Base):
    """数据银行操作资产表。"""

    __tablename__ = "mockplat_bank_operations"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name = Column(String(100), nullable=False)
    # db_query | http_request
    op_type = Column(String(20), nullable=False)

    # ---- db_query 专用 ----
    # FK 为 SET NULL（0014）：删数据源不级联删除操作资产，操作保留可重绑；
    # 执行时 datasource_id 为 None 报「缺少数据源」
    datasource_id = Column(
        Integer,
        ForeignKey("mockplat_data_sources.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sql_text = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)  # 仅 SELECT；执行层强校验

    # ---- http_request 专用 ----
    http_method = Column(String(10), nullable=True)
    http_url = Column(String(500), nullable=True)
    http_headers = Column(JSON, nullable=True)
    # raw 正文。MySQL 是 TEXT（64KB）—— 超限的正文走 binary 格式 + 资产库，
    # 不要指望把大文件塞进这一列（手册已写明这个上限）。
    http_body = Column(Text, nullable=True)

    # ---- http_request 正文格式（0047）----
    # 五个新列全部可空且无 server_default：INSTANT ADD COLUMN，不回填。
    # NULL 的语义见下方逐列注释——存量行必须与改造前逐字节一致地发出去。
    # none | urlencoded | raw | form_data | binary；NULL = raw（改造前的唯一形态）
    http_body_format = Column(String(16), nullable=True)
    # raw 的子类型：json | text | xml；NULL = json。
    # 只影响编辑器占位与 Content-Type 补全，不改变正文本身怎么发。
    http_raw_type = Column(String(8), nullable=True)
    # x-www-form-urlencoded 的有序行：[{"key","value","enabled"}, ...]
    # 与 http_form_data 分成两列而不是共用一列：共用时「urlencoded 模式下出现
    # 文件行」没有正确处置法——静默丢弃是这类仓库最该防的丢失，改成报错则
    # 用户连预览自己的配置都做不到。分列让错配在结构上不可能。
    http_urlencoded = Column(JSON, nullable=True)
    # form-data 的有序行：[{"key","value","type","asset_id","enabled"}, ...]
    # type = text | file；file 行的字节取自 http_body_asset_id 之外的资产库
    # （每行各自带 asset_id，一行一个文件，与 Postman 的表格一致）。
    http_form_data = Column(JSON, nullable=True)
    # binary 正文取自哪个资产。**不建 ForeignKey**：mockapi_schema.sql 第 4 行
    # 明令 DDL 不建外键约束（与 models/asset.py:37 同一口径），删除拦截由
    # app/services/asset_refs.py 的 referencing_operations 显式负责。
    # 刻意**不建索引**：这一列没有任何「按资产反查操作」的查询——删除拦截走的是
    # referencing_operations 按 project_id 扫（project_id 已有索引）。在一根
    # 绝大多数行为 NULL 的列上建索引只是白付写入成本，还会让迁移多一条 DDL。
    http_body_asset_id = Column(Integer, nullable=True)

    # 公共
    # JSONPath 捕获规则：[{"var": "token", "path": "$.data.token"}, ...]
    capture_rules = Column(JSON, nullable=True)
    timeout_ms = Column(Integer, nullable=False, default=5000)
    max_rows = Column(Integer, nullable=False, default=100)
    # 写入标志（0037）：False=只读 SELECT；True=允许写入但仅自建源
    is_write = Column(Boolean, nullable=False, default=False)
    description = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<BankOperation({self.id}, {self.name!r}, {self.op_type})>"
