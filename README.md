# 易摹 SimMock

<p align="center">
  <img src="logo.svg" alt="易摹 SimMock" width="140" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/stack-FastAPI%20%2B%20Vue3-6366f1" alt="Stack"/>
  <img src="https://img.shields.io/badge/DB-MySQL-4479A1" alt="DB"/>
  <img src="https://img.shields.io/badge/engine-Jinja2%20%2B%20JSON%20Directives-7c3aed" alt="Template engine"/>
  <img src="https://img.shields.io/badge/mode-Self--hosted-22863a" alt="Deploy mode"/>
  <img src="https://img.shields.io/badge/license-Private-lightgrey" alt="License"/>
</p>

> 面向测试工程师的企业级 Mock 数据平台。用一份代码同时管接口 Mock、动态模板、数据银行与 AI 模板助手。

易摹 SimMock 把「接口 / Stub / 模板引擎 / 数据银行 / AI 助手 / 调用日志」收进一个工作台：
后端 FastAPI（异步）+ 前端 Vue 3，模板引擎在 Jinja2 沙箱之上扩展了 JSON 指令（`$if / $repeat / $set / $switch / $raw`）
与内置函数库，生产可打成单容器同源部署。

**它能给你：**

- ⚡ **30 秒跑起来**：`./dev-start.sh` 一键拉起 MySQL + 后端 + 前端
- 🧩 **数据银行**：数据源（密码加密落库）、操作资产（只读 SQL / HTTP）、变量 `${vars.interface.*}` / `${vars.global.*}`、AI 供应商配置
- 🤖 **AI 模板助手**：OpenAI 兼容多供应商，会话式生成 / 修复响应模板，思考开关自动探测
- 🛡️ **模板安全护栏**：`repeat` 上限、递归深度上限、全局渲染超时、SSRF 防护（私网/保留段阻断 + 防 DNS 重绑）
- 🔄 **历史版本**：Example 每次保存自动快照，可查看 / 回滚（每模板保留最近 50 版）

---

## 目录（Table of Contents）

