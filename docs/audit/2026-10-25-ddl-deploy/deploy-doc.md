# DEPLOY.md 部署文档审计报告

- 审计对象：`DEPLOY.md`（404 行）+ `README.md` 部署章节（次）
- 审计范围：文档中**每一句可执行断言**是否与仓库真实代码/脚本一致
- 审计日期：2026-10-25
- 结论：**不建议按现状照抄执行**。主链路（建库 → 执行 `mockapi_schema.sql` → `docker run -p 80:80`）在"单机、root、账号有 REFERENCES 权限、不删 secrets 文件"的窄条件下可走通；但文档中有 **4 处阻塞级**、**7 处严重级** 断言与代码不符，其中 3 条会直接导致容器起不来或运维操作失败。

---

## 一、结论摘要

| 维度 | 结论 |
|---|---|
| 端口与访问 URL | ✅ `-p 80:80` 与镜像一致（Dockerfile `EXPOSE 80` / `CMD --port 80`）。**注意：`AGENTS.md` 里"Docker app 8080"是过时信息**，仓库代码与文档都是 80 |
| 健康检查命令 | ⚠️ 路径 `/api/v1/health` 存在但只是 **liveness**（不查 DB），建表失败也能返回 200 → 验证步骤形同虚设；`/api/v1/health/ready` 全文未提 |
| 环境变量 | ⚠️ 文档出现的 16 个变量全部在代码中存在（2 个是 entrypoint 变量而非 Settings 字段，文档未标注）；但 **12 组部署相关变量缺失**，其中 `MOCKAPI_HTTP_ALLOW_PRIVATE` / `MOCKAPI_DB_ALLOW_PRIVATE` 属于"不配就用不了内网数据源"的关键项 |
| Docker | ✅ 镜像名/容器名/卷挂载/entrypoint 不建表 全部一致；❌ 但 TLS 自签名示例漏挂 db_url 文件（容器直接退出）、"删掉 secrets 文件后 restart 不用它"是错的 |
| 离线部署 | ❌ `scp`/`docker load` 用的文件名是 `*.tar.gz.bak`，与 `pack-for-offline.sh` 产出的 `*.tar.gz` 不一致，照抄必失败 |
| 建表 | ❌ 文档承诺"DDL 不创建外键、不需要 REFERENCES 权限"，实测 `mockapi_schema.sql` 有 **7 条 FOREIGN KEY**（2 张表）→ 无 REFERENCES 的共享库账号建表失败；❌ 容器内 `init-admin` 命令必失败（`jwt_secret` 缺失） |
| TLS/HTTPS | ✅ 环境变量名、自签名 10 年、`/app/data/tls.{crt,key}`、HSTS 仅在 https 下发 全部一致；❌ "/mock/* 不加安全头"描述错误（实际加了 4 个防执行头） |
| 升级/迁移 | ❌ **完全缺失**。存量库怎么从旧 schema 升到新 schema、`alembic upgrade head` 与 `schema.sql` 的关系一字未讲，而仓库里另两份文档（`backend/README.md:21`、`README.md:147`）用的是 alembic —— 三份文档三种说法 |

---

## 二、逐项核对表

判定口径：**正确** = 与代码一致；**过时** = 曾经对、现在不对；**缺失** = 代码里有、文档没写；**错误** = 文档写错了（照做会失败或得到错误结论）。

### A. 端口与验证命令（清单 1）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| A1 | 96、159 | `docker run -p 80:80` | `Dockerfile:64` `EXPOSE 80`；`Dockerfile:71` `CMD [... "--port", "80"]`；`backend/docker-entrypoint.sh:67` `${MOCKAPI_PORT:-80}` | 正确 |
| A2 | 104、167 | 浏览器访问 `http://你的服务器IP` | 同源部署：`backend/app/main.py:211-231`（`MOCKAPI_SERVE_STATIC` → `/app/static`，`Dockerfile:60-62` 内置该 ENV） | 正确 |
| A3 | 103、166 | `curl http://localhost/api/v1/health` 作为部署验证 | 路径真实存在（`backend/app/routers/health.py:98` + `main.py:493` 挂 `prefix="/api/v1"`），但 `health.py:9-11` 明确"liveness，不碰 DB" | **错误（验证语义）**：建表失败/库不可用也会 200，验证通过≠部署成功 |
| A4 | 全文 | — | `backend/app/routers/health.py:114` 存在 `/health/ready`（查 DB，不可用返 503） | **缺失**：部署验证本该打这个 |
| A5 | 268 | "改 `-p`：`-p 6080:80` 外部用 6080" | 容器内固定 80，映射任意宿主端口成立 | 正确 |
| A6 | 103（隐含） | 健康检查语义 | `Dockerfile:67-68` HEALTHCHECK 打 `/api/v1/health`（与 health.py 的设计注释一致：避免 MySQL 抖动导致容器反复重启） | 正确 |

