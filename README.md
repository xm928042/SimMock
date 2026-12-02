# SimMock — 开源私有化动态 API Mock 平台

简体中文 | [English](README.en.md) | [AI 索引 (llms.txt)](llms.txt)

> **Self-Hosted Dynamic API Mocking Platform** · Programmable Templates (`$if` / `$repeat` / `$set` / `$switch` / `$raw`) · Data Bank (SQL / HTTP) · Upstream Proxy & Recording · OpenAPI 3 / 3.1 & CI CLI · 93-Locale Faker · AI Assistant

<p align="center">
  <img src="frontend/public/logo.svg" alt="SimMock" width="140" />
</p>

> 深耕测试，因上下游环境连通、动态 Mock、环境隔离与测试数据的诸多痛点，搭建此平台，以灵活的动态响应，支撑开发测试与团队管理。

**SimMock** 是一个面向开发、测试与多团队协作的**开源可自托管 Web API Mock 平台**（区别于博世 DSE ModelC 嵌入式测试库）。它将 **接口管理、单接口多响应规则路由、可编程动态模板引擎、真实数据源（SQL/HTTP 数据银行）、未命中透传代理与录制、OpenAPI 3 & CLI 契约门禁、全局 AI 助手、调用日志与团队 RBAC 审计** 收进同一个工作台。

后端基于 **FastAPI（异步）+ MySQL 8.0**，前端基于 **Vue 3 + TypeScript + Element Plus**，模板引擎在 **Jinja2 沙箱** 之上扩展 JSON 指令与 93 种语言 Faker，生产环境可打包为**单个同源 Docker 容器**离线/内网部署。

<p align="center">
  <img src="docs/showcase/assets/zh/hero.gif" alt="SimMock 工作台演示" width="900" />
</p>

**核心亮点：**

- 🎯 **单接口多响应规则切换**：同一接口可配置多个响应模板（Stub），支持 Header / Query / Path / Body 多级条件匹配（等值、正则、存在性；`全部满足 / 任一满足`）、优先级排序与 default 兜底；支持延迟与弱网模拟（800~3000ms），以及图片/二进制资源库响应
- ⚡ **可编程模板引擎 + 93 种语言 Faker**：Jinja2 沙箱扩展 `$if / $repeat / $set / $switch / $raw` 指令、30+ 内置函数与 Faker 全集（如 `${faker_zh.name()}`、`${faker.mobile()}`）；支持 Python 表达式二次运算（如 `${random_int(1, 100) - 1}`）与同会话跨接口上游响应联动（`${upstream.api[id].body.*}`）
- 🧩 **数据银行（SQL / HTTP）与前后置步骤**：直接连接 MySQL / PostgreSQL / SQLite / HTTP 上游执行只读查询（自建数据源可显式开启写入），通过 `${vars.interface.*}` / `${vars.global.*}` 与前置/后置步骤让 Mock 响应消费真实环境数据
- 🔀 **未命中透传代理与流量录制**：配置上游 `base_url` 即成反向代理，实现“先 Mock 一部分、其余透传真实后端”的灰度联调；支持「录制未命中」自动生成默认模板，以及在调用日志中一键「录成模板」
- 📜 **OpenAPI 3 / 3.1 导入导出 & CI 契约门禁**：工作台支持原生 JSON 与 OpenAPI 3 导入导出（`rename / skip / overwrite` 冲突策略）；内置 `python -m app.cli openapi export / import / lint / diff` 直接接入 CI 门禁
- 🤖 **全局 AI 模板与排查助手**：兼容 OpenAI 的多供应商接入与思考开关探测；支持会话式生成/修复模板、选区局部改写、视觉识图建模板、数据银行 SQL/HTTP 生成，以及调用日志异常与 P95/P99 延迟排查
- 🛡️ **团队协作、审计与企业级安全**：6 级 RBAC 角色、50 版自动快照与字段级 Diff/回滚、评论、乐观锁（`ETag`/`If-Match`）、审计日志与还原、Prometheus `/metrics`；统一出站 SSRF 防护（默认拦截私网/保留段 + 已解析 IP 直连防 DNS 重绑）、`secret_box` 密钥加密与渲染超时/深度护栏

---

## 目录

