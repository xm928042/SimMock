# mockapi_schema.sql ↔ ORM 模型 一致性审计报告

- **审计日期**：2026-10-25
- **审计员**：ddl-schema-auditor（task-1）
- **真源**：`backend/app/models/*.py`（SQLAlchemy metadata）
- **被审对象**：仓库根 `mockapi_schema.sql`（实测 **691 行**，27 个 `CREATE TABLE`；任务书写的"约 950 行"与实测不符，以实测为准）
- **审计范围**：仅"DDL vs 模型"。alembic 迁移不在本人范围内，仅在需要解释差异成因时引用。
- **纪律**：只审计，未修改任何源码、DDL、迁移。

---

## 0. 审计方法与归一化口径

不用"解析 SQL 文本"这种容易出错的路线，而是走**运行时比对**：把 `mockapi_schema.sql` 灌进临时库，再用 `information_schema` 导出现实列定义，与 ORM metadata 逐项比。这样比的是"照这个脚本建出来的库到底长什么样"，而不是"脚本字面写了什么"。

```
ORM metadata  ──(mysql dialect 编译)──┐
                                       ├── 归一化 ──> 逐表逐列 diff
schema.sql ──(导入临时库)──> information_schema ┘
```

类型归一规则（两侧都先归一化再比，避免"同一语义两种写法"误报）：

| 模型侧编译产物 | DDL 侧 `COLUMN_TYPE` | 归一后 |
|---|---|---|
| `BOOL` | `tinyint(1)` | `tinyint(1)` |
| `DATETIME`（含 `UTCDateTime`） | `datetime` | `datetime` |
| `DATETIME(6)`（含 `UTCDateTime6`） | `datetime(6)` | `datetime(6)` |
| `INTEGER` | `int` | `int` |
| `NUMERIC(12, 6)` | `decimal(12,6)` | `decimal(12,6)` |
| `TEXT` / `MEDIUMTEXT` / `JSON` | `text` / `mediumtext` / `json` | 原样（**三者严格区分，不互相折算**） |
| `VARCHAR(n)` | `varchar(n)` | 含长度，长度不同即差异 |

比对维度：表集合、列集合、列类型、列可空性、`server_default` vs `DEFAULT`、列注释、主键、索引（名称/列/顺序/唯一性）、唯一约束、表 ENGINE、表/列字符集与排序规则、`AUTO_INCREMENT` 起始值、分区方案、外键约束。

---

## 1. 结论摘要

**结构骨架完全对齐，问题集中在"脚本自身可用性"和"约束/索引的声明漂移"两块。**

| 比对维度 | 结果 |
|---|---|
| 表集合 | ✅ 27 vs 27，双向差集 0 |
| 列集合 | ✅ 292 vs 292，无缺列、无多列 |
| 列类型（归一化后） | ✅ 292/292 一致，**零类型差异** |
| 主键 | ✅ 27/27 一致（含 `request_logs` 复合主键 `(id, created_at)`） |
| 表 ENGINE | ✅ 实际建出 27/27 均为 InnoDB |
| 表排序规则 | ⚠️ 26 张显式 `utf8mb4_unicode_ci`，1 张（`system_settings`）靠继承 → 见 S3 |
| `AUTO_INCREMENT` 起始值 | ✅ 脚本无 `AUTO_INCREMENT=N` 子句，模型亦无 `mysql_auto_increment`，无漂移 |
| 分区 | ✅ `request_logs` RANGE(`TO_DAYS(created_at)`) 49 个分区，与脚本文本一致；但模型无法表达 → 见 N4 |
| 外键 | ❌ DDL 7 个 FK 约束 vs 模型 38 个 FK 列 → 见 B1 / S2 |
| 索引 | ❌ 3 个索引模型未声明，3 个唯一约束名不一致 → 见 S4 / N1 |
| 列可空性 | ❌ 25 列漂移 → 见 N2 |
| 列默认值 | ❌ 74 列漂移（方向均为"DDL 有 DEFAULT、模型只有 Python default"）→ 见 N3 |

**发现合计 10 项：阻塞 1 项、严重 4 项、一般 5 项。**

历史回归点（任务书点名的 11 项）**全部核查通过**，见第 3 节。

> 一句话结论：**照 `mockapi_schema.sql` 在"有 REFERENCES 权限的账号 + 显式 COLLATE 建库"的前提下建库，应用能正常起来、列级语义与模型一致；但脚本第 4 行的"本脚本不创建外键约束"是假话，且脚本不可重复执行——这两点在它自己声明的目标场景（无 REFERENCES 权限的共享库账号、重复部署）下会直接中断建库并留下残缺库。**

---

## 2. 差异清单

### 2.1 阻塞（照脚本建库应用起不来 / 静默错数据）

#### B1. `mockapi_schema.sql` 违反自身"不建外键"承诺，无 REFERENCES 权限的账号建库中断，只建出 16/27 张表

- **证据位置**
  - 承诺：`mockapi_schema.sql:4` —— "为兼容无 REFERENCES 权限的共享库账号，本脚本不创建外键约束"
  - 实际：`mockapi_schema.sql:527-530`（`mockplat_comments` 4 个 FK）、`mockapi_schema.sql:550-552`（`mockplat_ai_usage` 3 个 FK），共 **7 个 `FOREIGN KEY ... REFERENCES`**
- **实测证据**（建一个缺 `REFERENCES` 权限的账号，照脚本执行）：

  ```
  ERROR 1142 (42000) at line 517: REFERENCES command denied to user
  'audit_norefs'@'localhost' for table 'audit_ddl_norefs.mockplat_projects'
  EXIT=1
  → 事后 information_schema 计数：16 张表（应为 27）
  ```
