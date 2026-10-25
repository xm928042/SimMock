# alembic 迁移链 ↔ mockapi_schema.sql ↔ ORM 模型 三方一致性审计

- **审计日期**：2026-10-25
- **审计员**：migration-auditor（共享任务 `task-2`）
- **被审对象**：`backend/alembic/versions/`（**68** 个迁移文件 / 68 个 revision，单一 head `0067`）、仓库根 `mockapi_schema.sql`（691 行、27 个 `CREATE TABLE`）、`backend/app/models/*.py`（27 表 metadata）
- **审计范围**：迁移链从零跑到 head 的**运行时库结构**、`schema.sql` 导入后的**运行时库结构**、ORM metadata 三方比对；`downgrade` 可逆性；迁移脚本静态审查（裸 SQL / 对称性 / 命名）。
- **纪律**：只审计，未修改任何源码、迁移、DDL。所有试跑只发生在**新建临时库** `audit_ddl_mig` / `audit_ddl_sql`，未读写任何既有库（`mockapi`、`mockapi_test` 及历史审计库一律未触碰），收尾已 DROP 并验证（见 §9）。

---

## 0. 结论摘要

**迁移链本身是健康的：从零 `upgrade head` 一次成功、68 个迁移逐个往返（downgrade→upgrade）结构完全还原、空库 `downgrade base` 干净收场。问题全部集中在"三方不同步"和"生产建库脚本 `schema.sql` 与迁移链是两套事实"上。**

| 比对 | 表 | 列（名/类型） | 列属性 | 索引 | 外键 | 分区 | 结论 |
|---|---|---|---|---|---|---|---|
| `alembic head` vs `schema.sql` | 27 = 27 | 292 = 292，类型 **0** 差异 | **61 处**不同 | 迁移独有 **27** 个索引名 / 脚本独有 **19** 个 | **40 vs 7** | **完全一致**（49 分区） | ❌ 不等价 |
| `alembic head` vs ORM | 27 = 27 | 类型 **0** 差异 | **104 项**差异（93 组） | 15 删 + 13 加（命名漂移） | ORM 38 / 库 **40**（多 2 个陈旧 FK） | ORM 无分区声明 | ❌ 不等价 |
| `schema.sql` vs ORM | 27 = 27 | 类型 0 差异 | 74 处默认值 + 12 处可空 | 命名体系不同 | ORM 38 / 库 **7**（缺 **31**） | 一致 | ❌ 不等价（详见 `schema-vs-model.md`） |

**可逆性**：空库 68/68 全通；**有数据时** `downgrade base` 会被 0037 的"数据门禁"主动拦下（exit 1，非缺陷，是设计）；0044 的 `downgrade` 是**明示的 no-op**（不可逆，有注释论证）。

**最该先修的三件事**（详见 §7）：① `mockapi_schema.sql` 补 `DROP TABLE IF EXISTS mockplat_project_tokens`（当前重跑会炸库并留下 4 张表的残库）；② `0012` 的 `ai_configs.scope` 默认值 `'public'` 已是**废弃域值**，必须改成 `'project'`；③ `schema.sql` 补 `idx_project_method_path` 多列索引；外键那条要么补齐 31 条 FK（连带自动补上 6 个缺失索引），要么把文件头注释改成与现状一致。

---

## 1. 方法与可复现命令

不走"解析 SQL 文本"的路线，全部走**运行时比对**：两个全新临时库分别用两条路径建出来，再从 `information_schema` 导出现实结构逐项 diff；ORM 侧直接读 `Base.metadata`。

```
alembic upgrade head ──┐
                       ├── information_schema 导出 ──> 逐表/逐列/逐索引 diff
schema.sql 导入 ───────┘
ORM Base.metadata ─────> 同一形状 TSV / alembic compare_metadata
```

完整可复现命令（临时库，收尾会 DROP）：

