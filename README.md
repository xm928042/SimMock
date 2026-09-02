# Mock API Platform

面向测试工程师的企业级 Mock 数据平台。

后端 FastAPI + SQLAlchemy 2.x（异步），前端 Vue 3 + Vite + Element Plus，
模板引擎在 Jinja2 沙箱之上扩展了 JSON 指令（`$if / $repeat / $set / $switch / $raw`）
以及覆盖随机 / 时间 / faker / 编码 / HTTP 的内置函数库。

核心能力：
- **数据银行**：数据源连接（密码加密落库）、操作资产（只读 SQL / HTTP）、项目级变量 `$vars.project.*`
- **AI 模板助手**：多供应商 OpenAI 兼容配置（项目/公共激活切换）、会话式生成与修复、思考开关自动探测
- **响应模板历史版本**：每次保存自动快照，可查看 / 回滚（每模板保留最近 50 版）
- **模板安全护栏**：`repeat` 上限、递归深度上限、全局渲染超时（防资源耗尽），SSRF 防护（私网/保留网段阻断 + 明文 http 直连已解析 IP 防 DNS 重绑）
- **密钥安全**：数据源密码 / AI api_key 用 secret_box（Fernet）加密落库，支持主密钥独立配置与轮换后历史密文兼容

## 仓库结构

```
README.md             本文件
DEPLOY.md             生产部署指南（纯 docker run，含 DDL / TLS / 配置说明）
backend/              FastAPI 服务：alembic 迁移 / CLI / 模板引擎 / Mock 引擎 /
                      secret_box 加密 / 数据银行 / AI 助手
frontend/             Vue 3 工作台（项目 → 目录 → 接口 → Example → 日志）
docs/                 需求 / 设计 / 计划 / 用户手册 / 接口审计
dev-start.sh          本地一键启动（MySQL + 后端 + 前端）
pack-for-offline.sh   离线打包部署脚本
mockapi_schema.sql    完整建表脚本（含数据银行 / AI 全部新表，与 alembic 对齐）
```

## 开发环境快速启动

本地推荐配置：Python 3.13 + Node 18+ + Docker Desktop。

### 1. 启动 MySQL（Docker）

本地推荐直接用 `./dev-start.sh` 一键启动 MySQL + 后端 + 前端（依赖已装时）。
也可手动启动 MySQL：

```bash
# 在项目根目录执行（首次拉取镜像，后续秒起）
docker run -d --name mockapi-mysql \
  -p 13306:3306 \
  -e MYSQL_ROOT_PASSWORD=root \
  -e MYSQL_DATABASE=mockapi \
  -e MYSQL_USER=mockuser \
  -e MYSQL_PASSWORD=mockpass \
  mysql:8.0

# 确认已启动
docker ps --filter name=mockapi-mysql
```

MySQL 连接信息：
- Host: `127.0.0.1`（本机）
- Port: `13306`
- Database: `mockapi`
- User: `mockuser`
- Password: `mockpass`

### 2. 启动后端

```bash
cd backend

# ---------- 2a. 创建虚拟环境 ----------
python -m venv .venv
source .venv/bin/activate

# 先升级 pip 和 setuptools（Python 3.13 必须，否则安装可能报错）
pip install --upgrade pip setuptools wheel

# ---------- 2b. 安装依赖 ----------
pip install -e ".[dev]"
```

> **常见问题**：`pip install -e .` 报错找不到 `setuptools>=40.8.0` → 执行上面的 `pip install --upgrade pip setuptools wheel` 即可。

#### 准备环境变量

创建 `backend/.env` 文件（若不存在；`.env` 被 gitignore 不入库）。可按下面
示例新建，或先复制模板 `cp backend/.env.example backend/.env` 再编辑：

```bash
cat > .env <<'ENV'
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi
MOCKAPI_JWT_SECRET=dev-secret-please-change-in-production-32+
MOCKAPI_JWT_EXPIRES_MIN=720
ENV
```

> **配置说明**：
> - `MOCKAPI_DB_URL`：连接上一步 Docker 启动的 MySQL，`mockuser:mockpass@127.0.0.1:13306/mockapi`
> - `MOCKAPI_JWT_SECRET`：JWT 签名密钥，生产环境请更换为随机长字符串
> - `MOCKAPI_JWT_EXPIRES_MIN`：JWT 过期时间，默认 12 小时

#### 运行数据库迁移

```bash
alembic upgrade head
```

首次运行会自动建表。如果成功，输出类似：`INFO  [alembic.runtime.migration] Running upgrade  -> 0001_xxx`

#### 初始化管理员账号

```bash
python -m app.cli init-admin admin admin123
```

此命令创建管理员用户 `admin`，密码 `admin123`。**仅首次启动需要执行**，数据库已有该用户时会跳过。

#### 启动开发服务器

```bash
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

终端看到 `Uvicorn running on http://127.0.0.1:8000` 即启动成功。

验证后端是否正常：
```bash
curl http://127.0.0.1:8000/api/v1/health
# 应返回 {"status":"ok"}
```

### 3. 启动前端

```bash
cd frontend
npm install
npm run dev
```