- **性质判定：阻塞**
- **依据**：脚本第 4 行把"无 REFERENCES 权限的共享库账号"列为**受支持场景**。在这个场景下，脚本在第 517 行（`CREATE TABLE mockplat_comments`）整体中断，`comments`、`ai_usage`、`ai_config_grants`、`ai_config_user_grants`、`datasource_*_grants`、`system_settings`、`ai_conversations`、`ai_messages`、`example_versions`、`confirm_token_uses` 共 11 张表根本不存在。应用启动后任何一次触达这些表的请求都是 `ERROR 1146 Table doesn't exist`（500），且**没有回滚**——库停在半成品状态。这正是脚本自己声称要防的故障。
- **建议方向**（未执行）：二选一——(a) 删掉这 7 个 FK，回到"零外键 + 应用层级联"（与其余 20 张表、与第 4 行承诺一致）；(b) 保留 FK 但同步修正第 4 行承诺与 DEPLOY.md，并明确要求 REFERENCES 权限。

---

### 2.2 严重（功能异常 / 部署路径行为不一致）

#### S1. `DROP TABLE` 清单漏掉 `mockplat_project_tokens`，脚本不可重复执行；重复部署会**清空 users/projects、丢掉 admin 账号、留下孤儿 token**

- **证据位置**
  - DROP 清单：`mockapi_schema.sql:21-48`（26 条 `DROP TABLE IF EXISTS`），**无 `mockplat_project_tokens`**
  - 建表：`mockapi_schema.sql:112` `CREATE TABLE mockplat_project_tokens`
  - 与文件头承诺冲突：`mockapi_schema.sql:8` —— "可重复执行（先 DROP IF EXISTS）"
- **实测证据**（先正常建库并造 1 用户 / 1 项目 / 1 token，再执行第二遍）：

  ```
  第一次执行：成功，27 张表
  BEFORE  users=2  projects=1  tokens=1
  第二次执行：
  ERROR 1050 (42S01) at line 112: Table 'mockplat_project_tokens' already exists
  EXIT=1
  AFTER   users=0  projects=0  tokens=1     ← admin 种子行没了，token 变孤儿
  ```
- **性质判定：严重**
- **依据**：DROP 清单按依赖倒序执行，`mockplat_users`(46)、`mockplat_projects`(47)、`mockplat_project_members`(48) 都在断点（112 行）**之前**被删掉，而 `project_tokens` 存活。后果是三重：① 已存在的数据（用户、项目、成员）被静默删除且无事务回滚；② 脚本第 690 行的 `INSERT INTO mockplat_users ... admin` 永远执行不到 → **重新部署后 admin 账号直接丢失，登录不了**；③ `project_tokens` 里指向已删项目的行变成孤儿，鉴权查询会命中"token 存在但项目不存在"的路径。这不是"漂移"，是重复部署必炸的破坏性缺陷。

#### S2. 模型声明 38 个外键列，DDL 只有 7 个 FK 约束——两条部署路径的删除语义不一致

- **证据位置**
  - 模型侧：38 个列带 `ForeignKey(...)`，全部显式 `ondelete=`（如 `backend/app/models/comment.py:23` `ondelete="CASCADE"`、`backend/app/models/audit_log.py:42` `ondelete="SET NULL"`）
  - DDL 侧：仅 `mockplat_comments`(527-530) 与 `mockplat_ai_usage`(550-552) 共 7 个，其余 **31 个 FK 列在 DDL 里只是普通 `KEY`**
- **缺失分布**（31 个）

  | 表 | 缺失 FK 列 |
  |---|---|
  | `mockplat_ai_config_grants` | system_config_id, project_id |
  | `mockplat_ai_config_user_grants` | system_config_id, project_id, user_id, granted_by |
  | `mockplat_ai_configs` | project_id |
  | `mockplat_ai_conversations` | project_id, op_id |
  | `mockplat_ai_messages` | conversation_id |
  | `mockplat_api_examples` | api_id |
  | `mockplat_apis` | project_id |
  | `mockplat_audit_logs` | project_id, user_id |
  | `mockplat_bank_operations` | project_id, datasource_id |
  | `mockplat_bank_variables` | project_id |
  | `mockplat_data_sources` | project_id, preset_id |
  | `mockplat_datasource_preset_grants` | preset_id, project_id |
  | `mockplat_datasource_user_grants` | preset_id, project_id, user_id |
  | `mockplat_directories` | project_id |
  | `mockplat_example_versions` | example_id, created_by |
  | `mockplat_project_members` | project_id, user_id |
  | `mockplat_project_tokens` | project_id |
  | `mockplat_projects` | owner_id |

  （已存在的 7 个 FK 的 `ondelete` 与模型**完全一致**：ai_usage.project_id=CASCADE、ai_usage.user_id/ai_config_id=SET NULL、comments.project_id/api_id/example_id=CASCADE、comments.user_id=SET NULL。所以问题不是"规则错"，是"只做了一部分"。）
- **实测证据**：临时库 `information_schema.table_constraints` 中 `constraint_type='FOREIGN KEY'` 计数 = **7**；模型 metadata 中带 `foreign_keys` 的列计数 = **38**。
- **性质判定：严重**
- **依据**：按 alembic 建库（迁移里 `sa.ForeignKey(...)` 齐全，如 `backend/alembic/versions/0001_m1_initial.py:49`）与按 `mockapi_schema.sql` 建库，得到的是**两张删除语义不同的库**：前者删项目会由数据库级联清 `apis`/`examples`/`directories`，后者只清 `comments`/`ai_usage`。当前靠 `app/services/cascade.py` 应用层级联兜住，所以没爆；但"哪条路径下哪些孤儿行会残留"取决于建库方式，这类差异在故障排查时极难定位（线上库多半是 alembic 建的，本地/新环境是 schema.sql 建的，行为不一致）。另外 7 个 FK 的存在还直接导致了 B1。

