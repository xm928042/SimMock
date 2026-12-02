"""ORM 模型聚合导出。

集中导入全部模型以确保 SQLAlchemy Base.metadata 完整注册，
也方便业务代码 from app.models import User 一处导入。
"""
from app.models.user import User
from app.models.project import Project, ProjectMember
from app.models.project_token import ProjectApiToken
from app.models.directory import Directory
from app.models.api import Api
from app.models.example import ApiExample
from app.models.example_version import ExampleVersion
from app.models.request_log import RequestLog
from app.models.upstream_snapshot import UpstreamSnapshot
from app.models.audit_log import AuditLog
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.bank_operation import BankOperation
from app.models.bank_variable import BankVariable
from app.models.ai_config import AIConfig
from app.models.ai_usage import AIUsage
from app.models.preset_grant import DataSourcePresetGrant
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.ai_config_user_pref import AIConfigUserPref
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.ai_capability_grant import AICapabilityGrant
from app.models.ai_action import AIAction
from app.models.ai_workflow import AIWorkflowTask, AIWorkflowStep
# 的三张 effect 表必须在这里聚合导入：否则它们只在 workflow 的函数级
# lazy import 时才进入 Base.metadata，而测试的建表/清库发生在导入之前——
# 表现为「DELETE FROM simmock_ai_workflow_effects → 表不存在」的跨用例假红，
# 测试清库与 DDL 对账也会漏掉这三张表。
from app.models.ai_effect import (
    AIWorkflowEffect,
    AIWorkflowEffectGeneration,
    AIWorkflowEffectScope,
)
from app.models.system_setting import SystemSetting
from app.models.confirm_token_use import ConfirmTokenUse
from app.models.confirm_token_binding import ConfirmTokenBinding
from app.models.asset import Asset  # noqa: F401
from app.models.storage_object import StorageObject
from app.models.ai_image import AIImage
from app.models.comment import Comment
from app.models.user_ai_permissions import UserAIPermission

__all__ = [
    "User",
    "Project",
    "ProjectMember",
    "ProjectApiToken",
    "Directory",
    "Api",
    "ApiExample",
    "ExampleVersion",
    "RequestLog",
    "UpstreamSnapshot",
    "AuditLog",
    "DataSource",
    "DataSourcePreset",
    "BankOperation",
    "BankVariable",
    "AIConfig",
    "AIUsage",
    "DataSourcePresetGrant",
    "AIConfigUserGrant",
    "AIConfigUserPref",
    "DataSourceUserGrant",
    "AIConversation",
    "AIMessage",
    "AICapabilityGrant",
    "AIAction",
    "AIWorkflowTask",
    "AIWorkflowStep",
    "AIWorkflowEffect",
    "AIWorkflowEffectScope",
    "AIWorkflowEffectGeneration",
    "SystemSetting",
    "ConfirmTokenUse",
    "ConfirmTokenBinding",
    "Asset",
    "StorageObject",
    "AIImage",
    "Comment",
    "UserAIPermission",
]