1. [10 秒看懂动态模板](#10-秒看懂动态模板)
2. [它能做什么](#它能做什么)
3. [与常见 Mock 工具的定位对比](#与常见-mock-工具的定位对比)
4. [快速开始](#快速开始)
5. [界面速览](#界面速览)
6. [架构](#架构)
7. [文档](#文档)
8. [开源协议](#开源协议)

---

## 10 秒看懂动态模板

### 1. 可编程动态生成（局部变量、随机运算、93 语言 Faker、循环与条件）

在模板中可直接组合 `$set`、`$repeat`、`$if`、Faker 多语言假数据、变量与 Python 表达式运算（如生成随机数后再做算术运算）：

```json
{
  "$set": {
    "count": "${random_int(1, 5)}",
    "raw_score": "${random_int(50, 100)}"
  },
  "env": "${vars.global.env}",
  "score_adjusted": "${raw_score - 1}",
  "user": {
    "id": "${snowflake()}",
    "name": "${faker_zh.name()}",
    "mobile": "${faker.mobile()}"
  },
  "items": [
    "${repeat(count)}",
    {
      "seq": "${index + 1}",
      "sku": "${uuid_short()}"
    }
  ],
  "vip_notice": {
    "$if": "request.query.vip == '1'",
    "$then": "尊享会员通道",
    "$else": "普通通道"
  }
}
```

### 2. 跨接口上游响应联动（同一 `X-Mock-Session` 有状态串联）

接口 A（`id=12`）每次随机返回订单与支付状态；接口 B（`id=13`）在同一 `X-Mock-Session` 下读取接口 A 的实际返回结果并分支响应（用 `default()` 为缺失值兜底）：

```json
{
  "$if": "default(upstream.api[12].body.pay_status, '') == 'paid'",
  "$then": {
    "code": 0,
    "order_id": "${upstream.api[12].body.order_id}",
    "upstream_http_status": "${upstream.api[12].status}",
    "paid": true
  },
  "$else": {
    "code": 404,
    "order_id": "${default(upstream.api[12].body.order_id, '')}",
    "paid": false
  }
}
```

---

## 它能做什么

| 能力模块 | 核心功能与特性 | 手册参考 |
|---|---|---|
| **接口 Mock 与多响应路由** | 项目 → 目录 → 接口 → 多响应模板（Stub）；Header / Query / Path / Body 多级条件匹配（等值/正则/存在性、`全部满足/任一满足`）、优先级排序与 default 兜底 | [§4](docs/user-manual.md#4-接口与响应模板api-and-stubs) · [§5](docs/user-manual.md#5-匹配条件match-conditions) |
| **未命中透传代理与录制** | 配置上游 `base_url` 将未命中 Mock 转发到真实服务（灰度联调）；支持自动「录制未命中」与日志详情一键「录成模板」 | [§4.5](docs/user-manual.md#45-未命中透传与录制fallback-upstream) |
| **可编程模板引擎 & Faker** | Jinja2 沙箱 + `$if / $repeat / $set / $switch / $raw` JSON 指令 + 30+ 内置函数 + 93 种语言 Faker 全集 + Python 表达式运算 | [§7](docs/user-manual.md#7-模板语法template-syntax) · [§8](docs/user-manual.md#8-内置函数库functions) |
| **跨接口联动与前后置步骤** | 同会话 `${upstream.api[id].*}` 引用前置接口响应；支持前置/后置 SQL 与 HTTP 步骤完成状态副作用 | [§7.9b](docs/user-manual.md#79b-上游响应引用upstream-response) |
| **数据银行与变量体系** | SQL / HTTP 操作资产（默认只读，自建数据源可显式开写）与接口/全局变量（`${vars.interface.*}` / `${vars.global.*}`） | [§7.9](docs/user-manual.md#79-变量与数据银行data-bank) |
| **OpenAPI 3 & CLI 契约门禁** | 原生 JSON 与 OpenAPI 3/3.1 双向导入导出（`rename/skip/overwrite`）；`python -m app.cli openapi export / import / lint / diff` 集成 CI | [§17](docs/user-manual.md#17-导入与导出port) · [§22](docs/user-manual.md#22-命令行openapi--cicli-openapi) |
| **延迟模拟与资源库响应** | 固定延迟 / 区间随机 / 弱网模拟（800~3000ms）；资源库内联图片与二进制附件响应（含日志图片预览） | [§7.12](docs/user-manual.md#712-延迟模拟delay) · [§7.13](docs/user-manual.md#713-资源库与资源响应assets) |
| **全局 AI 助手** | OpenAI 兼容多供应商、思考开关探测；模板生成/修复、选区编辑、视觉识图、SQL/HTTP 生成、调用日志异常与 P95/P99 排查 | [§23](docs/user-manual.md#23-ai-助手ai-assistant) |
| **团队协作、RBAC 与审计** | 6 级角色权限、50 版自动快照 + 字段级 Diff/回滚、评论、乐观锁（`If-Match` / `ETag`）、操作审计日志与一键还原 | [§4.7](docs/user-manual.md#47-协作评论版本-diff-与乐观锁collaboration) · [§16](docs/user-manual.md#16-成员与权限members) · [§18](docs/user-manual.md#18-审计日志与变更历史audit) |
| **试一试与可观测性** | 编辑器内「试一试」智能预填与 4 种正文格式；完整调用日志、命中规则追踪与 Prometheus `/metrics` | [§9](docs/user-manual.md#9-试一试抽屉try-runner) · [§10](docs/user-manual.md#10-调用日志log-rules) |
| **安全与渲染护栏** | bcrypt、JWT、登录限流、`secret_box` 加密；统一出站 SSRF 拦截 + IP 直连防 DNS 重绑；`repeat`/递归/超时护栏 | [§13](docs/user-manual.md#13-ssrf-与安全safety) |
| **私有化单容器部署** | `./dev-start.sh` 一键本地开发；生产打成单个同源 Docker 容器（`port 80`），支持 `./pack-for-offline.sh` 离线导出 | [DEPLOY.md](DEPLOY.md) |

---

## 与常见 Mock 工具的定位对比

| 维度 | SimMock | EasyMock | Mockoon | WireMock |
|---|---|---|---|---|
| **产品形态与协作** | 自托管 Web 平台（6 级 RBAC、版本 Diff、评论、审计还原） | 自托管 Web 平台（基础团队项目） | 桌面客户端 + 无头 CLI | Java 库 / 独立服务端（偏代码/JSON 配置） |
| **多响应规则路由** | 单接口多 Stub + Header/Query/Path/Body 多级匹配 + 优先级 | 较弱（单接口偏单模板） | 多响应 + 规则/随机/顺序模式 | 强（请求匹配优先） |
| **动态模板与随机数据** | Jinja2 沙箱 + `$if/$repeat/$set/$switch/$raw` + 93 语言 Faker + 表达式运算 | Mock.js 语法 + JS 响应式函数 | Handlebars + Faker.js | Handlebars + 扩展 |
| **真实数据源查询** | **数据银行**（SQL / HTTP 资产 + 前后置步骤 + 变量） | 无 | Data buckets（静态/内存级） | 需自行开发扩展 |
| **跨接口有状态联动** | 同会话 `${upstream.api[id].*}` 读取上游响应 | 无 | 有限（需模板变量变通） | State Machine / Scenarios |
| **代理透传与录制** | 未命中透传代理 + 自动录制未命中 + 日志一键录成模板 | 基础接口代理 | Proxy 模式 + 流量录制 | Record & Playback |
| **OpenAPI & CI CLI** | OpenAPI 3/3.1 导入导出 + `cli openapi lint / diff` CI 门禁 | Swagger/OpenAPI 导入 | OpenAPI 导入导出 | OpenAPI 导入（部分商业版特性） |
| **AI 辅助** | **全局 AI 助手**（生成/修复/识图/SQL/日志排查/用量统计） | 无 | 无 | 无 |
| **出站安全与护栏** | 统一 SSRF 防护（防 DNS 重绑）+ 密钥加密 + 渲染护栏 | 基础 | 本地工具无企业级出站隔离 | 需自行配置网络边界 |

> 选型建议：如果只需个人本地快速起服务，**Mockoon** 非常轻便；如果是 Java 后端单元/集成测试代码内嵌桩，**WireMock** 生态成熟；如果需要**内网私有化部署、多团队协作治理、真实数据库/HTTP 数据联动、灰度透传录制以及 AI 辅助写模板与排障**，**SimMock** 提供了完整的一体化工作台。

---

## 快速开始

### 本地开发

> **最快路径**：只要装了 Docker、Python 3.13 和 Node 22.18+，`./dev-start.sh` 会一次性拉起 MySQL、后端（:8000）与前端（:5173）。

```bash
./dev-start.sh
# 前端 http://localhost:5173  后端 http://localhost:8000  登录 admin / admin123
```

| 服务 | 地址 | 说明 |
|---|---|---|
| 前端 | `http://localhost:5173` | Vue 3 + Vite 工作台（Vite 将 `/api` 代理到后端） |
| 后端 | `http://localhost:8000` | FastAPI，`/docs` 提供自动生成的接口文档 |
| MySQL | `127.0.0.1:13306` | 容器 `simmock-mysql`，数据库 `simmock` / `mockuser` / `mockpass` |

### 生产部署（Docker）

生产环境将前端静态资源、后端 API 与 Mock 引擎打包为单个同源容器（仅暴露 `80` 端口），前置需准备 **MySQL 8.0+**：

1. **建库并导入表结构**（[simmock_schema.sql](simmock_schema.sql) 含 `DROP TABLE`，仅用于空库首次初始化，会创建 41 张 `simmock_*` 表与初始管理员 `admin` / `admin123`）：

```bash
mysql -h <MySQL-IP> -P 3306 -u <user> -p -e \
  "CREATE DATABASE IF NOT EXISTS simmock CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -h <MySQL-IP> -P 3306 -u <user> -p simmock < simmock_schema.sql
```

2. **创建只读数据库连接文件**（避免明文凭据出现在 `docker inspect` 中）：

```bash
mkdir -p /opt/simmock/secrets
echo 'mysql+aiomysql://mockuser:your-password@<MySQL-IP>:3306/simmock' > /opt/simmock/secrets/db_url
chmod 600 /opt/simmock/secrets/db_url
```

3. **构建镜像并启动单容器**：

```bash
docker build -t simmock-platform:latest .
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 80:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  simmock-platform:latest
```

4. **就绪检查与登录改密**：

```bash
curl -f http://localhost/api/v1/health/ready
```

随后访问 `http://<server-ip>`，使用 `admin / admin123` 登录后立即修改密码。

> 离线环境可执行 `./pack-for-offline.sh [amd64|arm64]` 导出镜像包；TLS/HTTPS、加密主密钥及完整运维说明详见 [DEPLOY.md](DEPLOY.md)。

---

## 界面速览

用真实系统录制的演示（简体中文界面，数据来自示例项目）：

**动态模板：`$repeat` / `$if` / 变量**

<p align="center">
  <img src="docs/showcase/assets/zh/template.gif" alt="动态模板：$repeat / $if / 变量" width="880" />
</p>

**发一次请求，查看响应与日志**

<p align="center">
  <img src="docs/showcase/assets/zh/try-log.gif" alt="试一试与调用日志" width="880" />
</p>

**数据银行：SQL 查询与变量复用**

<p align="center">
  <img src="docs/showcase/assets/zh/databank.gif" alt="数据银行：SQL 查询与变量复用" width="880" />
</p>

| 接口与模板匹配 | 调用日志 |
|---|---|
| ![接口与模板匹配](docs/showcase/assets/zh/shots/shot-api-stub.png) | ![调用日志](docs/showcase/assets/zh/shots/shot-logs.png) |

| AI 助手 | 项目列表 |
|---|---|
| ![AI 模板助手](docs/showcase/assets/zh/shots/shot-ai.png) | ![项目列表](docs/showcase/assets/zh/shots/shot-projects.png) |

| 模板编辑与实时预览 | 数据银行与变量 |
|---|---|
| ![模板编辑与实时预览](docs/showcase/assets/zh/shots/shot-template.png) | ![数据银行与变量](docs/showcase/assets/zh/shots/shot-databank.png) |

> 素材由 `scripts/showcase/run.sh` 从真实系统录制并生成；重跑说明见
> [docs/showcase/README.md](docs/showcase/README.md)。

---

## 架构

| 层 | 技术 |
|---|---|
| 后端 | FastAPI (Python 3.13) · SQLAlchemy 2.x（异步） |
| 数据库 | MySQL 8.0（生产与测试的唯一方言） |
| 前端 | Vue 3 + TypeScript + Vite + Element Plus |
| 模板引擎 | Jinja2 沙箱 + 自定义 JSON 指令扩展 + 93 语言 Faker |
| 容器 | Docker（单容器：前端 dist + 后端 + Mock 引擎 + uvicorn） |

---

## 文档

- 英文 README：[README.en.md](README.en.md)
- AI 检索索引：[llms.txt](llms.txt)
- 中文用户手册（23 章完整指南）：[docs/user-manual.md](docs/user-manual.md)
- 英文用户手册（23 Chapters）：[docs/user-manual.en.md](docs/user-manual.en.md)
- 生产部署指南：[DEPLOY.md](DEPLOY.md) · [English](DEPLOY.en.md)
- 数据库架构与表结构文档：[docs/database.md](docs/database.md) · [English](docs/database.en.md)

---

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。