```bash
ROOT=/Users/zhouxiongwang/Documents/Ww-MockPlatfrom
MYSQL="docker exec mockapi-mysql mysql -uroot -proot"

# 0) 建两个全新临时库（严禁对既有库执行）
$MYSQL -e "DROP DATABASE IF EXISTS audit_ddl_mig; DROP DATABASE IF EXISTS audit_ddl_sql;
CREATE DATABASE audit_ddl_mig CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE audit_ddl_sql CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"

# 1) 路径 A：alembic 从零到 head（env 变量名以 app/config.py 的 MOCKAPI_ 前缀为准）
cd "$ROOT/backend"
MOCKAPI_DB_URL="mysql+aiomysql://root:root@127.0.0.1:13306/audit_ddl_mig" \
  .venv/bin/alembic upgrade head
MOCKAPI_DB_URL="mysql+aiomysql://root:root@127.0.0.1:13306/audit_ddl_mig" \
  .venv/bin/alembic current            # → 0067 (head)

# 2) 路径 B：导入全量 DDL
cd "$ROOT"
docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_sql < mockapi_schema.sql

# 3) 导出两库结构快照（COLUMNS / STATISTICS / TABLES / PARTITIONS / FK）
bash /tmp/audit_export.sh audit_ddl_mig /tmp/c_mig
bash /tmp/audit_export.sh audit_ddl_sql /tmp/c_sql

# 4) 两库 diff
cd "$ROOT/backend" && .venv/bin/python /tmp/audit_diff.py /tmp/c_mig /tmp/c_sql

# 5) ORM 三方比对
.venv/bin/python /tmp/audit_meta_compare3.py        # alembic compare_metadata
.venv/bin/python /tmp/audit_fk_cmp.py audit_ddl_mig # FK 目标 + DELETE_RULE

# 6) 可逆性
MOCKAPI_DB_URL=".../audit_ddl_mig" .venv/bin/alembic downgrade base
.venv/bin/python /tmp/audit_rt2.py audit_ddl_mig    # 逐迁移 upgrade→downgrade→upgrade 往返
```

临时脚本（全部在 `/tmp`，不污染工作区）：`audit_export.sh`（information_schema 导出）、`audit_diff.py`（两库 diff）、`audit_meta_dump.py` / `audit_meta_compare3.py` / `audit_fk_cmp.py`（ORM 侧）、`audit_rt2.py`（逐迁移往返）、`audit_sym.py`（静态对称性扫描）、`seed_data.py`（有数据降级测试）。

---

## 2. 运行时证据 ①：`alembic upgrade head` 一次成功

```
UPGRADE_EXIT=0
Running upgrade 行数=68
error/warning 行数=0
alembic current → 0067 (head)
alembic_version.version_num → 0067
```

- 链完整：68 文件 / 68 revision / **断链 0** / **缺 `downgrade()` 0 个** / 单一 head `0067`。
- 注意 `0007_m17_audit_logs.py` 的 revision 是字符串 `"0007a"`（`revision: str = "0007a"`，文件第 10 行），下游 `0008` 的 `down_revision="0007a"` —— 按文件名排序会误判，按 revision 走是对的。
- 库表数：**mig 28 张**（27 业务表 + `alembic_version`）/ **sql 27 张**。

## 3. 运行时证据 ②：两库结构 diff（alembic head vs schema.sql）

```
## COLUMNS: 仅 alembic head 有 0 列；仅 schema.sql 有 0 列；共有 292 列，属性不一致 61 处，顺序不一致 99 列
## STATISTICS: 仅 alembic head 有 30 条索引项；仅 schema.sql 有 20 条；共有索引项属性不一致 0 条
### 索引名集合差异：仅 alembic head 有 27 个，仅 schema.sql 有 19 个
## TABLES: 27 vs 27
## PARTITIONS: 仅 alembic_version 一条伪记录差异（业务表分区完全一致）
## 外键（KEY_COLUMN_USAGE）：40 vs 7
```

- **类型（`COLUMN_TYPE`）零差异**、**表引擎/排序规则零差异**、**分区定义逐条一致**（`mockplat_request_logs` 49 个分区：`p202501`…`p202812` + `pmax`）—— 骨架是对齐的。
- 不等价集中在：列属性 61 处、索引命名 27 vs 19、外键 40 vs 7。

---

## 4. 三方差异清单（带 `文件:行号`）

### 4.1 默认值：一处**语义性**差异，其余是系统性漂移

**（a）`mockplat_ai_configs.scope` 默认值是已废弃域值 `'public'` —— 严重**

