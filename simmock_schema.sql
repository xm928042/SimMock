-- ============================================================
-- SimMock 正式建表脚本（MySQL 8.0+）
--
-- 说明：
--   * 所有业务表统一使用 `simmock_` 前缀，共 41 张业务表，避免与同库其他应用冲突。
--   * 为兼容无 REFERENCES 权限的共享库账号，全库不创建外键约束；
--     删除项目 / 删除用户等级联清理由应用层 `app/services/cascade.py` 保证。
--   * 初始管理员：admin / admin123（登录后请立即修改密码）。
--
-- ⚠️ 破坏性重建语义（仅用于「首次建库」或「空库重建」）：
--    脚本开头会执行 DROP TABLE IF EXISTS 清理全部 41 张 `simmock_*` 业务表并重建，
--    已有业务数据会全部丢失。严禁对已有业务数据的生产存量库执行本脚本。
--
-- ⚠️ 必须保留最前方的 `SET NAMES utf8mb4;`：
--    本文件含中文注释与中文种子数据（初始管理员 display_name = '管理员'），
--    缺少该语句会导致客户端按默认字符集错误解码为乱码。
-- ============================================================
SET NAMES utf8mb4;

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS simmock_user_ai_permissions;
DROP TABLE IF EXISTS simmock_ai_actions;
DROP TABLE IF EXISTS simmock_ai_capability_grants;
DROP TABLE IF EXISTS simmock_confirm_token_uses;
DROP TABLE IF EXISTS simmock_confirm_token_bindings;
DROP TABLE IF EXISTS simmock_ai_workflow_approval_records;
DROP TABLE IF EXISTS simmock_ai_workflow_effects;
DROP TABLE IF EXISTS simmock_ai_workflow_effect_scopes;
DROP TABLE IF EXISTS simmock_ai_workflow_effect_generations;
DROP TABLE IF EXISTS simmock_ai_workflow_plan_history;
DROP TABLE IF EXISTS simmock_ai_workflow_steps;
DROP TABLE IF EXISTS simmock_ai_images;
DROP TABLE IF EXISTS simmock_storage_objects;
DROP TABLE IF EXISTS simmock_ai_workflow_tasks;
DROP TABLE IF EXISTS simmock_ai_messages;
DROP TABLE IF EXISTS simmock_ai_conversations;
DROP TABLE IF EXISTS simmock_system_settings;
DROP TABLE IF EXISTS simmock_ai_config_user_prefs;
DROP TABLE IF EXISTS simmock_ai_config_user_grants;
DROP TABLE IF EXISTS simmock_datasource_preset_grants;
DROP TABLE IF EXISTS simmock_datasource_user_grants;
DROP TABLE IF EXISTS simmock_datasource_presets;
DROP TABLE IF EXISTS simmock_comment_images;
DROP TABLE IF EXISTS simmock_comments;
DROP TABLE IF EXISTS simmock_ai_usage;
DROP TABLE IF EXISTS simmock_ai_configs;
DROP TABLE IF EXISTS simmock_example_versions;
DROP TABLE IF EXISTS simmock_assets;
DROP TABLE IF EXISTS simmock_bank_variables;
DROP TABLE IF EXISTS simmock_bank_operations;
DROP TABLE IF EXISTS simmock_data_sources;
DROP TABLE IF EXISTS simmock_audit_logs;
DROP TABLE IF EXISTS simmock_upstream_snapshots;
DROP TABLE IF EXISTS simmock_request_logs;
DROP TABLE IF EXISTS simmock_api_examples;
DROP TABLE IF EXISTS simmock_apis;
DROP TABLE IF EXISTS simmock_directories;
DROP TABLE IF EXISTS simmock_project_tokens;
DROP TABLE IF EXISTS simmock_project_members;
DROP TABLE IF EXISTS simmock_projects;
DROP TABLE IF EXISTS simmock_users;
SET FOREIGN_KEY_CHECKS = 1;

