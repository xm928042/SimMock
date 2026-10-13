"""ORM 模型聚合导出。

集中暴露给 Alembic env.py 用于 metadata 自动发现，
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
from app.models.audit_log import AuditLog
from app.models.data_source import DataSource
from app.models.datasource_preset import DataSourcePreset
from app.models.bank_operation import BankOperation
# ⚠️ bank_operation_capture 故意**不**在这里导出：0051 已把
# mockplat_bank_operation_capture_cache DROP 掉（快照表退役），只要这个模块还被
# app.models 导入，BankOperationCaptureCache 就会注册进 Base.metadata，
# conftest 的 Base.metadata.create_all 随即将已 DROP 的表建回来 —— 测试库与
# alembic 库 schema 分叉，而分叉在 SQLite 内存库上毫无征兆。
# 模块本身留着（Task 11 删代码层），测试可直接 from app.models.bank_operation_capture import。
from app.models.bank_variable import BankVariable
from app.models.ai_config import AIConfig
from app.models.preset_grant import AIConfigGrant, DataSourcePresetGrant
from app.models.ai_config_user_grant import AIConfigUserGrant
from app.models.datasource_user_grant import DataSourceUserGrant
from app.models.ai_conversation import AIConversation, AIMessage
from app.models.system_setting import SystemSetting
from app.models.confirm_token_use import ConfirmTokenUse
from app.models.asset import Asset  # noqa: F401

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
    "AuditLog",
    "DataSource",
    "DataSourcePreset",
    "BankOperation",
    "BankVariable",
    "AIConfig",
    "AIConfigGrant",
    "DataSourcePresetGrant",
    "AIConfigUserGrant",
    "DataSourceUserGrant",
    "AIConversation",
    "AIMessage",
    "SystemSetting",
    "ConfirmTokenUse",
    "Asset",
]