| 来源 | 位置 | 默认值 |
|---|---|---|
| 迁移（库现状） | `backend/alembic/versions/0012_ai_configs_data_market.py:30` | `server_default="public"` |
| 全量 DDL | `mockapi_schema.sql:487` | `DEFAULT 'project'` |
| 模型 | `backend/app/models/ai_config.py:42` | `default="project"`（Python 侧） |

`public` 这个域值在 `0035_ai_config_flatten.py:177` 已被整体改写成 `system`（`UPDATE mockplat_ai_configs SET scope='system' WHERE scope='public'`），**当前代码只认 `system` / `project` 两种**。任何绕过 ORM 的裸 `INSERT`（DBA 手工补数据、运维脚本、未来的 `bulk_insert`）只要不显式写 `scope`，在迁移库上会落进 `'public'` → 该行在应用层不可见/行为未定义。这条必须修。

**（b）`mockplat_project_tokens.scopes` 默认值只在迁移侧有**

- `backend/alembic/versions/0021_project_api_tokens.py:25` → `server_default="read"`；`mockapi_schema.sql:117` 是 `scopes VARCHAR(16) NOT NULL`（无默认）；模型 `backend/app/models/project_token.py:34` 是 Python 侧 `default="read"`。影响小（裸 INSERT 在 sql 库会直接 1048 报错而不是静默取默认值），但三方不一致。

**（c）60 处"库有 DEFAULT、ORM 未声明" —— 结构性漂移（一般）**

`compare_metadata` 给出 `modify_default 61`（其中 60 处方向是"库有、metadata 无"），`mockplat_bank_variables.api_key` 是唯一反向（ORM 声明了 `server_default=None` 而库无默认）。即：**ORM 基本不在 DDL 层声明默认值**（时间戳走 Python 侧 `default=_utcnow`），所有 `DEFAULT` 都由迁移/DDL 提供。后果是 `alembic revision --autogenerate` 会持续生成"删除默认值"的假差异，autogenerate 不可直接使用。

**（d）`created_at/updated_at` 的 `DEFAULT CURRENT_TIMESTAMP [ON UPDATE ...]` 只在 sql 侧有 —— 系统性（一般）**

涉及 `ai_configs`、`ai_conversations`、`ai_messages`、`bank_operations`、`bank_variables`、`data_sources`、`datasource_presets`、`example_versions` 等：`schema.sql` 是 `NOT NULL DEFAULT CURRENT_TIMESTAMP [ON UPDATE CURRENT_TIMESTAMP]`，迁移库是 **可空 + 无默认**。同一份代码在两条建库路径上，裸 SQL 写入的时间戳行为不同（迁移库不会自动填 `updated_at`）。

### 4.2 可空性：12 处，方向一致

`compare_metadata` 的 `modify_nullable 12` 全是"库 NOT NULL + 有默认 / ORM 可空无默认"：`api_examples`、`apis`、`assets`、`directories`、`projects`、`users` 的 `created_at/updated_at`，`audit_logs.created_at`，`project_members.joined_at`。

反向一处：`mockplat_audit_logs.created_at` 在迁移库是 `NOT NULL`、在 `schema.sql` 是 **可空 + DEFAULT**（两库 diff 的 61 处之一）。

### 4.3 索引：命名体系两套 + 6 处真实缺失 + 2 处冗余

**（a）命名漂移（一般，但会让 `autogenerate` 反复抖动）**

- 迁移早期用短名：`ix_apis_project_id`、`ix_apis_directory_id`（`backend/alembic/versions/0003_m2_apis.py:50-52`）、`ix_directories_*`（`0002_m2_directories.py:35,38`）、`ix_audit_logs_*`（`0007_m17_audit_logs.py:39-40`）、`ix_api_examples_api_id`（`0004_m2_examples.py:47`）。
- `schema.sql` 与 ORM 一致用 `ix_mockplat_*` 长名（`Base` 无 `naming_convention`，`index=True` 自然生成 `ix_<表名>_<列>`，见 `backend/app/db.py:20-22`）。
- 结果：`compare_metadata` 报 `remove_index 15` + `add_index 13`，**全部是同一批索引的名字不同**，列与顺序一致（共有索引项属性差异 **0** 条）。

**（b）真实缺失 ①：`alembic head` 缺 `ix_mockplat_api_examples_sort_order`（一般）**