#### S3. `mockplat_system_settings` 是唯一没有 `ENGINE` / `CHARSET` / `COLLATE` 子句的表，排序规则随建库方式漂移

- **证据位置**：`mockapi_schema.sql:618-624`（`CREATE TABLE mockplat_system_settings (...)` 后直接 `);`，无表选项）；对照 `mockapi_schema.sql:124` 等其余 26 张表均带 `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci`
- **实测证据**（`ENGINE=InnoDB` 出现 26 次 / `CREATE TABLE` 27 次）：

  ```
  # 建库时显式 COLLATE（DEPLOY.md 的写法）→ 一致
  CREATE DATABASE ... COLLATE utf8mb4_unicode_ci  → system_settings.collation = utf8mb4_unicode_ci ✅

  # 建库时只写 CHARACTER SET（MySQL 8 服务器默认 collation=utf8mb4_0900_ai_ci）
  CREATE DATABASE audit_ddl_defcoll;              → 其余 26 表 = utf8mb4_unicode_ci
                                                  → system_settings = utf8mb4_0900_ai_ci ❌
  ```
- **性质判定：严重**
- **依据**：`mockapi_schema.sql:9` 自己给的用法是"连接到目标库（如 pwms_dev）后整段执行"——目标库是**别人建好的**，脚本无法控制其 collation。MySQL 8 默认 `utf8mb4_0900_ai_ci`，一旦目标库没显式指定 `utf8mb4_unicode_ci`，`system_settings` 就成了全库唯一的异类排序规则。后果是任何与其它表字符串列的 JOIN/比较都可能抛 `ERROR 1267 (Illegal mix of collations)`，且这种错误只在特定查询路径上出现，本地（DEPLOY.md 写法）永远复现不了。此外 `key` 列作为主键在不同 collation 下大小写/重音敏感性也不同（`0900_ai_ci` 更宽松），可能出现"键值冲突"的静默行为差异。

#### S4. 模型未声明 `mockplat_request_logs` 的 3 个索引——按"模型是唯一真源"跑 autogenerate 会把这 3 个索引 DROP 掉

- **证据位置**
  - DDL 有、模型无：
    - `mockapi_schema.sql:235` `KEY ix_mockplat_request_logs_example_id (example_id)`
    - `mockapi_schema.sql:237` `KEY idx_project_created (project_id, created_at)`
    - `mockapi_schema.sql:238` `KEY idx_api_created (api_id, created_at)`
  - 模型侧：`backend/app/models/request_log.py` **完全没有 `__table_args__`**；`backend/app/models/request_log.py:47` 是 `example_id = Column(Integer, nullable=True)`（无 `index=True`），而同文件 `:45` `project_id`、`:46` `api_id` 有 `index=True`
- **实测证据**：metadata 的 `table.indexes` 中 `mockplat_request_logs` 只有 `ix_mockplat_request_logs_project_id`、`ix_mockplat_request_logs_api_id`、`ix_mockplat_request_logs_created_at` 三个；DDL 建出的库有 6 个（含上表 3 个）。
- **性质判定：严重**
- **依据**：AGENTS.md 明写"`backend/app/models/*.py`（ORM 定义，唯一真源）"。`mockplat_request_logs` 是**全库最大的表**（且是分区表），`idx_project_created` / `idx_api_created` 正是"按项目/按 API 翻日志"这两个主查询路径的覆盖索引。任何以模型为基线执行 `alembic revision --autogenerate` 的操作，都会生成 `op.drop_index('idx_project_created')` / `op.drop_index('idx_api_created')`——一次看似正常的迁移提交就能把日志页查询打回全表扫描。这 3 个索引在 `backend/alembic/versions/0005_m2_request_logs.py:50,53` 和 `backend/alembic/versions/0056_request_logs_partition.py:116` 里都建了，**唯独模型没写**，所以是模型侧漏声明。

---

### 2.3 一般（漂移但无即时故障）

#### N1. 3 个唯一约束"列与唯一性都对、只有名字不一样"

| 表 | 列 | DDL 名字 | 模型名字 | 模型位置 |
|---|---|---|---|---|
| `mockplat_users` | `username` | `uk_mockplat_users_username`（`mockapi_schema.sql:68`） | `ix_mockplat_users_username` | `backend/app/models/user.py:31` |
| `mockplat_projects` | `code` | `uk_mockplat_projects_code`（`mockapi_schema.sql:98`） | `ix_mockplat_projects_code` | `backend/app/models/project.py:49` |
| `mockplat_project_members` | `(project_id, user_id)` | `uk_mockplat_project_user`（`mockapi_schema.sql:108`） | `uk_project_user` | `backend/app/models/project.py:106` |

- **性质判定：一般**
- **依据**：索引列与唯一性完全一致，约束语义无差别，不会造成任何运行时错误。但 `alembic autogenerate` 会把"改名"识别成 drop+create，产生无意义迁移；运维按索引名排查慢查询时会对不上号。附带发现（超出本人范围、供 Lead 参考）：迁移 `0001_m1_initial.py:36,66,92` 用的是**第三套名字**（`ix_users_username`、`idx_code`、`uk_project_user`），其中 `idx_code` 还是非唯一索引——即这三处在 models / migrations / schema.sql 里各叫各的名字。

#### N2. 25 列可空性漂移：模型 `nullable=True`，DDL `NOT NULL`（方向恒为"DDL 更严"）

