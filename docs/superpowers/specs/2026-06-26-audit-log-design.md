# 审计日志模块 — 设计规格

## 概述

在 Mock API Platform 中新增项目维度的配置变更审计日志，记录谁在什么时候对项目下的资源（API、Example、目录、项目设置、成员）做了什么操作，并保存变更前后的完整快照。

## 需求背景

当前系统只有 `RequestLog` 记录 mock 请求命中情况，缺乏配置变更的可追溯性。测试工程师修改了某个 API 的响应模板后，无法回溯「谁改的、什么时候改的、改之前是什么」。

## 功能范围

### 记录范围

| 资源 | 操作 | 触发点 |
|------|------|--------|
| project | create / update / delete | `routers/projects.py` |
| api | create / update / delete / clone | `routers/apis.py` |
| example | create / update / delete / clone | `routers/examples.py` |
| directory | create / update / delete | `routers/directories.py` |
| member | add / remove | `routers/members.py` |

### 不记录

- 全局用户管理操作（创建/删除用户等），因为审计日志按项目维度组织
- Mock 请求命中（已有 `RequestLog`）
- 登录/登出（不属于项目配置变更）

## 数据模型

### audit_logs 表

```python
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id             = Column(BigInteger, primary_key=True, autoincrement=True)
    project_id     = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id        = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    username       = Column(String(50), nullable=False)
    action         = Column(String(20), nullable=False)    # create / update / delete
    resource_type  = Column(String(20), nullable=False)    # project / api / example / directory / member
    resource_id    = Column(Integer, nullable=True)
    resource_name  = Column(String(200), nullable=True)
    snapshot_before = Column(JSON, nullable=True)          # 变更前完整快照
    snapshot_after  = Column(JSON, nullable=True)          # 变更后完整快照
    created_at     = Column(DateTime(timezone=True), default=_utcnow, index=True)
```

### 字段说明

- `user_id`：操作人 ID，用户被删除时设为 NULL（不阻塞审计记录）
- `username`：冗余操作人用户名，用户删除后仍可辨识
- `action`：create / update / delete
- `resource_type`：project / api / example / directory / member
- `resource_id`：资源主键，资源被删后为 NULL
- `resource_name`：冗余资源名称，方便列表展示
- `snapshot_before`：变更前完整资源 JSON（create 时为 None）
- `snapshot_after`：变更后完整资源 JSON（delete 时为 None）

### 快照策略

- **create**：`snapshot_before=None`，`snapshot_after=完整资源 JSON`
- **update**：`snapshot_before=变更前完整 JSON`，`snapshot_after=变更后完整 JSON`
- **delete**：`snapshot_before=删除前完整 JSON`，`snapshot_after=None`
- **clone**：记为 `action=create`，快照逻辑同 create
- 快照使用 Pydantic schema 的 `model_dump()` 序列化，datetime 转为 ISO 字符串

## API 设计

### 查询审计日志

```
GET /api/v1/projects/{project_id}/audit-logs
```

**权限**：需要是项目成员（require_member）

**查询参数**：

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| page | int | 1 | 页码，>=1 |
| page_size | int | 20 | 每页条数，1-100 |
| resource_type | str? | None | 筛选资源类型 |
| action | str? | None | 筛选操作类型 |
| user_id | int? | None | 筛选操作人 |

**响应**：`PaginatedResponse[AuditLogRead]`

```json
{
  "items": [
    {
      "id": 1,
      "project_id": 1,
      "user_id": 1,
      "username": "admin",
      "action": "update",
      "resource_type": "api",
      "resource_id": 42,
      "resource_name": "GET /orders/list",
      "snapshot_before": { ... },
      "snapshot_after": { ... },
      "created_at": "2026-06-26T10:30:00Z"
    }
  ],
  "total": 100,
  "page": 1,
  "page_size": 20
}
```

### 不提供删除/修改 API

审计日志为只读数据，不提供删除或修改接口，遵循不可篡改原则。

## 后端实现

### 新增文件

```
backend/app/models/audit_log.py       # ORM 模型
backend/app/schemas/audit.py          # Pydantic schemas
backend/app/services/audit_writer.py  # 写入服务
backend/app/routers/audit.py          # 查询路由
backend/alembic/versions/0007_m17_audit_logs.py  # 数据库迁移
```

### 修改文件

| 文件 | 变更 |
|------|------|
| `routers/projects.py` | create/update/delete 后调用 write_audit |
| `routers/apis.py` | create/update/delete/clone 后调用 write_audit |
| `routers/examples.py` | create/update/delete/clone 后调用 write_audit |
| `routers/directories.py` | create/update/delete 后调用 write_audit |
| `routers/members.py` | add/remove 后调用 write_audit |
| `models/__init__.py` | 导入 AuditLog |
| `main.py` | 注册 audit router |

### 服务层设计

`app/services/audit_writer.py` 提供：

```python
async def write_audit(
    session: AsyncSession,
    project_id: int,
    user: User,
    action: str,
    resource_type: str,
    resource_id: int | None,
    resource_name: str,
    snapshot_before: dict | None,
    snapshot_after: dict | None,
) -> AuditLog:
    """写入一条审计日志并返回。"""
```

`write_audit` 内部不 commit，由调用方在业务操作的同一事务中 commit，保证数据一致性。

### 快照序列化

每个写入点负责把 ORM 对象转为 dict：

- 读取快照：在业务操作前查询 ORM 对象并用对应 Pydantic schema 的 `model_validate(obj).model_dump(mode="json")` 生成 JSON
- 写后快照：在业务操作后同样方式生成 JSON
- 成员操作：`snapshot_before=None`（add），`snapshot_after=None`（remove），仅记录操作人和被操作成员信息

## 前端设计

### 新增文件

```
frontend/src/api/audit.ts           # API 客户端
```

### 修改文件

| 文件 | 变更 |
|------|------|
| `views/ProjectSettingsView.vue` | 新增「变更历史」标签页 |

### UI 设计

ProjectSettingsView 原有标签页基础上新增「变更历史」：

**筛选栏**：
- 资源类型下拉：全部 / 项目 / API / Example / 目录 / 成员
- 操作类型下拉：全部 / 创建 / 修改 / 删除
- 操作人搜索输入框

**列表**：
- 表格列：操作人 | 操作 | 资源 | 时间（倒序）
- 每行显示图标区分资源类型和操作类型
- 操作描述如「admin 修改了 API GET /orders/list」

**快照对比**：
- 每行可展开，展开后显示左右两栏 JSON 对比
- 使用 Monaco Editor 的 diff 模式或纯文本高亮对比
- create 操作只显示右侧（after），delete 操作只显示左侧（before）
- update 操作左右并排显示 before/after

**权限**：
- 仅项目成员可查看该项目的审计日志
- 路由守卫复用现有 `require_member` 逻辑

## 数据库迁移

新增 `0007_m17_audit_logs.py`，创建 `audit_logs` 表。

`id` 字段使用 `BigInteger`（MySQL）/ `INTEGER`（SQLite with_variant），与 `request_logs` 保持一致。

## 测试

后端新增 `tests/test_audit.py`，覆盖：
- 各资源类型创建/更新/删除时写入审计日志
- 快照内容正确性
- 查询分页和筛选
- 权限校验（非成员无法查看）
- 用户删除后审计记录保留（user_id=NULL, username 保留）

## 不包含

- 审计日志的删除/清理功能
- 基于快照的回滚功能（V2 考虑）
- 跨项目聚合查询
- 导出审计报告