`schema.sql` 与 ORM 都有，迁移链没有。旁证：`0056_request_logs_partition.py:107` 的注释自己就写了"补齐模型/全量 DDL 里有、但迁移链漏掉的单列索引"，说明这类漏项是**已知模式**，只是没补全。

**（c）真实缺失：`schema.sql` 缺 1 个显式多列索引 + 6 个"因缺 FK 而连带缺失"的 FK 索引（严重，生产性能）**

**① 显式索引缺失（真·脚本漏写）**

| 索引 | 表.列 | 迁移来源 |
|---|---|---|
| `idx_project_method_path` | `apis(project_id, method, path)` | `0003_m2_apis.py:53` |

这正是 mock 路由匹配的热路径（按项目 + 方法 + 路径定位接口），`schema.sql` 里完全没有。

**② 其余 6 个迁移独有的索引全部是 FK 列上的 MySQL 自动索引，不是迁移显式建的**

| 索引 | 表.列 | 成因 |
|---|---|---|
| `owner_id` | `projects(owner_id)` | FK → `users.id` |
| `audit_logs_user_id_fkey` | `audit_logs(user_id)` | FK → `users.id` |
| `created_by` | `example_versions(created_by)` | FK → `users.id`（`0015_example_versions.py:42-46` 无 `index=True`） |
| `user_id` | `project_members(user_id)` | FK → `users.id` |
| `granted_by` | `ai_config_user_grants(granted_by)` | FK → `users.id`（`0035_ai_config_flatten.py:76` 无 `index=True`） |
| `fk_projects_default_*` | `projects(default_ai_binding_id/default_datasource_id)` | FK → `ai_configs` / `data_sources` |

这些列在迁移里**并没有** `index=True`，索引是 MySQL 为外键自动创建的。`schema.sql` 不声明这些外键，MySQL 也就不会建索引 → **缺 FK 必然连带缺索引**，与 §4.4(a) 同源。影响：`projects.owner_id`（项目列表过滤）、`project_members.user_id`（"我的项目"查询）在生产库上是**全表扫描**。

**（d）冗余索引 2 处（一般）**

- `mockplat_users`：迁移库同时有 `username` 与 `ix_users_username` 两个**唯一**索引（`0001_m1_initial.py:36` 创建 `ix_users_username`，PK/唯一约束另建），`schema.sql` 只有一个 `uk_mockplat_users_username`。
- `mockplat_projects`：迁移库 `code` 列上既有唯一约束又有非唯一 `idx_code`（`0001_m1_initial.py:66`）。写放大 + 优化器选择变差。

### 4.4 外键：40 / 7 / 38 —— 三方三个数

| 来源 | 数量 | 说明 |
|---|---|---|
| `alembic head` | **40** | 全部带 `ON DELETE` 语义（`CASCADE` 或 `SET NULL`） |
| `schema.sql` | **7** | 仅 `comments` 4 条（`mockapi_schema.sql:527-530`）+ `ai_usage` 3 条（`:550-552`） |
| ORM | **38** | 目标与 `DELETE_RULE` 与库**完全一致**（0 处不一致） |

**（a）`schema.sql` 与自身注释矛盾（严重）**：文件头注释声称"不创建外键约束"，实际声明了 7 条。更要紧的是**生产库（走 `schema.sql`）没有 DB 级外键**，`project_members`、`apis`、`ai_configs`、`data_sources` 等 31 条级联关系全靠应用层 `cascade` 保证；而开发/迁移库有 DB 级 `ON DELETE CASCADE`。**同一个删除操作在两条建库路径上语义不同**（迁移库可能静默级联删掉子行，生产库会留下孤儿行或由应用层补救）。

**（b）2 个陈旧 FK（一般）**：`mockplat_projects.default_ai_binding_id` → `ai_configs`、`default_datasource_id` → `data_sources`（均 `SET NULL`），由 `0032_project_defaults.py:37,51` 建立；但模型已把它们降级为普通列（`backend/app/models/project.py:84-85`，无 `ForeignKey`），**没有任何迁移把它们 DROP**。于是 ORM 不知道这两条 FK 存在，`autogenerate` 每次都会想删（`remove_fk 2`）。

