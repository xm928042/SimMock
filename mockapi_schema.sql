-- ============================================================
-- Mock API Platform 建表脚本（MySQL 5.7.8+ / 8.0）
-- 表名统一 mockplat_ 前缀，避免与同一数据库内其它应用冲突。
-- 为兼容无 REFERENCES 权限的共享库账号，本脚本不创建外键约束；
-- 删除项目 / 删除用户的级联清理由应用层保证（见 app/services/cascade.py）。
-- 用法：连接到目标库（如 pwms_dev）后整段执行；可重复执行（先 DROP IF EXISTS）。
-- 初始管理员：admin / admin123（登录后请立即修改密码）
-- ============================================================

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS mockplat_audit_logs;
DROP TABLE IF EXISTS mockplat_request_logs;
DROP TABLE IF EXISTS mockplat_api_examples;
DROP TABLE IF EXISTS mockplat_apis;
DROP TABLE IF EXISTS mockplat_directories;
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
  owner_id INT NOT NULL,
  is_public TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_projects_code (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_project_members (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  role VARCHAR(20) NOT NULL DEFAULT 'member',
  joined_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_mockplat_project_user (project_id, user_id)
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
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_apis_project_id (project_id),
  KEY ix_mockplat_apis_directory_id (directory_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_api_examples (
  id INT NOT NULL AUTO_INCREMENT,
  api_id INT NOT NULL,
  name VARCHAR(100) NOT NULL DEFAULT '默认响应',
  match_headers JSON NULL,
  match_query JSON NULL,
  match_body JSON NULL,
  status_code INT NOT NULL DEFAULT 200,
  response_headers JSON NULL,
  response_body MEDIUMTEXT NULL,
  response_format VARCHAR(16) NULL,
  response_delay INT NOT NULL DEFAULT 0,
  delay_strategy VARCHAR(20) NOT NULL DEFAULT 'none',
  delay_min INT NULL,
  delay_max INT NULL,
  is_default TINYINT(1) NOT NULL DEFAULT 0,
  sort_order INT NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
  request_body TEXT NULL,
  response_status INT NULL,
  response_headers JSON NULL,
  response_body TEXT NULL,
  latency_ms INT NULL,
  client_ip VARCHAR(50) NULL,
  matched_rule VARCHAR(100) NULL,
  created_at DATETIME NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_request_logs_project_id (project_id),
  KEY ix_mockplat_request_logs_api_id (api_id),
  KEY ix_mockplat_request_logs_created_at (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE mockplat_audit_logs (
  id BIGINT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  user_id INT NULL,
  username VARCHAR(50) NOT NULL,
  action VARCHAR(20) NOT NULL,
  resource_type VARCHAR(20) NOT NULL,
  resource_id INT NULL,
  resource_name VARCHAR(200) NULL,
  snapshot_before JSON NULL,
  snapshot_after JSON NULL,
  created_at DATETIME NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY ix_mockplat_audit_logs_project_id (project_id),
  KEY ix_mockplat_audit_logs_created_at (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 初始管理员：admin / admin123（登录后请立即修改密码）
INSERT INTO mockplat_users (username, password_hash, display_name, is_admin)
VALUES ('admin', '$2b$12$aDkyrLgDt9MzFTQDdu2OSecl/I9Fs/4Qt4QEmSmClBP/bMtvbwXYi', '管理员', 1);
