"""Directory ORM 模型 - 对应 directories 表。

目录用于组织项目下的 API，支持任意层级嵌套：
- parent_id = 0 表示根目录直属（项目下顶层目录）
- parent_id 指向另一个 Directory.id 时为子目录
- 删除目录时由业务层级联删除子目录与下属 API（数据库外键不带 ON DELETE）
- 同一 parent_id 下 name 不可重复（业务校验，返回 409）

V1 暂不引入 sort_order；同层目录按 created_at 升序排列。
"""

from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Integer, String, text
from app.models.types import UTCDateTime

from app.db import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Directory(Base):
    """目录表。

    字段说明：
        id          自增主键
        project_id  所属项目（CASCADE 删除）
        parent_id   父目录 ID；0 表示根目录直属
        name        目录名（同 parent 下唯一）
        created_at  创建时间
    """

    __tablename__ = "mockplat_directories"

    id = Column(Integer, primary_key=True)
    project_id = Column(
        Integer,
        ForeignKey("mockplat_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 父目录 ID；不做外键约束以便用 0 表示"根目录直属"
    # DB 侧有默认值，模型也声明：create_all 建的测试库才带同一套默认
    parent_id = Column(Integer, nullable=False, default=0, server_default=text("0"), index=True)
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    name = Column(String(100), nullable=False)
    # DB 侧 NOT NULL DEFAULT CURRENT_TIMESTAMP；模型也声明，create_all 建的测试库才一致
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def __repr__(self) -> str:
        return f"<Directory({self.id}, project={self.project_id}, name={self.name!r})>"