### 4.5 列顺序：99 列不同（一般，仅影响可读性与 `SELECT *`）

迁移库因大量 `ALTER TABLE ADD COLUMN`，后加的列（`created_at`/`updated_at`/`scope`/`pre_steps` 等）落在表尾；`schema.sql` 按逻辑顺序声明。列名集合完全一致（0 缺 0 多），不影响正确性。

### 4.6 分区：两库一致（已核查，无差异）

`mockplat_request_logs`：`RANGE(TO_DAYS(created_at))`，`p202501`…`p202812` + `pmax`，共 **49** 个，两库逐条相同；`created_at` 均 `NOT NULL`，主键均 `(id, created_at)`。**这一项是三方对齐的样板**。

---

## 5. 可逆性（downgrade）

### 5.1 空库 `downgrade base`：68 步全通

```
DOWNGRADE_EXIT=0
Running downgrade 行数=68
残留表: alembic_version     ← 唯一残留，alembic 自身版本表，预期行为
残留列=1 残留索引=1 残留外键=0
```

### 5.2 逐迁移往返（`upgrade R → downgrade parent → upgrade R`）：68/68 结构完全还原

用绝对目标（不用相对 `-1/+1`，避免版本漂移误判）对每个 revision 做一次往返，每次比对 COLUMNS / STATISTICS / TABLES / PARTITIONS / FK 五类快照：

```
链长=68
68 个迁移全部 OK
===== 不可往返迁移数=0 =====
```

**结论：迁移链在 DDL 层面是可逆的，包括 `0056` 分区、`0044/0048/0052/0063/0064/0065` 这些 drop 类。** 特别复核：

| 迁移 | 升级后 | 回退后 | 结论 |
|---|---|---|---|
| `0056` 分区 | 49 分区、`created_at` NOT NULL、PK `(id, created_at)` | 0 分区、`created_at` 可空、PK `(id)` | ✅ 完全可逆 |
| `0044` 图片格式下线 | 数据归一 `image`→`text` | **no-op**（`0044_drop_image_response_format.py:82`，注释论证"改回去会更坏"） | ⚠️ 明示不可逆 |
| `0063/0064/0065`（撤销 0057/0058/0062） | 删表/删列 | 重新建回，定义一致 | ✅ 可逆（但建回的表**当前模型不认识**） |

### 5.3 有数据时的 `downgrade base`：被门禁主动拦下（设计如此）

播种 6 张表（用户/项目/接口/模板/系统域 AI 配置/请求日志，含接口级 `pre_steps` 与日志 `steps_detail`）后执行 `downgrade base`：

```
DOWNGRADE_EXIT=1
Running downgrade 0038 -> 0037 ...
RuntimeError: 0037 downgrade 中断：存在不可恢复数据——1 行接口级前后置步骤配置（整个特性的产出，无处备份）；
1 行请求日志 steps_detail 明细（历史轨迹，无处备份）。downgrade 仅恢复结构，不恢复数据；
请从迁移前备份恢复，不要强行降级。
```

- 门禁位置：`backend/alembic/versions/0037_prestep_poststep.py:155-200`（**任何结构变更之前**先判），`0035_ai_config_flatten.py:370-376` 与 `:513-520` 同款（`NULL api_key_enc` 行会被拦）。
- **失败后库状态干净**：`alembic current` 仍是 `0037`，`apis.pre_steps/post_steps` 两列仍在（门禁在 DDL 之前），没有半截变更。这一点做得对。
- 运维含义：**生产库一旦用起来，`downgrade` 就不可用**，回滚只能靠备份恢复。DEPLOY 文档需要写明这一点（本次审计的部署文档视角另见 `deploy-doc.md`）。

---

## 6. 静态审查

### 6.1 裸 SQL：全部为数据搬运/归一，只有 1 处改结构