| # | 表 | 列 | 模型 | DDL |
|---|---|---|---|---|
| 1 | `mockplat_ai_configs` | `created_at` | `backend/app/models/ai_config.py:84` nullable=True | `mockapi_schema.sql:507` NOT NULL |
| 2 | `mockplat_ai_configs` | `updated_at` | `backend/app/models/ai_config.py:85` nullable=True | `mockapi_schema.sql:508` NOT NULL |
| 3 | `mockplat_ai_conversations` | `created_at` | `backend/app/models/ai_conversation.py:54` nullable=True | `mockapi_schema.sql:636` NOT NULL |
| 4 | `mockplat_ai_conversations` | `updated_at` | `backend/app/models/ai_conversation.py:55` nullable=True | `mockapi_schema.sql:637` NOT NULL |
| 5 | `mockplat_ai_messages` | `created_at` | `backend/app/models/ai_conversation.py:81` nullable=True | `mockapi_schema.sql:649` NOT NULL |
| 6 | `mockplat_api_examples` | `created_at` | `backend/app/models/example.py:103` nullable=True | `mockapi_schema.sql:182` NOT NULL |
| 7 | `mockplat_apis` | `created_at` | `backend/app/models/api.py:62` nullable=True | `mockapi_schema.sql:152` NOT NULL |
| 8 | `mockplat_apis` | `updated_at` | `backend/app/models/api.py:63` nullable=True | `mockapi_schema.sql:153` NOT NULL |
| 9 | `mockplat_assets` | `created_at` | `backend/app/models/asset.py:55` nullable=True | `mockapi_schema.sql:439` NOT NULL |
| 10 | `mockplat_assets` | `updated_at` | `backend/app/models/asset.py:56` nullable=True | `mockapi_schema.sql:440` NOT NULL |
| 11 | `mockplat_bank_operations` | `created_at` | `backend/app/models/bank_operation.py:95` nullable=True | `mockapi_schema.sql:412` NOT NULL |
| 12 | `mockplat_bank_operations` | `updated_at` | `backend/app/models/bank_operation.py:96` nullable=True | `mockapi_schema.sql:413` NOT NULL |
| 13 | `mockplat_bank_variables` | `created_at` | `backend/app/models/bank_variable.py:183` nullable=True | `mockapi_schema.sql:469` NOT NULL |
| 14 | `mockplat_bank_variables` | `updated_at` | `backend/app/models/bank_variable.py:184` nullable=True | `mockapi_schema.sql:470` NOT NULL |
| 15 | `mockplat_data_sources` | `created_at` | `backend/app/models/data_source.py:64` nullable=True | `mockapi_schema.sql:359` NOT NULL |
| 16 | `mockplat_data_sources` | `updated_at` | `backend/app/models/data_source.py:65` nullable=True | `mockapi_schema.sql:360` NOT NULL |
| 17 | `mockplat_datasource_presets` | `created_at` | `backend/app/models/datasource_preset.py:43` nullable=True | `mockapi_schema.sql:380` NOT NULL |
| 18 | `mockplat_datasource_presets` | `updated_at` | `backend/app/models/datasource_preset.py:44` nullable=True | `mockapi_schema.sql:381` NOT NULL |
| 19 | `mockplat_directories` | `created_at` | `backend/app/models/directory.py:48` nullable=True | `mockapi_schema.sql:132` NOT NULL |
| 20 | `mockplat_example_versions` | `created_at` | `backend/app/models/example_version.py:53` nullable=True | `mockapi_schema.sql:666` NOT NULL |
| 21 | `mockplat_project_members` | `joined_at` | `backend/app/models/project.py:117` nullable=True | `mockapi_schema.sql:106` NOT NULL |
| 22 | `mockplat_projects` | `created_at` | `backend/app/models/project.py:86` nullable=True | `mockapi_schema.sql:92` NOT NULL |
| 23 | `mockplat_projects` | `updated_at` | `backend/app/models/project.py:87` nullable=True | `mockapi_schema.sql:93` NOT NULL |
| 24 | `mockplat_users` | `created_at` | `backend/app/models/user.py:58` nullable=True | `mockapi_schema.sql:65` NOT NULL |
| 25 | `mockplat_users` | `updated_at` | `backend/app/models/user.py:61` nullable=True | `mockapi_schema.sql:66` NOT NULL |

- **性质判定：一般**
- **依据**：方向一致（DDL 严格、模型宽松），运行时应用总在 Python 侧写 `default=_utcnow`，所以**不会产生 NULL 时间戳**，也不会报错。危害在于：① 以模型为基线 autogenerate 会生成"把 `created_at` 改成 nullable"的迁移，把 DDL 的防线拆掉；② 唯一真正危险的一列已被 0056 单独处理好了——`mockplat_request_logs.created_at` 在模型里是 `nullable=False`（`backend/app/models/request_log.py:89`），与 DDL `NOT NULL`（`mockapi_schema.sql:230`）一致，所以"NULL 行落最小分区、清理永远删不到"那个坑没有复发。其余 25 列若真被改成 nullable，最坏后果是排序/清理逻辑拿到 `None`。

#### N3. 74 列"DDL 有 `DEFAULT`、模型只有 Python `default=`"

全部 74 列的形态完全一致：模型侧 `Column(..., default=X)`（Python 侧默认值，不产出 DDL `DEFAULT`），DDL 侧写了 `DEFAULT X`。**没有任何一列是"模型有 `server_default` 而 DDL 缺"**，也没有值冲突（同一列两侧的值都相等）。