浏览器访问 **http://localhost:5173**，用 `admin` / `admin123` 登录。

Vite 已将 `/api/*` 请求自动代理到 `http://127.0.0.1:8000`，无需额外配置 CORS。

### 4. 端到端验证

登录后按以下步骤验证完整流程：

1. **新建项目**：点击「创建项目」，填写：
   - 项目名称：`Demo`
   - 项目标识：`demo`
   - 基础路径：`/demo`
2. **进入工作台**：点击项目卡片进入。
3. **新建接口**：在左侧侧栏点击「新建接口」→ 填写：
   - 请求方法：`GET`
   - 请求路径：`/orders/list`
   - 匹配规则：`exact`
4. **编辑响应模板**：在接口详情中编辑默认 Example 的响应模板：

   ```json
   {
     "code": 0,
     "trace_id": "${request.headers['X-Trace-Id']}",
     "data": [
       "${repeat(random_int(2,4))}",
       {
         "id": "${uuid()}",
         "name": "${faker.name()}",
         "ts": "${now_iso()}",
         "index": "${index}"
       }
     ]
   }
   ```

5. **命中 Mock 接口**——打开另一个终端，用 curl 访问：

   ```bash
   curl -i -H 'X-Trace-Id: trace-001' http://127.0.0.1:5173/mock/demo/orders/list
   ```

   应返回动态生成的 JSON，包含 `code`、`trace_id`、`data` 列表。

6. **查看调用日志**：回到前端工作台，点击侧栏「更多 → 日志」，能看到刚才请求的完整记录（请求头、响应体、状态码、响应时间等）。

## 常用命令速查

| 目的 | 命令 |
|------|------|
| 启动 MySQL | `docker start mockapi-mysql`（或上文 `docker run`） |
| 停止 MySQL | `docker stop mockapi-mysql` |
| 重置 MySQL（删数据） | `docker rm -f mockapi-mysql` 后按上文 `docker run` |
| 启动后端 | `cd backend && source .venv/bin/activate && uvicorn app.main:app --reload --host 127.0.0.1 --port 8000` |
| 启动前端 | `cd frontend && npm run dev` |
| 运行测试 | `cd backend && source .venv/bin/activate && pytest -q` |
| 类型检查 | `cd frontend && npx vue-tsc --noEmit` |

## 测试

```bash
cd backend && source .venv/bin/activate && pytest -q   # 应当 215 passed
cd frontend && npx vue-tsc --noEmit                    # 类型检查
```

### 常见测试问题

- **`pytest` 报错无法连接 MySQL**：测试默认使用内存 SQLite（`conftest.py` 中自动注入 `MOCKAPI_DB_URL=sqlite+aiosqlite:///:memory:`），不依赖 Docker MySQL。如果仍然报错，检查是否有残留的环境变量覆盖：
  ```bash
  unset MOCKAPI_DB_URL
  ```

## 停止服务

开发完毕后停止后端（Ctrl+C），前端（Ctrl+C），MySQL：

```bash
docker stop mockapi-mysql
```

数据保留在容器中，下次 `docker start mockapi-mysql` 数据仍在。

## 常见问题

- **`NOT NULL constraint failed: request_logs.id`**：旧版 alembic 迁移在 SQLite 上把 `id` 写成 BIGINT，无法成为 rowid 别名；已在 `backend/alembic/versions/0005_m2_request_logs.py` 修复，对应有回归测试 `backend/tests/test_migrations.py`。如果你在 SQLite 上拉到旧库，删 `mockapi_dev.db` 重新跑 `alembic upgrade head`（使用 MySQL 时无此问题）。
- **前端 `npm run dev` 看不到接口数据**：确认 `vite.config.ts` 的 `server.proxy['/api']` 还在；否则浏览器会因为跨域被拦。
- **CLI 报 `error reading bcrypt version`**：来自 passlib 与新版 bcrypt 的兼容警告，不影响功能，可通过 `pip install 'bcrypt<4.1'` 消除。

## 文档

- 设计规范：`docs/superpowers/specs/2026-06-23-mockapi-v1-design.md`
- 模板用户手册（前端「手册」抽屉直读）：`docs/user-manual.md`
- 里程碑计划：`docs/superpowers/plans/`

## 技术栈

| 层 | 技术 |
|----|------|
| 后端框架 | FastAPI (Python 3.13) |
| ORM | SQLAlchemy 2.x (异步) |
| 数据库 | MySQL 8.0（生产）/ SQLite（测试） |
| 迁移工具 | Alembic |
| 前端框架 | Vue 3 + TypeScript |
| UI 组件 | Element Plus |
| 构建工具 | Vite |
| 模板引擎 | Jinja2 + 自定义 JSON 指令扩展 |
| 容器化 | Docker / Docker Compose |


## 生产单容器部署

生产环境把「前端 dist + 后端 API + Mock 引擎」打成一个镜像，只暴露 80 端口，
外部提供 MySQL。前后端同源，无需处理跨域。**完整部署步骤见 `DEPLOY.md`**（含
建库、执行 `mockapi_schema.sql` 建表、在线/离线 docker run 启动、TLS 配置）。

### 前置条件