| 位置 | 内容 | 是否改结构 |
|---|---|---|
| `0056_request_logs_partition.py:90-152` | 回填 `created_at`、`MODIFY ... NOT NULL`、`ADD PRIMARY KEY (id, created_at)`、`PARTITION BY RANGE` | **是**（唯一一处结构性裸 SQL；有 `_require_mysql()` 门禁，回退逻辑先拆分区再恢复单列主键，顺序正确） |
| `0010_schema_reconcile_audit_untangle.py:40,45,50,55,60` | 加列（`match_body`/`sort_order`×2/`example_name`/`api_name`）—— 走的是 `op.add_column`，非裸 SQL；reconcile 语义是"把历史漂移收敛到模型口径" | 是（走 API，可逆） |
| `0006_m16_user_role_displayname.py:44` | `UPDATE mockplat_users SET is_admin=1 WHERE username='admin'` | 否（数据） |
| `0007_m17_delay_strategy.py:58` | `UPDATE mockplat_api_examples SET delay_strategy='fixed' ...` | 否 |
| `0014_data_bank_integrity.py:30-69` | 去重 + 唯一约束前的清洗 | 否（数据；约束本身走 `create_unique_constraint`） |
| `0022_log_delay_total.py:28-29` | 回填 `delay_ms/total_ms` | 否 |
| `0026_ai_providers_queue.py:75-114` | 预设表数据搬迁 | 否 |
| `0035_ai_config_flatten.py:140-330` | ai_configs 拍平：域值改写 `public`→`system`、预设行搬入、授权两表改名搬运（id 映射防断链） | 否（数据）；结构变更全走 API |
| `0037_prestep_poststep.py:128-153` | 前置步骤上移到 `apis.pre_steps` | 否 |
| `0044_drop_image_response_format.py:56-75` | `image`→`text` 归一，JSON 快照用 `JSON_SET`（不是字符串 REPLACE，正确） | 否 |
| `0045_project_faker_locale.py:39` | 回填 `faker_locale` | 否 |
| `0051_vars_interface_scope.py:243,273` | `scope` 域值改写 + capture_rules JSON 重写 | 否 |

**评价**：结构性变更基本都走 `op.*` API，裸 SQL 只用在"必须原子改数据"的地方，且写库前都有存在性判断（`_columns_of` / `_tables()` / `sa.inspect`），这是好实践。

### 6.2 upgrade/downgrade 对称性

- **缺 `downgrade()`：0 个**（68/68 都有）。
- **往返实测：0 个不对称**（§5.2）。
- 唯一"故意不对称"的是 `0044`（no-op downgrade，注释在 `0044_drop_image_response_format.py:82-110`）。
- 有数据时的对称性由 0035/0037 的门禁代替（宁可拒绝降级也不静默丢数据）—— 这是**有意选择**，但意味着"可逆"只在空库/无相关数据时成立。

### 6.3 sqlite 专有写法：已核查，未发现

- `grep -rn "sqlite" backend/alembic/versions/` 只命中 `0051` 的注释（讲的是"被查询的数据源"是 SQLite，不是迁移目标）。
- `0006`/`0007a` 用了 `op.batch_alter_table`，但 MySQL 下退化为普通 ALTER，实测无异常。
- `0056:37-42`、`0066:16-18` 都有 `_require_mysql()` 门禁，非 MySQL 直接 `RuntimeError`，与"只支持 MySQL"的裁决一致。
- `0066` 标题里的 "SQLite 无端口语义" 指的是**数据源类型**（数据银行连的 SQLite 库），不是迁移方言 —— 不是 sqlite 写法。

### 6.4 分区方案的时间边界（一般）

`0056_request_logs_partition.py:16-17` 自己写明：分区只到 2028-12，超出落 `pmax`，"需要时用 `REORGANIZE PARTITION` 手工加"。全仓库 `grep "ADD PARTITION"` **零命中**（除迁移与文档），即**没有任何滚动维护脚本/CLI**。2029-01 之后：日志全部堆进 `pmax`，分区裁剪失效、单分区无限增长 —— 一个会静默退化的定时炸弹。建议加一个 `app.cli` 子命令（或 0057 之后的迁移）做"预建未来 12 个月分区"。

### 6.5 两条建库路径互斥（严重）

- `alembic upgrade head` 建的库：28 表（含 `alembic_version`），后续可继续 `upgrade`。
- `schema.sql` 建的库：27 表、**无 `alembic_version`**。对它直接跑迁移：

```
ALEMBIC_ON_SQLDB_EXIT=1
Running upgrade  -> 0001, M1 initial schema
pymysql.err.OperationalError: (1050, "Table 'mockplat_users' already exists")
```

