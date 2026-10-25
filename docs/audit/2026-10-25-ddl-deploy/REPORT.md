# DDL 与部署文档审计报告（汇总）

- **审计日期**：2026-10-25
- **审计对象**：`mockapi_schema.sql`（691 行 / 27 表）、`backend/alembic/versions/`（68 个迁移，head `0067`）、`backend/app/models/*.py`（27 表 292 列）、`DEPLOY.md`（404 行）
- **方法**：**运行时比对**，不是文本比对。两个全新临时库分别用 `alembic upgrade head` 与 `mysql < mockapi_schema.sql` 建出，从 `information_schema` 导出现实结构逐项 diff，再与 ORM metadata 比对；部署文档逐条对照代码/脚本。所有试跑仅发生在临时库（`audit_ddl_*` / `lead_ddl_*`），已 DROP 复核无残留，`mockapi`、`mockapi_test` 全程未触碰。
- **分报告**：[schema-vs-model.md](schema-vs-model.md)（DDL↔模型）、[migration-vs-model.md](migration-vs-model.md)（迁移链↔DDL↔模型）、[deploy-doc.md](deploy-doc.md)（部署文档↔代码）

---

## 一、总体结论

**结构骨架是对的，坏在"两套建库事实"和"文档承诺与代码相反"。**

| 比对 | 表 | 列名/类型 | 列属性 | 索引 | 外键 | 分区 | 结论 |
|---|---|---|---|---|---|---|---|
| alembic head ↔ schema.sql | 27=27 | 292=292，类型 **0** 差异 | **61 处** | 27 vs 19 | **40 vs 7** | 一致（49 个） | ❌ 不等价 |
| alembic head ↔ ORM | 27=27 | 类型 0 差异 | **104 项** | 15 删 + 13 加 | 38 vs 40（2 个陈旧） | ORM 无法表达 | ❌ 不等价 |
| schema.sql ↔ ORM | 27=27 | 292=292，类型 **0** 差异 | 74 默认值 + 12 可空 | 命名体系不同 | 38 vs 7（缺 31） | 一致 | ❌ 不等价 |

**好消息**（都已实测，不是推断）：
- 迁移链**健康**：空库 `upgrade head` 一次成功（68 步，0 error），单 head 无断链；逐迁移 `upgrade→downgrade→upgrade` 往返 **68/68 结构完全还原**。
- 列级骨架**零漂移**：表集合、列集合、列类型（归一化后 292/292）、主键（含 `request_logs` 复合主键）、ENGINE、49 个分区，两侧完全一致。
- 11 个历史回归点（`session_version`、`max_tokens`、MEDIUMTEXT、`upstream_snapshots`、`upstream_refs`、`cors_origins`、分区、`ai_usage`、`comments`、`port` 可空、`response_body_raw`）**全部通过**——上次审计修过的地方没有退化。

**坏消息**：文档承诺的两种"受支持场景"（无 REFERENCES 权限的共享库账号、重复执行脚本）**都会当场炸**，且全新部署后**无法接管 alembic 升级链**。

---

## 二、阻塞级（照文档操作直接失败 / 丢数据）

### P0-1 `mockapi_schema.sql` 重跑会炸库并**丢 admin 账号**（已独立复现）

- 证据：DROP 清单 `mockapi_schema.sql:21-48` 共 26 条，**漏 `mockplat_project_tokens`**，而建表在 `:112`；文件头 `:8` 承诺"可重复执行（先 DROP IF EXISTS）"。
- 复现（我本人在 `lead_ddl_twice` 库跑两遍）：
  ```
  第一遍：tables=27, users=1
  第二遍：ERROR 1050 (42S01) at line 112: Table 'mockplat_project_tokens' already exists
          tables=4, users=0        ← admin 种子行(:690) 永远执行不到
  ```
- 后果三重：① `users`/`projects`/`project_members` 在断点**之前**已被 DROP，数据静默丢失且无回滚；② 重部署后 **admin 账号消失，登录不了**；③ 残库只剩 4 张表。
- 修复：DROP 清单补一行 `DROP TABLE IF EXISTS mockplat_project_tokens;`

### P0-2 `mockapi_schema.sql` 违反自身"零外键"承诺，无 REFERENCES 权限账号**建库中断**

