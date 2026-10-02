# 易摹 SimMock 部署指南

## 你需要准备什么

- 一台服务器（Linux x86\_64 或 arm64），装好 Docker
- 一个 MySQL（5.7.8+ / 8.0，需要 JSON 类型支持）

---

## 第一步：MySQL 建库

```sql
CREATE DATABASE IF NOT EXISTS mockapi CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'mockuser'@'%' IDENTIFIED BY 'your-password-here';
GRANT ALL PRIVILEGES ON mockapi.* TO 'mockuser'@'%';
FLUSH PRIVILEGES;
```

> 也可部署到已有的共享库（如 `pwms_dev`），表名统一带 `mockplat_` 前缀不会与其它应用冲突。账号只要有该库的 CREATE / ALTER / INDEX / INSERT / SELECT / UPDATE / DELETE 权限即可——**不需要 REFERENCES 权限**，DDL 不创建外键。

---

## 第二步：建表与初始化管理员（执行 DDL）

> 镜像启动时**不再自动建表**，需要你手动执行下面这段 DDL。它会创建全部 8 张表（表名统一带 `mockplat_` 前缀），并插入一个初始管理员账号：用户名 `admin` / 密码 `admin123`（**登录后请立即修改密码**）。
>
> 为兼容无 REFERENCES 权限的共享库账号，DDL **不创建外键约束**；删除项目 / 删除用户的级联清理由应用层保证（`app/services/cascade.py`），行为与有外键时一致。

用对该库有权限的账号连接后整段执行；也可直接用仓库根目录的 `mockapi_schema.sql`：

```bash
mysql -h MySQL-IP -P 3306 -u your-user -p 你的库 < mockapi_schema.sql
```

```sql
-- ============ 易摹 SimMock 建表脚本（MySQL 5.7.8+ / 8.0）============
-- 表名统一 mockplat_ 前缀；不建外键（兼容无 REFERENCES 权限的账号）；
-- 级联删除由应用层保证。可重复执行（先 DROP IF EXISTS 再 CREATE）。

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
```

> 想换默认账号/密码：可修改上面 INSERT 的用户名，或用 bcrypt 重新生成 `password_hash` 替换；也可建表后在容器内另建管理员：`docker exec mockapi-app python -m app.cli init-admin <用户名> <密码>`。

---

## 第三步：创建数据库连接配置文件

在宿主机上创建一个文件，写入 MySQL 连接串。这个文件不会打包进镜像，
只在 `docker run` 时只读挂载进容器，`docker inspect` 和 `ps` 都看不到内容。

```bash
# 创建配置目录
mkdir -p /opt/mockapi/secrets

# 写入连接串（改成你的实际信息）
echo 'mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/你的库名' > /opt/mockapi/secrets/db_url

# 只允许 root 读取
chmod 600 /opt/mockapi/secrets/db_url
```

> 部署成功后，这个文件可以安全删除。
> 注意：如果后续需要 `docker rm` 后重新 `docker run` 重建容器，需要文件还在。
> `docker restart` 不需要。

---

## 第四步：部署

### 在线部署（服务器有网）

```bash
# 1) 上传代码
scp -r /path/to/Ww-MockPlatfrom user@your-server:/opt/mockapi

# 2) 构建镜像
cd /opt/mockapi
docker build -t mockapi-platform:latest .

# 3) 一条命令启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 4) 验证
curl http://localhost/api/v1/health
# 浏览器 → http://你的服务器IP，用 admin / admin123 登录
```

> 启动前请确认已完成第一步建库 + 第二步建表，否则容器连上数据库后会因表不存在而报错。

---

### 离线部署

适用于目标服务器无网络。

#### 在开发机上打包

```bash
cat > pack-for-offline.sh << 'SCRIPT'
#!/usr/bin/env bash
# 用法: ./pack-for-offline.sh [目标架构]
# 架构可选: amd64(默认/Intel) | arm64(ARM/苹果M/树莓派)
set -euo pipefail
ARCH="${1:-amd64}"
echo "=== 目标架构: linux/${ARCH} ==="

# 构建
docker build --platform linux/${ARCH} -t mockapi-platform:latest .

# 导出
docker save mockapi-platform:latest | gzip > mockapi-platform-${ARCH}.tar.gz

echo "=== 完成: mockapi-platform-${ARCH}.tar.gz ==="
SCRIPT
chmod +x pack-for-offline.sh

# 打包
./pack-for-offline.sh amd64     # Intel 服务器
# 或
./pack-for-offline.sh arm64     # ARM 服务器
```