| 表 | 列（DDL DEFAULT 值） | 模型侧现状 | 模型文件 |
|---|---|---|---|
| `mockplat_ai_config_grants` | `is_enabled`='1' | 仅 Python `default=`，无 `server_default` | `backend/app/models/preset_grant.py` |
| `mockplat_ai_configs` | `created_at`='CURRENT_TIMESTAMP', `is_active`='0', `is_enabled`='1', `scope`='project', `timeout_s`='180', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/ai_config.py` |
| `mockplat_ai_conversations` | `created_at`='CURRENT_TIMESTAMP', `kind`='template', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/ai_conversation.py` |
| `mockplat_ai_messages` | `created_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/ai_conversation.py` |
| `mockplat_ai_usage` | `completion_tokens`='0', `created_at`='CURRENT_TIMESTAMP', `model`='', `prompt_tokens`='0', `total_tokens`='0' | 仅 Python `default=`，无 `server_default` | `backend/app/models/ai_usage.py` |
| `mockplat_api_examples` | `created_at`='CURRENT_TIMESTAMP', `delay_strategy`='none', `is_default`='0', `name`='默认响应', `response_delay`='0', `sort_order`='0', `status_code`='200' | 仅 Python `default=`，无 `server_default` | `backend/app/models/example.py` |
| `mockplat_apis` | `created_at`='CURRENT_TIMESTAMP', `directory_id`='0', `match_type`='exact', `priority`='0', `sort_order`='0', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/api.py` |
| `mockplat_assets` | `created_at`='CURRENT_TIMESTAMP', `delivery`='attachment', `kind`='upload', `size_bytes`='0', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/asset.py` |
| `mockplat_audit_logs` | `created_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/audit_log.py` |
| `mockplat_bank_operations` | `created_at`='CURRENT_TIMESTAMP', `is_write`='0', `max_rows`='100', `timeout_ms`='5000', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/bank_operation.py` |
| `mockplat_bank_variables` | `created_at`='CURRENT_TIMESTAMP', `scope`='global', `source`='手动', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/bank_variable.py` |
| `mockplat_comments` | `created_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/comment.py` |
| `mockplat_data_sources` | `created_at`='CURRENT_TIMESTAMP', `db_type`='mysql', `follow_preset`='0', `is_enabled`='1', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/data_source.py` |
| `mockplat_datasource_preset_grants` | `is_enabled`='1' | 仅 Python `default=`，无 `server_default` | `backend/app/models/preset_grant.py` |
| `mockplat_datasource_presets` | `created_at`='CURRENT_TIMESTAMP', `database_name`='', `db_type`='mysql', `host`='127.0.0.1', `is_enabled`='1', `last_test_ok`='0', `sort_order`='0', `updated_at`='CURRENT_TIMESTAMP', `username`='' | 仅 Python `default=`，无 `server_default` | `backend/app/models/datasource_preset.py` |
| `mockplat_directories` | `created_at`='CURRENT_TIMESTAMP', `parent_id`='0', `sort_order`='0' | 仅 Python `default=`，无 `server_default` | `backend/app/models/directory.py` |
| `mockplat_example_versions` | `created_at`='CURRENT_TIMESTAMP', `source`='manual' | 仅 Python `default=`，无 `server_default` | `backend/app/models/example_version.py` |
| `mockplat_project_members` | `joined_at`='CURRENT_TIMESTAMP', `role`='member' | 仅 Python `default=`，无 `server_default` | `backend/app/models/project.py` |
| `mockplat_projects` | `base_path`='/', `created_at`='CURRENT_TIMESTAMP', `is_public`='0', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/project.py` |
| `mockplat_request_logs` | `created_at`='CURRENT_TIMESTAMP(6)' | 仅 Python `default=`，无 `server_default` | `backend/app/models/request_log.py` |
| `mockplat_users` | `created_at`='CURRENT_TIMESTAMP', `updated_at`='CURRENT_TIMESTAMP' | 仅 Python `default=`，无 `server_default` | `backend/app/models/user.py` |

- **性质判定：一般**
- **依据**：经 ORM 写入时 Python `default=` 先生效，值一模一样；DDL 的 `DEFAULT` 只对"绕过 ORM 的裸 SQL 插入"和"迁移时补列"起作用。不造成故障，但意味着 `Base.metadata.create_all()` 建出来的库这 74 列**没有 DEFAULT**，与 `mockapi_schema.sql` 建出来的库不同——同类差异累积下去就是"两个环境同样一条裸 SQL，一个成功一个 1364 Field doesn't have a default value"。
- **备注**：其中 `CURRENT_TIMESTAMP` 一类（`created_at`/`updated_at`/`joined_at`）与 N2 是同一批列的两种表现，建议一起处理（给模型补 `server_default=text("CURRENT_TIMESTAMP")` + `nullable=False`）。

#### N4. `mockplat_request_logs` 的 RANGE 分区方案只存在于 DDL，模型侧无法表达

- **证据位置**：`mockapi_schema.sql:240-291`（`/*!50100 PARTITION BY RANGE (TO_DAYS(created_at)) ... pmax */`）；模型 `backend/app/models/request_log.py` 无 `__table_args__`，metadata `table.kwargs` 为空（无 `mysql_partition_by`）
- **实测证据**：临时库 `information_schema.partitions` → `mockplat_request_logs` 共 **49 个分区**（`p202501`…`p202812` + `pmax`），`PARTITION_METHOD=RANGE`、`PARTITION_EXPRESSION=to_days(\`created_at\`)`，与脚本文本逐月一致（2025-01 至 2028-12，共 48 个月分区 + pmax）。
- **性质判定：一般**（脚本正确，模型缺表达）
- **依据**：DDL 侧完全正确且可执行（版本注释 `/*!50100` 在 MySQL ≥5.1 生效，实测生效）。模型侧无法表达分区，所以"模型建库"得到的是一张非分区表。当前清理逻辑（按 `created_at` 删旧行）不依赖分区，只依赖索引，所以不会功能故障；但分区裁剪带来的性能收益在模型建库的环境里会消失，且 `DROP PARTITION` 类的运维手段会失效。

#### N5. `mockplat_ai_conversations.op_id` 的列注释只在 DDL 里