### B. 环境变量（清单 2）

| # | DEPLOY.md | 变量 | 代码证据 | 判定 |
|---|---|---|---|---|
| B1 | 99、162、184、204 | `MOCKAPI_DB_URL_FILE` | `backend/app/config.py:39`；`docker-entrypoint.sh:5-8` | 正确 |
| B2 | 266 | `MOCKAPI_DB_URL`（旧方式） | `config.py:36`；`docker-entrypoint.sh:9-12` | 正确 |
| B3 | 185、205、216 | `MOCKAPI_TLS_ENABLED`（默认 false） | `config.py:122` | 正确 |
| B4 | 206、217 | `MOCKAPI_TLS_CERT`，文档称默认 `/app/data/tls.crt` | `config.py:123` 默认是**空串**；`/app/data/tls.crt` 是 `docker-entrypoint.sh:52` 的兜底值 | 一般（默认值张冠李戴，读者会以为 Settings 有默认路径） |
| B5 | 207、218 | `MOCKAPI_TLS_KEY` 同上 | `config.py:124` 空串；`docker-entrypoint.sh:53` | 一般（同上） |
| B6 | 219 | `MOCKAPI_TLS_HOST`（默认 localhost） | **不是 Settings 字段**，仅 `docker-entrypoint.sh:57` 读取 | 一般（未标注"仅 entrypoint 生效"） |
| B7 | 220 | `MOCKAPI_LOGIN_RATE_LIMIT`（10/minute） | `config.py:125` | 正确 |
| B8 | 221 | `MOCKAPI_CORS_ORIGINS`（空=同源） | `config.py:62`；`main.py:181` 空列表直接不挂中间件（fail-closed） | 正确 |
| B9 | 222 | `MOCKAPI_CONFIRM_SECRET_FILE`（/app/data/confirm_secret） | **不是 Settings 字段**，仅 `docker-entrypoint.sh:33` | 一般（同上） |
| B10 | 245 | `MOCKAPI_CONFIRM_SECRET`（多副本必须同值） | `app/services/confirm_token.py:94,105`；`main.py:425-432` fail-fast | 正确（fail-fast 适用条件见 D 组 C-问题 5） |
| B11 | 284 | `MOCKAPI_ENC_MASTER_KEY`（空→回退 jwt_secret） | `config.py:46`；`app/services/secret_box.py:28` `master = s.enc_master_key or s.jwt_secret` | 正确 |
| B12 | 285 | `MOCKAPI_ENC_LEGACY_KEYS` | `config.py:51`；`secret_box.py:29` | 正确 |
| B13 | 294 | `MOCKAPI_AI_BASE_URL` / `_AI_API_KEY` / `_AI_MODEL` | `config.py:78-82` | 正确 |
| B14 | 296 | `MOCKAPI_AI_ALLOW_PRIVATE_URLS`（默认 false） | `config.py:94` | 正确 |
| B15 | 271、280 | "JWT 密钥自动生成，持久化在 volume" | `docker-entrypoint.sh:14-27`（仅走 entrypoint 时成立） | 正确（但 `config.py:42` 是必填字段，绕过 entrypoint 直跑 uvicorn 不会生成，见 C-问题 3） |
| B16 | — | `MOCKAPI_HTTP_ALLOW_PRIVATE` / `MOCKAPI_HTTP_ALLOWLIST` | `config.py:99-104` | **缺失**（严重）：文档 234 只讲"私网全拦"，没讲内网回调怎么放行 → 内网部署的模板 http 步骤直接不可用 |
| B17 | — | `MOCKAPI_DB_ALLOW_PRIVATE` / `MOCKAPI_DB_ALLOWLIST` | `config.py:109-114`（注释明确"自托管部署的数据库地址就在环回上"） | **缺失**（严重）：内网 MySQL/Redis 数据源默认全拦，文档无一字 |
| B18 | — | `MOCKAPI_METRICS_TOKEN` + `/metrics` | `app/routers/metrics.py:35-38`（未设 token 返 404，fail-closed）；`main.py:490` 挂根路径 | **缺失**（一般）：接 Prometheus 的唯一入口没写 |
| B19 | — | `MOCKAPI_TEMPLATE_RATE_LIMIT`(600/minute)、`MOCKAPI_TEMPLATE_MAX_BODY_MB`(8)、`MOCKAPI_MAX_REQUEST_BODY_MB`(0) | `config.py:145-157`；`main.py:157-168`（body_limit 中间件） | **缺失**（一般）：大模板/大批量上传撞 413 时无调参指引 |
| B20 | — | `MOCKAPI_JWT_EXPIRES_MIN`(720)、`MOCKAPI_BCRYPT_ROUNDS`(12) | `config.py:56,59` | **缺失**（建议） |
| B21 | — | `MOCKAPI_AI_TIMEOUT_S`(180)、`MOCKAPI_AI_API_FORMAT`(openai_chat)、`MOCKAPI_AI_PROXY_URL` | `config.py:83-91` | **缺失**（一般）：企业出网必须走代理，这是唯一出口配置 |
| B22 | — | `MOCKAPI_PORT`（默认 80） | 仅 `docker-entrypoint.sh:67`，**且只在 TLS 分支生效** | **缺失**（建议）：改了不生效的坑 |
| B23 | 272 | "静态资源内嵌在镜像里" | `Dockerfile:54`；`config.py:67-74`（`SERVE_STATIC`/`STATIC_DIR`，镜像已用 ENV 覆盖） | 正确 |
| B24 | — | `MOCKAPI_LOG_ASYNC*`、`MOCKAPI_RENDER_LARGE_*`、`MOCKAPI_MOCK_CACHE_*`、`MOCKAPI_EXPR_CACHE_SIZE` | `app/services/log_writer.py:55-58`；`render_pool.py:57-60`；`mock_cache.py:28-30`；`template/sandbox.py:523` | **缺失**（建议）：性能旋钮，非必配 |
| B25 | — | `MOCKAPI_SQLITE_DATA_DIR` | `config.py:117-119` | **缺失**（建议）：仅约束 sqlite 数据源路径，留空=不限制 |
| B26 | — | （反向核对）"日志目录/保留期/并发池"是否有 env | `config.py` 全量 215 行**无**日志目录/保留期字段；保留期在 DB `system_settings`（`app/services/system_settings.py:216+` 的 `log_cleanup_*`）；渲染池固定 `RENDER_WORKERS = 2`（`render_pool.py:53`） | 说明：这三项**不存在对应 env**，不算文档缺失（Lead 清单里的这一条前提不成立） |

