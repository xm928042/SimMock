# SimMock 部署指南

[English](DEPLOY.en.md) | 简体中文

本文档适用于 **SimMock** 生产单容器部署。数据库表结构设计、41 张业务表说明与分区维护详见 [数据库文档](docs/database.md)。

## 前置条件

- 一台服务器（Linux x86\_64 或 arm64），已安装 Docker
- **MySQL 8.0+**（日志统计分位数依赖窗口函数，5.7 不支持；需 JSON 与 RANGE 分区支持）

---

## 第一步：MySQL 建库

```sql
CREATE DATABASE IF NOT EXISTS simmock CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'mockuser'@'%' IDENTIFIED BY 'your-password-here';
GRANT ALL PRIVILEGES ON simmock.* TO 'mockuser'@'%';
FLUSH PRIVILEGES;
```

- **建议统一设为 UTC 时区**（`--default-time-zone='+00:00'` 或配置文件 `default-time-zone = '+00:00'`）：应用侧以 UTC 写入时间，保持数据库默认时区一致可避免时间偏移。
- **共享库兼容性**：所有表名均带 `simmock_` 前缀。建表脚本 [simmock_schema.sql](simmock_schema.sql) **不创建外键约束**，数据库账号无需 `REFERENCES` 权限（级联清理由应用层 `app/services/cascade.py` 保证），且不使用任何外部元数据表。

---

## 第二步：初始化表结构与管理员

镜像启动时**不自动建表**，仓库根目录的 [simmock_schema.sql](simmock_schema.sql) 是唯一初始化建表脚本（保留文件开头的 `SET NAMES utf8mb4;` 以避免中文注释和默认显示名乱码）。脚本会创建 41 张 `simmock_*` 业务表并写入初始管理员 `admin` / `admin123`（**登录后请立即修改密码**）。

```bash
mysql -h MySQL-IP -P 3306 -u your-user -p simmock < simmock_schema.sql
```

> ⚠️ **仅用于首次建库或空库重建**
> `simmock_schema.sql` 开头包含 `DROP TABLE IF EXISTS`（先清空后重建），**严禁对已有业务数据的存量库执行**。后续版本升级请参见 [数据库文档](docs/database.md) 先备份再按增量 SQL 变更。

如需额外创建管理员账号，可在容器启动后执行：

```bash
docker exec simmock-app sh -c \
  'SIMMOCK_JWT_SECRET=$(cat /app/data/jwt_secret) \
   python -m app.cli init-admin <用户名> <密码>'
```

> **关于 `docker exec` 与 `SIMMOCK_JWT_SECRET`**：默认部署未显式传入 `-e SIMMOCK_JWT_SECRET` 时，`docker-entrypoint.sh` 会自动生成并持久化到 `/app/data/jwt_secret`，但该变量不会继承到 `docker exec` 新进程，因此 CLI 命令需通过 `sh -c` 读取（数据库连接配置 `-e SIMMOCK_DB_URL_FILE` 已在容器环境中，无需额外传）。若启动时已显式传入 `-e SIMMOCK_JWT_SECRET=...`，直接运行 `docker exec simmock-app python -m app.cli ...` 即可。

---

## 第三步：创建数据库连接配置文件

在宿主机创建连接文件，通过只读挂载传入容器，避免密钥出现在 `docker inspect` 或进程参数中：

```bash
mkdir -p /opt/simmock/secrets
echo 'mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/simmock' > /opt/simmock/secrets/db_url
chmod 600 /opt/simmock/secrets/db_url
```

> 容器每次启动或 `docker restart` 都会重新读取 `/app/secrets/db_url`，请在容器整个生命周期内保留该文件（通过 `chmod 600` 与 `:ro` 只读挂载保护，勿删除）。

---

## 第四步：部署

### 在线部署

```bash
# 1) 上传代码并构建镜像
scp -r /path/to/SimMock user@your-server:/opt/simmock
cd /opt/simmock
docker build -t simmock-platform:latest .

# 2) 启动容器（前置需完成建库、建表与 db_url 文件创建）
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 80:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  simmock-platform:latest

# 3) 验证数据库连接、服务版本与表结构
curl -f http://localhost/api/v1/health/ready
mysql -h MySQL-IP -P 3306 -u your-user -p simmock -e \
  "SELECT COUNT(*) AS business_tables FROM information_schema.tables
     WHERE table_schema = DATABASE() AND table_name LIKE 'simmock\_%';"
```