- 承诺：`mockapi_schema.sql:4`「为兼容无 REFERENCES 权限的共享库账号，本脚本不创建外键约束」
- 实际：`:527-530`（`mockplat_comments` 4 条）、`:550-552`（`mockplat_ai_usage` 3 条），共 **7 条 FOREIGN KEY**。我在实建库用 `information_schema.KEY_COLUMN_USAGE` 确认这 7 条真实存在。
- 实测（子审计员用无 REFERENCES 权限账号）：`ERROR 1142 (42000) at line 517: REFERENCES command denied`，**只建出 16/27 张表**，无回滚。
- 影响面：`DEPLOY.md:19,27` 正是拿"不需要 REFERENCES 权限"作为卖点推荐共享库部署 → 照做得到残缺库，应用访问 `comments`/`ai_usage`/各 grants 表全是 500。
- 修复：二选一——(a) 删这 7 条 FK，回到"零外键 + 应用层级联"（与其余 20 张表、与 `:4` 承诺一致）；(b) 保留 FK 并同步改 `:4` 与 `DEPLOY.md`，明确要求 REFERENCES 权限。**注意这牵涉 P1-1 的设计选择，需先定方向。**

### P0-3 全新部署后**无法用 alembic 升级**（无版本戳，已独立复现）

- 证据：`mockapi_schema.sql` 全文无 `alembic_version` 写入；实建库中该表不存在。
- 复现：在 `schema.sql` 建的库上跑 `alembic upgrade head` →
  ```
  pymysql.err.OperationalError: (1050, "Table 'mockplat_users' already exists")
  EXIT=1
  ```
- 影响：`DEPLOY.md` 是唯一推荐部署路径（用 schema.sql 建库），所以**每一个按文档部署的实例都没有版本戳**。第一次需要升级 schema 时，`alembic upgrade head` 会从 `0001` 重放并立刻 1050，运维被卡死，只能手工 `alembic stamp 0067`（文档没写）。
- 修复：`mockapi_schema.sql` 末尾补 `CREATE TABLE alembic_version ...; INSERT INTO alembic_version VALUES ('0067');`（每次改 DDL 同步改版本号），并在 `DEPLOY.md` 补"存量升级"章节。

### P0-4 `DEPLOY.md` TLS 自签名示例漏挂 db_url 文件 → **容器起不来**

- 证据：`DEPLOY.md:180-187` 传了 `-e MOCKAPI_DB_URL_FILE=/app/secrets/db_url` 却**没有 `-v` 挂载**；`backend/docker-entrypoint.sh:5-12`：文件不存在且 `MOCKAPI_DB_URL` 为空 → `ERROR: provide MOCKAPI_DB_URL or MOCKAPI_DB_URL_FILE` → `exit 1`。
- 修复：该示例补 `-v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro`（与前文在线部署示例对齐）。

### P0-5 `DEPLOY.md:74-76` "secrets 文件可安全删除 / restart 不需要"是**错的**

- `docker-entrypoint.sh:5-8` 每次启动都重新读该文件；`MOCKAPI_DB_URL` 只是 entrypoint 自己 `export` 的进程内变量，`docker restart`/`docker exec` 不继承。
- 实测：删文件后 `docker restart` → `exit=1`。
- 修复：删掉该句，改成"该文件必须在容器生命周期内一直存在；`docker rm` 重建同样需要它"。

---