- 一台可跑 Docker 的服务器（Docker 20.10+）
- 已就绪的 MySQL 实例（外部托管或自建），已建库 `mockapi`
- 已在目标库执行最新的 `mockapi_schema.sql`（含数据银行 / AI 全部新表），
  或对已有库跑 `alembic upgrade head` 迁移

### 部署步骤（摘要）

1. 上传代码 → 构建镜像：`docker build -t mockapi-platform .`
2. 建库 + 建表：详见 DEPLOY.md 第一、二步（`mockapi_schema.sql` 可重复执行）
3. 启动（密码通过文件挂载，不暴露在命令行）：

   ```bash
   docker run -d --name mockapi \
     -p 80:80 \
     -e MOCKAPI_DB_URL_FILE=/opt/mockapi/secrets/db_url \
     -v /opt/mockapi/secrets:/opt/mockapi/secrets:ro \
     -v mockapi-data:/app/data \
     mockapi-platform
   ```

4. 打开浏览器访问 `http://<服务器>:80/`，用 admin / admin123 登录（登录后立即改密）。

> 离线环境用 `./pack-for-offline.sh [amd64|arm64]` 打包镜像与建表脚本，详见 DEPLOY.md。

### 关键设计

- **Mock 引擎路由前缀**：所有 mock 请求走 `/mock/{project_code}/{sub_path}`，
  未来在前端新增页面路径（例如 `/settings`）不用维护白名单。
- **同源部署**：前端静态资源、`/api/v1/*` 管理接口、`/mock/*` mock 接口都由
  同一个 uvicorn 处理，浏览器无跨域，`MOCKAPI_CORS_ORIGINS` 默认为空。
- **JWT 密钥**：不设置 `MOCKAPI_JWT_SECRET` 时，容器首次启动用
  `secrets.token_urlsafe(48)` 生成 64 字节随机串，写卷 `/app/data/jwt_secret`
  （`chmod 600`）；重启不再重新生成。删除该文件重启即主动轮换。
- **静态加密主密钥**：数据源密码 / AI api_key 落库加密默认与 JWT 共源
  （向后兼容）；生产建议独立配置 `MOCKAPI_ENC_MASTER_KEY`，轮换时用
  `MOCKAPI_ENC_LEGACY_KEYS` 保留旧密钥以继续解历史密文（详见 DEPLOY.md）。
- **健康检查**：容器 HEALTHCHECK 定期访问 `/api/v1/health`，悬空自动重启。

### 常用环境变量

| 变量 | 说明 | 生产默认 |
|------|------|----------|
| `MOCKAPI_DB_URL` / `MOCKAPI_DB_URL_FILE` | MySQL 连接串（文件方式更安全） | 必填 |
| `MOCKAPI_JWT_SECRET` | JWT 签名密钥 | 留空自动生成 |
| `MOCKAPI_JWT_EXPIRES_MIN` | JWT 有效期（分钟） | 720 |
| `MOCKAPI_BCRYPT_ROUNDS` | bcrypt 成本因子 | 12 |
| `MOCKAPI_ENC_MASTER_KEY` | 静态加密主密钥（secret_box） | 空（回退 JWT） |
| `MOCKAPI_ENC_LEGACY_KEYS` | 历史主密钥（轮换后解旧密文） | 空 |
| `MOCKAPI_AI_BASE_URL` / `MOCKAPI_AI_API_KEY` / `MOCKAPI_AI_MODEL` | AI 助手环境变量兜底 | 空（界面配置优先） |
| `MOCKAPI_AI_TIMEOUT_S` | AI 请求超时（秒） | 60 |
| `MOCKAPI_AI_ALLOW_PRIVATE_URLS` | 允许 AI 指向私网/127.0.0.1（自托管 LLM 场景） | false（SSRF 防护） |
| `MOCKAPI_TLS_ENABLED` / `MOCKAPI_TLS_CERT` / `MOCKAPI_TLS_KEY` | TLS(HTTPS) 配置 | 关 |
| `MOCKAPI_LOGIN_RATE_LIMIT` | 登录限流 | 10/minute |
| `MOCKAPI_CORS_ORIGINS` | 允许跨域来源，逗号分隔 | 空（同源部署） |
| `MOCKAPI_SERVE_STATIC` | 是否托管前端静态资源 | true（镜像内固定） |
| `MOCKAPI_STATIC_DIR` | 前端静态资源目录 | /app/static |
| `APP_PORT` | 宿主机映射端口 | 80 |

### 只暴露一个端口

单容器方案里，前端静态、`/api`、`/mock` 都从同一个进程走，因此 **只需要
暴露一个端口（默认 80）**，不用另外开 8000。本地访问 mock 接口示例：

```bash
curl -i http://<服务器>:80/mock/demo/orders/list
```

### 升级与回滚

- 升级：`git pull && docker build -t mockapi-platform . && docker rm -f mockapi && docker run ...`
  （起点同上）；已有库用 `alembic upgrade head` 迁移到最新 DDL。数据卷保留 JWT / 加密密钥。
- 回滚：切回上一个 tag，重新 build & run。MySQL 数据由外部实例托管，与容器解耦。