> `/api/v1/health` 仅做存活检查（liveness），`/api/v1/health/ready` 校验数据库连通性、渲染池与日志队列（正常返回 HTTP 200 及就绪状态）。上线前请确认 `business_tables = 41`，随后访问 `http://你的服务器IP` 使用 `admin / admin123` 登录并改密。

### 离线部署

适用于无公网环境，使用根目录脚本打包镜像：

```bash
# 开发机打包（按目标服务器选择 amd64 或 arm64）
./pack-for-offline.sh amd64

# 拷贝镜像包与建表脚本到目标服务器
scp simmock-platform-amd64.tar.gz simmock_schema.sql user@server:/opt/simmock/

# 目标服务器导入镜像
cd /opt/simmock
docker load < simmock-platform-amd64.tar.gz
```

导入镜像后，按前文完成「建库 → 导入 `simmock_schema.sql` → 创建 `db_url` → `docker run` → 健康与表结构验证」即可。

---

## 安全与 TLS（HTTPS）

默认以 HTTP 运行，生产部署建议开启 TLS，防止登录凭据与 JWT Token 明文传输。

### 开启 TLS（自签名证书）

```bash
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 443:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  -e SIMMOCK_TLS_ENABLED=true \
  simmock-platform:latest
```

未指定证书时，entrypoint 会自动生成 10 年有效期的自签名证书并持久化至 `/app/data/tls.crt` 与 `/app/data/tls.key`。若保留 `-p 80:80`，浏览器需显式带上 `:80`（`https://服务器IP:80`）；改为 `-p 443:80` 可直接通过 `https://服务器IP` 访问。

### 使用正式证书（推荐）

```bash
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 443:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -v /opt/simmock/certs:/app/certs:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  -e SIMMOCK_TLS_ENABLED=true \
  -e SIMMOCK_TLS_CERT=/app/certs/server.crt \
  -e SIMMOCK_TLS_KEY=/app/certs/server.key \
  simmock-platform:latest
```

### 安全与网络环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SIMMOCK_TLS_ENABLED` | `false` | 是否启用 HTTPS |
| `SIMMOCK_TLS_CERT` | 空 | 正式证书路径（为空且开启 TLS 时由 entrypoint 生成 `/app/data/tls.crt`） |
| `SIMMOCK_TLS_KEY` | 空 | 正式私钥路径（为空且开启 TLS 时由 entrypoint 生成 `/app/data/tls.key`） |
| `SIMMOCK_TLS_HOST` | `localhost` | 自签名证书 CN / SAN 主机名（仅 entrypoint 读取） |
| `SIMMOCK_PORT` | `80` | 容器内监听端口，同时用于 `HEALTHCHECK`（仅 entrypoint 读取） |
| `SIMMOCK_LOGIN_RATE_LIMIT` | `10/minute` | 登录限流阈值 |
| `SIMMOCK_CORS_ORIGINS` | 空 | 跨域允许来源，逗号分隔；同源部署保持为空 |
| `SIMMOCK_CONFIRM_SECRET` | 空 | 写操作确认票据签名密钥；多副本或 `--workers > 1` 时必填或共用 `/app/data` |
| `SIMMOCK_CONFIRM_SECRET_FILE` | `/app/data/confirm_secret` | 未设 `SIMMOCK_CONFIRM_SECRET` 时由 entrypoint 自动持久化密钥的位置 |

### 已内置的安全护栏