## 三、严重级（部署"成功"但功能缺失 / 静默错数据 / 性能坑）

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| P1-1 | **两条建库路径删除语义不同**：alembic 建出 40 条 FK（DB 级联），schema.sql 只有 7 条（靠应用层 `cascade.py`） | 迁移侧 40 / 脚本 7 / 模型 38 | 同一份代码在两条部署路径下删除行为不一致；用 schema.sql 的实例多出 31 个"孤儿行"风险 |
| P1-2 | **`schema.sql` 缺 `idx_project_method_path`**（mock 路由热路径），且因不建 FK 连带缺 6 个 FK 支撑索引 | `0003_m2_apis.py:53` 有，`mockapi_schema.sql` 无 | 生产 mock 匹配与大表 JOIN 退化为全表扫描 |
| P1-3 | **部署验证假绿灯**：`curl /api/v1/health` 只 liveness，缺表也返 200；`/api/v1/health/ready` 全文未提 | `DEPLOY.md:103,166`；`app/routers/health.py:98`(liveness) / `:114`(ready)；`main.py:493` 挂 `prefix="/api/v1"` | 建表失败/DB 不可用被当"部署成功"，故障延后到用户登录 500 |
| P1-4 | 容器内 `python -m app.cli init-admin` **必失败** | `DEPLOY.md:54`；容器内无 `.env`，`jwt_secret` 由 entrypoint export 到主进程，`docker exec` 不继承 → `ValidationError: jwt_secret Field required` | 文档给的"改管理员"逃生通道不可用 |
| P1-5 | 离线部署文件名写错：`mockapi-platform-amd64.tar.gz.bak` | `DEPLOY.md:146,150` vs `pack-for-offline.sh:10` 产出 `mockapi-platform-${ARCH}.tar.gz` | `scp`/`docker load` 照抄必失败 |
| P1-6 | **缺"存量升级"章节**，三份文档三种口径 | `DEPLOY.md` 零处提及 alembic/stamp；`backend/README.md:21`、`README.md:147` 用 alembic | 与 P0-3 叠加，升级路径完全断裂 |
| P1-7 | `system_settings` 是唯一无 `ENGINE/CHARSET/COLLATE` 的表 | `mockapi_schema.sql:618-624`（26 次 ENGINE vs 27 张表） | 在默认 collation 库下漂成 `utf8mb4_0900_ai_ci`，与其余 26 表 JOIN 有 1267 风险 |
| P1-8 | 模型未声明 `request_logs` 的 3 个索引 | `mockapi_schema.sql:235,237,238`；`models/request_log.py` 无 `__table_args__` | 下次 autogenerate 会把最大表的覆盖索引 DROP 掉 |
| P1-9 | 缺 SSRF 放行开关文档 | `config.py:99-114`（`MOCKAPI_HTTP_ALLOW_PRIVATE` / `_ALLOWLIST`、`MOCKAPI_DB_ALLOW_PRIVATE` / `_ALLOWLIST`）未在 `DEPLOY.md` 出现 | 内网数据源/回调默认全拦，部署后功能"莫名其妙不可用"且无指引 |
| P1-10 | 缺 `/metrics` 与 `MOCKAPI_METRICS_TOKEN` 文档 | `routers/metrics.py:35-38` fail-closed 返 404 | 监控接入无从下手 |

---

## 四、一般级（漂移 / 过时描述，按类合并）

**DDL 侧**
- `ai_configs.scope` 的 **DB 默认值是废弃域值 `'public'`**（`0012_ai_configs_data_market.py:30`），而 `schema.sql:487` 与模型 `ai_config.py:42` 都是 `'project'`，且**无后续迁移修正**。当前域只认 `system`/`project` → 裸 INSERT 会写脏值。实际影响有限（应用总显式写 scope），故列一般。
- 60~74 处 DB 默认值 ORM 未声明（方向单一：DDL 有 `DEFAULT`、模型只有 Python `default=`），另有 12~25 处可空性漂移，集中在 `created_at`/`updated_at`/`joined_at`。**已单独确认最危险的 `request_logs.created_at` 两侧一致（NOT NULL）**，0056 的防线没退回去。
- 索引命名两套体系（`ix_apis_*` vs `ix_mockplat_*`）、3 处唯一约束仅改名、2 个陈旧 FK（`0032:37,51` 建、`models/project.py:84-85` 已删、无迁移删除）、`users.username` 双唯一索引。
- `request_logs` 分区只排到 `p202812`（`< 2029-01-01`），之后全部落 `pmax MAXVALUE`；**不会插入失败**，但分区裁剪收益归零，且全仓库无滚动维护脚本。

