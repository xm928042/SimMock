# SimMock 数据库文档

[English](database.en.md) | 简体中文

本文档说明 SimMock 的数据库架构、初始化规范、41 张核心业务表结构分组、日志分区维护以及备份升级约定。

---

## 1. 数据库环境要求

- **唯一存储方言**：**MySQL 8.0+**（应用本身存储仅支持 MySQL，不支持 SQLite；SQLite 仅可作为「数据银行」的被查询外部数据源）。
  - 日志统计分位数依赖 MySQL 8.0 窗口函数（5.7 不支持）。
  - 广泛使用 `JSON`、`MEDIUMTEXT` 及 MySQL `RANGE` 分区特性。
- **字符集与排序规则**：库与所有表强制使用 `utf8mb4` / `utf8mb4_unicode_ci`。连接执行建表或维护 SQL 时必须保留 `SET NAMES utf8mb4;`。
- **时区建议**：建议将 MySQL 服务默认时区设为 UTC（`--default-time-zone='+00:00'`）。应用侧统一以 UTC 写入时间。
- **`max_allowed_packet`**：使用数据库存储后端（`db`）保存上传文件或大响应体时，建议在 MySQL 服务端配置 `max_allowed_packet >= 64M`（至少 `16M`）。
- **表前缀与共享库兼容性**：全部 41 张业务表统一以 `simmock_` 开头。初始化脚本 [simmock_schema.sql](../simmock_schema.sql) 不使用 `alembic_version` 等通用元数据表，可安全部署于独立库或权限受限的共享库。

---

## 2. 核心设计约定

### 2.1 零外键约束与级联清理

[simmock_schema.sql](../simmock_schema.sql) **不创建任何数据库外键（FOREIGN KEY）**，原因如下：

1. 兼容无 `REFERENCES` 权限的共享数据库账号，避免建表中断。
2. 避免双向引用成环（如 `simmock_users` 与 `simmock_ai_configs`）以及 MySQL 禁止对 `STORED` 生成列基列建立 `CASCADE` 外键（如 `simmock_bank_variables.api_id`）。
3. 保证审计日志等历史追溯记录在父资源被删除后仍可独立保留。

所有删除项目、删除用户、删除目录、删除接口、删除数据源及删除会话时的级联删除与外键置空，全部由应用层 [cascade.py](../backend/app/services/cascade.py) 显式事务保证。

### 2.2 Schema 管理与版本演进（纯 SQL）

SimMock 采用**纯 SQL 管理模式**（不使用 Alembic，不存在 `alembic_version` 表）：

- **首次建库 / 空库重建**：唯一真源为仓库根目录的 [simmock_schema.sql](../simmock_schema.sql)。
- **ORM 与 DDL 两处同步**：所有表、列、索引与默认值修改，必须保证 `backend/app/models/*.py` 与 [simmock_schema.sql](../simmock_schema.sql) 逐表逐列一致，由测试套件 [test_schema_sql_guards.py](../backend/tests/test_schema_sql_guards.py) 进行静态解析及真库 `information_schema` 双重校验。
- **严禁对存量库重跑全量脚本**：[simmock_schema.sql](../simmock_schema.sql) 开头包含 `DROP TABLE IF EXISTS`，仅限首次建库或空库重建。未来版本（如 v1.1+）对存量库升级时，先全量备份，再执行对应的增量升级 SQL 脚本。

---

## 3. 41 张业务表清单

### 3.1 用户、权限与系统设置（4 张）

| 表名 | 说明 |
|---|---|
| `simmock_users` | 平台用户（含 `session_version` 会话版本控制、`locale` 语言偏好、`default_ai_config_id` 与头像指针） |
| `simmock_user_ai_permissions` | 用户级 AI 操作权限开关（一用户一行，`user_id` 非自增主键，4 项权限默认全关） |
| `simmock_system_settings` | 全局系统设置键值表（存储后端、出站安全策略、AI 清理参数等） |
| `simmock_audit_logs` | 平台操作审计日志（`BIGINT` 自增主键，含操作前后快照与 `ai_step_id` 归因） |

### 3.2 项目、接口与模板版本（7 张）

| 表名 | 说明 |
|---|---|
| `simmock_projects` | Mock 项目（编码全局唯一，含全局响应头、项目级 CORS、Faker 语言、透传与录制配置） |
| `simmock_project_members` | 项目成员与角色表（项目管理员 / 成员 / 访客） |
| `simmock_project_tokens` | 项目 API 令牌（CI/自动化集成使用，仅存 `sha256` 哈希与 `read`/`write` 权限范围） |
| `simmock_directories` | 接口目录树（支持任意层级嵌套，同父目录下名称唯一） |
| `simmock_apis` | Mock 接口定义（方法、路径、匹配模式、优先级、接口级前置/后置步骤） |
| `simmock_api_examples` | 响应模板 / Stub（多维匹配条件、模板内容、`asset_refs`/`upstream_refs` 派生引用、`latest_version_no` 乐观锁版本） |
| `simmock_example_versions` | 响应模板历史版本快照（保存自动快照，支持对比与回滚） |

### 3.3 调用日志与上游快照（2 张）

| 表名 | 说明 |
|---|---|
| `simmock_request_logs` | Mock 调用日志（**按月 RANGE 分区**，复合主键 `(id, created_at)`，含步骤明细、未命中诊断与脱敏/原始响应体） |
| `simmock_upstream_snapshots` | 上游响应短期快照（按 `(project_id, session_key, api_id, example_id)` 覆盖保存，支持跨接口引用） |

