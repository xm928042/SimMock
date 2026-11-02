-- ============================================================
-- 易摹 SimMock 建表脚本（MySQL 5.7.8+ / 8.0）
-- 表名统一 mockplat_ 前缀，避免与同一数据库内其它应用冲突。
-- 为兼容无 REFERENCES 权限的共享库账号，本脚本不创建外键约束；
-- 删除项目 / 删除用户的级联清理由应用层保证（见 app/services/cascade.py）。
-- 注意：AI 配置拍平（0035）后无预设表，系统/项目配置同表
-- （mockplat_ai_configs，scope=system/project），授权即用无影子行。
-- 用法：连接到目标库（如 pwms_dev）后整段执行。
--
-- ⚠️ 本脚本是【重建】语义，**不是幂等升级**：开头即 DROP 全部 mockplat_* 表，
--    已有业务数据会全部丢失，且退出码 0、无任何报错（事后日志也看不出来）。
--    只用于「首次建库」或「空库重建」；存量库升级一律走 alembic（见 DEPLOY.md
--    的「存量升级」一节），禁止对生产存量库执行本脚本。
--
-- ⚠️ 版本戳写进 alembic 的**默认表** alembic_version。本脚本只清掉 4 位数字形式
--    的版本戳（0001…0069、0007a），不动其它行；但若同库还有别的应用也用 alembic
--    默认 version_table，多个版本戳会让 alembic 报「多 head」——这种库请勿共库。
--
-- 建完即写入 alembic_version 版本戳（当前 0072），因此本脚本建的库可直接用
-- `alembic upgrade head` 接管后续升级（否则 upgrade 会从 0001 重放并报 1050）。
-- 初始管理员：admin / admin123（登录后请立即修改密码）
--
-- 与 alembic head（0072）的**已知**结构差异（不影响建库，但别把它当逐字节等价）：
--   * 外键：本脚本 0 条；alembic 建的开发库有 46 条（见 DEPLOY.md 两条建库路径说明）。
--   * 索引：除命名外还有**存在性**差异 —— 本脚本独有 api_examples(sort_order)、
--     datasource_user_grants(preset_id)；alembic 独有 projects(code) 非唯一索引。
--     另：idx_project_method_path 沿用迁移里的名字，是本脚本里唯一不带 ix_mockplat_ 前缀的索引。
--   列级属性（默认值、可空性、ON UPDATE CURRENT_TIMESTAMP）已由 0068 迁移对齐，
--   两条建库路径的列定义一致 —— 上面这两条是仅剩的差异。
-- ============================================================
-- ⚠️ 必须留在文件最前面：本文件含中文注释与中文数据（初始管理员的 display_name
--    '管理员'）。若不先 SET NAMES utf8mb4，连接字符集用的是客户端默认值，
--    这些中文会被**静默**按该字符集解释并双重编码 —— 不报错，只是存进去是乱码。
--    实测（2026-10-14）：默认字符集加载 → display_name 存成 C3A7C2AEC2A1…；
--    加了本行后同一个命令（`mysql -u… 库 < mockapi_schema.sql`）→ E7AEA1E79086E59198
--    （正确的「管理员」），列注释同步修正。
--    注意：表尾的 DEFAULT CHARSET=utf8mb4 只管**表**的字符集，管不了**连接**的，
--    所以它救不了这个问题。
SET NAMES utf8mb4;

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS mockplat_confirm_token_uses;
DROP TABLE IF EXISTS mockplat_ai_messages;
DROP TABLE IF EXISTS mockplat_ai_conversations;
DROP TABLE IF EXISTS mockplat_system_settings;
DROP TABLE IF EXISTS mockplat_ai_config_grants;
DROP TABLE IF EXISTS mockplat_ai_config_user_grants;
DROP TABLE IF EXISTS mockplat_datasource_preset_grants;
DROP TABLE IF EXISTS mockplat_datasource_user_grants;
DROP TABLE IF EXISTS mockplat_datasource_presets;
DROP TABLE IF EXISTS mockplat_comments;
DROP TABLE IF EXISTS mockplat_ai_usage;
DROP TABLE IF EXISTS mockplat_ai_configs;
DROP TABLE IF EXISTS mockplat_example_versions;
DROP TABLE IF EXISTS mockplat_assets;
DROP TABLE IF EXISTS mockplat_bank_variables;
DROP TABLE IF EXISTS mockplat_bank_operations;
DROP TABLE IF EXISTS mockplat_data_sources;
DROP TABLE IF EXISTS mockplat_audit_logs;
DROP TABLE IF EXISTS mockplat_upstream_snapshots;
DROP TABLE IF EXISTS mockplat_request_logs;
DROP TABLE IF EXISTS mockplat_api_examples;
DROP TABLE IF EXISTS mockplat_apis;
DROP TABLE IF EXISTS mockplat_directories;
DROP TABLE IF EXISTS mockplat_project_tokens;
DROP TABLE IF EXISTS mockplat_project_members;
DROP TABLE IF EXISTS mockplat_projects;
DROP TABLE IF EXISTS mockplat_users;
SET FOREIGN_KEY_CHECKS = 1;