**部署文档侧**
- `README.md:101` 称迁移"至 0016"，实际 `0067`；`README.md` 容器名 `mockapi` 与 `DEPLOY.md` 的 `mockapi-app` 不一致。
- `AGENTS.md` 端口表"Docker app 8080"**过时**：`Dockerfile:64 EXPOSE 80`、`:71 --port 80`、entrypoint `${MOCKAPI_PORT:-80}`，全仓库 grep 8080 零命中。`DEPLOY.md` 的 `-p 80:80` 是对的，**要改的是 AGENTS.md**。
- `DEPLOY.md` 说"24 张表"实为 27；"首行 SET NAMES"实为第 19 行；`MOCKAPI_TLS_CERT/KEY` 文档默认值与 `config.py:123-124` 的空串不符（`/app/data/tls.*` 是 entrypoint 兜底）；`MOCKAPI_TLS_HOST`/`CONFIRM_SECRET_FILE`/`PORT` 非 Settings 字段未标注；"`/mock/*` 不加安全头"错误（`main.py:85-101` 实际注入 4 个防执行头）；多副本 fail-fast 描述与代码不符（只在 `--workers>1` 且无 `CONFIRM_SECRET` 时抛错）。

---

## 五、建议修复顺序（按提交批次）

1. **批次 A：schema.sql 可用性**（改 3 处，风险最低，收益最大）
   - DROP 清单补 `mockplat_project_tokens` → 消除 P0-1
   - 末尾补 `alembic_version` 建表 + 写入 `0067` → 消除 P0-3
   - 补 `idx_project_method_path` 与 `system_settings` 表选项 → 消除 P1-2 / P1-7
2. **批次 B：外键方向定调**（需你拍板）
   - 方案一（推荐，与 `:4` 承诺一致）：删 schema.sql 那 7 条 FK，长期补齐"应用层级联 + 零外键"口径，同时补回 6 个 FK 支撑索引
   - 方案二：保留并补齐到 40 条 FK，改 `:4`、`DEPLOY.md:19,27`，明确要求 REFERENCES 权限
3. **批次 C：部署文档纠错**（纯文档，无风险）
   - P0-4 补 `-v`、P0-5 删错误句、P1-5 改文件名、P1-3 改 `curl -f /api/v1/health/ready`、P1-6 新增"存量升级"章节、P1-9/P1-10 补变量、P1-4 修正 init-admin 用法（或改成 `docker exec -e MOCKAPI_JWT_SECRET=...`）
   - 顺手修 `README.md` 的"至 0016"与容器名、`AGENTS.md` 的 8080→80
4. **批次 D：模型补声明**（P1-8 + 60 处默认值），让 `alembic autogenerate` 变成可用工具，而不是每次都要人工过滤噪声
5. **批次 E：`0012` scope 默认值**用新迁移改 `server_default='project'`（存量库才需要，全新库靠批次 A）

---

## 六、局限与未覆盖

- **MySQL 5.7 实机未验**：DDL 语法无 8.0 专有特性，但 `:682-687`（`project_tokens.token VARCHAR(200)` 上的唯一键，索引前缀共 800 字节）在 5.7 上依赖 `innodb_large_prefix`（默认开启），未在 5.7 实例实测。
- **arm64 跨架构打包未验**：只核对了 `pack-for-offline.sh` 的参数与产物名，未真跑 `docker build --platform linux/arm64`。
- **未做真容器启动验证**：`docker exec` 环境继承问题用等价环境复现（`ValidationError`），未起真容器（避免与 5173/8000 开发环境争用）。
- **未评估业务层正确性**：本次只看 DDL/迁移/文档一致性，未审 `cascade.py` 的级联实现是否与 FK 语义等价（P1-1 的深水区）。

---

## 七、修复记录（2026-10-25 当晚落地，批次 A / B / C）

> 批次 D（模型补声明）、批次 E（`0012` scope 默认值）**本次未做**，仍在"未修项"清单里。

### 批次 A：`mockapi_schema.sql` 可用性（691 → 740 行）

| 改动 | 消除 |
|---|---|
| DROP 清单补 `DROP TABLE IF EXISTS mockplat_project_tokens;` | P0-1（重跑 1050 中断、admin 种子行丢失） |
| 文件尾建 `alembic_version` 并写 `0067`（`DELETE ... WHERE version_num REGEXP '^[0-9]{4}a?$'` 再 INSERT） | P0-3（新库无法被 alembic 接管，`upgrade` 报 1050） |
| `mockplat_apis` 补 `KEY idx_project_method_path (project_id, method, path)` | P1-2（mock 热路径全表扫描） |
| `mockplat_system_settings` 补 `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci` | P1-7（唯一漏表选项，跨表 JOIN 有 1267 风险） |
| 补 8 个索引：`projects.owner_id` / `default_ai_binding_id` / `default_datasource_id`、`project_members.user_id`、`audit_logs.user_id`、`example_versions.created_by`、`ai_config_user_grants.granted_by` | P1-2（FK 支撑索引缺口） |
| 文件头补「重建语义 ≠ 幂等升级」「版本戳写进默认 `alembic_version`，同库有别的 alembic 应用勿共库」「与 alembic head 的已知结构差异（14 列 NOT NULL 更严 / audit_logs.created_at 反向 / 外键 0 vs 40 / 索引名两套）」 | 文档口径（challenger 第 ⑧ 条） |