- **证据位置**：`mockapi_schema.sql:632` `op_id int DEFAULT NULL COMMENT '关联操作资产；可空（新建操作保存前无 id）'`；模型 `backend/app/models/ai_conversation.py:48` 无 `comment=`
- **性质判定：一般（纯元数据）**
- **依据**：全库仅此 1 处列注释（`grep -c "COMMENT '"` = 1），模型侧 `comment=` 出现 0 次。不影响任何运行行为，仅是"照 DDL 建的库能看到注释、照模型建的库看不到"。表注释两侧均为空，无差异。

---

## 3. 任务书点名的 11 个历史回归点：逐项复核结论

| # | 复核项 | 结论 | 证据 |
|---|---|---|---|
| 1 | 0050 `users.session_version` | ✅ 一致 | 两侧均 `int NOT NULL DEFAULT 0`；模型 `backend/app/models/user.py`，DDL `mockapi_schema.sql:64`。**历史上"漏列→登录 1054"未复发** |
| 2 | 0049 `ai_configs.max_tokens` | ✅ 一致 | 两侧均 `int NULL`，无默认值；DDL `mockapi_schema.sql:496` |
| 3 | 0010 `request_body`/`response_body` 必须 MEDIUMTEXT | ✅ 一致 | 两侧均 `mediumtext`；DDL `mockapi_schema.sql:213`、`:216`；模型 `backend/app/models/request_log.py`。**"建成 TEXT→大响应 500"未复发** |
| 4 | 0053 `upstream_snapshots` | ✅ 一致 | 9 列全对：`session_key varchar(64) COLLATE utf8mb4_bin NOT NULL DEFAULT ''`（两侧 collation 均为 `utf8mb4_bin`）、`body mediumtext`、`updated_at datetime(6)`；8 个索引（含 1 个唯一键 `uq_upstream_snapshots_scope`）名称/列/顺序/唯一性全一致 |
| 5 | 0054 `request_logs.upstream_refs` | ✅ 一致 | 两侧均 `json NULL`；DDL `mockapi_schema.sql:227` |
| 6 | 0055 `projects.cors_origins` | ✅ 一致 | 两侧均 `json NULL`；DDL `mockapi_schema.sql:79` |
| 7 | 0056 `request_logs` 分区 | ✅ 一致（脚本侧） | RANGE(`TO_DAYS(created_at)`)，49 分区；复合主键 `(id, created_at)` 两侧一致；`created_at NOT NULL DEFAULT CURRENT_TIMESTAMP(6)` 两侧一致。模型侧无法表达 → N4 |
| 8 | 0060 `ai_usage` | ✅ 列一致 / ⚠️ 索引有差异 | 10 列类型、可空、默认值全对（`cost_usd decimal(12,6)` 两侧一致）；索引差异即 S2 里那 2 个 `*_fk`（FK 产物，非独立漂移） |
| 9 | 0061 `comments` | ✅ 列一致 / ⚠️ 索引有差异 | 7 列全对（含 `body text NOT NULL`，`mockapi_schema.sql:523`）；同上，3 个 `*_fk` 是 FK 产物 |
| 10 | 0066 `data_sources.port` 可空 | ✅ 一致 | 两侧均 `int NULL`，无默认值 |
| 11 | 0067 `log_response_body_raw` | ✅ 一致 | 实际列名为 `request_logs.response_body_raw`，两侧均 `mediumtext NULL`；DDL `mockapi_schema.sql:220`（脚本内注释明确标注"0067：未脱敏响应体，仅供服务端录制 Stub"） |

> 关于第 8、9 项：`mockplat_ai_usage_config_fk`、`mockplat_ai_usage_user_fk`、`mockplat_comments_api_fk/example_fk/user_fk` 这 5 个"索引"是 MySQL 为 FK 约束自动创建的支撑索引，模型侧以 `ForeignKey()` 声明（`backend/app/models/comment.py:28,31,34`、`backend/app/models/ai_usage.py:28,32`），因此**不算索引漂移**；它们的存在只是 B1/S2 的副作用。

---

## 4. 已核查，未发现（逐项）

以下每一项都用脚本/命令比对过，结果为"零差异"，不是口头放行：

1. **表集合**：模型 27 表 vs DDL 27 表，双向差集均为空（`Base.metadata.tables` 27，`information_schema.tables` 27，名称完全一致）。
2. **列集合**：模型 292 列 vs DDL 292 列，**无缺列、无多列**（逐表集合差集均为空）。
3. **列类型**：292 列全部按第 0 节规则归一化后比对，**0 处不一致**。VARCHAR 长度、DECIMAL(12,6) 精度、JSON、TEXT/MEDIUMTEXT 区分全部核对过。
4. **主键**：27 张表主键列与顺序全部一致；`request_logs` 复合主键 `(id, created_at)`、`system_settings` 字符串主键 `(key)` 均已核对。
5. **ENGINE**：实际建库 27/27 均为 `InnoDB`。
6. **`AUTO_INCREMENT` 起始值**：脚本无 `AUTO_INCREMENT=N` 子句，模型无 `mysql_auto_increment`，两侧无约定差异。实测 `users` 起始值为 2，来自脚本第 690 行插入 admin 种子行，属预期。
7. **唯一约束的列与唯一性**：除 N1 的 3 处**改名**外，其余唯一键（含 `upstream_snapshots` 的 4 列复合唯一键）列、顺序、唯一性全部一致；无"一侧唯一、另一侧非唯一"的情况。
8. **索引列顺序**：所有同名索引的列顺序与唯一性均一致，无顺序错位。
9. **`SET NAMES utf8mb4`**：`mockapi_schema.sql:19` 存在且在文件最前（早于所有 DDL 与第 690 行种子 INSERT）。实测种子数据 `display_name` 的十六进制为 `E7AEA1E79086E59198`（即"管理员"），**未出现双重编码**。
10. **种子数据与模型的兼容性**：第 690 行 `INSERT INTO mockplat_users (username, password_hash, display_name, is_admin)` 只写 4 列，其余列均有 DDL 默认值或可空，不触发 1364。
11. **`system_settings` 列定义**：`key varchar(100) NOT NULL` / `value text NOT NULL` / `updated_by int NULL` / `updated_at datetime NULL`，与模型 `backend/app/models/system_setting.py:26-29` 类型、可空性全一致（仅表选项缺失 → S3）。
12. **`session_key` 的二进制排序规则**：模型 `VARCHAR(64) COLLATE utf8mb4_bin` 与 DDL `COLLATE utf8mb4_bin` 一致（这是全库唯一一处列级 collation，已单独核对）。
13. **`bank_variables.api_key` 生成列**：模型 `Computed("COALESCE(api_id, 0)", persisted=True)`（`backend/app/models/bank_variable.py:177`）与 DDL `api_key INT GENERATED ALWAYS AS (COALESCE(api_id, 0)) STORED`（`mockapi_schema.sql:465`）一致。
14. **无残留的已删表**：0022/0063/0064/0065 删除的 `scenario_fault_state`、`example_assertions`、`webhooks` 在 DDL 与模型中均不存在（表集合已证明）。
15. **无 MySQL 保留字裸写**：`system_settings.key` / `value` 两侧均用反引号（`mockapi_schema.sql:619-620`）。

