"""Project 与 ProjectMember ORM 模型 - 对应 projects 和 project_members 表。

权限模型说明（V1 精简版）：
- 项目 owner：projects.owner_id 字段，权限最高（删除项目、加减成员）
- 项目 member：在 project_members 表里，可读可写但不能管理成员
- owner 不在 project_members 表里出现，避免双重角色判断
- is_public=True 时，所有登录用户可读但不可改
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
    UniqueConstraint,
)

from app.db import Base


def _utcnow():
    """避免在多处重复 lambda: datetime.now(...)，统一封装。"""
    return datetime.now(timezone.utc)


class Project(Base):
    """项目表 - 每个 Mock 项目一行。

    字段说明：
        code           项目唯一编码（如 demo-project），URL 路由用：/{code}/...
                       校验规则：3-50 字符，^[a-zA-Z0-9_-]+$，全局唯一
        name           项目显示名称
        description    可选项目描述
        base_path      项目内所有 API 的统一前缀（默认 /）
        global_headers 项目级响应头 JSON，会自动附加到所有 mock 响应上
        owner_id       项目所有者用户 ID
        is_public      公开项目，所有登录用户可读
    """
    __tablename__ = "mockplat_projects"

    id = Column(Integer, primary_key=True)
    # unique + index：登录后 Mock 引擎按 code 路由请求，是热点查询
    code = Column(String(50), nullable=False, unique=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    base_path = Column(String(100), default="/", nullable=False)
    # JSON 列存键值对，比如 {"X-Mock-By": "Mock API Platform"}
    global_headers = Column(JSON, nullable=True)
    # 项目被删除时级联删除（owner 用户被删则项目消失）
    owner_id = Column(
        Integer, ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=False
    )
    is_public = Column(Boolean, default=False, nullable=False)
    # 调用日志保留天数（REQ-023）：NULL=永久保留；否则 clean-expired 清理早于此的日志
    log_retention_days = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ProjectMember(Base):
    """项目成员表 - 一个用户在某个项目里的成员关系。

    V1 简化：只有 member 一种 role（owner 不入表），所以这张表本质上只是
    "user_id 是 project_id 的成员"的关系映射。
    role 字段保留是为了 V2 加 viewer/admin 等子角色时不用改表。
    """
    __tablename__ = "mockplat_project_members"
    # 复合唯一：同一个用户不能在同一个项目里出现多次
    __table_args__ = (
        UniqueConstraint("project_id", "user_id", name="uk_project_user"),
    )

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer, ForeignKey("mockplat_projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id = Column(
        Integer, ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=False
    )
    role = Column(String(20), default="member", nullable=False)
    joined_at = Column(DateTime(timezone=True), default=_utcnow)