即 `schema.sql` 建的库**无法接管进迁移链**（没有 `stamp` 路径、也没有文档说明）。DEPLOY.md:29-32 明确"建表脚本的唯一来源是 `mockapi_schema.sql`、不跑 alembic"，所以生产与开发从第一天起就是**两套结构**（§4 的 61 处属性 / 27 vs 19 索引 / 40 vs 7 外键全部由此而来）。要么给 `schema.sql` 尾部补一条 `alembic_version` 种子 + 文档化的 `stamp 0067`，要么明确"迁移只用于开发、生产 DDL 以脚本为准"并在脚本里补齐迁移的增量（推荐后者 + 一个 CI 比对任务）。

### 6.6 `mockapi_schema.sql` 不可重跑（严重，实测）

文件头声称"可重复执行（先 DROP IF EXISTS）"，但 DROP 列表只有 **26** 张表、CREATE 有 **27** 张，**漏了 `mockplat_project_tokens`**：

```bash
$ docker exec -i mockapi-mysql mysql -uroot -proot audit_ddl_sql < mockapi_schema.sql   # 第二次
SECOND_IMPORT_EXIT=1
ERROR 1050 (42S01) at line 112: Table 'mockplat_project_tokens' already exists
```

更糟的是**失败后留下残库**：DROP 语句已执行、CREATE 只跑到第 4 张表就中断，库里只剩

```
mockplat_users / mockplat_projects / mockplat_project_members / mockplat_project_tokens
```

—— 一次"重跑部署脚本"就会把生产库打成 4 张表的残废状态（数据已随 DROP 丢失）。修复：`mockapi_schema.sql:45-48` 一带的 DROP 列表补 `DROP TABLE IF EXISTS mockplat_project_tokens;`（放在 `mockplat_projects` 之后、`mockplat_project_members` 之前以满足依赖顺序），或改用 `SET FOREIGN_KEY_CHECKS=0` + 统一 DROP 列表。**注意这条同时影响部署安全，属于跨任务的高危项。**

---

## 7. 问题分级

### 阻塞（0 项）

迁移链本身无阻塞项：`upgrade head` 一次成功、68/68 可逆、空库降级干净。

### 严重（4 项）

| # | 问题 | 证据位置 |
|---|---|---|
| S1 | `schema.sql` 重跑炸库并留下 4 张表的残库（DROP 列表漏 `mockplat_project_tokens`） | `mockapi_schema.sql:112`；实测 `ERROR 1050 at line 112` |
| S2 | 生产建库脚本缺 `idx_project_method_path`（mock 路由热路径），并因不建 FK 连带缺 6 个 FK 索引（`projects.owner_id`、`project_members.user_id` 等） | `0003_m2_apis.py:53`；§4.3(c) |
| S3 | `ai_configs.scope` 的 DB 默认值是**废弃域值** `'public'` | `0012_ai_configs_data_market.py:30` vs `mockapi_schema.sql:487` / `models/ai_config.py:42` |
| S4 | 两条建库路径互斥：`schema.sql` 库无法接管迁移（1050），且外键 40 vs 7 导致删除语义不同 | 实测 §6.5；§4.4 |

### 一般（6 项）

| # | 问题 | 证据位置 |
|---|---|---|
| G1 | 2 个陈旧 FK（`projects.default_ai_binding_id/default_datasource_id`），模型已删、迁移未删 | `0032_project_defaults.py:37,51` vs `models/project.py:84-85` |
| G2 | 索引命名两套体系（`ix_apis_*` vs `ix_mockplat_*`），`autogenerate` 反复抖动（15 删 + 13 加） | `0003:50-52`、`0002:35-38`、`0007a:39-40`、`0004:47` |
| G3 | 冗余索引：`users.username` 双唯一、`projects.code` 唯一+非唯一 | `0001_m1_initial.py:36,66` |
| G4 | 60 处 DB 默认值 ORM 未声明 + 12 处可空性反向 → `autogenerate` 不可直接用 | `compare_metadata` 输出 |
| G5 | 分区只到 2028-12，无滚动维护脚本，2029 起静默退化 | `0056:16-17,50-60` |
| G6 | 有数据时 `downgrade` 必然被 0035/0037 门禁拦下，生产回滚只能靠备份 | `0037:155-200`、`0035:370-376,513-520` |