1. [快速开始](#快速开始quickstart)
2. [它能做什么](#它能做什么capabilities)
3. [架构与目录](#架构与目录architecture)
4. [开发环境](#开发环境development)
5. [配置与环境变量](#配置与环境变量configuration)
6. [模板引擎速查](#模板引擎速查template-cheatsheet)
7. [安全措施](#安全措施security)
8. [生产单容器部署](#生产单容器部署production)
9. [测试](#测试testing)
10. [故障排查](#故障排查troubleshooting)
11. [文档与手册](#文档与手册docs)
12. [贡献](#贡献contributing)

---

## 快速开始（Quickstart）

> **最快路径**：只要装了 Docker + Python 3.13 + Node 18，`./dev-start.sh` 会**一次性启动** MySQL、后端(:8000)、前端(:5173)。

```bash
# 项目根目录
./dev-start.sh
# 前端 http://localhost:5173  后端 http://localhost:8000  登录 admin / admin123
```

想拆开跑，依次见 [开发环境](#开发环境development)。三个服务的产物：

| 服务 | 地址 | 说明 |
|------|------|------|
| 前端 | `http://localhost:5173` | Vue 3 + Vite 工作台（Vite 代理 `/api` 到后端）|
| 后端 | `http://localhost:8000` | FastAPI + `/docs` 自动接口文档 |
| MySQL | `127.0.0.1:13306` | 容器 `mockapi-mysql`，库 `mockapi` / `mockuser` / `mockpass` |

---

## 它能做什么（Capabilities）

| 能力 | 你得到什么 | 位置 |
|------|-----------|------|
| **接口 Mock** | 项目 → 目录 → 接口 → Stub(Example)，多级匹配条件 + 响应策略 | 工作台 |
| **模板引擎** | `$if/$repeat/$set/$switch/$raw` JSON 指令 + 30+ 内置函数，Jinja2 沙箱执行 | 接口响应体 |
| **数据银行** | 数据源连接、只读 SQL / HTTP 操作资产、全局变量、AI 配置 | `界面/数据银行` |
| **AI 模板助手** | 会话式生成/修复模板、语法解释、思考开关 | `界面/工作台` |
| **历史版本** | 每次保存自动快照，查看/回滚（50 版）| `界面/Stub 版本` |
| **调用日志** | 完整请求/响应 + 匹配规则记录 | `界面/日志` |
| **安全** | bcrypt、JWT、登录限流、secret_box 加密、SSRF 防护、渲染护栏 | 全局 |

> **与 Postman 的区别**：数据银行 = Postman 变量管理器增强版；变量、操作资产、AI 配置都加密落库、接口不回显明文。

---

## 架构与目录（Architecture）

### 技术栈

| 层 | 技术 |
|----|------|
| 后端 | FastAPI (Python 3.13) · SQLAlchemy 2.x(异步) · Alembic |
| 数据库 | MySQL 8.0（生产 + 测试，唯一方言）|
| 前端 | Vue 3 + TypeScript + Vite + Element Plus |
| 模板引擎 | Jinja2 沙箱 + 自定义 JSON 指令扩展 |
| 容器 | Docker（单容器：前端 dist + 后端 + Mock 引擎 + uvicorn）|

### 仓库结构

| 路径 | 内容 |
|------|------|
| `README.md` / `DEPLOY.md` | 本文档 / 生产部署指南 |
| `backend/` | FastAPI 服务：`app/`（routers / models / services / template）、`alembic/` 迁移（至 0067）|
| `frontend/` | Vue 3 工作台 + `components/workbench/`（DataBank / AiAssist / TemplateEditor …）|
| `docs/` | 设计规范、里程碑计划、用户手册 |
| `mockapi_schema.sql` | 完整建表脚本（与 alembic 对齐，含数据银行 / AI 全部新表）|
| `dev-start.sh` / `pack-for-offline.sh` | 一键启动 / 离线打包脚本 |

---

## 开发环境（Development）

### 1. 启动 MySQL（Docker）

本地推荐直接用 `./dev-start.sh` 一键启动（依赖已装时）。也可手动起 MySQL：

```bash
docker run -d --name mockapi-mysql \
  -p 13306:3306 \
  -e MYSQL_ROOT_PASSWORD=root \
  -e MYSQL_DATABASE=mockapi \
  -e MYSQL_USER=mockuser \
  -e MYSQL_PASSWORD=mockpass \
  mysql:8.0
```

连接信息：Host `127.0.0.1` · Port `13306` · DB `mockapi` · User `mockuser` · Pass `mockpass`

### 2. 启动后端

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install --upgrade pip setuptools wheel && pip install -e ".[dev]"
```

准备环境变量（**若 `backend/.env` 不存在需先创建**——`.env` 被 gitignore 不入库）：

```bash
cp backend/.env.example backend/.env      # 推荐：复制模板再改
# 或直接新建，至少填两项：
#   MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi
#   MOCKAPI_JWT_SECRET=<至少 32 位随机串>
```

建表 + 初始化管理员 + 启动：

```bash
alembic upgrade head
python -m app.cli init-admin admin admin123   # 仅首次
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### 3. 启动前端

```bash
cd frontend && npm install && npm run dev
```

### 常用命令速查

| 目的 | 命令 |
|------|------|
| 启动 MySQL | `docker start mockapi-mysql`（或上文 `docker run`）|
| 停止 MySQL | `docker stop mockapi-mysql` |
| 重置 MySQL（删数据）| `docker rm -f mockapi-mysql` 后按上文 `docker run` |
| 运行后端 | `cd backend && source .venv/bin/activate && uvicorn app.main:app --reload --port 8000` |
| 运行前端 | `cd frontend && npm run dev` |
| 运行测试 | `cd backend && source .venv/bin/activate && pytest -q` |
| 数据库迁移 | `cd backend && source .venv/bin/activate && alembic upgrade head` |

---

## 配置与环境变量（Configuration）

> 所有环境变量前缀均为 `MOCKAPI_`，由 `backend/app/config.py` 读取（pydantic-settings，支持 `.env`）。
> 生产详见 [DEPLOY.md](DEPLOY.md)「配置说明」。模板：`backend/.env.example`。

| 变量 | 说明 | 何时需要 |
|------|------|----------|
| `MOCKAPI_DB_URL` / `MOCKAPI_DB_URL_FILE` | MySQL 连接串（文件方式更安全）| **必填** |
| `MOCKAPI_JWT_SECRET` | JWT 签名密钥 | **必填**（生产可留空由 entrypoint 生成）|
| `MOCKAPI_JWT_EXPIRES_MIN` | 登录有效期（分钟）| 默认 720 |
| `MOCKAPI_BCRYPT_ROUNDS` | bcrypt 成本因子 | 默认 12 |
| `MOCKAPI_ENC_MASTER_KEY` | 静态加密主密钥（secret_box）| 生产建议独立配置 |
| `MOCKAPI_ENC_LEGACY_KEYS` | 历史主密钥（轮换后解旧密文）| 主密钥轮换时 |
| `MOCKAPI_AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL` | AI 助手环境变量兜底 | 界面未配供应商时 |
| `MOCKAPI_AI_TIMEOUT_S` | AI 请求超时（秒）| 默认 60 |
| `MOCKAPI_AI_ALLOW_PRIVATE_URLS` | 允许 AI 指向内网/127.0.0.1 | 自托管 LLM 时（SSRF 防护，默认关）|
| `MOCKAPI_TLS_ENABLED` / `TLS_CERT` / `TLS_KEY` | TLS(HTTPS) 配置 | 生产要对 HTTPS 时 |
| `MOCKAPI_LOGIN_RATE_LIMIT` | 登录限流 | 默认 10/minute |
| `MOCKAPI_CORS_ORIGINS` | 跨域白名单，逗号分隔 | 跨域部署时 |
| `MOCKAPI_SERVE_STATIC` / `STATIC_DIR` | 托管前端静态资源 | 单容器生产 |

> **密钥轮换提示**：数据源密码 / AI api_key 用 `secret_box`（Fernet）加密落库，默认与 JWT 共源（零迁移）。
> 若要轮换，先把旧主密钥保留在 `MOCKAPI_ENC_LEGACY_KEYS` 再做，否则历史密文将解不开。

---

## 模板引擎速查（Template Cheatsheet）

> 完整教程见 [docs/user-manual.md](docs/user-manual.md)。模板在接口 `Example` 的响应体里编写。

| 指令 / 函数 | 作用 | 示例 |
|------------|------|------|
| `${expr}` | 求值插入 | `${faker.name()}` |
| `$${` | 输出字面 `${` | `$${not-a-var}` |
| `$set` | 局部变量 | `{"\$set": {"uid": "${vars.request.userId}"}}` |
| `$if/$then/$else` | 条件分支 | 缺少字段时 `$REMOVE` |
| `$repeat(n) / repeat(arr)` | 循环展开 | 10000 上限 |
| `$switch` | 多分支 | 每用例带 `$if` |
| `$raw` | 原样返回 | 不经模板处理 |
| 内置函数 | random/id/time/encode/faker/http/utils/state | `http_get(url)` 等 |
| `request..field` | 双点号归一化 | 引擎自动 `request..→request.json.` |

> **护栏说明**：`repeat` 上限 10000、递归深度上限 100、全局渲染超时（5s 预算）——防止单次模板渲染拖死线程。

---

## 安全措施（Security）

- **密码**：bcrypt（成本 12）哈希存储；JWT 密钥强制 ≥32 字符
- **登录限流**：默认每 IP 每分钟 10 次，防暴力破解；登录失败统一提示避免账号枚举
- **敏感字段落库**：数据源密码 / AI api_key 用 `secret_box`（Fernet）加密，接口不回显明文；登录密码走 RSA 瞬时加密过线
- **SSRF 防护**：`http_get/http_post` 仅允许 http/https + 公网 host；阻断私网/回环/保留/CGNAT/文档段；明文 http 直连已解析 IP 防 DNS 重绑
- **模板渲染护栏**：`repeat` / 递归深度 / 全局超时，防资源耗尽
- **响应保真**：`/mock/*` 不套用平台那套安全头（CSP frame-ancestors / Permissions-Policy / HSTS 等），但**强制注入 4 个防执行头**（`nosniff` / `X-Frame-Options: DENY` / `Referrer-Policy: no-referrer` / 禁脚本的 CSP），响应体原样返回；这 4 个头由平台**强制覆盖**（Mock 里配了同名头也会被替换）

---

## 生产单容器部署（Production）

生产把「前端 dist + 后端 API + Mock 引擎」打成一个镜像，只暴露 80 端口，前后端同源零跨域。

> **完整步骤（建库、执行 DDL、在线/离线 docker run、TLS、加密主密钥）见 [DEPLOY.md](DEPLOY.md)。**

```bash
docker build -t mockapi-platform .
docker run -d --name mockapi-app \
  -p 80:80 \
  -e MOCKAPI_DB_URL_FILE=/opt/mockapi/secrets/db_url \
  -v /opt/mockapi/secrets:/opt/mockapi/secrets:ro \
  -v mockapi-data:/app/data \
  mockapi-platform
```

离线环境：`./pack-for-offline.sh [amd64|arm64]` 打包镜像与建表脚本。

---

## 测试（Testing）

```bash
cd backend && source .venv/bin/activate
pytest -q        # 后端测试（模板引擎 / 数据银行 / AI / 加密 / SSRF）
```

前端类型与构建校验：

```bash
cd frontend && npm run build   # vue-tsc 类型检查 + vite build
```

---

## 故障排查（Troubleshooting）

> 每条都来自真实踩坑，先看这里。

- **`pytest` 报无法连接 MySQL / 库不存在**：测试基线只有一个方言 MySQL 8（应用自身存储 2026-10-13 起不再支持 SQLite），默认库 `mockapi_test@127.0.0.1:13306`。启动期会给一句能照做的报错，照做即可：`docker start mockapi-mysql`；库没建时 `docker exec mockapi-mysql mysql -uroot -proot -e "CREATE DATABASE IF NOT EXISTS mockapi_test;"`。要换库就设 `MOCKAPI_DB_URL`（并行会话各自一个库，别共用）
- **`MOCKAPI_DB_URL` 设成 sqlite 启动就报错**：这是刻意为之 —— 迁移链自 0051 起只支持 MySQL，放行 sqlite 只会等跑迁移才炸。SQLite 仍可作为**被查询的数据源**（数据银行数据源配置），那是另一条路径
- **后端起不来 / 连不上 MySQL**：多半是 `backend/.env` 缺失或端口与 `dev-start.sh` 不一致（应为 `13306`/`mockuser`/`mockpass`）。见上方环境变量表
- **`pip install -e .` 报 `setuptools>=40.8.0`**：先 `pip install --upgrade pip setuptools wheel`
- **改主密钥后旧数据解密失败**：主密钥轮换需保留旧密钥在 `MOCKAPI_ENC_LEGACY_KEYS`

---

## 文档与手册（Docs）

- **用户手册**（前端「手册」抽屉直读）：[docs/user-manual.md](docs/user-manual.md)（模板语法 / 数据银行 / AI 助手 / SSRF）
- **生产部署**：[DEPLOY.md](DEPLOY.md)
- **后端 / 前端说明**：[backend/README.md](backend/README.md) · [frontend/README.md](frontend/README.md)
- **设计规范**：[docs/superpowers/specs/](docs/superpowers/specs/)

---

## 贡献（Contributing）

1. 本地起开发环境（见上文），跑通 `pytest -q` 与 `npm run build`
2. 每项改动独立 commit，附带回归测试（模板/数据银行/AI/加密/SSRF 均有对应测试目录）
3. 新增 `MOCKAPI_*` 环境变量时，同步更新 `backend/.env.example` 与本文件环境变量表

> 说明：本项目当前为内部使用，如计划开源，补充 LICENSE 后即可。