- **身份与凭据**：密码使用 bcrypt 哈希，JWT 密钥强制 ≥ 32 字符；登录限流且失败提示统一，防账号枚举；CORS 采用 fail-closed 策略。
- **静态加密与安全头**：数据源密码、AI `api_key` 与 S3 凭据经 `secret_box`（Fernet）加密落库；平台接口下发 `X-Content-Type-Options`、`X-Frame-Options: DENY`、`Referrer-Policy`、`Permissions-Policy`、`CSP frame-ancestors 'none'` 及 HTTPS 下的 HSTS。
- **Mock 响应保真与 XSS 防护**：`/mock/*` 响应保留自定义响应头与 `Content-Type`，同时强制覆盖注入 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer` 与禁脚本 CSP（防止同源 `text/html` Mock 窃取登录态）。
- **写操作确认票据与多副本**：高危写操作需一次性确认票据（数据库唯一索引保证不重放）。单容器多 worker（`WEB_CONCURRENCY` / `--workers > 1`）时未配 `SIMMOCK_CONFIRM_SECRET` 会启动失败；多容器部署若未共享同一 `/app/data` 数据卷，务必为所有副本配置相同的 `SIMMOCK_CONFIRM_SECRET`。

---

## 配置与进阶运维

### 加密主密钥

敏感配置默认使用 `SIMMOCK_JWT_SECRET` 派生密钥。如需独立加密密钥或轮换：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SIMMOCK_ENC_MASTER_KEY` | 空（回退 JWT 密钥） | 独立静态加密主密钥 |
| `SIMMOCK_ENC_LEGACY_KEYS` | 空 | 逗号分隔的历史主密钥；轮换主密钥时保留旧密钥在此，即可继续解密存量密文 |

### 统一出站安全策略（SSRF 防护）

AI 调用、模板 `http_get`/`http_post`、数据银行 HTTP/数据库源、未命中透传与 S3 存储共用统一出站守门（`app/services/outbound_guard.py`），支持对 HTTP/HTTPS（含 SNI）直连解析 IP 防 DNS 重绑：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SIMMOCK_OUTBOUND_ALLOW_PRIVATE` | `false` | 是否允许访问内网/环回/保留/CGNAT 网段 |
| `SIMMOCK_OUTBOUND_ALLOWLIST` | 空 | 逗号分隔允许列表（IP / CIDR / 域名及可选 `:端口`，IPv6 用 `[::1]:8080`，禁 `/0`） |
| `SIMMOCK_OUTBOUND_DENYLIST` | 空 | 逗号分隔禁止列表（最高优先级，对公网与内网均生效） |
| `SIMMOCK_SQLITE_DATA_DIR` | 空 | SQLite 数据源允许的目录限制 |

判定优先级：**`outbound_denylist` 优先拦截 > 公网未命中黑名单直接放行 > 内网须同时开启 `outbound_allow_private` 且命中 `outbound_allowlist`（白名单为空一律拒绝，fail-closed）**。平台「系统设置 → 出站安全」中保存的值优先于环境变量。

> **AI 助手与数据银行**：AI 配置分为「系统配置」与「个人配置」，全部在平台界面维护；内网自托管 LLM（如 Ollama / vLLM）需通过上述出站策略放行，需要出口代理时可配置 `SIMMOCK_AI_PROXY_URL` 或在「系统设置」中配置。

### 认证、请求体上限与性能调优

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SIMMOCK_JWT_EXPIRES_MIN` | `720` | 登录 JWT 有效期（分钟） |
| `SIMMOCK_BCRYPT_ROUNDS` | `12` | bcrypt 成本因子 |
| `SIMMOCK_TEMPLATE_RATE_LIMIT` | `600/minute` | 模板调试/渲染限流 |
| `SIMMOCK_TEMPLATE_MAX_BODY_MB` | `8` | 模板接口单次请求体上限（MB） |
| `SIMMOCK_MAX_REQUEST_BODY_MB` | `0` | 全局请求体上限（MB，`0` 表示不限制） |

高并发压测下的渲染进程池（`SIMMOCK_RENDER_WORKERS` / `SIMMOCK_STATIC_RENDER_CACHE_*`）、Mock 缓存、限流闸门及异步批量日志参数，完整说明见 [docs/user-manual.md](docs/user-manual.md) §21。

### 监控指标（Prometheus `/metrics`）

端点 `GET /metrics`（无 `/api/v1` 前缀）返回 Prometheus 文本格式，采用 **fail-closed**：未设置 `SIMMOCK_METRICS_TOKEN` 时直接返回 `404`。

- 启用方式：启动容器时加入 `-e SIMMOCK_METRICS_TOKEN='<高强度随机串>'`（该变量由路由直接读取，修改后需重建容器生效）。
- 抓取验证：
  ```bash
  curl -fsS -H "Authorization: Bearer <token>" http://localhost/metrics | head
  ```

### 请求日志分区滚动维护（建议每月执行）

