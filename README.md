# Mock API Platform

面向测试工程师的企业级 Mock 数据平台。

后端 FastAPI + SQLAlchemy 2.x（异步），前端 Vue 3 + Vite + Element Plus，
模板引擎在 Jinja2 沙箱之上扩展了 JSON 指令（`$if / $repeat / $set / $switch / $raw`）
以及覆盖随机 / 时间 / faker / 编码 / HTTP 的内置函数库。

## 仓库结构

```
README.md             本文件
docker-compose.yml    MySQL 服务定义（本地开发用）
backend/              FastAPI 服务，包含 alembic 迁移 / CLI / 模板引擎 / Mock 引擎
frontend/             Vue 3 工作台（项目 → 目录 → 接口 → Example → 日志）
docs/                 需求 / 设计 / 计划 / 用户手册
```

## 开发环境快速启动

本地推荐配置：Python 3.13 + Node 18+ + Docker Desktop。

### 1. 启动 MySQL（Docker）

项目根目录下的 `docker-compose.yml` 已定义 MySQL 8.0 服务。
第一次启动需要拉取镜像，后续秒起。

```bash
# 在项目根目录执行
docker compose up -d mysql

# 确认 MySQL 已就绪（等待 healthcheck 通过，约 30-60 秒）
docker compose ps
# 输出中 mysql 的 Status 应为 "healthy"
```

MySQL 连接信息：
- Host: `127.0.0.1`（本机）
- Port: `3306`
- Database: `mockapi`
- User: `mockapi`
- Password: `mockapi`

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

创建 `backend/.env` 文件，内容如下：

```bash
cat > .env <<'ENV'
MOCKAPI_DB_URL=mysql+aiomysql://mockapi:mockapi@127.0.0.1:3306/mockapi
MOCKAPI_JWT_SECRET=dev-secret-please-change-in-production-32+
MOCKAPI_JWT_EXPIRES_MIN=720
ENV
```

> **配置说明**：
> - `MOCKAPI_DB_URL`：连接上一步 Docker 启动的 MySQL，`mockapi:mockapi@127.0.0.1:3306/mockapi`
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
| 启动 MySQL | `docker compose up -d mysql` |
| 停止 MySQL | `docker compose stop mysql` |
| 重置 MySQL（删数据） | `docker compose down -v && docker compose up -d mysql` |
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
docker compose down
```

数据保留在 Docker volume 中，下次启动 `docker compose up -d mysql` 数据仍在。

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
外部提供 MySQL。前后端同源，无需处理跨域。

### 前置条件

- 一台可跑 Docker 的服务器（Docker 20.10+，Docker Compose v2）
- 已就绪的 MySQL 实例（外部托管或自建），已建库 `mockapi`

### 部署步骤

1. 复制并按需修改环境变量文件：

   ```bash
   cp .env.prod.example .env.prod
   # 编辑 .env.prod，至少填 MOCKAPI_DB_URL；其它保留默认
   ```

2. 构建并启动：

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
   ```

3. 首次初始化管理员（仅首次）：

   ```bash
   docker compose -f docker-compose.prod.yml exec app \
     python -m app.cli init-admin admin '<你的密码>'
   ```

4. 打开浏览器访问 `http://<服务器>:80/` 登录。

### 关键设计

- **Mock 引擎路由前缀**：所有 mock 请求走 `/mock/{project_code}/{sub_path}`，
  未来在前端新增页面路径（例如 `/settings`）不用维护白名单。
- **同源部署**：前端静态资源、`/api/v1/*` 管理接口、`/mock/*` mock 接口都由
  同一个 uvicorn 处理，浏览器无跨域，`MOCKAPI_CORS_ORIGINS` 默认为空。
- **JWT 密钥**：`.env.prod` 里不设置 `MOCKAPI_JWT_SECRET` 时，容器首次启动
  会用 `secrets.token_urlsafe(48)` 生成一个 64 字节随机串，写到卷
  `/app/data/jwt_secret` 里，`chmod 600`；重启不再重新生成。若想主动轮换，
  删除该文件后重启容器即可。
- **健康检查**：容器 HEALTHCHECK 定期访问 `/api/v1/health`，Docker Compose
  会自动重启崩溃实例。

### 常用环境变量

| 变量 | 说明 | 生产默认 |
|------|------|----------|
| `MOCKAPI_DB_URL` | MySQL 异步连接串 | 必填 |
| `MOCKAPI_JWT_SECRET` | JWT 签名密钥 | 留空自动生成 |
| `MOCKAPI_JWT_EXPIRES_MIN` | JWT 有效期（分钟） | 720 |
| `MOCKAPI_BCRYPT_ROUNDS` | bcrypt 成本因子 | 12 |
| `MOCKAPI_CORS_ORIGINS` | 允许跨域来源，逗号分隔 | 空（同源部署） |
| `MOCKAPI_SERVE_STATIC` | 是否托管前端静态资源 | true（镜像内固定） |
| `APP_PORT` | 宿主机映射端口 | 80 |

### 只暴露一个端口

单容器方案里，前端静态、`/api`、`/mock` 都从同一个进程走，因此 **只需要
暴露一个端口（默认 80）**，不用另外开 8000。本地访问 mock 接口示例：

```bash
curl -i http://<服务器>:80/mock/demo/orders/list
```

### 升级与回滚

- 升级：`git pull && docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build`
  （容器启动时自动跑 `alembic upgrade head`）。
- 回滚：切回上一个 tag，重新 build & up。数据卷 `mockapi-data` 保留 JWT
  密钥；MySQL 数据由外部实例托管，与容器解耦。