#### 在目标服务器部署

```bash
# 1) 拷贝镜像和建表脚本到服务器
scp mockapi-platform-amd64.tar.gz.bak mockapi_schema.sql user@server:/opt/mockapi/

# 2) 导入镜像
cd /opt/mockapi
docker load < mockapi-platform-amd64.tar.gz.bak

# 3) 建库 + 建表（先完成第一、二步）
mysql -h MySQL-IP -P 3306 -u your-user -p 你的库 < mockapi_schema.sql

# 4) 启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 5) 验证
curl http://localhost/api/v1/health
# 浏览器 → http://你的服务器IP，用 admin / admin123 登录
```

---

## 安全与 TLS（HTTPS）

默认情况下容器以 HTTP 运行（便于本地开发与调试）。**生产内网部署强烈建议开启 TLS**，
否则登录密码、JWT Token 等敏感信息会以明文在网络上传输。

### 开启 TLS（自签名证书，开箱即用）

```bash
docker run -d \
  --name mockapi-app \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  -e MOCKAPI_TLS_ENABLED=true \
  mockapi-platform:latest
```

- 未提供证书时，`docker-entrypoint.sh` 会自动生成一张自签名证书（10 年有效期），
  持久化到 volume（`/app/data/tls.crt`、`/app/data/tls.key`）。
- 访问地址改为 `https://你的服务器IP`；浏览器会提示证书不受信任，点「继续」即可
  （自签名证书的固有行为，内网可接受）。

### 使用正式证书（推荐）

把证书和私钥挂载进容器并指定路径：

```bash
docker run -d \
  --name mockapi-app \
  -p 443:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  -e MOCKAPI_TLS_ENABLED=true \
  -e MOCKAPI_TLS_CERT=/app/certs/server.crt \
  -e MOCKAPI_TLS_KEY=/app/certs/server.key \
  -v /opt/mockapi/certs:/app/certs:ro \
  mockapi-platform:latest
```

### 相关环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_TLS_ENABLED` | `false` | 是否启用 TLS（HTTPS） |
| `MOCKAPI_TLS_CERT` | `/app/data/tls.crt` | 证书路径；留空自动生成自签名证书 |
| `MOCKAPI_TLS_KEY` | `/app/data/tls.key` | 私钥路径；留空自动生成 |
| `MOCKAPI_TLS_HOST` | `localhost` | 自签名证书的 CN / SAN 主机名 |
| `MOCKAPI_LOGIN_RATE_LIMIT` | `10/minute` | 登录限流，防暴力破解 |
| `MOCKAPI_CORS_ORIGINS` | 空 | 跨域来源白名单，逗号分隔；同源部署留空 |
| `MOCKAPI_CONFIRM_SECRET_FILE` | `/app/data/confirm_secret` | 写操作确认票据的签名密钥落盘位置；未设 `MOCKAPI_CONFIRM_SECRET` 时自动生成并写入该文件 |

### 已内置的安全措施

- 密码 bcrypt 哈希存储；JWT 密钥强制 ≥32 字符
- 登录接口限流（默认每 IP 每分钟 10 次），防暴力破解
- 登录失败统一返回「用户名或密码错误」，避免账号枚举
- 安全响应头：`X-Content-Type-Options`、`X-Frame-Options: DENY`、
  `Content-Security-Policy: frame-ancestors 'none'`、`Referrer-Policy`、
  `Permissions-Policy`；HTTPS 下额外下发 `Strict-Transport-Security`
- CORS fail-closed：配置异常时不再回退到 `*` + 凭证的危险组合
- 数据源密码 / AI 配置 api_key 经 secret_box（Fernet）对称加密落库，数据库里存的是密文，接口不回显明文（见下方「加密主密钥」）
- SSRF 防护：模板 `http_get/http_post` 内置函数只允许 http/https + 公网 host，阻断私网/回环/保留/CGNAT 网段，并对明文 http 直连已解析 IP 防 DNS 重绑
- `/mock/*` 响应不加平台安全头，保证 Mock 引擎响应保真
- 写操作的红色确认框用「确认票据」把「你确认的行数」与「实际执行的语句」绑死：
  票据同时绑 **SQL + 数据源 + 绑定参数**，且**一次性消费**（同一张票重复提交 →
  409，不会写第二次）。一次性由数据库唯一索引保证，**跨 worker / 跨副本都成立**。

