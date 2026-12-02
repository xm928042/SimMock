"""AI 代办授权记录。

两道门的第二道：账户 RBAC 先过，AI 代办授权再过。授权按
user × conversation × project × capability × action 全等匹配：

项目内写能力的授权键包含 ``project_id``（D17 按项目隔离）；
账户级能力（创建项目）用 ``project_id = NULL`` 表示全局；
只记录 create / update，**delete 不落库**，每次现问（D8）；
会话结束或「新开会话」后按 ``conversation_id`` 查询自然失效（M5/M9）。
"""

import hashlib
from datetime import datetime, timezone

from sqlalchemy import Column, ForeignKey, Index, Integer, String, event, text

from app.db import Base
from app.models.types import UTCDateTime


def _utcnow():
    return datetime.now(timezone.utc)


def grant_scope_key(
    *, user_id: int, conversation_id: int, project_id: int | None,
    capability: str, action: str,
) -> str:
    """五元组 → 唯一 scope_key。

    计算格式：``SHA2(CONCAT(user_id, '|', conversation_id, '|',
    COALESCE(CAST(project_id AS CHAR), ''), '|', capability, '|', action), 256)``。
    """
    project = "" if project_id is None else str(project_id)
    raw = f"{user_id}|{conversation_id}|{project}|{capability}|{action}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AICapabilityGrant(Base):
    """AI 代办授权表。"""

    __tablename__ = "simmock_ai_capability_grants"

    id = Column(Integer, primary_key=True)
    # 授权人与被授权执行人是同一人（代办 = 以用户的身份做），没有第三方。
    user_id = Column(
        Integer,
        ForeignKey("simmock_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 授权作用于当前会话：新开会话即失效（M5）。
    conversation_id = Column(
        Integer,
        ForeignKey("simmock_ai_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 项目内能力必填；账户级能力（创建项目）为 NULL。NULL 表示「全局」，
    # 查询侧用 (project_id IS NULL) 全等匹配，不与具体项目混同。
    project_id = Column(
        Integer,
        ForeignKey("simmock_projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # capability：response_template / pre_steps / sql / project ...
    capability = Column(String(50), nullable=False)
    # 只允许 create / update；delete 每次现问，不落库（D8）
    action = Column(String(20), nullable=False)
    # 五元组的派生唯一键：唯一索引让「并发 select-then-insert
    # 双写同一授权」在 DB 层收敛为一条。插入前由 before_insert 自动填充，
    # 调用方（authorize.py）不需要改。
    scope_key = Column(String(64), nullable=False)
    created_at = Column(
        UTCDateTime, nullable=False, default=_utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    __table_args__ = (
        Index("uk_ai_capability_grant_scope", "scope_key", unique=True),
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<AICapabilityGrant({self.id}, u={self.user_id}, "
            f"c={self.conversation_id}, p={self.project_id}, "
            f"{self.capability}/{self.action})>"
        )


@event.listens_for(AICapabilityGrant, "before_insert")
def _fill_grant_scope_key(_mapper, _connection, target: AICapabilityGrant) -> None:
    """authorize_grant / 测试夹具都走 ORM 插入；唯一入口自动补键。

    显式赋值优先（迁移回填与冲突用例需要指定值）。
    """
    if not target.scope_key:
        target.scope_key = grant_scope_key(
            user_id=target.user_id,
            conversation_id=target.conversation_id,
            project_id=target.project_id,
            capability=target.capability,
            action=target.action,
        )