CREATE TABLE mockplat_users (
  id INT NOT NULL AUTO_INCREMENT,
  username VARCHAR(50) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  display_name VARCHAR(100) NULL,
  is_admin TINYINT(1) NOT NULL DEFAULT 0,
  is_disabled TINYINT(1) NOT NULL DEFAULT 0,
  must_change_password TINYINT(1) NOT NULL DEFAULT 0,
  -- 单点登录会话版本（迁移 0050）。JWT 带 sv 声明，鉴权时与本列比对，不等即失效。
  -- ⚠️ 本列曾漏在本脚本里（2026-10-14 实测）：照 DEPLOY.md 全新部署会得到没有本列的
  --    users 表，而 `select(User)` 会带上所有映射列 → `1054 Unknown column
  --    'mockplat_users.session_version'` → **登录必崩**。DEPLOY.md 的部署路径**只跑本
  --    脚本、不跑 alembic**，所以缺列不会被补上。改本脚本时请与 `app/models/*.py`
  --    逐列对齐（AGENTS.md 的硬要求）。
  session_version INT NOT NULL DEFAULT 0,
  -- 0069：个人 AI 助手默认配置（纯指针，刻意不建 FK：users→ai_configs→projects→users 会成环）
  default_ai_config_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_users_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_projects (
  id INT NOT NULL AUTO_INCREMENT,
  code VARCHAR(50) NOT NULL,
  name VARCHAR(100) NOT NULL,
  description TEXT NULL,
  base_path VARCHAR(100) NOT NULL DEFAULT '/',
  global_headers JSON NULL,
  -- 0055：项目级 CORS 来源（list[str] | NULL；仅 /mock/*，不支持 *）
  cors_origins JSON NULL,
  owner_id INT NOT NULL,
  is_public TINYINT(1) NOT NULL DEFAULT 0,
  is_disabled TINYINT(1) NOT NULL DEFAULT 0,
  log_retention_days INT NULL,
  -- 0045：假数据语言。决定 ${faker.*} 用什么语言生成姓名/地址等。
  -- 合法值取自 Faker 的可用 locale（app/template/faker_locales.py），
  -- 刻意不加 CHECK/ENUM 约束：上游 Faker 升降级会改变可用集合，
  -- 硬约束会让「上游删了 locale」变成「想改都得先改约束」。
  faker_locale VARCHAR(10) NOT NULL DEFAULT 'zh_CN',
  -- 授权模型 0032：项目默认源（助手切换器默认位；无 FK，接口层保证完整性）
  default_ai_binding_id INT NULL,
  default_datasource_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  -- 0059：未命中透传 / 录制
  fallback_upstream JSON NULL,
  record_misses TINYINT(1) NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_projects_code (code),
  -- FK 支撑索引（alembic 建库时由 FK 自动生成，本脚本无 FK 故显式声明）
  KEY ix_mockplat_projects_owner_id (owner_id),
  KEY ix_mockplat_projects_default_ai_binding_id (default_ai_binding_id),
  KEY ix_mockplat_projects_default_datasource_id (default_datasource_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_project_members (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  role VARCHAR(20) NOT NULL DEFAULT 'member',
  joined_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_project_user (project_id, user_id),
  KEY ix_mockplat_project_members_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 项目 API 令牌（CI 服务账号；token_hash 唯一，明文只显示一次）
CREATE TABLE mockplat_project_tokens (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  token_hash VARCHAR(64) NOT NULL,
  scopes VARCHAR(16) NOT NULL DEFAULT 'read',
  expires_at DATETIME NULL,
  revoked TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY ix_mockplat_project_tokens_token_hash (token_hash),
  KEY ix_mockplat_project_tokens_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_directories (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  parent_id INT NOT NULL DEFAULT 0,
  sort_order INT NOT NULL DEFAULT 0,
  name VARCHAR(100) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_directories_project_id (project_id),
  KEY ix_mockplat_directories_parent_id (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_apis (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  directory_id INT NOT NULL DEFAULT 0,
  method VARCHAR(10) NOT NULL,
  path VARCHAR(255) NOT NULL,
  match_type VARCHAR(20) NOT NULL DEFAULT 'exact',
  priority INT NOT NULL DEFAULT 0,
  sort_order INT NOT NULL DEFAULT 0,
  name VARCHAR(100) NULL,
  description MEDIUMTEXT NULL,
  -- 前后置上移 Api（0037）：上限 10 由应用层保证；NULL=未配置
  pre_steps JSON NULL,
  post_steps JSON NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_apis_project_id (project_id),
  KEY ix_mockplat_apis_directory_id (directory_id),
  -- mock 路由匹配热路径（0003_m2_apis.py:53 建，本脚本此前漏抄）
  KEY idx_project_method_path (project_id, method, path)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_api_examples (
  id INT NOT NULL AUTO_INCREMENT,
  api_id INT NOT NULL,
  name VARCHAR(100) NOT NULL DEFAULT '默认响应',
  match_headers JSON NULL,
  match_query JSON NULL,
  match_body JSON NULL,
  match_mode VARCHAR(8) NOT NULL DEFAULT 'all',
  match_path_params JSON NULL,
  status_code INT NOT NULL DEFAULT 200,
  response_headers JSON NULL,
  response_body MEDIUMTEXT NULL,
  response_format VARCHAR(16) NULL,
  -- 资源引用：body 里静态 asset:<id> 的 id 列表，服务端维护的派生列
  -- （存在理由：避免在 MEDIUMTEXT 上 LIKE 反查；不进版本快照）
  asset_refs JSON NULL,
  response_delay INT NOT NULL DEFAULT 0,
  delay_strategy VARCHAR(20) NOT NULL DEFAULT 'none',
  delay_min INT NULL,
  delay_max INT NULL,
  is_default TINYINT(1) NOT NULL DEFAULT 0,
  sort_order INT NOT NULL DEFAULT 0,
  pre_steps JSON NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- 0046：模板级资源展示方式，覆盖资源库那一行的 delivery。三态：
  -- NULL=继承资源库（默认）、inline=本模板预览、attachment=本模板强制下载。
  -- NULL 与 inline 不能合并（要能区分「用户没管过」与「用户明确要预览」）。
  -- 排在表末尾与 ADD COLUMN 的追加语义一致；且它**不能**让非位图绕开
  -- 强制下载那条 XSS 防线（mock 端点仍是免认证公开的）。
  asset_delivery VARCHAR(10) NULL,
  upstream_refs JSON NULL,
  is_recorded TINYINT(1) NOT NULL DEFAULT 0,
  -- 0072：最新版本号（ETag / If-Match 的唯一真源）。与 example 行同锁前进，
  -- 只前进不回退；空版本集也不取版本索引的 gap 锁（并发首版死锁）。
  latest_version_no INT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  KEY ix_mockplat_api_examples_api_id (api_id),
  KEY ix_mockplat_api_examples_sort_order (sort_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_request_logs (
  id BIGINT NOT NULL AUTO_INCREMENT,
  project_id INT NULL,
  api_id INT NULL,
  example_id INT NULL,
  example_name VARCHAR(100) NULL,
  api_name VARCHAR(200) NULL,
  request_method VARCHAR(10) NULL,
  request_path VARCHAR(255) NULL,
  request_headers JSON NULL,
  request_query JSON NULL,
  -- ⚠️ 必须是 MEDIUMTEXT，不是 TEXT：TEXT 上限 64KB，大响应体会写入失败，
  --    而且旧代码会把一次**成功**的 mock 变成 500。迁移 0010 已把这两列从
  --    TEXT 升到 MEDIUMTEXT，但本文件当时没跟上 —— 而 DEPLOY.md 教的正是用
  --    本文件建库（且没有 alembic 步骤），于是照文档部署就复现了这个 bug。
  --    2026-10-14 实测：本文件建库 → COLUMN_TYPE=text(65535)；
  --    alembic head 建库 → mediumtext(16777215)。
  request_body MEDIUMTEXT NULL,
  response_status INT NULL,
  response_headers JSON NULL,
  response_body MEDIUMTEXT NULL,
  -- 0067：未脱敏响应体，仅供服务端录制 Stub；API 不返回该列
  response_body_raw MEDIUMTEXT NULL,
  latency_ms INT NULL,
  delay_ms INT NULL,
  total_ms INT NULL,
  client_ip VARCHAR(50) NULL,
  matched_rule VARCHAR(100) NULL,
  -- 步骤执行明细一行合记（0037）：口令/Key/headers 永不进
  steps_detail JSON NULL,
  -- 本次响应引用到的上游快照（0053）：只记引用关系，不存上游响应体
  upstream_refs JSON NULL,
  -- 0056：NOT NULL + 复合主键，RANGE 分区要求分区列出现在每个唯一键里。
  -- NULL 行会落最小分区且 created_at < cutoff 恒 false，清理永远删不到。
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id, created_at),
  KEY ix_mockplat_request_logs_project_id (project_id),
  KEY ix_mockplat_request_logs_api_id (api_id),
  KEY ix_mockplat_request_logs_created_at (created_at),
  KEY ix_mockplat_request_logs_example_id (example_id),
  -- 0005 迁移建过、本文件曾漏掉的两个复合索引（2026-10-23 补齐）
  KEY idx_project_created (project_id, created_at),
  KEY idx_api_created (api_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
/*!50100 PARTITION BY RANGE (TO_DAYS(created_at))
(
  PARTITION p202501 VALUES LESS THAN (TO_DAYS('2025-02-01')),
  PARTITION p202502 VALUES LESS THAN (TO_DAYS('2025-03-01')),
  PARTITION p202503 VALUES LESS THAN (TO_DAYS('2025-04-01')),
  PARTITION p202504 VALUES LESS THAN (TO_DAYS('2025-05-01')),
  PARTITION p202505 VALUES LESS THAN (TO_DAYS('2025-06-01')),
  PARTITION p202506 VALUES LESS THAN (TO_DAYS('2025-07-01')),
  PARTITION p202507 VALUES LESS THAN (TO_DAYS('2025-08-01')),
  PARTITION p202508 VALUES LESS THAN (TO_DAYS('2025-09-01')),
  PARTITION p202509 VALUES LESS THAN (TO_DAYS('2025-10-01')),
  PARTITION p202510 VALUES LESS THAN (TO_DAYS('2025-11-01')),
  PARTITION p202511 VALUES LESS THAN (TO_DAYS('2025-12-01')),
  PARTITION p202512 VALUES LESS THAN (TO_DAYS('2026-01-01')),
  PARTITION p202601 VALUES LESS THAN (TO_DAYS('2026-02-01')),
  PARTITION p202602 VALUES LESS THAN (TO_DAYS('2026-03-01')),
  PARTITION p202603 VALUES LESS THAN (TO_DAYS('2026-04-01')),
  PARTITION p202604 VALUES LESS THAN (TO_DAYS('2026-05-01')),
  PARTITION p202605 VALUES LESS THAN (TO_DAYS('2026-06-01')),
  PARTITION p202606 VALUES LESS THAN (TO_DAYS('2026-07-01')),
  PARTITION p202607 VALUES LESS THAN (TO_DAYS('2026-08-01')),
  PARTITION p202608 VALUES LESS THAN (TO_DAYS('2026-09-01')),
  PARTITION p202609 VALUES LESS THAN (TO_DAYS('2026-10-01')),
  PARTITION p202610 VALUES LESS THAN (TO_DAYS('2026-11-01')),
  PARTITION p202611 VALUES LESS THAN (TO_DAYS('2026-12-01')),
  PARTITION p202612 VALUES LESS THAN (TO_DAYS('2027-01-01')),
  PARTITION p202701 VALUES LESS THAN (TO_DAYS('2027-02-01')),
  PARTITION p202702 VALUES LESS THAN (TO_DAYS('2027-03-01')),
  PARTITION p202703 VALUES LESS THAN (TO_DAYS('2027-04-01')),
  PARTITION p202704 VALUES LESS THAN (TO_DAYS('2027-05-01')),
  PARTITION p202705 VALUES LESS THAN (TO_DAYS('2027-06-01')),
  PARTITION p202706 VALUES LESS THAN (TO_DAYS('2027-07-01')),
  PARTITION p202707 VALUES LESS THAN (TO_DAYS('2027-08-01')),
  PARTITION p202708 VALUES LESS THAN (TO_DAYS('2027-09-01')),
  PARTITION p202709 VALUES LESS THAN (TO_DAYS('2027-10-01')),
  PARTITION p202710 VALUES LESS THAN (TO_DAYS('2027-11-01')),
  PARTITION p202711 VALUES LESS THAN (TO_DAYS('2027-12-01')),
  PARTITION p202712 VALUES LESS THAN (TO_DAYS('2028-01-01')),
  PARTITION p202801 VALUES LESS THAN (TO_DAYS('2028-02-01')),
  PARTITION p202802 VALUES LESS THAN (TO_DAYS('2028-03-01')),
  PARTITION p202803 VALUES LESS THAN (TO_DAYS('2028-04-01')),
  PARTITION p202804 VALUES LESS THAN (TO_DAYS('2028-05-01')),
  PARTITION p202805 VALUES LESS THAN (TO_DAYS('2028-06-01')),
  PARTITION p202806 VALUES LESS THAN (TO_DAYS('2028-07-01')),
  PARTITION p202807 VALUES LESS THAN (TO_DAYS('2028-08-01')),
  PARTITION p202808 VALUES LESS THAN (TO_DAYS('2028-09-01')),
  PARTITION p202809 VALUES LESS THAN (TO_DAYS('2028-10-01')),
  PARTITION p202810 VALUES LESS THAN (TO_DAYS('2028-11-01')),
  PARTITION p202811 VALUES LESS THAN (TO_DAYS('2028-12-01')),
  PARTITION p202812 VALUES LESS THAN (TO_DAYS('2029-01-01')),
  PARTITION pmax VALUES LESS THAN MAXVALUE
) */;

-- 上游响应快照（0053）：A 的每次成功响应留 30 分钟，供 B 用
-- ${upstream.api[<id>].body.x} / :upstream.api.<id>.body.x 引用。
-- 唯一键 (project_id, session_key, api_id, example_id) = "最近一次"覆盖语义；
-- session_key 来自请求头 X-Mock-Session（空串 = 未带会话，读取时回落项目内最近一次）。
-- 读取侧过滤 updated_at >= now-30min，写入侧按项目节流清理过期行。
CREATE TABLE mockplat_upstream_snapshots (
  id BIGINT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  session_key VARCHAR(64) COLLATE utf8mb4_bin NOT NULL DEFAULT '',
  api_id INT NOT NULL,
  example_id INT NOT NULL,
  status_code INT NOT NULL,
  -- 响应体文本，UTF-8 截断 32KB（读取时再尝试 JSON 解析）
  body MEDIUMTEXT NULL,
  -- DATETIME(6)：微秒精度（同秒多次调用时"最近一次"才确定）
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY uq_upstream_snapshots_scope (project_id, session_key, api_id, example_id),
  KEY ix_upstream_snapshots_lookup_api (project_id, session_key, api_id, updated_at),
  KEY ix_upstream_snapshots_lookup_example (project_id, session_key, example_id, updated_at),
  KEY ix_upstream_snapshots_lookup_api_nosession (project_id, api_id, updated_at),
  KEY ix_upstream_snapshots_lookup_example_nosession (project_id, example_id, updated_at),
  KEY ix_upstream_snapshots_cleanup (project_id, updated_at),
  KEY ix_upstream_snapshots_api_id (api_id),
  KEY ix_upstream_snapshots_example_id (example_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_audit_logs (
  id BIGINT NOT NULL AUTO_INCREMENT,
  project_id INT NULL,
  user_id INT NULL,
  username VARCHAR(50) NOT NULL,
  action VARCHAR(20) NOT NULL,
  resource_type VARCHAR(20) NOT NULL,
  resource_id INT NULL,
  resource_name VARCHAR(200) NULL,
  snapshot_before JSON NULL,
  snapshot_after JSON NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_audit_logs_project_id (project_id),
  KEY ix_mockplat_audit_logs_created_at (created_at),
  KEY ix_mockplat_audit_logs_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 数据银行（0011）：数据源 / 操作资产 / 变量
-- 说明：无外键（共享账号无 REFERENCES 权限）；bank_operations.datasource_id
-- 依赖删数据源的操作资产失效语义由应用层保证。password_enc 为 secret_box
-- Fernet 密文，任何接口不回显明文。
-- ============================================================

CREATE TABLE mockplat_data_sources (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  db_type VARCHAR(20) NOT NULL DEFAULT 'mysql',
  host VARCHAR(255) NOT NULL,
  port INT NULL,
  database_name VARCHAR(100) NOT NULL,
  username VARCHAR(100) NOT NULL,
  password_enc MEDIUMTEXT NOT NULL,
  description VARCHAR(500) NULL,
  -- 授权模型 0031：预设引用/跟随/启用（无 FK，接口层保证完整性）
  preset_id INT NULL,
  follow_preset TINYINT(1) NOT NULL DEFAULT 0,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_data_sources_project_id (project_id),
  KEY ix_mockplat_data_sources_preset_id (preset_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_datasource_presets (
  id INT NOT NULL AUTO_INCREMENT,
  name VARCHAR(100) NOT NULL,
  db_type VARCHAR(20) NOT NULL DEFAULT 'mysql',
  host VARCHAR(255) NOT NULL DEFAULT '127.0.0.1',
  port INT NULL,
  database_name VARCHAR(100) NOT NULL DEFAULT '',
  username VARCHAR(100) NOT NULL DEFAULT '',
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  sort_order INT NOT NULL DEFAULT 0,
  remark VARCHAR(500) NULL,
  -- 预设联通测试标记（0037）：grant 时要求 last_test_ok=1
  last_test_ok TINYINT(1) NOT NULL DEFAULT 0,
  last_test_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_bank_operations (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  op_type VARCHAR(20) NOT NULL,
  datasource_id INT NULL,
  sql_text MEDIUMTEXT NULL,
  http_method VARCHAR(10) NULL,
  http_url VARCHAR(500) NULL,
  http_headers JSON NULL,
  -- raw 正文。MySQL TEXT = 64KB；超限的正文走 binary 格式 + 资产库
  http_body TEXT NULL,
  -- 正文格式（0047）：none/urlencoded/raw/form_data/binary；NULL=raw（改造前唯一形态）
  http_body_format VARCHAR(16) NULL,
  -- raw 子类型（0047）：json/text/xml；NULL=json。只影响占位与 Content-Type 补全
  http_raw_type VARCHAR(8) NULL,
  -- urlencoded 有序行（0047）：[{"key","value","enabled"}, ...]
  http_urlencoded JSON NULL,
  -- form-data 有序行（0047）：[{"key","value","type","asset_id","enabled"}, ...]
  -- type=text|file；file 行的字节按行各自的 asset_id 从资产库取
  http_form_data JSON NULL,
  capture_rules JSON NULL,
  timeout_ms INT NOT NULL DEFAULT 5000,
  max_rows INT NOT NULL DEFAULT 100,
  description VARCHAR(500) NULL,
  -- 写入标志（0037）：0=只读 SELECT；1=允许写入但仅自建源
  is_write TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  upstream_refs JSON NULL,
  PRIMARY KEY (id),
  KEY ix_mockplat_bank_operations_project_id (project_id),
  KEY ix_mockplat_bank_operations_datasource_id (datasource_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_assets (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  -- upload=存字节；url=只存地址，运行时 302 跳转（不代抓）
  kind VARCHAR(8) NOT NULL DEFAULT 'upload',
  name VARCHAR(100) NOT NULL,
  -- 由 magic number 嗅探得出，不采信扩展名与客户端 Content-Type
  mime VARCHAR(100) NOT NULL,
  -- 进 Content-Disposition，保存前已净化（引号/CRLF 即响应头注入）
  filename VARCHAR(255) NOT NULL,
  size_bytes BIGINT NOT NULL DEFAULT 0,
  -- base64 存 MEDIUMTEXT：原文件 ≤11MB（base64 ≤15,379,116 字节，留 1.4MB 余量）
  content_b64 MEDIUMTEXT NULL,
  url VARCHAR(2048) NULL,
  -- inline=浏览器直接渲染；attachment=强制下载（安全默认）
  delivery VARCHAR(10) NOT NULL DEFAULT 'attachment',
  width INT NULL,
  height INT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_mockplat_assets_project_name (project_id, name),
  KEY ix_mockplat_assets_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 0051：双 scope 化（global=项目级 / interface=接口级）。同一项目下同名变量可以
-- 有多行 —— 靠 api_key 生成列把槽位分开，global 行 api_key=0、interface 行
-- api_key=所属 api 的 id，唯一约束是三元 (project_id, api_key, name)。
-- **api_id 不建外键**（与模型 app/models/bank_variable.py、迁移 0051 三面一致，
-- 2026-10-13 裁决）：MySQL 拒绝给 STORED 生成列的基列加带 CASCADE 的外键。因此
-- 删接口 / 删项目时的变量清理**唯一依赖应用层** app/services/cascade.py：
-- 删接口用 purge_interface_variables_for_apis（已接线进 apis.py / tree.py×2 /
-- directories.py / port.py 五处），删项目用 cascade_delete_projects。
CREATE TABLE mockplat_bank_variables (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  value TEXT NULL,
  scope VARCHAR(20) NOT NULL DEFAULT 'global',
  -- interface 作用域时指向所属接口；global 行为 NULL。
  -- ⚠️ 声明顺序：api_id 必须先于 api_key（生成列按名字引用它）。
  -- 生成列把 api_id 的 NULL 归一成 0，让「global 同名」与「interface 同名」
  -- 落在不同槽位；本列由 DB 计算，**禁写**（INSERT 里出现会被拒）。
  api_id INT NULL,
  api_key INT GENERATED ALWAYS AS (COALESCE(api_id, 0)) STORED,
  -- 变量来源：受控枚举，仅 '手动' / '自动写入' 两值（2026-10-12 从「写回的操作名」收窄）
  source VARCHAR(20) NOT NULL DEFAULT '手动',
  description VARCHAR(500) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  -- 三元而不是 (project_id, name)：与模型 __table_args__ 的约束名和列序逐字一致
  UNIQUE KEY uq_bank_variables_project_api_name (project_id, api_key, name),
  KEY ix_mockplat_bank_variables_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 助手（0012/0013/0016）：系统/项目配置同表 / 会话 / 消息
-- 拍平 0035：一张表两种域（scope=system/project，字段完全一样）；
-- 系统域 Key 可空（NULL=纯模板，不可解析）可存（托管，被授项目直接用），
-- 项目域 Key 必填；api_key 经 secret_box 加密落库（api_key_enc），接口不回显；
-- thinking_meta 存模型思考开关自动探测结果（0016）。
-- ============================================================

CREATE TABLE mockplat_ai_configs (
  id INT NOT NULL AUTO_INCREMENT,
  scope VARCHAR(20) NOT NULL DEFAULT 'project',
  project_id INT NULL,
  name VARCHAR(100) NOT NULL,
  base_url VARCHAR(500) NOT NULL,
  api_key_enc TEXT NULL,
  model VARCHAR(100) NOT NULL,
  timeout_s INT NOT NULL DEFAULT 180,
  -- AI 生成的 token 预算上限（迁移 0049）。NULL = 用后端默认 4000（保持存量行为）。
  -- 与 session_version 同批补上（2026-10-14）：两者都是「迁移加了列、本脚本没跟」。
  max_tokens INT NULL,
  probe_mode VARCHAR(10) NOT NULL DEFAULT 'auto',
  api_format VARCHAR(20) NOT NULL DEFAULT 'openai_chat',
  proxy_url VARCHAR(500) NULL,
  is_active TINYINT(1) NOT NULL DEFAULT 0,
  priority INT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  thinking_meta JSON NULL,
  input_price_per_1m DECIMAL(12,6) NULL,
  output_price_per_1m DECIMAL(12,6) NULL,
  remark VARCHAR(500) NULL,
  -- 0069：管理员标记「允许个人动作使用」（仅对 scope=system 有意义）
  allow_personal_use TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_configs_scope (scope),
  KEY ix_mockplat_ai_configs_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 协作评论（0061）：挂在项目/接口/模板上。
-- ============================================================
CREATE TABLE mockplat_comments (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  api_id INT NULL,
  example_id INT NULL,
  user_id INT NULL,
  body TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_comments_project_id (project_id),
  KEY ix_mockplat_comments_api_id (api_id),
  KEY ix_mockplat_comments_example_id (example_id),
  KEY ix_mockplat_comments_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 用量记账（0060）：按项目/用户/模型聚合 token 与成本。
-- ============================================================
CREATE TABLE mockplat_ai_usage (
  id BIGINT NOT NULL AUTO_INCREMENT,
  -- 0069：全局动作（问手册、建项目）没有项目归属 → 可空
  project_id INT NULL,
  user_id INT NULL,
  ai_config_id INT NULL,
  model VARCHAR(100) NOT NULL DEFAULT '',
  prompt_tokens INT NOT NULL DEFAULT 0,
  completion_tokens INT NOT NULL DEFAULT 0,
  total_tokens INT NOT NULL DEFAULT 0,
  cost_usd DECIMAL(12,6) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_usage_project_id (project_id),
  KEY ix_mockplat_ai_usage_created_at (created_at),
  KEY ix_mockplat_ai_usage_user_id (user_id),
  KEY ix_mockplat_ai_usage_ai_config_id (ai_config_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 授权模型 0029/0035：系统配置 → 项目显式授权（Q1 默认无资格，管理员逐项目授权）。
-- 用户级授权 0034/0035：托管 Key 行需 (system_config, project, user) 三元授权；
-- owner/admin 短路默认可用，普通成员需授权行。取消授权=删行（系统行跳过）。
-- 无外键约束（本脚本惯例）；级联删除由应用层保证。
-- ============================================================

CREATE TABLE mockplat_ai_config_grants (
  id INT NOT NULL AUTO_INCREMENT,
  system_config_id INT NOT NULL,
  project_id INT NOT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  -- 审计人非空（0036 回填存量 NULL→项目 owner 后收紧；新授权由接口写入 admin.id）
  granted_by INT NOT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_ai_config_grants_ref_project (system_config_id, project_id),
  KEY ix_mockplat_ai_config_grants_system_config_id (system_config_id),
  KEY ix_mockplat_ai_config_grants_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_ai_config_user_grants (
  id INT NOT NULL AUTO_INCREMENT,
  system_config_id INT NOT NULL,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  granted_by INT NOT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_config_user_grants_triple (system_config_id, project_id, user_id),
  KEY ix_mockplat_ai_config_user_grants_system_config_id (system_config_id),
  KEY ix_mockplat_ai_config_user_grants_project_id (project_id),
  KEY ix_mockplat_ai_config_user_grants_user_id (user_id),
  KEY ix_mockplat_ai_config_user_grants_granted_by (granted_by)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_datasource_preset_grants (
  id INT NOT NULL AUTO_INCREMENT,
  preset_id INT NOT NULL,
  project_id INT NOT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  granted_by INT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_datasource_preset_grants_ref_project (preset_id, project_id),
  KEY ix_mockplat_datasource_preset_grants_preset_id (preset_id),
  KEY ix_mockplat_datasource_preset_grants_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 个人授权 0037：预设 → 项目 → 用户三元授权；owner/admin 短路默认可用，
-- 普通成员需授权行。取消授权=删行。无外键（本脚本惯例），应用层保证完整性。
CREATE TABLE mockplat_datasource_user_grants (
  id INT NOT NULL AUTO_INCREMENT,
  preset_id INT NOT NULL,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_datasource_user_grants_triple (preset_id, project_id, user_id),
  KEY ix_mockplat_datasource_user_grants_preset_id (preset_id),
  KEY ix_mockplat_datasource_user_grants_project_id (project_id),
  KEY ix_mockplat_datasource_user_grants_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_system_settings (
  `key` varchar(100) NOT NULL,
  `value` text NOT NULL,
  `updated_by` int DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


CREATE TABLE mockplat_ai_conversations (
  id INT NOT NULL AUTO_INCREMENT,
  -- 0069：全局助手会话不挂项目 → 可空
  project_id INT NULL,
  -- 0069：会话归属人。全局会话必填；存量项目会话为 NULL（历史无归属人）
  user_id INT NULL,
  -- 0069：project=项目工作台会话（存量）；global=全局助手会话（每人一条）
  scope VARCHAR(20) NOT NULL DEFAULT 'project',
  kind VARCHAR(20) NOT NULL DEFAULT 'template',
  title VARCHAR(200) NOT NULL,
  -- 0074: per-conversation personal model selection; NULL follows system default
  selected_config_id INT NULL,
  `op_id` int DEFAULT NULL COMMENT '关联操作资产；可空（新建操作保存前无 id）',
  -- 注意：迁移 0040 在 op_id 上建了 FK fk_ai_conversations_op_id
  -- （REFERENCES mockplat_bank_operations(id) ON DELETE CASCADE）；
  -- 本脚本按第 4 行规则不建外键约束，级联清理由应用层/迁移库保证。
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_conversations_project_id (project_id),
  KEY ix_mockplat_ai_conversations_user_id (user_id),
  KEY `ix_mockplat_ai_conversations_op_id` (`op_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_ai_messages (
  id INT NOT NULL AUTO_INCREMENT,
  conversation_id INT NOT NULL,
  role VARCHAR(20) NOT NULL,
  content MEDIUMTEXT NOT NULL,
  meta JSON NULL,
  -- 0069：发这条消息时的页面上下文快照（route / project_id / api_id）
  context JSON NULL,
  -- 0069：本条消息实际使用的 AI 配置行 id（环境变量兜底时为 NULL）
  ai_config_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_messages_conversation_id (conversation_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 代办授权（0070，spec §7.2）：user × conversation × project ×
-- capability × action 全等匹配；delete 不落库（D8），会话删除即失效（M5）。
-- 与全库口径一致不建外键；用户/项目/会话删除的级联由应用层 cascade 保证。
-- ============================================================
DROP TABLE IF EXISTS mockplat_ai_capability_grants;
CREATE TABLE mockplat_ai_capability_grants (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  conversation_id INT NOT NULL,
  -- 账户级能力（创建项目）为 NULL；项目内能力必填（D17 按项目隔离）
  project_id INT NULL,
  capability VARCHAR(50) NOT NULL,
  -- 只允许 create / update；delete 每次现问，不落库（D8）
  action VARCHAR(20) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_capability_grants_user_id (user_id),
  KEY ix_mockplat_ai_capability_grants_conversation_id (conversation_id),
  KEY ix_mockplat_ai_capability_grants_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 代办动作（0070）：一次代办从授权到撤销的完整生命周期。
-- 状态机 grant → proposal → confirm_request → applied / error；
-- applied 可 undone 一次。载荷只收白名单字段（应用层 filter_payload），
-- payload_digest 供确认票据绑定（TOCTOU → 摘要不等 → 拒执行）。
-- ============================================================
DROP TABLE IF EXISTS mockplat_ai_actions;
CREATE TABLE mockplat_ai_actions (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  -- 0071：可空。删项目动作发生时项目内会话已被级联删除，没有会话可归属；
  -- 审计记录必须比被审计对象活得久，不能因此写不进去（1048 → 删除 500）。
  conversation_id INT NULL,
  project_id INT NULL,
  capability VARCHAR(50) NOT NULL,
  -- grant | proposal | confirm_request | applied | undone | error（封闭枚举）
  action_type VARCHAR(30) NOT NULL,
  status VARCHAR(20) NOT NULL,
  target_type VARCHAR(30) NOT NULL,
  target_id INT NULL,
  payload_digest VARCHAR(64) NOT NULL DEFAULT '',
  payload JSON NULL,
  snapshot_before JSON NULL,
  snapshot_after JSON NULL,
  applied_at DATETIME NULL,
  undone_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_actions_user_id (user_id),
  KEY ix_mockplat_ai_actions_conversation_id (conversation_id),
  KEY ix_mockplat_ai_actions_project_id (project_id),
  KEY ix_mockplat_ai_actions_target_id (target_id),
  KEY ix_mockplat_ai_actions_payload_digest (payload_digest),
  KEY ix_mockplat_ai_actions_conv_target (conversation_id, target_type, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 响应模板历史版本（0015）：防修改丢数据，查看/回滚
-- snapshot 为模板完整快照 JSON；source=manual/rollback。
-- ============================================================

CREATE TABLE mockplat_example_versions (
  id INT NOT NULL AUTO_INCREMENT,
  example_id INT NOT NULL,
  version_no INT NOT NULL,
  snapshot JSON NOT NULL,
  source VARCHAR(20) NOT NULL DEFAULT 'manual',
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_example_version_no (example_id, version_no),
  KEY ix_mockplat_example_versions_example_id (example_id),
  KEY ix_mockplat_example_versions_created_by (created_by)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 写操作确认票据的消费记录（0041）：一次性消费跨 worker / 跨副本
-- 唯一索引 = 「一次性」的全部实现：并发或多副本下第二个插入者拿到
-- 唯一键冲突 → 409，而不是静默双写。票据不属于任何项目/用户，
-- 故无外键（与第 4 行规则一致）。consumed_at 用 BIGINT 存 epoch 秒：
-- GC 只做按时间窗批量删，整数比较在 MySQL / SQLite 上逐字一致。
-- ============================================================

CREATE TABLE mockplat_confirm_token_uses (
  id INT NOT NULL AUTO_INCREMENT,
  token VARCHAR(200) NOT NULL,
  consumed_at BIGINT NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_mockplat_confirm_token_uses_token (token),
  KEY ix_mockplat_confirm_token_uses_consumed_at (consumed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 初始管理员：admin / admin123（登录后请立即修改密码）
INSERT INTO mockplat_users (username, password_hash, display_name, is_admin)
VALUES ('admin', '$2b$12$aDkyrLgDt9MzFTQDdu2OSecl/I9Fs/4Qt4QEmSmClBP/bMtvbwXYi', '管理员', 1);

-- ============================================================
-- AI Assistant V2 durable workflow tasks (0073)
-- No FK constraints, matching this schema's application-managed cleanup policy.
-- ============================================================
CREATE TABLE mockplat_ai_workflow_tasks (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  conversation_id INT NULL,
  project_id INT NULL,
  request_text TEXT NOT NULL,
  context_json JSON NULL,
  goal VARCHAR(1000) NOT NULL,
  summary VARCHAR(1200) NOT NULL DEFAULT '',
  plan_json JSON NOT NULL,
  plan_version INT NOT NULL DEFAULT 1,
  status VARCHAR(32) NOT NULL DEFAULT 'draft',
  cancel_requested INT NOT NULL DEFAULT 0,
  pause_requested INT NOT NULL DEFAULT 0,
  lease_owner VARCHAR(100) NULL,
  lease_expires_at DATETIME NULL,
  last_error_code VARCHAR(80) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at DATETIME NULL,
  PRIMARY KEY (id),
  KEY ix_mockplat_ai_workflow_tasks_user_id (user_id),
  KEY ix_mockplat_ai_workflow_tasks_conversation_id (conversation_id),
  KEY ix_mockplat_ai_workflow_tasks_project_id (project_id),
  KEY ix_mockplat_ai_workflow_tasks_status (status),
  KEY ix_ai_workflow_user_status_updated (user_id, status, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_ai_workflow_steps (
  id INT NOT NULL AUTO_INCREMENT,
  task_id INT NOT NULL,
  step_key VARCHAR(48) NOT NULL,
  tool_name VARCHAR(120) NOT NULL,
  schema_version VARCHAR(16) NOT NULL DEFAULT '1',
  input_json JSON NOT NULL,
  dependency_keys JSON NOT NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'pending',
  approval_digest VARCHAR(64) NULL,
  approved_at DATETIME NULL,
  output_json JSON NULL,
  error_code VARCHAR(80) NULL,
  attempts INT NOT NULL DEFAULT 0,
  idempotency_key VARCHAR(96) NOT NULL,
  lease_owner VARCHAR(100) NULL,
  lease_expires_at DATETIME NULL,
  started_at DATETIME NULL,
  finished_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_workflow_idempotency (idempotency_key),
  KEY ix_mockplat_ai_workflow_steps_task_id (task_id),
  KEY ix_mockplat_ai_workflow_steps_status (status),
  UNIQUE KEY uk_ai_workflow_task_step (task_id, step_key),
  KEY ix_ai_workflow_step_claim (task_id, status, lease_expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- alembic 版本戳（P0-3）
-- 本脚本建出的结构与 alembic head（0074）等价（文件头列出的已知差异除外），
-- 故直接标记为已升级到 0074。没有这段时，用本脚本建的库跑 `alembic upgrade head`
-- 会从 0001 重放，立刻因 mockplat_users 已存在报 1050，运维只能手工 stamp。
-- ⚠️ 新增迁移时同步改这里的版本号（与 alembic head 保持一致）。
-- ⚠️ 下面的 DELETE 只清「本应用形态」的版本戳（4 位数字 / 0007a），刻意不写成
--    无条件 DELETE：共享库里若还有别的应用用 alembic 默认 version_table，无条件
--    删除会把对方的版本记录一起抹掉（实测会被静默改成 0068，对方下次 upgrade
--    从 base 重放）。真要共库，请给对方应用配独立的 version_table。
-- ============================================================
CREATE TABLE IF NOT EXISTS alembic_version (
  version_num VARCHAR(32) NOT NULL,
  PRIMARY KEY (version_num)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
DELETE FROM alembic_version WHERE version_num REGEXP '^[0-9]{4}a?$';
INSERT INTO alembic_version (version_num) VALUES ('0074');