> **多副本 / 多 worker 部署**：票据的签名密钥默认每个进程各生成一份，
> **多副本之间互相验不过**（用户只会看到「确认票据无效或已失效」）。
> 用上面挂 volume 的 `docker run` 时 `docker-entrypoint.sh` 会把密钥落到
> `/app/data/confirm_secret`，**多副本天然共享**；若绕开 entrypoint 直接
> `uvicorn --workers N`、或跑多个容器且不共享 volume，请显式给所有副本配同一个
> `MOCKAPI_CONFIRM_SECRET` —— 否则服务会**拒绝启动**并说明原因
> （宁可启动失败，也不要静默半坏）。

---

## 配置说明

连接串写在 `/opt/mockapi/secrets/db_url` 文件里（第三步创建），格式：

```
mysql+aiomysql://用户名:密码@MySQL-IP:3306/数据库名
```

| 字段 | 示例 | 说明 |
|------|------|------|
| 用户名 | `mockuser` | MySQL 用户名 |
| 密码 | `your-password` | MySQL 密码 |
| MySQL-IP | `10.0.0.5` | MySQL 服务器地址 |
| 端口 | `3306` | MySQL 端口 |
| 数据库 | `mockapi` | 数据库名 |

> 也兼容旧方式 `-e MOCKAPI_DB_URL=...`，但文件方式更安全。

改端口的话改 `-p`：比如 `-p 6080:80` 外部用 6080 访问。

其余自动处理：
- JWT 密钥自动生成，持久化在 volume 里
- 静态资源内嵌在镜像里

> 数据库表需在部署前手动执行 DDL 创建（见第二步），镜像启动不再自动迁移。
> 这一步执行最新的 `mockapi_schema.sql`，已包含数据银行与 AI 助手的全部新表。

### 加密主密钥（可选独立配置）