---

## 5. 复现命令

全部命令可在本机直接重跑。临时库名统一 `audit_ddl_*`，**绝不触碰 `mockapi` / `mockapi_test`**。

### 5.1 环境前置

```bash
cd /Users/zhouxiongwang/Documents/Ww-MockPlatfrom
docker ps --format '{{.Names}}' | grep mockapi-mysql          # 需已启动
docker exec mockapi-mysql mysql -uroot -proot -e "select version();"   # 8.0.44
```

### 5.2 主比对（27 表 / 292 列）

```bash
# 1) 建临时库并导入 schema.sql（显式 COLLATE，等同 DEPLOY.md 写法）
docker exec mockapi-mysql mysql -uroot -proot -e "
  DROP DATABASE IF EXISTS audit_ddl_schema_only;
  CREATE DATABASE audit_ddl_schema_only DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_schema_only < mockapi_schema.sql
docker exec mockapi-mysql mysql -uroot -proot -N -B -e "
  select count(*) from information_schema.tables where table_schema='audit_ddl_schema_only';"   # → 27

# 2) 两侧计数（模型侧）
cd backend && .venv/bin/python -c "
import app.models; from app.db import Base
print(len(Base.metadata.tables), sum(len(t.columns) for t in Base.metadata.tables.values()))"
# → 27 292
```

比对脚本（本次实际使用，存放于 `/tmp/ddl_audit/`：`dump_meta.py` 导出 metadata、`dump_db.py` 导出 information_schema、`compare.py` 归一化比对）。核心信息可从 information_schema 直接查得，等价命令：

```sql
-- 列定义
select TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA,
       CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE, COLLATION_NAME, COLUMN_COMMENT
from information_schema.COLUMNS where TABLE_SCHEMA='audit_ddl_schema_only'
order by TABLE_NAME, ORDINAL_POSITION;
-- 索引（名称/顺序/唯一性）
select TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME
from information_schema.STATISTICS where TABLE_SCHEMA='audit_ddl_schema_only'
order by TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX;
-- 表选项
select TABLE_NAME, ENGINE, TABLE_COLLATION, AUTO_INCREMENT, CREATE_OPTIONS
from information_schema.TABLES where TABLE_SCHEMA='audit_ddl_schema_only';
-- 分区
select TABLE_NAME, PARTITION_NAME, PARTITION_METHOD, PARTITION_EXPRESSION
from information_schema.PARTITIONS where TABLE_SCHEMA='audit_ddl_schema_only'
  and PARTITION_NAME is not null;
-- 外键
select kcu.TABLE_NAME, kcu.CONSTRAINT_NAME, kcu.COLUMN_NAME, kcu.REFERENCED_TABLE_NAME, rc.DELETE_RULE
from information_schema.KEY_COLUMN_USAGE kcu
join information_schema.REFERENTIAL_CONSTRAINTS rc
  on rc.CONSTRAINT_SCHEMA=kcu.CONSTRAINT_SCHEMA and rc.CONSTRAINT_NAME=kcu.CONSTRAINT_NAME
where kcu.TABLE_SCHEMA='audit_ddl_schema_only';
```

### 5.3 复现 B1（无 REFERENCES 权限账号建库中断）

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "
  DROP DATABASE IF EXISTS audit_ddl_norefs; CREATE DATABASE audit_ddl_norefs;
  DROP USER IF EXISTS 'audit_norefs'@'%'; CREATE USER 'audit_norefs'@'%' IDENTIFIED BY 'auditpw';
  GRANT SELECT,INSERT,UPDATE,DELETE,CREATE,DROP,ALTER,INDEX,CREATE VIEW,SHOW VIEW,
        EXECUTE,CREATE ROUTINE,ALTER ROUTINE,TRIGGER,EVENT ON audit_ddl_norefs.* TO 'audit_norefs'@'%';"
docker exec -i mockapi-mysql mysql -uaudit_norefs -pauditpw audit_ddl_norefs < mockapi_schema.sql
# 期望复现：ERROR 1142 (42000) at line 517: REFERENCES command denied ...  EXIT=1
docker exec mockapi-mysql mysql -uroot -proot -N -B -e "
  select count(*) from information_schema.tables where table_schema='audit_ddl_norefs';"   # → 16