### C. Docker（清单 3）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| C1 | 90、100、127、163、186、209、403 | 镜像名 `mockapi-platform:latest` | `pack-for-offline.sh:8`、`Dockerfile`（无 tag 覆盖） | 正确 |
| C2 | 94、157、181、200、388-400 | 容器名 `mockapi-app`，常用命令一致 | 全文 10 处 `mockapi-app`，无第二种写法 | 正确 |
| C3 | 97、160、183、202 | `-v mockapi-data:/app/data` | `Dockerfile:57-58`（`mkdir -p /app/data` + `VOLUME`） | 正确 |
| C4 | 98、161、203 | `-v .../db_url:/app/secrets/db_url:ro` | `docker-entrypoint.sh:5-8` | 正确 |
| C5 | 95、158 | `--restart unless-stopped` | — | 正确；但 TLS 两个示例（180-187、199-210）**都漏了** `--restart` → 一般（一致性） |
| C6 | — | 运行用户 | `Dockerfile` 全文无 `USER` 指令 → 容器以 **root** 运行 | **缺失**（建议）：生产安全基线应显式说明 |
| C7 | 274 | "镜像启动不再自动迁移" | `docker-entrypoint.sh:48`（注释 + 无 alembic/create_all）；`app/main.py:389-390`（"Docker 镜像的 entrypoint 与本地 dev-start.sh 都不跑它"） | 正确 |
| C8 | 74-76 | "部署成功后，这个文件可以安全删除……`docker restart` 不需要" | `docker-entrypoint.sh:5-12`：每次启动都重新读文件；`docker exec`/restart 不继承 entrypoint 里 `export` 的变量。**实测**：`MOCKAPI_DB_URL_FILE=/tmp/不存在 MOCKAPI_DB_URL= bash backend/docker-entrypoint.sh echo x` → `[entrypoint] ERROR: provide MOCKAPI_DB_URL or MOCKAPI_DB_URL_FILE`，`exit=1` | **错误（阻塞）**：删了文件后 `docker restart` 容器起不来 |
| C9 | 180-187 | TLS 自签名示例的 `docker run` | 该示例**没有** `-v .../db_url:/app/secrets/db_url:ro`，却仍传 `-e MOCKAPI_DB_URL_FILE=/app/secrets/db_url` → 走 C8 同一条退出分支 | **错误（阻塞）**：照抄则容器立刻退出 |
| C10 | 199-210 | 正式证书示例 | `-p 443:80` + cert/key 挂载 + db_url 挂载 + 三个 TLS env，与 `docker-entrypoint.sh:51-69` 完全对得上 | 正确 |