### 记录项（非缺陷）

- `0044` 的 no-op downgrade：明示不可逆，注释论证充分。
- `0063/0064/0065` 撤销 `0057/0058/0062`：迁移链存在"加完再删"的往返，降级后会建回当前模型不认识的表 —— 属历史决策残留，不建议改。
- 列顺序 99 列不同：只影响可读性。

---

## 8. 已核查未发现

- **迁移链完整性**：68 文件 / 68 revision / 断链 0 / 多 head 0 / 重复 revision 0（含 `"0007a"` 字符串 revision 的特殊情况）。
- **缺 `downgrade()`**：0 个。
- **upgrade/downgrade 不对称**：逐迁移往返实测 0 个（含全部 drop 类与分区类）。
- **类型漂移**：`alembic head` vs `schema.sql` 的 `COLUMN_TYPE` 零差异；vs ORM 的 `modify_type` 零差异。
- **分区漂移**：两库 49 个分区逐条一致；`0056` 升级/回退的 `created_at` 可空性与主键列数变化均可逆。
- **sqlite 专有写法**：未发现（`batch_alter_table` 在 MySQL 下等价 ALTER；非 MySQL 有 `_require_mysql()` 显式拒绝）。
- **表/列遗漏**：两库 27 表、292 列，列名集合零缺零多；ORM 27 表与库表名完全对应。
- **外键目标与 `DELETE_RULE` 一致性**：ORM 与迁移库 38 条共有 FK 的目标/删除规则 **0 处不一致**。
- **门禁失败后的库状态**：`0037` 拒绝降级后无半截 DDL（列仍在、版本号仍 0037）。

---

## 9. 清理证据

```bash
$ docker exec mockapi-mysql mysql -uroot -proot -e \
  "DROP DATABASE audit_ddl_mig; DROP DATABASE audit_ddl_sql;"
$ docker exec mockapi-mysql mysql -uroot -proot -N -e \
  "SELECT schema_name FROM information_schema.schemata \
   WHERE schema_name IN ('audit_ddl_mig','audit_ddl_sql');"
（无输出 = 两库已不存在）
```

清理结果与退出码见本报告末尾实测记录。既有库（`mockapi`、`mockapi_test` 及历史审计库）**全程未读未写**。

### 实测记录（2026-10-25，收尾）

```
$ docker exec mockapi-mysql mysql -uroot -proot -N -e \
  "SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'audit_ddl_%';"
audit_ddl_sql
audit_ddl_mig

$ docker exec mockapi-mysql mysql -uroot -proot -e \
  "DROP DATABASE IF EXISTS audit_ddl_mig; DROP DATABASE IF EXISTS audit_ddl_sql;"
DROP_EXIT=0

$ docker exec mockapi-mysql mysql -uroot -proot -N -e \
  "SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'audit_ddl_%';"
（无输出）CHECK_EXIT=0

$ docker exec mockapi-mysql mysql -uroot -proot -N -e \
  "SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name IN ('mockapi','mockapi_test');"
2        ← 既有库完好，未受影响
```

**临时库已全部清理，零残留；既有库（`mockapi`、`mockapi_test`）与历史审计库全程未读未写。**

---

## 附：证据文件（本机 /tmp，非交付物）

| 文件 | 内容 |
|---|---|
| `/tmp/c_up2.log` | `alembic upgrade head` 68 步日志（exit 0） |
| `/tmp/c_diff2.txt` | 两库结构 diff 全文（COLUMNS/STATISTICS/TABLES/PARTITIONS/FK） |
| `/tmp/roundtrip3.log` / `/tmp/rt2.log` | 逐迁移往返测试日志（绝对目标版 68/68 OK） |
| `/tmp/dg_with_data.log` | 有数据时 `downgrade base` 被 0037 门禁拦下的完整栈 |
| `/tmp/sym.txt` | upgrade/downgrade 静态对称性扫描（含裸 SQL 行号） |
| `/tmp/audit_export.sh`、`/tmp/audit_diff.py`、`/tmp/audit_rt2.py`、`/tmp/audit_sym.py`、`/tmp/seed_data.py` | 本次审计脚本（可重跑） |