**批次 B 决策（外键方向）= 删掉那 7 条 FK，维持"生产库零外键 + 应用层级联"**。理由：`:4` 与 `DEPLOY.md:19,27` 的"不需要 REFERENCES 权限"是真实部署场景（共享库账号实测无该权限时，改前只能建出 16/27 张表）；反向补齐 40 条 FK 会推翻该场景。

**但 challenger 实测证明：只删 FK 会丢应用层语义**（`cascade.py` 里 Comment / AIUsage 零处理），因此同批补齐应用层，共 7 条关系（4 条 CASCADE + 3 条 SET NULL）：

- `app/services/cascade.py` 新增 `purge_comments_for_apis()` / `purge_comments_for_examples()`；`cascade_delete_apis` 在 `delete(ApiExample)` **之前**调用前者；`cascade_delete_projects` 补 `delete(Comment)` / `delete(AIUsage)`。
- 10 个接线点：`apis.py`、`tree.py`×2、`directories.py`、`port.py`、`examples.py`×2、`users.py`×2（`update(...).values(user_id=None)`）、`ai_assist.py`（`ai_usage.ai_config_id` 置空）。
- `comments.py` 孤儿评论不再 500：`scalar_one_or_none()`，项目缺失时只允许 admin 删（普通用户 404，与原"非成员与不存在统一 404"同口径）。

### 批次 C：部署文档（`DEPLOY.md` +283/−33、`README.md`、`AGENTS.md`）

P0-4 补 `-v` 挂载、P0-5 删"secrets 可安全删除"、P1-3 改 `curl -f /api/v1/health/ready` 并说明 liveness 与 ready 的区别、P1-4 init-admin 补 `MOCKAPI_JWT_SECRET`、P1-5 离线包名去 `.bak`、P1-6 新增「## 存量升级」（三分法分流 + `stamp 0067` + 备份 + 共库警告）、P1-9 新增「内网访问放行」、P1-10 新增「监控指标」、P2 的 24→27 张表 / SET NAMES 位置 / TLS 默认值 / `/mock/*` 安全头 / 多副本 fail-fast 全部按代码改写。新增「## 用 `mockapi_schema.sql` 建库（首次 / 空库重建）」明确"重跑 = 清库、退出码 0、无任何报错"。

### 证据（全部实测）

| 项 | 结果 |
|---|---|
| 新脚本建库 | 28 表（27 业务 + `alembic_version`）、102 索引项、`FOREIGN KEY` 计数 0 |
| 重跑幂等 | 连跑三次 exit 0、28 表、admin=1、`display_name` hex 无双重编码、`alembic_version=0067` |
| 残缺库自愈 | 2 表 + 脏数据 → 全脚本 exit 0 → 28 表、admin=1 |
| 无 REFERENCES 权限账号 | 建库 exit 0、28 表（改前 16/27 表 + `ERROR 1142`） |
| 接管 alembic | schema.sql 库上 `alembic upgrade head` exit 0、`current = 0067 (head)`（改前 1050） |
| 结构回归 | 与 alembic head 列级差异 35 → 34 行（唯一变化是 `alembic_version` 列被匹配上）；27 表 ENGINE+COLLATE 全一致 |
| 索引功能缺口 | 对比 alembic head 仅剩 `mockplat_projects(code)` 一条（alembic 有非唯一索引，schema.sql 只有唯一键，冗余不复刻） |
| ORM 冒烟 | 27 表全表 count 查询 0 失败 |
| 热路径 | `EXPLAIN` 命中 `idx_project_method_path`，`type=ref` |
| 新增护栏 | `tests/test_schema_sql_guards.py` 5 passed（含 `alembic_version` 写入必须 scoped）；变异探针 17/17 符合预期 |
| 级联测试 | `tests/test_comment_cascade.py` 12 passed（在 `mockapi_comment_nofk` 上先 DROP 7 条 FK，确保不靠 DB 兜底）；5 个变异全部如期失败 |
| 迁移链 | `tests/test_migrations.py` 27 passed |