`simmock_request_logs` 按月分区，DDL 预建至 `2028-12`（及末尾 `pmax` 兜底分区）。建议从部署起配置月度 cron 执行容器内维护脚本，提前补足未来 12 个月分区，避免数据落入 `pmax` 导致查询退化（详细说明见 [数据库文档 §4.1](docs/database.md#41-simmock_request_logs-按月分区维护)）：

```bash
# 预览变更（不落库）
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --dry-run

# 实际执行（补足未来 12 个月；支持通过环境变量自动读取 SIMMOCK_DB_URL_FILE）
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py

# 可选：清理 N 个月前的历史分区（永久删除，默认不删）
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --retention-months 24
```

### 统一存储层（头像 / 资源库 / AI 图片 / 评论图片）

对象元数据统一存放在 `simmock_storage_objects`，管理员可在「系统设置 → 存储」中分别为头像（默认 `db`）、资源库文件（默认 `db`）与 AI / 评论图片（默认 `local`）配置写入后端。**切换后端只影响新写入**，既有对象按各自记录的 `source` 正常读写。

| 后端 | 字节位置 | 备份与上线要点 |
|---|---|---|
| `db` | `simmock_storage_objects.content_b64` | 随 `mysqldump` 备份（体积约原件 ×1.33）；需确认 `max_allowed_packet` 与反代上传上限 |
| `local` | `SIMMOCK_AI_IMAGE_LOCAL_DIR`（容器内 `/app/data/ai-images`） | 需持久化 `/app/data` 并单独备份目录 |
| `s3` | S3 兼容存储（阿里云 OSS / MinIO） | 配置桶策略与备份；改配置前先迁移旧对象 |

- **`db` 后端检查**：受 `MEDIUMTEXT` 行上限限制，单文件上限为 `11MB`（Base64 编码后约 `15.4MB`）。上线前执行 `SHOW VARIABLES LIKE 'max_allowed_packet';` 确认不小于 `16M`（MySQL 8.0 建议设为 `64M`）。若前置 nginx 等反向代理，至少配置 `client_max_body_size 12m;`。
- **`local` 后端与 `/app/data` 数据卷**：`SIMMOCK_AI_IMAGE_LOCAL_DIR` 默认 `data/ai-images`（权限 `0700`）。勿随意修改该路径以免旧 `source=local` 对象失联。`/app/data` 卷内文件清单如下：

  | 路径 | 用途 | 丢失影响 |
  |---|---|---|
  | `/app/data/jwt_secret` | 自动生成的 JWT 密钥 | 已签发 Token 失效 |
  | `/app/data/confirm_secret` | 写操作确认票据密钥 | 跨进程/历史票据验签失败 |
  | `/app/data/tls.crt`、`/app/data/tls.key` | 自动生成的自签名证书 | 开启 TLS 后重新生成 |
  | `/app/data/ai-images` | `local` 后端对象文件 | 历史图片与文件无法读取 |
- **`s3` 后端配置**：选择 `s3` 后在「系统设置 → 存储」填写 `storage_s3_endpoint`（`http(s)://...`）、`storage_s3_bucket`、`storage_s3_region`、`storage_s3_path_prefix`，并在「S3 凭据」保存 Access Key / Secret Key（加密存储、不回显）。
- **AI 图片 TTL 清理**：支持在「系统设置 → 存储」配置保留天数（`ai_image_retention_days`，默认 `7`）、清理周期（`ai_image_cleanup_interval_h`，默认 `24` 小时）与单批上限（`ai_image_cleanup_batch`，默认 `200`）。
- **调用日志「查看图片」指纹核对**：浏览器通过 `crypto.subtle` 计算图片指纹，仅在受信任 HTTPS 或 `localhost` 下可用；纯 HTTP IP 或自签名证书访问时提示「无法核对是否变更」属正常浏览器安全上下文限制。

---

## 多架构交叉打包

```bash
# 安装跨架构模拟（Intel Mac ↔ ARM 服务器互打时执行）
docker run --privileged --rm tonistiigi/binfmt --install all

# 打包指定架构
./pack-for-offline.sh arm64
# 或 ./pack-for-offline.sh amd64

# 验证镜像架构
docker inspect simmock-platform:latest | grep Architecture
```

---

## 常用命令

```bash
docker logs -f simmock-app                    # 查看实时日志
docker restart simmock-app                    # 重启容器
docker stop simmock-app                       # 停止容器
docker start simmock-app                      # 启动已停止容器
docker rm -f simmock-app                      # 停止并删除容器
docker build -t simmock-platform:latest .      # 构建镜像
```
