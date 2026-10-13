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
# mockplat_bank_operation_capture_cache DROP 掉（快照表退役），删掉这里的导出能
# 让 Base.metadata 不含它，conftest 的 Base.metadata.create_all 就不会把已 DROP
# 的表建回来（表在则测试库与 alembic 库 schema 分叉，而分叉在 SQLite 内存库上
# 毫无征兆）。
# ⚠️ **但这层防护有前提**：只在进程**未** import 过
# app.services.capture_cache / app.routers.* / app.services.cascade 任一者时有效
# —— 实测只要 import 过三者之一，`import app.models.bank_operation_capture` 就会
# 顺着链子被拉起，BankOperationCaptureCache 重新注册进 Base.metadata，快照表
# 照样被 create_all 建回来（实测：import app.routers.bank 后
# `'mockplat_bank_operation_capture_cache' in Base.metadata.tables` 为 True）。
# 本 task 只删导出、留模块；彻底解法是 Task 11 把代码层（capture_cache.py +
# 该模型文件）一并删掉，届时前提才真正消失。
# 模块本身留着，测试可直接 from app.models.bank_operation_capture import。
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
