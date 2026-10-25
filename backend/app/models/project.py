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
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    text,
)
from app.models.types import UTCDateTime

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
        is_disabled    禁用开关：禁用后 Mock 引擎返回 503，管理端照常可用
    """
    __tablename__ = "mockplat_projects"

    id = Column(Integer, primary_key=True)
    # unique + index：登录后 Mock 引擎按 code 路由请求，是热点查询
    code = Column(String(50), nullable=False, unique=True, index=True)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    base_path = Column(String(100), default="/", nullable=False, server_default=text("'/'"))
    # JSON 列存键值对，比如 {"X-Mock-By": "Mock API Platform"}
    global_headers = Column(JSON, nullable=True)
    # 项目级跨域来源白名单（0055，WP3）：list[str] | NULL。
    # 仅对 /mock/* 生效；由 ProjectCorsMiddleware 在全局 CORSMiddleware 之前处理。
    # 刻意不支持 "*"：公开 mock 端点 + 任意来源会把响应暴露给所有站点。
    cors_origins = Column(JSON, nullable=True)
    # 项目被删除时级联删除（owner 用户被删则项目消失）
    owner_id = Column(
        Integer, ForeignKey("mockplat_users.id", ondelete="CASCADE"), nullable=False
    )
    is_public = Column(Boolean, default=False, nullable=False, server_default=text("0"))
    is_disabled = Column(Boolean, nullable=False, default=False, server_default="0")
    # 调用日志保留天数（REQ-023）：NULL=永久保留；否则 clean-expired 清理早于此的日志
    log_retention_days = Column(Integer, nullable=True)

    # 假数据语言（2026-09-30）：决定 ${faker.*} 生成姓名/地址等用什么语言。
    # default 是给新行用的，server_default 是给**已有行** ALTER 时回填用的 ——
    # 两者都要，否则存量项目迁移后该列是 NULL。
    #
    # ⚠️ 不用 Enum / Check 约束：合法值来自 faker.config.AVAILABLE_LOCALES，
    #   上游 Faker 一升级就可能变（增删 locale）。硬编码进 DB 约束会让
    #   「上游删了 locale」变成「想改都得先改约束」。校验放在两处：
    #   写入口（schema 层 422）与读时兜底（faker_locales.resolve 回退 + 日志）。
    faker_locale = Column(String(10), nullable=False, default="zh_CN",
                           server_default="zh_CN")
    # 授权模型（0032）：项目默认源（助手源切换器默认选中位，仅 owner 可改；
    # 目标行须属本项目且可用，失效回落队列；删除目标行 SET NULL）。
    # 无 DB 外键（刻意）：projects ↔ ai_configs/data_sources 双向 FK 会导致
    # create_all 建表循环（CircularDependencyError）+ drop_all 1091；
    # 完整性由接口层保证（归属校验 + 目标行删除时清零，见 routers/projects.py）。
    # DDL 脚本惯例同样不建外键；alembic 0032 保留 MySQL FK（失败不挡迁移）。
    default_ai_binding_id = Column(Integer, nullable=True)
    default_datasource_id = Column(Integer, nullable=True)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime, nullable=False, default=_utcnow, onupdate=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    # ---- 未命中透传 / 录制（0059，WP7）-------------------------------------
    # {enabled, base_url, timeout_s, headers, allow_private}；NULL = 未启用。
    fallback_upstream = Column(JSON, nullable=True)
    # 透传成功时是否把响应录成 Stub（默认关；只有 owner 显式打开才写数据）。
    record_misses = Column(Boolean, nullable=False, default=False, server_default="0")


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
    role = Column(String(20), default="member", nullable=False, server_default=text("'member'"))
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    joined_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