### 二轮 challenger 复核（只读，工作区零改动）结论：可提交，无阻塞

二轮由独立 teammate `final-challenger` 对最终 diff 做对抗审计，实测确认：7 个 `delete(ApiExample)` 站点全部在删除前调了 purge 且顺序正确；无部分提交（每个入口单次 commit，异常 close 即回滚）；权限无实质泄露（孤儿 / 不存在 / 非成员统一 404 同文案）；`usage_summary` 不读 `user_id`，置空不炸；测试**不是假绿**（fixture 先断言 7 条 FK 存在再 DROP；M3/M5 变异分别 `1 failed` / `2 failed`）；无 REFERENCES 权限账号 61/61 语句成功、27 表 0 FK；7 个删 FK 的列 `EXPLAIN` 全走 `ix_mockplat_*` range；边界（空列表 / 1000 个 id / 重复调用）全部 no-op 或幂等。

它同时挑出 1 严重 + 2 一般，已在同批修掉：

- **S1（严重，真语义回归）**：`app/routers/ai_providers.py:256` 删**系统级** AIConfig 时漏了 `ai_usage.ai_config_id` 置空（解析顺序会回落到 system 配置，`ai_assist.py` 会把它写进用量行）。已在 `delete(p)` 前补 `update(AIUsage)...values(ai_config_id=None)`，并新增用例 `test_delete_system_provider_route_nulls_usage_config`；变异（去掉那 5 行）→ `1 failed, 12 passed`，恢复后 `13 passed`。
- **G2（一般）**：`DELETE ... WHERE version_num REGEXP '^[0-9]{4}a?$'` 实测会清掉**别的应用**的 4 位数字戳（`0042`/`0099` 被删，`abc123` 留下）。`DEPLOY.md` 原写"不会抹掉对方的行"是过度承诺，已改为"只认形态不认应用，对方同为 4 位数字照样被清，共库没有任何技术兜底"。
- **G3（一般）**：`mockapi_schema.sql` 文件头"已知差异"补全：`ai_configs.scope` 默认值 `project` vs `public`、`project_tokens.scopes` 无默认 vs `read`、10 处 `updated_at` 带 `ON UPDATE CURRENT_TIMESTAMP`（列明 10 张表）、索引**存在性**差异（脚本独有 `api_examples(sort_order)`、`datasource_user_grants(preset_id)`；alembic 独有 `projects(code)` 非唯一索引；`idx_project_method_path` 是唯一不带 `ix_mockplat_` 前缀的索引）。

同时按它的提示收紧两处措辞：`DEPLOY.md` 的"40 条外键"限定为"**全新** alembic 建出来的库"（仓库现成开发库 `mockapi` 停在 `0066`、只有 38 条），"冷门表未必"改为点名未覆盖里的热表（`ai_configs.project_id`、`example_versions.example_id`）。

**未纳入本批的既有问题（记录在案）**：`create_comment` 不锁父行（并发删接口时评论可能落在 purge 之后 → 零外键库成孤儿）；`record_usage` 用独立 `SessionLocal` 旁路提交，删项目后仍可能写入悬空 `project_id`。

### 仍未修（留档）

- **批次 D**：模型未声明 `request_logs` 的 3 个索引（`schema.sql` 有、模型无 → `autogenerate` 会 DROP 覆盖索引）；60~74 处 DB 默认值 ORM 未声明。
- **批次 E**：`0012_ai_configs_data_market.py:30` 的 `server_default="public"` 是废弃域值。
- 40 条 FK 里**另外 33 条**的 DB 级语义应用层仍未覆盖（本次只覆盖被删的 7 条，二轮又补上系统级 provider 这个入口，合计 8 个入口全覆盖）。
- `0039_grant_indexes.py:14` 的 `mockapi_schema.sql:377` 行号注释已失效（未改迁移文件）。
- `request_logs` 分区只到 `p202812`，无滚动维护脚本。
- MySQL 5.7 / arm64 / 真容器启动仍未实测（同第六节）。