数据源密码、AI 配置 api_key 等敏感字段由 secret_box（Fernet）加密落库，默认用
`MOCKAPI_JWT_SECRET` 派生密钥（向后兼容既有数据，**零迁移**）。生产建议额外独立配置：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_ENC_MASTER_KEY` | 空（回退 jwt_secret） | 静态加密主密钥；若配置，则数据用该密钥加密 |
| `MOCKAPI_ENC_LEGACY_KEYS` | 空 | 逗号分隔的历史主密钥。轮换主密钥后，把旧密钥填此即可继续解密历史密文（无需重录数据源） |

> 注意：老数据若无 legacy 又仅依赖旧密钥，换主密钥后历史密文将解不开——请务必把旧主密钥保留在 `MOCKAPI_ENC_LEGACY_KEYS` 再做轮换。

### AI 助手与数据银行（可选功能）

- **AI 助手**：三方式生效优先级 = **项目激活配置 > 公共激活配置 > 环境变量兜底**。
  生产推荐在平台「数据银行 → AI 配置」界面配置 OpenAI 兼容供应商（base_url / api_key / model，
  支持 DeepSeek、通义千问、GLM、Kimi 等），无需改部署；api_key 加密落库。
  若只想快速跑通，也可用环境变量 `MOCKAPI_AI_BASE_URL` / `MOCKAPI_AI_API_KEY` / `MOCKAPI_AI_MODEL`
  兜底。自托管 LLM（Ollama/vLLM 指向内网/127.0.0.1）需管理员显式设
  `MOCKAPI_AI_ALLOW_PRIVATE_URLS=true`（默认关闭，防 SSRF）。
- **数据银行**：数据源 / 操作资产 / 变量均在平台界面管理，无需部署配置；数据源密码加密落库。
- **响应模板历史版本**已启用：每次保存自动生成快照，可查看/回滚，每模板保留最近 50 版。

### 资源库（图片/资源响应）部署项

资源库里上传的文件以 **base64 文本**存进 MySQL 的 `MEDIUMTEXT` 列（自包含、不引对象存储）。
这带来四个部署项，前两个不配就会在**上传大文件时**才暴露：

| 项 | 要求 | 不配的后果 |
|---|---|---|
| MySQL `max_allowed_packet` | ≥ **16M** | 接近上限的 base64 INSERT 被服务端拒绝，连接被掐，表现为上传报网络错误 / `MySQL server has gone away` |
| 反向代理请求体上限 | nginx 写 `client_max_body_size 12m;`（覆盖页面路径；脚本直连批量上传要按份数放大，见下） | nginx 默认 1m，请求**到不了 FastAPI**，浏览器只看到 413，平台里查不到任何记录 |
| Python 依赖 | `python-multipart` | FastAPI 收 multipart 表单必需，已写进 `backend/pyproject.toml`，正常构建镜像时已装好 |
| 备份体积 | 备份 ≈ 原件 ×1.33 | 按原件体积估的磁盘/备份空间不够 |

说明与自查：

- **`max_allowed_packet` 必须显式确认**：本文件开头写的支持范围是 MySQL 5.7.8+ / 8.0，
  而这个变量的默认值**随版本走**（5.7 是 4MB 量级、8.0 已到 64MB 量级）——同一份部署脚本
  在两个版本上的行为完全不同。**别按版本号推断**，上线前查一次实际值：

  ```sql
  SHOW VARIABLES LIKE 'max_allowed_packet';
  ```

  需要持久化时写进 MySQL 配置文件的 `[mysqld]` 段：`max_allowed_packet = 64M`。

- **16M 的由来**：单文件上限 11MB 编码后是 15379116 字节，距 16M（16777216）还剩
  约 1.33MB 给 INSERT 语句其余部分，所以 16M 是一个有余量的整数档。

- **单文件上限为什么是 11MB 而不是 12MB**：`MEDIUMTEXT` 单行上限 16777215 字节，
  12MB 文件编码后正好 16777216 字节，**超 1 字节**，插不进去。所以管理员在
  「系统设置 → 资源限制」里能调到的最大值就是 11MB，不要往上调。
  （上面那个 `12m` 与这个 11MB 不冲突：12m 是给 11MB 的文件留出 multipart 边界的余量。）

- **12m 只覆盖页面路径，直接调批量接口要按份数放大**：上传接口收的是文件**列表**，
  单次请求的文件数上限可在「系统设置 → 资源限制」调到 50。两者相乘，单请求最大可达
  **50 × 11MB = 550MB**，12m 会把这种合法请求打成 413。资源库页自己是一次传一个
  （逐个串行），所以 12m 对界面路径够用；**只有**你用脚本直连接口做批量上传时，
  才需要按 `单次上传文件数 × 单文件上限` 放大这一项。

- **反向代理那一项与默认部署无关**：上面「在线部署」第 3 步的 `docker run -p 80:80`
  前面没有代理，不受这个限制。**只有**你在前面加了 nginx / OpenResty / Traefik 之类的
  反向代理时才需要改——那才是生产上常见的形态，而它的默认值（1m）远小于平台自己的 11MB 上限。

#### 一条由部署形态决定的界面行为：调用日志里的「查看图片」指纹核对

调用日志只存图片的摘要（`Content-Type · 字节数 · sha256 前 8 位`），不存图片正文，
点「查看图片」时现取**当前**模板的内容再算指纹比对。要算指纹，浏览器需要
`crypto.subtle`，而它**只在 secure context 下存在**（HTTPS，或 `localhost`）。

所以在上面那个默认部署形态（`-p 80:80` + `http://你的服务器IP`）下，
`crypto.subtle` 不存在，界面显示「无法核对是否变更（当前环境不支持计算指纹）」，
也就是「有没有变过」这一项**核对不了**。这是默认部署下的常态，不是故障。

另外：**自签名证书不算**。开启上面「安全与 TLS」一节的自签名 HTTPS 后，
浏览器点「继续」也不构成 secure context，现象完全一样。

想让指纹核对真正生效，必须是浏览器认可的 secure context，即受信任证书的 HTTPS
（见「安全与 TLS → 使用正式证书」）。在此之前，界面不会谎称「没变」——
它明说核对不了。

---

## 多架构交叉打包

### Intel Mac → ARM 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh arm64
```

### ARM Mac（M系列）→ Intel 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh amd64
```

验证架构：
```bash
docker inspect mockapi-platform:latest | grep Architecture
```

---

## 常用命令

```bash
# 查看日志
docker logs -f mockapi-app

# 重启
docker restart mockapi-app

# 停止
docker stop mockapi-app

# 停止并删除
docker rm -f mockapi-app

# 启动（停止后）
docker start mockapi-app

# 重新构建
docker build -t mockapi-platform:latest .
```
