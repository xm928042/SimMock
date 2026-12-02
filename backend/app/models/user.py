"""User ORM 模型 - 对应 users 表。

Mock API Platform V1 用户体系：
- 注册不开放，第一个用户由系统初始化创建（CLI 命令 init-admin）
- 后续用户由已登录用户通过 POST /api/v1/users 添加
- 登录认证用 username + password，签发 JWT
"""

from datetime import datetime, timezone
from sqlalchemy import Boolean, Column, Integer, String, text
from app.models.types import UTCDateTime

from app.db import Base


class User(Base):
    """用户表。

    字段说明：
        id            自增主键
        username      用户名，全局唯一，登录账号
        password_hash bcrypt 哈希后的密码（永不存明文）
        created_at    创建时间
        updated_at    最后更新时间（修改密码等会触发）
    """
    __tablename__ = "simmock_users"

    id = Column(Integer, primary_key=True)

    # 用户名最多 50 字符；unique + index 加速登录场景的 WHERE username = ?
    username = Column(String(50), nullable=False, unique=True, index=True)

    # 存 bcrypt hash 字符串。bcrypt 输出固定 60 字节，留 255 余量给未来算法升级
    password_hash = Column(String(255), nullable=False)

    # 真实姓名/显示名，用于区分同名账号；可为空（仅用户名时退回 username 显示）
    display_name = Column(String(100), nullable=True)

    # 邮箱：仅展示/联系用途，不参与登录与找回。
    email = Column(String(255), nullable=True)

    # 头像对象指针：指向 simmock_storage_objects.id。
    # 刻意不建 FK（本仓零外键口径）。读取端点必须反查「该 id 是否被某条用户行
    # 引用」——对象表没有 kind 列，不校验就能按 id 读到 AI 图片/项目资源（IDOR）。
    avatar_object_id = Column(Integer, nullable=True, index=True)

    # 界面语言偏好（NULL = 未设置，跟随浏览器；'zh-CN' / 'en' = 用户显式选择）。
    locale = Column(String(16), nullable=True, default=None)

    # 是否为管理员。V1 角色只有「admin / 普通用户」两档，管理员可以做用户管理。
    # 第一个 init-admin 创建的账号会被标记为 True；后续由管理员手动晋升。
    is_admin = Column(Boolean, nullable=False, default=False, server_default="0")

    # 是否被禁用。被禁用的账号无法登录，已签发的 token 在下次鉴权时失效；
    # 与物理删除不同，禁用保留用户及关联数据，可随时启用恢复。
    is_disabled = Column(Boolean, nullable=False, default=False, server_default="0")

    # 是否必须修改密码。新建用户 / 管理员重置密码后置 True，
    # 下次登录强制改密（改密成功后清 False）。。
    must_change_password = Column(Boolean, nullable=False, default=False, server_default="0")

    # 个人 AI 助手默认配置。只能指向 scope=personal、
    # owner_user_id=本人、启用的行；NULL=没有个人配置或个人默认（回落系统链）。
    #
    # 刻意不建 FK：users → ai_configs → users 会成环，测试库
    # drop_all/create_all 的依赖排序直接失败；生产库本来零外键。
    # 悬空指针由服务层校验（解析时按创建时间倒序自动顺延）。
    default_ai_config_id = Column(Integer, nullable=True)

    # 单点登录会话版本。JWT 带 sv 声明携带签发时的版本号，每次"单点登录"
    # 开关生效下的新登录 +1；鉴权时 token 的 sv 与当前值不等即失效（挤下线）。
    # 开关关闭时登录不自增，多处登录互不影响；存量 token 无 sv 声明按 0 处理，
    # 与本列默认值 0 相等，向前兼容。
    session_version = Column(Integer, nullable=False, default=0, server_default="0")

    # 用 lambda 确保 default 在每次插入时取当前时间，而不是模块加载时。
    # server_default 与迁移/schema.sql 的 DDL 对齐：裸 SQL 插入也有时间戳。
    created_at = Column(
        UTCDateTime, default=lambda: datetime.now(timezone.utc),
        nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )
    updated_at = Column(
        UTCDateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False, server_default=text("CURRENT_TIMESTAMP"),
    )

    @property
    def avatar_url(self) -> str | None:
        """对外契约里的头像地址；真正的字节由 GET /users/avatars/{id} 返回。"""
        if self.avatar_object_id is None:
            return None
        return f"/api/v1/users/avatars/{self.avatar_object_id}"

    def __repr__(self) -> str:
        return f"<User({self.id}, {self.username!r})>"