### D. 离线部署（清单 4）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| D1 | 120-123、137-139、367、374 | 架构参数 `amd64`(默认)/`arm64` | `pack-for-offline.sh:5` `ARCH="${1:-amd64}"`、`:8` `--platform linux/${ARCH}` | 正确 |
| D2 | 146、150 | `scp mockapi-platform-amd64.tar.gz.bak ...` / `docker load < mockapi-platform-amd64.tar.gz.bak` | `pack-for-offline.sh:10` 产出 `mockapi-platform-${ARCH}.tar.gz`（无 `.bak`） | **错误（严重）**：文件名对不上，两条命令照抄都失败 |
| D3 | 118-134 | 文档内嵌一份 `pack-for-offline.sh` 全文（heredoc 重建脚本） | `diff` 实测：与仓库 `pack-for-offline.sh` **逐行一致**（仅空行差异） | 正确，但**与文档自己 48-49 行的"重复的 DDL 是漂移磁铁/单一真相源"原则自相矛盾** → 建议删掉内嵌副本 |
| D4 | 366、373 | `docker run --privileged --rm tonistiigi/binfmt --install all` | 无法在本机验证跨架构构建（需 docker 特权，本次审计环境不执行） | **待确认**：命令形式正确，但"装完 binfmt 后 `--platform linux/arm64` 构建成功"未实测 |
| D5 | 379 | `docker inspect mockapi-platform:latest \| grep Architecture` | 标准 docker 用法 | 正确 |

### E. 建表与初始管理员（清单 5）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| E1 | 32、153 | `mysql -h ... -P 3306 -u ... -p 库 < mockapi_schema.sql` | `mockapi_schema.sql` 为纯 SQL、无 psql 专有语法 | 正确 |
| E2 | 45-52 | "`mockapi_schema.sql` **首行**是 `SET NAMES utf8mb4`——别删" | `mockapi_schema.sql:19` `SET NAMES utf8mb4;`（前面 18 行是注释横幅） | 正确（措辞不精确：是"第一条语句"，不是"首行"）→ 一般 |
| E3 | 25、54、104、167 | 初始管理员 `admin` / `admin123` | `mockapi_schema.sql:690-691` 的 bcrypt 哈希；**实测** `bcrypt.checkpw(b'admin123', hash) == True` | 正确 |
| E4 | 54 | `docker exec mockapi-app python -m app.cli init-admin <用户名> <密码>` | 命令与参数顺序真实存在：`app/cli.py:4`（用法注释）、`:268-273`（`init-admin` + 两个位置参数）、`:317`（`__main__` 守卫）；镜像内 `WORKDIR /app` + `/venv/bin` 在 PATH（`Dockerfile:39,60`） | 命令形式正确，**但见 E5** |
| E5 | 54 | 该命令"可用" | **实测失败**：容器内没有 `.env`（`.dockerignore` 排除 `backend/.env`，`Dockerfile` 也不 COPY），`MOCKAPI_JWT_SECRET` 只是 entrypoint 在自己进程里 `export`（`docker-entrypoint.sh:16-27`），`docker exec` 不继承 → `config.py:42` 的必填字段缺失。模拟实测：`pydantic_core._pydantic_core.ValidationError: 1 validation error for Settings / jwt_secret / Field required` | **错误（严重）**：文档给的"另建管理员"唯一途径 100% 失败 |
| E6 | 19、27 | "账号……**不需要 REFERENCES 权限**，DDL 不创建外键" | `mockapi_schema.sql:527-530`（`mockplat_comments` 4 条 FK）、`:550-552`（`mockplat_ai_usage` 3 条 FK），共 **7 条 `FOREIGN KEY`**；MySQL 建 FK 需要 REFERENCES 权限 | **错误（阻塞）**：无 REFERENCES 的共享库账号在 `CREATE TABLE mockplat_comments` 处失败 → 缺表 → 应用不可用。脚本头部注释（`:4-5`）与 DEPLOY.md 犯的是同一个错 |
| E7 | 38 | "内嵌副本只有 8 张表，而 `mockapi_schema.sql` 有 **24 张**" | `grep -c "CREATE TABLE"` = **27**；`grep -c "__tablename__" backend/app/models/*.py` = **27** | 过时（一般）：实际 27 张 |
| E8 | — | （脚本自称"可重复执行"，`mockapi_schema.sql:8`） | 26 条 `DROP TABLE IF EXISTS` vs 27 条 `CREATE TABLE`，`mockplat_project_tokens` **没有 DROP** → 重复执行报 1050 | 一般：文档第二步没提"重复执行会失败"，用户重跑会踩 |
| E9 | 43-44 | `request_body`/`response_body` 必须是 `MEDIUMTEXT` | `mockapi_schema.sql:170,213,216,218` 全部 `MEDIUMTEXT` | 正确 |
| E10 | 40-42 | 迁移 0049/0050 补的 `session_version`、`max_tokens` 已在脚本里 | `mockapi_schema.sql:64`（`session_version INT NOT NULL DEFAULT 0`）、`:496`（`max_tokens INT NULL`）；迁移文件 `0049_ai_config_max_tokens.py`、`0050_user_session_version.py` 均存在 | 正确 |