### 3.4 数据银行与资源库（7 张）

| 表名 | 说明 |
|---|---|
| `simmock_data_sources` | 项目数据源（自建源或绑定系统预设源，密码经 `secret_box` Fernet 加密存储） |
| `simmock_datasource_presets` | 全局系统数据源预设（管理员统一维护与连通性测试） |
| `simmock_datasource_preset_grants` | 系统数据源预设对项目的授权关系 |
| `simmock_datasource_user_grants` | 系统数据源预设对项目内普通成员的三元个人授权 |
| `simmock_bank_operations` | 数据银行操作资产（`db_query` 只读/受控写入 SQL、`http_request` 多种正文格式与 JSONPath 捕获规则） |
| `simmock_bank_variables` | 变量表（`global` / `interface` 双作用域，通过 `STORED` 生成列 `api_key` 区分槽位，来源枚举为 `手动` / `自动写入`） |
| `simmock_assets` | 项目静态资源库（本地上传文件或外部 URL 302 跳转，新上传对象关联 `simmock_storage_objects`） |

### 3.5 统一对象存储与协作评论（4 张）

| 表名 | 说明 |
|---|---|
| `simmock_storage_objects` | 统一对象存储元数据与数据库字节后端（支持 `db`/`local`/`s3` 三后端，`(source, sha256)` 唯一去重） |
| `simmock_ai_images` | AI 对话与工作流图片引用表（带 `expires_at` TTL 自动过期清理依据） |
| `simmock_comments` | 协作评论（挂载到项目、接口或响应模板） |
| `simmock_comment_images` | 评论附件图片关联表（关联统一存储对象） |

### 3.6 AI 配置、会话与工作流（17 张）

| 表名 | 说明 |
|---|---|
| `simmock_ai_configs` | AI 模型配置（`scope=system` 系统级与 `scope=personal` 个人级统一存储，含密文 Key、定价与思考探测元数据） |
| `simmock_ai_config_user_grants` | 系统级 AI 配置对用户的个人授权表 |
| `simmock_ai_config_user_prefs` | 用户对系统级 AI 配置的个人启用/停用偏好 |
| `simmock_ai_conversations` | AI 助手会话（`project` 项目工作台会话与 `global` 全局助手会话） |
| `simmock_ai_messages` | AI 会话消息记录（含页面上下文快照与实际使用配置 ID） |
| `simmock_ai_capability_grants` | AI 会话内高风险能力的动态授权记录（通过 `scope_key` SHA256 唯一约束去重） |
| `simmock_ai_actions` | AI 单步代办动作生命周期审计与撤销快照 |
| `simmock_ai_usage` | AI Token 消耗与成本记账流水 |
| `simmock_confirm_token_uses` | 写操作一次性确认票据消费防重放表 |
| `simmock_confirm_token_bindings` | 删除确认票据的目标版本集合绑定表 |
| `simmock_ai_workflow_tasks` | AI 工作流持久化任务主表（含租约 `lease_token`、计划版本乐观锁与重排提案） |
| `simmock_ai_workflow_steps` | AI 工作流执行步骤表（含幂等键 `idempotency_key` 与步骤级租约 fencing） |
| `simmock_ai_workflow_plan_history` | AI 工作流计划变更历史 |
| `simmock_ai_workflow_approval_records` | AI 工作流关键动作审批快照记录（多摘要绑定） |
| `simmock_ai_workflow_effect_scopes` | AI 工作流副作用作用域状态与 epoch 控制表 |
| `simmock_ai_workflow_effects` | AI 工作流副作用账本（防重复执行与外部超时对账） |
| `simmock_ai_workflow_effect_generations` | AI 工作流副作用代际切换令牌记录 |

---

## 4. 关键运维机制

### 4.1 `simmock_request_logs` 按月分区维护

`simmock_request_logs` 使用 `PARTITION BY RANGE (TO_DAYS(created_at))` 按月分区，[simmock_schema.sql](../simmock_schema.sql) 预置了 `2025-01` 至 `2028-12` 的月度分区以及末尾兜底分区 `pmax`。

- 若新增数据落入 `pmax` 后未及时拆分，范围查询性能会退化，且清理脚本无法直接 `DROP PARTITION` 回收历史空间。
- 建议每月通过 cron 执行容器内维护脚本（脚本通过 MySQL `GET_LOCK` 保证互斥且幂等）：

```bash
# 预览将要执行的分区变更（不写库）
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --dry-run

# 自动补足未来 12 个月分区
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py

# 可选：按保留月数清理过期历史分区（永久删除）
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --retention-months 24
```

### 4.2 统一存储与容量边界

- 对象字节支持 `db`（`simmock_storage_objects.content_b64`）、`local`（`/app/data/ai-images`）与 `s3` 三种写入后端。
- 当写入 `db` 后端时，受 `MEDIUMTEXT`（16MB）行上限限制，单文件严格限制在 **11MB** 以内（Base64 编码后约 15.4MB）。
- 系统级图片过期与孤儿对象清理均使用后台周期任务 + `GET_LOCK` 分布式锁，支持多副本安全运行。

### 4.3 备份与恢复

```bash
# 逻辑全量备份（推荐在低峰期或升级前执行）
mysqldump -h MySQL-IP -P 3306 -u your-user -p \
  --single-transaction --default-character-set=utf8mb4 \
  simmock > simmock-backup-$(date +%F-%H%M).sql

# 恢复备份
mysql -h MySQL-IP -P 3306 -u your-user -p --default-character-set=utf8mb4 simmock < simmock-backup-YYYY-MM-DD-HHMM.sql
```