```

### 5.4 复现 S1（重复执行 + 孤儿行）

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "
  DROP DATABASE IF EXISTS audit_ddl_idem;
  CREATE DATABASE audit_ddl_idem DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_idem < mockapi_schema.sql   # 第一遍成功
docker exec mockapi-mysql mysql -uroot -proot audit_ddl_idem -e "
  INSERT INTO mockplat_users (id,username,password_hash,display_name,is_admin) VALUES (2,'audit2','h','审计2',0);
  INSERT INTO mockplat_projects (id,name,code,owner_id) VALUES (99,'audit-proj','AUDITP',2);
  INSERT INTO mockplat_project_tokens (id,project_id,name,token_hash,scopes) VALUES (7,99,'t','h','read');
  select 'BEFORE',(select count(*) from mockplat_users),(select count(*) from mockplat_projects),
                 (select count(*) from mockplat_project_tokens);"      # → BEFORE 2 1 1
docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_idem < mockapi_schema.sql
# 期望复现：ERROR 1050 (42S01) at line 112: Table 'mockplat_project_tokens' already exists
docker exec mockapi-mysql mysql -uroot -proot audit_ddl_idem -e "
  select 'AFTER',(select count(*) from mockplat_users),(select count(*) from mockplat_projects),
                (select count(*) from mockplat_project_tokens);
  select id,project_id,name from mockplat_project_tokens;"             # → AFTER 0 0 1，token 成孤儿
```

### 5.5 复现 S3（排序规则漂移）

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE IF EXISTS audit_ddl_defcoll;
  CREATE DATABASE audit_ddl_defcoll;"            # 不指定 COLLATE，走 MySQL 8 默认 utf8mb4_0900_ai_ci
docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_defcoll < mockapi_schema.sql
docker exec mockapi-mysql mysql -uroot -proot -N -B -e "
  select TABLE_NAME, TABLE_COLLATION from information_schema.TABLES
  where TABLE_SCHEMA='audit_ddl_defcoll' and TABLE_COLLATION<>'utf8mb4_unicode_ci';"
# 期望复现：mockplat_system_settings  utf8mb4_0900_ai_ci
```

### 5.6 复现 S4 / S2（索引与外键计数）

```bash
cd backend && .venv/bin/python -c "
import app.models; from app.db import Base
t=Base.metadata.tables['mockplat_request_logs']
print('模型索引:', sorted(i.name for i in t.indexes))
print('模型 FK 列:', sum(1 for tb in Base.metadata.tables.values() for c in tb.columns if c.foreign_keys))"
# 模型索引只有 3 个（无 idx_project_created / idx_api_created / ix_..._example_id）；FK 列 = 38
```

---

## 6. 临时资源清理

本次审计创建的临时对象**全部位于 `audit_ddl_*` 前缀下，未触碰 `mockapi`、`mockapi_test` 或任何既有库**。清理命令：

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "
  DROP DATABASE IF EXISTS audit_ddl_schema_only;
  DROP DATABASE IF EXISTS audit_ddl_norefs;
  DROP DATABASE IF EXISTS audit_ddl_idem;
  DROP DATABASE IF EXISTS audit_ddl_defcoll;
  DROP USER IF EXISTS 'audit_norefs'@'%';"
docker exec mockapi-mysql mysql -uroot -proot -N -B -e "
  select schema_name from information_schema.schemata where schema_name like 'audit_ddl%';"   # 本人的 4 个库应已消失
```

**清理已执行并复核**：

```
$ docker exec mockapi-mysql mysql -uroot -proot -N -B -e \
    "select schema_name from information_schema.schemata where schema_name like 'audit_ddl%';"
audit_ddl_mig
audit_ddl_sql
```

→ 本人创建的 4 个库（`audit_ddl_schema_only`、`audit_ddl_norefs`、`audit_ddl_idem`、`audit_ddl_defcoll`）与临时账号 `audit_norefs` 已全部删除。残留的 `audit_ddl_mig`、`audit_ddl_sql` **不是本人的**（属本次审计中另一位负责 alembic 迁移的审计员），未做任何处理。

既有库状态复核（未受影响）：

```
$ docker exec mockapi-mysql mysql -uroot -proot -N -B -e \
    "select schema_name from information_schema.schemata where schema_name in ('mockapi','mockapi_test');"
mockapi
mockapi_test
```

工作区侧：`git status --porcelain` 仅显示 `?? docs/audit/`（本次新增的报告目录），**未修改任何源码 / `mockapi_schema.sql` / 迁移脚本**；临时脚本全部在 `/tmp/ddl_audit/`（`dump_meta.py`、`dump_db.py`、`compare.py`、`locate.py`、`gen_frag.py`、`final_diff.py`），未污染仓库。

---

## 7. 建议的修复优先级（仅建议，本人未做任何修改）

1. **先修 B1 + S1**（同一处文件、同一次提交）：删掉 `mockapi_schema.sql:527-530`、`:550-552` 的 7 个 FK 约束（回到零外键 + 应用层级联，与第 4 行承诺和其余 20 张表一致），并把 `mockplat_project_tokens` 补进 `mockapi_schema.sql:21-48` 的 DROP 清单。这两项是"照脚本建库"这条路上唯一的硬故障。
2. **再修 S2 的表述一致性**：若决定保留零外键策略，则需明确 models 里的 `ForeignKey(...)` 只是"逻辑关系声明、不落 DDL"，否则下一个人还会照 models 加 FK、再次打破第 4 行承诺。
3. **S3 + S4 可合并为一次"模型/DDL 补全"提交**：给 `system_settings` 补表选项；给 `request_logs` 补 `__table_args__` 三个索引声明，并顺手对齐 N1 的 3 个索引名、N2 的 25 处 `nullable=False`、N3 的 `server_default`。