### F. TLS / HTTPS（清单 6）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| F1 | 189 | 未提供证书时自动生成自签名证书（**10 年**） | `docker-entrypoint.sh:59-62` `-days 3650` | 正确 |
| F2 | 190 | 持久化到 `/app/data/tls.crt`、`/app/data/tls.key` | `docker-entrypoint.sh:52-53` 默认值 + `Dockerfile:58` VOLUME | 正确 |
| F3 | 191 | "访问地址改为 `https://你的服务器IP`" | 示例用 `-p 80:80` → 实际是 `https://IP:80`；浏览器默认 443 会连不上 | 一般（应写明端口，或改用 `-p 443:80`） |
| F4 | 206-208 | `MOCKAPI_TLS_CERT` / `MOCKAPI_TLS_KEY` / 挂载 `/app/certs` | `docker-entrypoint.sh:52-53,66`（指定即不生成自签名） | 正确 |
| F5 | 231 | HTTPS 下额外下发 `Strict-Transport-Security` | `app/main.py:113`（`max-age=63072000; includeSubDomains`，仅 `scheme == "https"`） | 正确 |
| F6 | 229-231 | 安全响应头清单（5 项） | `app/main.py:66-72` `_BASE_HEADERS` 五项逐一对应（另多一个 `x-xss-protection: 0`，文档没写但无害） | 正确 |
| F7 | 235 | "`/mock/*` 响应**不加**平台安全头，保证 Mock 引擎响应保真" | `app/main.py:85-101`：`/mock/*` 实际注入 4 个头（`nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`CSP default-src 'none' … script-src 'none'`），只是不加 `_BASE_HEADERS` 全套 | **错误（一般）**：说"不加"会让人以为 `/mock/*` 裸奔；实际是"换一套防执行头"（这正是防 `/mock` 同源 XSS 的设计，`main.py:63-65` 有说明） |
| F8 | 342-357 | `crypto.subtle` 仅 secure context；自签名不算 | `frontend/src/utils/assetLibrary.ts:604-605,791`（`'no-digest'` → "无法核对是否变更（当前环境不支持计算指纹）"） | 正确（文案逐字对得上） |

### G. 路径与文件名真实性（清单 7）

| # | DEPLOY.md | 引用 | 存在性 | 判定 |
|---|---|---|---|---|
| G1 | 29、32、146、153 | `mockapi_schema.sql` | ✅ 根目录，691 行 | 正确 |
| G2 | 118、367、374 | `pack-for-offline.sh` | ✅ 根目录，11 行，可执行 | 正确 |
| G3 | 309 | `python-multipart` 已写进 `backend/pyproject.toml` | ✅ `backend/pyproject.toml:22` | 正确 |
| G4 | 27 | `app/services/cascade.py` | ✅ 10140 字节 | 正确 |
| G5 | 54 | 模块 `app.cli` | ✅ `backend/app/cli.py` | 正确 |
| G6 | 65、252、98 | `/opt/mockapi/secrets`、`/app/certs`、`/app/data` | 均为**部署时自建/镜像内目录**，非仓库文件 | 说明（无需核对） |

### H. 其它（清单 8）

| # | DEPLOY.md | 文档断言 | 代码证据 | 判定 |
|---|---|---|---|---|
| H1 | 6、314 | MySQL **5.7.8+ / 8.0**（需 JSON 支持） | `mockapi_schema.sql` 无 8.0 专有语法（无窗口函数/CTE/`utf8mb4_0900_*`/`CHECK`）；用了 `JSON`（`mockapi_schema.sql:77,79,95,150-151`，5.7.8+ 才有）与生成列（`:465` `GENERATED ALWAYS AS ... STORED`，5.7+）→ 版本下限与脚本自洽 | 正确（未在 5.7 实机跑过 → 见"待确认"） |
| H2 | 13、51 | `utf8mb4` / `utf8mb4_unicode_ci` | 建库语句与 27 张表的 `DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci` 一致 | 正确 |
| H3 | 307、314-325 | `max_allowed_packet ≥ 16M`，11MB→15379116 字节 | `backend/app/models/asset.py:3-4`（"单行上限 16,777,215 B 反推出原文件 ≤11MB"）、`system_settings.py:190-199`（`asset_max_file_mb` max=11） | 正确 |
| H4 | 全文 | 存量库升级路径 | `grep -i "alembic" DEPLOY.md` → 只命中 3 处历史注释（41、44、48 行），**没有一节讲升级**；而 `backend/README.md:21`、`README.md:147,168` 用的是 `alembic upgrade head` | **缺失（严重）**：全新部署用 `schema.sql`、存量升级用 alembic，这个关系是全文最大空白 |
| H5 | 310 | 只有"备份 ≈ 原件 ×1.33"一句 | 无 `mysqldump`/备份/回滚章节 | **缺失**（建议） |
| H6 | 107 | "否则容器连上数据库后会因表不存在而报错" | `app/main.py:398-411`：启动期 DB 检查被 `try/except` 包住，只 `logger.warning`，**不会拦住启动**；缺表时容器正常起来、`/api/v1/health` 返 200，故障延后到登录 500 | **错误（严重）**：与 A3 叠加，形成"验证通过但登录不了"的假绿灯 |

---

## 三、问题清单（按严重度）

### 阻塞（照文档操作 → 起不来 / 登录不了）

1. **【C9】TLS 自签名示例缺 db_url 挂载 → 容器立刻退出**（DEPLOY.md:180-187）
   示例里 `-e MOCKAPI_DB_URL_FILE=/app/secrets/db_url` 却没有对应 `-v`，`docker-entrypoint.sh:5-12` 在文件不存在且 `MOCKAPI_DB_URL` 为空时 `exit 1`。实测该分支 `exit=1`。
2. **【C8】"secrets 文件可安全删除 / restart 不需要它"是错的**（DEPLOY.md:74-76）
   `docker restart` 会重新执行 entrypoint，而 `MOCKAPI_DB_URL` 是 entrypoint 内部 `export` 的，不在容器 config 里 → 文件删了，restart 直接失败。实测 `exit=1`。这是最容易踩的运维陷阱（"部署成功了，删掉敏感文件"）。
3. **【E6】"不需要 REFERENCES 权限 / DDL 不创建外键"与脚本不符**（DEPLOY.md:19、27）
   `mockapi_schema.sql:527-530,550-552` 共 7 条 `FOREIGN KEY`。无 REFERENCES 的共享库账号（文档明确推荐的 `pwms_dev` 场景）会在建 `mockplat_comments` 时失败 → 缺 2 张表 → 应用不可用。要么删 FK，要么改文档。
4. **【H6+A3】验证步骤是假绿灯**（DEPLOY.md:103、107、166）
   `curl /api/v1/health` 只是 liveness（`health.py:98`），缺表也 200；启动期 DB 检查异常被吞（`main.py:398-411`），所以"容器 running + curl 200"不代表能登录。文档 107 行说"会因表不存在而报错"不成立。

### 严重（功能缺失 / 安全风险 / 命令必失败）

5. **【E5】容器内 `init-admin` 命令 100% 失败**（DEPLOY.md:54）
   `docker exec` 不继承 entrypoint 的 `export`，容器内无 `.env` → `jwt_secret` 必填校验失败。实测 `ValidationError: jwt_secret Field required`。需要 `docker exec -e MOCKAPI_JWT_SECRET="$(cat /app/data/jwt_secret)" ...` 才能用（同理，`alembic` 在容器内也需要这个 `-e`，已实测同一条报错）。
6. **【D2】离线部署文件名对不上**（DEPLOY.md:146、150）
   产物是 `mockapi-platform-amd64.tar.gz`，文档写 `*.tar.gz.bak`，`scp` 与 `docker load` 照抄都失败。
7. **【H4】缺"存量升级"章节**（全文）
   `alembic upgrade head` 与 `schema.sql` 的关系、什么时候用哪个、升级前怎么备份、升级命令在容器里怎么跑（还要带 `-e MOCKAPI_JWT_SECRET`）——全部空白，而仓库另外两份文档用的是 alembic，三处口径不一。
8. **【B16/B17】缺 SSRF 放行开关**（DEPLOY.md:234 只有"全拦"）
   `MOCKAPI_HTTP_ALLOW_PRIVATE`/`HTTP_ALLOWLIST`（`config.py:99-104`）、`MOCKAPI_DB_ALLOW_PRIVATE`/`DB_ALLOWLIST`（`config.py:109-114`）没写。内网数据源/内网回调在默认配置下全部不可用，运维只能读源码。
9. **【B18】缺 `/metrics` 与 `MOCKAPI_METRICS_TOKEN`**（`metrics.py:35-38`，未设 token 返 404）。监控接入无从下手。
10. **【C8 衍生】多副本 fail-fast 的描述不成立**（DEPLOY.md:240-246）
    文档说"多容器且不共享 volume → 否则服务会拒绝启动"。实际 fail-fast 只在 `WEB_CONCURRENCY`/`--workers N` > 1 且无 `MOCKAPI_CONFIRM_SECRET` 时触发（`confirm_token.py:115-129`、`main.py:425`）；多个容器各自 1 worker **不会**报错，而是静默半坏（A 签的票 B 验不过）。文档给的是虚假安全感。
11. **【F7】`/mock/*` 安全头描述错误**（DEPLOY.md:235）
    实际注入 4 个防执行头（`main.py:85-101`）。按文档理解会误判 `/mock` 裸奔，也可能让后续维护者"顺手"删掉这层 XSS 防护。

### 一般（过时 / 表述不准）

12. 【B4/B5】TLS 证书/私钥"默认值"是 entrypoint 兜底值，`config.py:123-124` 实际是空串。
13. 【B6/B9】`MOCKAPI_TLS_HOST`、`MOCKAPI_CONFIRM_SECRET_FILE` 不是 Settings 字段（仅 entrypoint 读），表格未标注作用域；同理 `MOCKAPI_PORT`（B22）只影响 TLS 分支。
14. 【E7】"`mockapi_schema.sql` 有 24 张表" → 实际 27 张（模型也是 27）。
15. 【E2】"首行是 `SET NAMES utf8mb4`" → 实际第 19 行（第一条 SQL 语句），措辞应改为"第一条语句"。
16. 【E8】脚本对 `mockplat_project_tokens` 没有 `DROP TABLE IF EXISTS`，重复执行会 1050 失败，文档未提示。
17. 【C5】TLS 两个 `docker run` 示例都缺 `--restart unless-stopped`（与主示例不一致）。
18. 【F3】自签名示例 `-p 80:80` + `https://IP`，实际要访问 `https://IP:80`。
19. 【D3】文档内嵌一份 `pack-for-offline.sh` 副本（当前与仓库一致），违反自身"单一真相源"原则，迟早漂移；且 heredoc 会在当前目录覆盖同名脚本。
20. 【C6】镜像以 root 运行（`Dockerfile` 无 `USER`），文档未提。
21. 【B19-B21、B24、B25】12 组部署相关变量未入文档（详见 B 组），至少 `MAX_REQUEST_BODY_MB`、`TEMPLATE_MAX_BODY_MB`、`AI_PROXY_URL` 属运维会用到的。
22. 【次】`README.md:237` 容器名是 `mockapi`，`DEPLOY.md` 是 `mockapi-app`，两处"docker logs"命令不能互抄。
23. 【次】`README.md:101` 写"alembic 迁移（至 0016）"，实际已到 `0067_log_response_body_raw.py`（68 个迁移文件）。

### 建议

24. 把 A3 的验证命令换成 `curl -f http://localhost/api/v1/health/ready`，并保留 `/api/v1/health` 作为 liveness 说明（两句话讲清语义差别）。
25. 补一节"升级与备份"：`mysqldump` 示例 → `docker exec -e MOCKAPI_JWT_SECRET=... mockapi-app alembic upgrade head` → `curl /health/ready` 复验。
26. 补一节"运维端点"：`/api/v1/health`、`/api/v1/health/ready`、`/metrics`（需 `MOCKAPI_METRICS_TOKEN`）。
27. 删掉文档内嵌的 `pack-for-offline.sh` 副本，只留 `./pack-for-offline.sh amd64` 用法。
28. 在环境变量章节加一句作用域说明：「本表前 3 项由 `docker-entrypoint.sh` 读取，其余由 `app/config.py` 读取」。
29. `docker run` 示例统一加 `--restart unless-stopped`，TLS 示例补齐 db_url 挂载。

---

## 四、已核查未发现

以下断言逐条比对后**未发现问题**（给出证据，避免"笼统过关"）：

| 断言 | 证据 |
|---|---|
| 容器端口 80 / `-p 80:80` / `-p 6080:80` | `Dockerfile:64,71`；`docker-entrypoint.sh:67` |
| 容器名 `mockapi-app` 在全文 10 处一致（含常用命令 388-400） | `grep -n mockapi-app DEPLOY.md` |
| 镜像名 `mockapi-platform:latest` 与打包脚本一致 | `pack-for-offline.sh:8` |
| `-v mockapi-data:/app/data` 与 `VOLUME` 声明一致 | `Dockerfile:57-58` |
| entrypoint 不建表、不跑 alembic | `docker-entrypoint.sh:48`；`main.py:389-390` |
| JWT 密钥自动生成并持久化 `/app/data/jwt_secret` | `docker-entrypoint.sh:14-27` |
| 确认票据密钥落 `/app/data/confirm_secret`（多副本共享） | `docker-entrypoint.sh:33-46` |
| 确认票据"一次性消费、跨 worker 成立" | `confirm_token.py:50-51`（唯一索引 `uq_mockplat_confirm_token_uses_token`）；`mockapi_schema.sql:687` 该唯一索引真实存在 |
| 初始管理员 admin/admin123 | `mockapi_schema.sql:690-691`；bcrypt 实测 `checkpw == True` |
| `init-admin` 子命令与参数顺序（命令本身存在） | `app/cli.py:4,268-273,312-313,317` |
| `SET NAMES utf8mb4` 必需且已在脚本最前（第一条语句） | `mockapi_schema.sql:19` |
| 不创建外键的**意图**在脚本注释里也写了（但与实现不符，见 E6） | `mockapi_schema.sql:4-5` |
| `request_body`/`response_body` 为 MEDIUMTEXT | `mockapi_schema.sql:170,213,216,218` |
| `session_version`/`max_tokens` 已在脚本中 | `mockapi_schema.sql:64,496` |
| 自签名证书 10 年 + 路径 | `docker-entrypoint.sh:59-62,52-53` |
| HSTS 仅 https 下发 | `main.py:113` |
| 五项安全响应头 | `main.py:66-72` |
| CORS fail-closed（空=不挂中间件，异常=关闭） | `main.py:181` |
| 密码 bcrypt + JWT ≥32 字符 | `config.py:195-197`（`len(v) < 32` 直接拒绝启动）；`hash_password` in `app/security.py` |
| 登录限流默认 10/minute | `config.py:125` |
| secret_box 用 Fernet、主密钥回退 jwt_secret、legacy 轮换 | `secret_box.py:22-32` |
| 资源库以 base64 存 MEDIUMTEXT | `app/models/asset.py:48`（`Text().with_variant(MEDIUMTEXT(), "mysql")`） |
| 单文件上限 11MB、批量上限 50、`python-multipart` 已装 | `system_settings.py:190-215`；`pyproject.toml:22` |
| `crypto.subtle` 文案与前端实现一致 | `frontend/src/utils/assetLibrary.ts:604-605,791` |
| 前端 dev 端口 5173（AGENTS.md 硬性事实） | `frontend/vite.config.ts:32` |
| MySQL 开发端口 13306 | `dev-start.sh:13` |
| 脚本无 8.0 专有语法（窗口函数/CTE/0900 排序规则） | `grep` 全部为空 |
| `mockapi_schema.sql` 表数 = 模型表数 | 各 27 |
| 迁移 0049/0050 存在 | `backend/alembic/versions/0049_ai_config_max_tokens.py`、`0050_user_session_version.py` |

---

## 五、待确认（缺什么）

1. **`mockapi_schema.sql` 与 alembic head 是否逐列一致**：尝试用 `alembic upgrade head --sql`（离线导出，零副作用）比对，但迁移链在第 9 张表处抛 `sqlalchemy.exc.NoInspectionAvailable: No inspection system is available for object of type <class 'sqlalchemy.engine.mock.MockConnection'>`（某条迁移用 `inspect()` 做在线判断），只导出了 8 张表。**需要在临时库实跑 `alembic upgrade head` 后 `SHOW CREATE TABLE` 与脚本逐列 diff** —— 这是"全新部署走 schema.sql / 存量升级走 alembic"能否并存的前提，本次未完成。
2. **MySQL 5.7 实机验证**：语法扫描未见 8.0 专有特性（生成列 5.7+、JSON 5.7.8+ 自洽），但未在 5.7 实例上跑过；`VARCHAR(200)` 上的 `UNIQUE KEY`（`mockapi_schema.sql:687`，utf8mb4 下 800 字节）依赖 `innodb_large_prefix=ON`（5.7.7+ 默认开）——5.7 早期版本可能踩 767 字节上限。
3. **跨架构离线包实跑**：`pack-for-offline.sh arm64` 在 Intel 机器上构建 + 目标机 `docker load` 未实测（需 docker 特权，本次审计环境不执行）。
4. **`docker exec` 环境变量继承**的实测：本次用"无 `.env` + 仅 `MOCKAPI_DB_URL`"的等价环境复现（`ValidationError: jwt_secret`），未在真实容器里跑 `docker exec`（需 docker 权限）。

---

## 六、给 Lead 的事实修正

> **`AGENTS.md` 里「Docker app | 8080」与代码不符。**
> 证据：`Dockerfile:64` `EXPOSE 80`、`Dockerfile:71` `CMD [... "--port", "80"]`、`backend/docker-entrypoint.sh:67` `${MOCKAPI_PORT:-80}`，`DEPLOY.md` 全文也是 `-p 80:80` / `-p 6080:80`。
> 全仓库 `grep -rn 8080` 在业务代码里**零命中**（只有测试里的 `192.168.1.50:8080` 这类示例地址）。
> 建议：DEPLOY.md 保持 80 不变，改 `AGENTS.md` 的端口表，否则下一个照 AGENTS.md 部署的人会 `-p 8080:80` 后在 8080 上等一个不会来的服务。

其余 Lead 给定事实均核对无误：dev 后端 8000（`dev-start.sh:26`）、前端 5173（`vite.config.ts:32`）、MySQL 13306（`dev-start.sh:13`）、`/health` 是 liveness、`/api/v1/health/ready` 查 DB、镜像不自动建表、仅支持 MySQL（`config.py:182-188` 拒绝 sqlite）、admin/admin123。