CREATE TABLE simmock_users (
  id INT NOT NULL AUTO_INCREMENT,
  username VARCHAR(50) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  display_name VARCHAR(100) NULL,
  -- 个人中心：邮箱仅展示/联系用；头像指针指向 simmock_storage_objects.id，
  -- 零外键（反查用户行做读取鉴权）。
  email VARCHAR(255) NULL,
  avatar_object_id INT NULL,
  -- 界面语言偏好（NULL = 跟随浏览器；'zh-CN' / 'en' = 用户显式设置）。
  locale VARCHAR(16) NULL,
  is_admin TINYINT(1) NOT NULL DEFAULT 0,
  is_disabled TINYINT(1) NOT NULL DEFAULT 0,
  must_change_password TINYINT(1) NOT NULL DEFAULT 0,
  -- 单点登录会话版本。JWT 带 sv 声明，鉴权时与本列比对，不等即失效。
  -- 与 `app/models/user.py` 保持逐列对齐。
  session_version INT NOT NULL DEFAULT 0,
  -- 个人 AI 默认配置（纯指针，只指向本人 scope=personal 的启用行）。
  -- 刻意不建 FK：users→ai_configs→users 会成环；悬空指针由解析层顺延。
  default_ai_config_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_simmock_users_username (username),
  KEY ix_simmock_users_avatar_object_id (avatar_object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_projects (
  id INT NOT NULL AUTO_INCREMENT,
  code VARCHAR(50) NOT NULL,
  name VARCHAR(100) NOT NULL,
  description TEXT NULL,
  global_headers JSON NULL,
  -- 项目级 CORS 来源（list[str] | NULL；仅 /mock/*，不支持 *）
  cors_origins JSON NULL,
  owner_id INT NOT NULL,
  is_public TINYINT(1) NOT NULL DEFAULT 0,
  is_disabled TINYINT(1) NOT NULL DEFAULT 0,
  log_retention_days INT NULL,
  -- 假数据语言。决定 ${faker.*} 用什么语言生成姓名/地址等。
  -- 合法值取自 Faker 的可用 locale（app/template/faker_locales.py），
  -- 刻意不加 CHECK/ENUM 约束：上游 Faker 升降级会改变可用集合。
  faker_locale VARCHAR(10) NOT NULL DEFAULT 'zh_CN',
  default_datasource_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  -- 未命中透传 / 录制
  fallback_upstream JSON NULL,
  record_misses TINYINT(1) NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE KEY uk_simmock_projects_code (code),
  -- 关联查询支撑索引
  KEY ix_simmock_projects_owner_id (owner_id),
  KEY ix_simmock_projects_default_datasource_id (default_datasource_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_project_members (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  role VARCHAR(20) NOT NULL DEFAULT 'member',
  joined_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_simmock_project_user (project_id, user_id),
  KEY ix_simmock_project_members_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 项目 API 令牌（CI 服务账号；token_hash 唯一，明文只显示一次）
CREATE TABLE simmock_project_tokens (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  token_hash VARCHAR(64) NOT NULL,
  scopes VARCHAR(16) NOT NULL DEFAULT 'read',
  expires_at DATETIME NULL,
  revoked TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY ix_simmock_project_tokens_token_hash (token_hash),
  KEY ix_simmock_project_tokens_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_directories (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  parent_id INT NOT NULL DEFAULT 0,
  sort_order INT NOT NULL DEFAULT 0,
  name VARCHAR(100) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_simmock_directories_project_parent_name (project_id, parent_id, name),
  KEY ix_simmock_directories_parent_id (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_apis (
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
  -- 前后置步骤配置：上限 10 由应用层保证；NULL=未配置
  pre_steps JSON NULL,
  post_steps JSON NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_apis_directory_id (directory_id),
  -- mock 路由匹配热路径
  KEY idx_project_method_path (project_id, method, path)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_api_examples (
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
  -- 模板级资源展示方式，覆盖资源库那一行的 delivery。三态：
  -- NULL=继承资源库（默认）、inline=本模板预览、attachment=本模板强制下载。
  -- NULL 与 inline 不能合并（要能区分「用户没管过」与「用户明确要预览」）；
  -- 非位图资源强制按附件下载以防范 XSS（mock 端点仍是免认证公开的）。
  asset_delivery VARCHAR(10) NULL,
  upstream_refs JSON NULL,
  is_recorded TINYINT(1) NOT NULL DEFAULT 0,
  -- 最新版本号（ETag / If-Match 的唯一真源）。与 example 行同锁前进，
  -- 只前进不回退；避免对空版本区间取 gap 锁引发并发死锁。
  latest_version_no INT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  KEY ix_simmock_api_examples_api_id (api_id),
  KEY ix_simmock_api_examples_sort_order (sort_order)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_request_logs (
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
  -- 使用 MEDIUMTEXT（16MB）：MySQL TEXT 上限仅 64KB，大请求/响应体会触发写入失败
  request_body MEDIUMTEXT NULL,
  response_status INT NULL,
  response_headers JSON NULL,
  response_body MEDIUMTEXT NULL,
  -- 未脱敏响应体，仅供服务端录制 Stub；API 不返回该列
  response_body_raw MEDIUMTEXT NULL,
  -- 406/404 未命中原因诊断（只含键名/类别/方法名，不含条件值或请求值）
  match_diagnostics JSON NULL,
  -- AI 助手发起试一试时的步骤与操作者归因（零外键，外部 HTTP 调用恒为 NULL）
  ai_step_id INT NULL,
  ai_actor VARCHAR(50) NULL,
  latency_ms INT NULL,
  delay_ms INT NULL,
  total_ms INT NULL,
  client_ip VARCHAR(50) NULL,
  matched_rule VARCHAR(100) NULL,
  -- 步骤执行明细一行合记：口令/Key/headers 永不进
  steps_detail JSON NULL,
  -- 本次响应引用到的上游快照：只记引用关系，不存上游响应体
  upstream_refs JSON NULL,
  -- NOT NULL + 复合主键：RANGE 分区要求分区列出现在每个唯一键里，
  -- 且 NULL 行会落入最小分区导致按时间保留清理无法命中。
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id, created_at),
  KEY ix_simmock_request_logs_created_at (created_at),
  KEY ix_simmock_request_logs_example_id (example_id),
  KEY ix_simmock_request_logs_ai_step_id (ai_step_id),
  -- 项目与接口日志范围查询覆盖索引
  KEY idx_project_created (project_id, created_at),
  KEY idx_api_created_example (api_id, created_at, example_id)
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

-- 上游响应快照：A 的每次成功响应留 30 分钟，供 B 用
-- ${upstream.api[<id>].body.x} / :upstream.api.<id>.body.x 引用。
-- 唯一键 (project_id, session_key, api_id, example_id) = "最近一次"覆盖语义；
-- session_key 来自请求头 X-Mock-Session（空串 = 未带会话，读取时回落项目内最近一次）。
-- 读取侧过滤 updated_at >= now-30min，写入侧按项目节流清理过期行。
CREATE TABLE simmock_upstream_snapshots (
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

CREATE TABLE simmock_audit_logs (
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
  -- 平台写审计的 AI 步骤关联（auto 档没有 approval record）
  ai_step_id INT NULL,
  PRIMARY KEY (id),
  KEY ix_simmock_audit_logs_created_at (created_at),
  KEY ix_simmock_audit_logs_user_id (user_id),
  KEY ix_simmock_audit_logs_ai_step_id (ai_step_id),
  KEY idx_audit_project_created_id (project_id, created_at, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 数据银行：数据源 / 操作资产 / 变量
-- 说明：无外键（共享账号无 REFERENCES 权限）；bank_operations.datasource_id
-- 依赖删数据源的操作资产失效语义由应用层保证。password_enc 为 secret_box
-- Fernet 密文，任何接口不回显明文。
-- ============================================================

CREATE TABLE simmock_data_sources (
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
  -- 单一来源判据：preset_id 非空=系统数据源（连接/密码由预设托管），
  -- 空=项目自建；一个项目对一个预设最多一条系统行（无 FK，接口层保证完整性）
  preset_id INT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_data_sources_preset_id (preset_id),
  UNIQUE KEY uk_simmock_data_sources_project_preset (project_id, preset_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_datasource_presets (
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
  -- 预设托管密码：Fernet 密文，读接口只回 has_password
  password_enc MEDIUMTEXT NULL,
  -- 预设联通测试标记：grant 时要求 last_test_ok=1
  last_test_ok TINYINT(1) NOT NULL DEFAULT 0,
  last_test_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_bank_operations (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  name VARCHAR(100) NOT NULL,
  op_type VARCHAR(20) NOT NULL,
  datasource_id INT NULL,
  sql_text MEDIUMTEXT NULL,
  http_method VARCHAR(10) NULL,
  http_url VARCHAR(500) NULL,
  http_headers JSON NULL,
  -- raw 正文。MySQL TEXT = 64KB；超限的正文走 form_data 文件字段 + 资源库
  http_body TEXT NULL,
  -- 正文格式：none/urlencoded/raw/form_data；NULL=raw
  http_body_format VARCHAR(16) NULL,
  -- raw 子类型：json/text/xml；NULL=json。只影响占位与 Content-Type 补全
  http_raw_type VARCHAR(8) NULL,
  -- urlencoded 有序行：[{"key","value","enabled"}, ...]
  http_urlencoded JSON NULL,
  -- form-data 有序行：[{"key","value","type","asset_id","enabled"}, ...]
  -- type=text|file；file 行的字节按行各自的 asset_id 从资产库取
  http_form_data JSON NULL,
  capture_rules JSON NULL,
  timeout_ms INT NOT NULL DEFAULT 5000,
  max_rows INT NOT NULL DEFAULT 100,
  description VARCHAR(500) NULL,
  -- 写入标志：0=只读 SELECT；1=允许写入但仅自建源
  is_write TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  upstream_refs JSON NULL,
  PRIMARY KEY (id),
  KEY ix_simmock_bank_operations_project_id (project_id),
  KEY ix_simmock_bank_operations_datasource_id (datasource_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_assets (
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
  -- 统一存储层：新上传字节在 simmock_storage_objects，本列指对象行 id；
  -- 兼容旧行 NULL（读端兼容旧 content_b64）。不建外键（应用层保证级联）。
  object_id INT NULL,
  url VARCHAR(2048) NULL,
  -- inline=浏览器直接渲染；attachment=强制下载（安全默认）
  delivery VARCHAR(10) NOT NULL DEFAULT 'attachment',
  width INT NULL,
  height INT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_simmock_assets_project_name (project_id, name),
  KEY ix_simmock_assets_object_id (object_id),
  KEY idx_assets_project_created_id (project_id, created_at, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 双 scope 化：global=项目级 / interface=接口级。同一项目下同名变量可以
-- 有多行 —— 靠 api_key 生成列把槽位分开，global 行 api_key=0、interface 行
-- api_key=所属 api 的 id，唯一约束是三元 (project_id, api_key, name)。
-- api_id 不建外键（MySQL 不允许对 STORED 生成列的基列加带 CASCADE 的外键）。
-- 因此删接口 / 删项目时的变量清理依赖应用层 app/services/cascade.py。
CREATE TABLE simmock_bank_variables (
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
  -- 变量来源：受控枚举，仅 '手动' / '自动写入' 两值
  source VARCHAR(20) NOT NULL DEFAULT '手动',
  description VARCHAR(500) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  -- 三元而不是 (project_id, name)：与模型 __table_args__ 的约束名和列序逐字一致
  UNIQUE KEY uq_bank_variables_project_api_name (project_id, api_key, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 助手：配置 / 会话 / 消息
-- 一张表两域：scope=system（管理员维护，Key 可空=模板）与
-- scope=personal（owner_user_id 归属，Key 必填）。个人配置仅本人可见。
-- 系统配置用 is_default 标记系统默认、default_all 标记默认全员；
-- api_key 经 secret_box 加密落库（api_key_enc），接口不回显；
-- thinking_meta 存模型思考开关自动探测结果。
-- ============================================================

CREATE TABLE simmock_ai_configs (
  id INT NOT NULL AUTO_INCREMENT,
  scope VARCHAR(20) NOT NULL DEFAULT 'system',
  -- 个人配置归属；系统配置为 NULL。刻意不建 FK（零外键脚本惯例）。
  owner_user_id INT NULL,
  name VARCHAR(100) NOT NULL,
  base_url VARCHAR(500) NOT NULL,
  api_key_enc TEXT NULL,
  model VARCHAR(100) NOT NULL,
  timeout_s INT NOT NULL DEFAULT 180,
  -- AI 生成的 token 预算上限。NULL = 不限制。
  max_tokens INT NULL,
  -- 模型上下文窗口上限（tokens）。NULL = 默认 128000；非空为 4096~2000000。
  context_window INT NULL,
  probe_mode VARCHAR(10) NOT NULL DEFAULT 'auto',
  api_format VARCHAR(20) NOT NULL DEFAULT 'openai_chat',
  proxy_url VARCHAR(500) NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  thinking_meta JSON NULL,
  input_price_per_1m DECIMAL(12,6) NULL,
  output_price_per_1m DECIMAL(12,6) NULL,
  remark VARCHAR(500) NULL,
  -- 系统默认（同一时刻至多一条 scope=system 且 is_default=1）
  is_default TINYINT(1) NOT NULL DEFAULT 0,
  -- 默认全员（系统配置对全部用户可见可用；个人授权行仍保留）
  default_all TINYINT(1) NOT NULL DEFAULT 0,
  -- 模型是否支持图片输入；False 时带图请求 400
  supports_vision TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_configs_scope (scope),
  KEY ix_simmock_ai_configs_owner_user_id (owner_user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 协作评论：挂在项目/接口/模板上。
-- ============================================================
CREATE TABLE simmock_comments (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  api_id INT NULL,
  example_id INT NULL,
  user_id INT NULL,
  body TEXT NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_comments_project_id (project_id),
  KEY ix_simmock_comments_api_id (api_id),
  KEY ix_simmock_comments_example_id (example_id),
  KEY ix_simmock_comments_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_comment_images (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  comment_id INT NOT NULL,
  user_id INT NULL,
  object_id INT NOT NULL,
  thumb_object_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_comment_images_project_id (project_id),
  KEY ix_simmock_comment_images_comment_id (comment_id),
  KEY ix_simmock_comment_images_user_id (user_id),
  KEY ix_simmock_comment_images_object_id (object_id),
  KEY ix_simmock_comment_images_thumb_object_id (thumb_object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 用量记账：按项目/用户/模型聚合 token 与成本。
-- ============================================================
CREATE TABLE simmock_ai_usage (
  id BIGINT NOT NULL AUTO_INCREMENT,
  -- 全局动作（问手册、建项目）没有项目归属 → 可空
  project_id INT NULL,
  user_id INT NULL,
  ai_config_id INT NULL,
  model VARCHAR(100) NOT NULL DEFAULT '',
  prompt_tokens INT NOT NULL DEFAULT 0,
  completion_tokens INT NOT NULL DEFAULT 0,
  total_tokens INT NOT NULL DEFAULT 0,
  cost_usd DECIMAL(12,6) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- 归因标签（router|planner|answer|generation|summary）
  purpose VARCHAR(32) NULL,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_usage_project_id (project_id),
  KEY ix_simmock_ai_usage_created_at (created_at),
  KEY ix_simmock_ai_usage_user_id (user_id),
  KEY ix_simmock_ai_usage_ai_config_id (ai_config_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 配置授权模型：系统配置 → 个人。
-- default_all=1 的系统配置对全员可用；其余需显式个人授权行。
-- 授权跟着人走：离开项目不回收，新成员也不自动获得。取消授权=删行。
-- granted_by 可空：授权管理员被删后保留授权、置空审计人。
-- 无外键约束（本脚本惯例）；级联删除由应用层保证。
-- ============================================================

CREATE TABLE simmock_ai_config_user_prefs (
  id INT NOT NULL AUTO_INCREMENT,
  system_config_id INT NOT NULL,
  user_id INT NOT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_config_user_prefs_pair (system_config_id, user_id),
  KEY ix_simmock_ai_config_user_prefs_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_config_user_grants (
  id INT NOT NULL AUTO_INCREMENT,
  system_config_id INT NOT NULL,
  user_id INT NOT NULL,
  granted_by INT NULL,
  created_at DATETIME NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_config_user_grants_pair (system_config_id, user_id),
  KEY ix_simmock_ai_config_user_grants_user_id (user_id),
  KEY ix_simmock_ai_config_user_grants_granted_by (granted_by)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_datasource_preset_grants (
  id INT NOT NULL AUTO_INCREMENT,
  preset_id INT NOT NULL,
  project_id INT NOT NULL,
  is_enabled TINYINT(1) NOT NULL DEFAULT 1,
  granted_by INT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_simmock_datasource_preset_grants_ref_project (preset_id, project_id),
  KEY ix_simmock_datasource_preset_grants_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 个人授权：预设 → 项目 → 用户三元授权；owner/admin 短路默认可用，
-- 普通成员需授权行。取消授权=删行。无外键（本脚本惯例），应用层保证完整性。
CREATE TABLE simmock_datasource_user_grants (
  id INT NOT NULL AUTO_INCREMENT,
  preset_id INT NOT NULL,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  created_at DATETIME NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_datasource_user_grants_triple (preset_id, project_id, user_id),
  KEY ix_simmock_datasource_user_grants_project_id (project_id),
  KEY ix_simmock_datasource_user_grants_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_system_settings (
  `key` varchar(100) NOT NULL,
  `value` text NOT NULL,
  `updated_by` int DEFAULT NULL,
  `updated_at` datetime DEFAULT NULL,
  PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


CREATE TABLE simmock_ai_conversations (
  id INT NOT NULL AUTO_INCREMENT,
  -- 全局助手会话不挂项目 → 可空
  project_id INT NULL,
  -- 会话归属人。全局会话必填；部分早期会话可能为 NULL
  user_id INT NULL,
  -- project=项目工作台会话；global=全局助手会话（每人一条）
  scope VARCHAR(20) NOT NULL DEFAULT 'project',
  kind VARCHAR(20) NOT NULL DEFAULT 'template',
  title VARCHAR(200) NOT NULL,
  -- 会话级个人模型选择；NULL 跟随系统默认
  selected_config_id INT NULL,
  `op_id` int DEFAULT NULL COMMENT '关联操作资产；可空（新建操作保存前无 id）',
  -- 关联操作资产 id，级联清理由应用层保证。
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_conversations_project_id (project_id),
  KEY ix_simmock_ai_conversations_user_id (user_id),
  KEY `ix_simmock_ai_conversations_op_id` (`op_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_messages (
  id INT NOT NULL AUTO_INCREMENT,
  conversation_id INT NOT NULL,
  role VARCHAR(20) NOT NULL,
  content MEDIUMTEXT NOT NULL,
  meta JSON NULL,
  -- 发这条消息时的页面上下文快照（route / project_id / api_id）
  context JSON NULL,
  -- 本条消息实际使用的 AI 配置行 id
  ai_config_id INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_messages_conversation_id (conversation_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 代办授权：user × conversation × project ×
-- capability × action 全等匹配；delete 不落库，会话删除即失效。
-- 与全库口径一致不建外键；用户/项目/会话删除的级联由应用层 cascade 保证。
-- ============================================================
CREATE TABLE simmock_ai_capability_grants (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  conversation_id INT NOT NULL,
  -- 账户级能力（创建项目）为 NULL；项目内能力必填（按项目隔离）
  project_id INT NULL,
  capability VARCHAR(50) NOT NULL,
  -- 只允许 create / update；delete 每次现问，不落库
  action VARCHAR(20) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- 五元组派生的唯一键（SHA2(CONCAT(...), 256)，见 grant_scope_key）
  scope_key VARCHAR(64) NOT NULL,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_capability_grants_user_id (user_id),
  KEY ix_simmock_ai_capability_grants_conversation_id (conversation_id),
  KEY ix_simmock_ai_capability_grants_project_id (project_id),
  UNIQUE KEY uk_ai_capability_grant_scope (scope_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- AI 代办动作：一次代办从授权到撤销的完整生命周期。
-- 状态机 grant → proposal → confirm_request → applied / error；
-- applied 可 undone 一次。载荷只收白名单字段（应用层 filter_payload），
-- payload_digest 供确认票据绑定（TOCTOU → 摘要不等 → 拒执行）。
-- ============================================================
CREATE TABLE simmock_ai_actions (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  -- 可空：删项目动作发生时项目内会话已被级联删除，没有会话可归属；
  -- 审计记录需保留以便追溯，不能因会话删除而无法落库。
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
  KEY ix_simmock_ai_actions_user_id (user_id),
  KEY ix_simmock_ai_actions_project_id (project_id),
  KEY ix_simmock_ai_actions_target_id (target_id),
  KEY ix_simmock_ai_actions_payload_digest (payload_digest),
  KEY ix_simmock_ai_actions_conv_target (conversation_id, target_type, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 响应模板历史版本：防修改丢数据，查看/回滚
-- snapshot 为模板完整快照 JSON；source=manual/rollback。
-- ============================================================

CREATE TABLE simmock_example_versions (
  id INT NOT NULL AUTO_INCREMENT,
  example_id INT NOT NULL,
  version_no INT NOT NULL,
  snapshot JSON NOT NULL,
  source VARCHAR(20) NOT NULL DEFAULT 'manual',
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_example_version_no (example_id, version_no),
  KEY ix_simmock_example_versions_created_by (created_by)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 写操作确认票据的消费记录：一次性消费跨 worker / 跨副本
-- 唯一索引 = 「一次性」的全部实现：并发或多副本下第二个插入者拿到
-- 唯一键冲突 → 409，而不是静默双写。票据不属于任何项目/用户，
-- 故无外键。consumed_at 用 BIGINT 存 epoch 秒，GC 按时间窗批量清理。
-- ============================================================

CREATE TABLE simmock_confirm_token_uses (
  id INT NOT NULL AUTO_INCREMENT,
  token VARCHAR(200) NOT NULL,
  consumed_at BIGINT NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_simmock_confirm_token_uses_token (token),
  KEY ix_simmock_confirm_token_uses_consumed_at (consumed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 删除确认票据的版本绑定：跨请求 typed 漂移分类的载体。
-- 只存 sha256(票据原文) + 签发时版本列表（JSON 数组）+ 过期秒；
-- versions_json 只在服务端重建票据上下文时读取，绝不进任何响应体。
-- 无外键；生命周期与票据 TTL 相同（600s），GC 按 expires_at 批量清理。
CREATE TABLE simmock_confirm_token_bindings (
  token_digest CHAR(64) NOT NULL,
  versions_json TEXT NOT NULL,
  expires_at BIGINT NOT NULL,
  PRIMARY KEY (token_digest),
  KEY ix_simmock_confirm_token_bindings_expires_at (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 初始管理员：admin / admin123（登录后请立即修改密码）
INSERT INTO simmock_users (username, password_hash, display_name, is_admin)
VALUES ('admin', '$2b$12$aDkyrLgDt9MzFTQDdu2OSecl/I9Fs/4Qt4QEmSmClBP/bMtvbwXYi', '管理员', 1);

-- ============================================================
-- AI Assistant V2 durable workflow tasks
-- No FK constraints, matching this schema's application-managed cleanup policy.
-- ============================================================
CREATE TABLE simmock_ai_workflow_tasks (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  conversation_id INT NULL,
  project_id INT NULL,
  request_text TEXT NOT NULL,
  context_json JSON NULL,
  goal VARCHAR(1000) NOT NULL,
  summary VARCHAR(2000) NOT NULL DEFAULT '',
  plan_json JSON NOT NULL,
  plan_version INT NOT NULL DEFAULT 1,
  status VARCHAR(32) NOT NULL DEFAULT 'draft',
  -- 任务协议版本：NULL = 早期旧任务（协议 1）；新代码显式写 2。
  -- 刻意无默认值：避免旧任务被错标成新协议。
  protocol_version INT NULL,
  cancel_requested INT NOT NULL DEFAULT 0,
  pause_requested INT NOT NULL DEFAULT 0,
  lease_owner VARCHAR(100) NULL,
  lease_expires_at DATETIME NULL,
  -- 租约 fencing token / 崩溃回收计数（与语义 attempts 独立）
  lease_token VARCHAR(64) NULL,
  crash_count INT NOT NULL DEFAULT 0,
  last_error_code VARCHAR(80) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at DATETIME NULL,
  -- 计划版本与重排提案（revision 用于步骤修改的乐观锁）
  revision INT NOT NULL DEFAULT 1,
  proposed_plan_json JSON NULL,
  proposed_revision INT NULL,
  replan_feedback TEXT NULL,
  replan_error_json JSON NULL,
  replan_target_key VARCHAR(48) NULL,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_workflow_tasks_conversation_id (conversation_id),
  KEY ix_simmock_ai_workflow_tasks_project_id (project_id),
  KEY ix_simmock_ai_workflow_tasks_status (status),
  KEY ix_ai_workflow_user_status_updated (user_id, status, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_workflow_steps (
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
  error_detail JSON NULL,
  attempts INT NOT NULL DEFAULT 0,
  idempotency_key VARCHAR(96) NOT NULL,
  lease_owner VARCHAR(100) NULL,
  lease_expires_at DATETIME NULL,
  -- 领取时轮换；commit_step/heartbeat 以它做条件更新（fencing）
  lease_token VARCHAR(64) NULL,
  crash_count INT NOT NULL DEFAULT 0,
  started_at DATETIME NULL,
  finished_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  -- 审批时的影响摘要与步骤表单正文快照
  impact_digest VARCHAR(64) NULL,
  body_text TEXT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_workflow_idempotency (idempotency_key),
  KEY ix_simmock_ai_workflow_steps_status (status),
  UNIQUE KEY uk_ai_workflow_task_step (task_id, step_key),
  KEY ix_ai_workflow_step_claim (task_id, status, lease_expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_workflow_plan_history (
  id INT NOT NULL AUTO_INCREMENT,
  task_id INT NOT NULL,
  plan_version INT NOT NULL,
  revision INT NOT NULL,
  plan_json JSON NOT NULL,
  reason TEXT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_ai_workflow_plan_history_task (task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- 审批记录：approve 事务唯一的快照落点。
-- task_id 可空、零外键；索引非唯一——同 ordinal 多次 approve 各留一条。
-- ============================================================
CREATE TABLE simmock_ai_workflow_approval_records (
  id INT NOT NULL AUTO_INCREMENT,
  task_id INT NULL,
  step_key VARCHAR(48) NOT NULL,
  effect_ordinal INT NOT NULL DEFAULT 0,
  approval_digest VARCHAR(64) NOT NULL,
  input_digest VARCHAR(64) NOT NULL,
  preview_digest VARCHAR(64) NOT NULL,
  target_snapshot_digest VARCHAR(64) NOT NULL,
  permission_snapshot_digest VARCHAR(64) NOT NULL,
  plan_revision INT NOT NULL,
  approved_by INT NOT NULL,
  approved_at DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY ix_ai_approval_record_slot (task_id, step_key, effect_ordinal)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================
-- Effect Ledger：effects / scopes / generations。
-- 三张表全部零外键；task_id 可空，删任务由应用层显式置 NULL。
-- 唯一索引：identity / scope / generation token / generation slot。
-- ============================================================
CREATE TABLE simmock_ai_workflow_effect_scopes (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  effect_scope_key VARCHAR(64) NOT NULL,
  active_effect_id INT NULL,
  epoch INT NOT NULL DEFAULT 0,
  state_version INT NOT NULL DEFAULT 1,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_effect_scope (user_id, effect_scope_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_workflow_effects (
  id INT NOT NULL AUTO_INCREMENT,
  effect_identity VARCHAR(64) NOT NULL,
  task_id INT NULL,
  step_key VARCHAR(48) NOT NULL,
  effect_ordinal INT NOT NULL DEFAULT 0,
  generation INT NOT NULL DEFAULT 0,
  tool_name VARCHAR(120) NULL,
  input_digest VARCHAR(64) NOT NULL,
  state VARCHAR(32) NOT NULL DEFAULT 'prepared',
  attempt_no INT NOT NULL DEFAULT 0,
  scope_epoch INT NOT NULL DEFAULT 0,
  dispatch_owner_token VARCHAR(64) NULL,
  external_deadline_at DATETIME NULL,
  reconcile_kind VARCHAR(32) NULL,
  approval_record_id INT NULL,
  effect_scope_key VARCHAR(64) NOT NULL,
  user_id INT NULL,
  conversation_id INT NULL,
  dispatched_at DATETIME NULL,
  finished_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_effect_identity (effect_identity),
  KEY ix_ai_effect_state (state),
  KEY ix_ai_effect_scope_key (effect_scope_key),
  KEY ix_ai_effect_external_deadline_at (external_deadline_at),
  KEY ix_ai_effect_scope_state (user_id, effect_scope_key, state),
  KEY ix_ai_effect_slot (task_id, step_key, effect_ordinal, generation)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE simmock_ai_workflow_effect_generations (
  id INT NOT NULL AUTO_INCREMENT,
  task_id INT NULL,
  step_key VARCHAR(48) NOT NULL,
  effect_ordinal INT NOT NULL DEFAULT 0,
  from_generation INT NOT NULL,
  token VARCHAR(64) NOT NULL,
  approval_record_id INT NULL,
  confirmation_digest VARCHAR(64) NOT NULL,
  reason VARCHAR(32) NOT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ai_effect_generation_token (token),
  UNIQUE KEY uk_ai_effect_generation_slot (task_id, step_key, effect_ordinal, from_generation)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 统一存储对象表（资源库 / 头像 / AI 图片 / 评论图片公共对象表）。
-- 零外键；source=local|s3|db 的白名单由服务层校验（不建 CHECK）。
-- content_b64 仅 db 后端使用；sha256 保持普通索引，(source, sha256) 唯一约束防并发重复。
CREATE TABLE simmock_storage_objects (
  id INT NOT NULL AUTO_INCREMENT,
  source VARCHAR(8) NOT NULL DEFAULT 'local',
  storage_key VARCHAR(500) NULL,
  thumb_key VARCHAR(500) NULL,
  content_b64 MEDIUMTEXT NULL,
  mime VARCHAR(100) NOT NULL,
  size_bytes BIGINT NOT NULL DEFAULT 0,
  thumb_size_bytes BIGINT NOT NULL DEFAULT 0,
  sha256 VARCHAR(64) NOT NULL,
  width INT NULL,
  height INT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_storage_objects_sha256 (sha256),
  KEY ix_simmock_storage_objects_thumb_key (thumb_key(64)),
  UNIQUE KEY uq_simmock_storage_objects_source_sha256 (source, sha256)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- AI 图片表（业务行只引用统一存储对象）。
-- 零外键：object_id / thumb_object_id 只存 id，级联由应用层保证。
-- expires_at 是 TTL 清理的唯一依据（上传时写 now + 保留天数）。
CREATE TABLE simmock_ai_images (
  id INT NOT NULL AUTO_INCREMENT,
  user_id INT NOT NULL,
  conversation_id INT NULL,
  message_id INT NULL,
  object_id INT NOT NULL,
  thumb_object_id INT NULL,
  expires_at DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_simmock_ai_images_user_id (user_id),
  KEY ix_simmock_ai_images_conversation_id (conversation_id),
  KEY ix_simmock_ai_images_message_id (message_id),
  KEY ix_simmock_ai_images_object_id (object_id),
  KEY ix_simmock_ai_images_thumb_object_id (thumb_object_id),
  KEY ix_simmock_ai_images_expires_at (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 用户级 AI 操作权限。四项默认全关，一用户一行，零外键。
-- 缺行不落库；读异常与字段脏值在服务端按全关处理。
-- ============================================================
CREATE TABLE simmock_user_ai_permissions (
  user_id INT NOT NULL,
  allow_create TINYINT(1) NOT NULL DEFAULT 0,
  allow_update TINYINT(1) NOT NULL DEFAULT 0,
  allow_delete TINYINT(1) NOT NULL DEFAULT 0,
  allow_datasource_query TINYINT(1) NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
