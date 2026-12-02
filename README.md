# SimMock

简体中文 | [English](README.en.md)

<p align="center">
  <img src="frontend/public/logo.svg" alt="SimMock" width="140" />
</p>

> 深耕测试，因上下游环境连通、动态 Mock、环境隔离与测试数据的诸多痛点，搭建此平台，以灵活的动态响应，支撑开发测试与团队管理。

SimMock 将接口、响应模板、模板引擎、数据银行、AI 助手与调用日志收进同一个工作台。后端采用 FastAPI（异步），前端基于 Vue 3。模板引擎在 Jinja2 沙箱之上扩展了 JSON 指令（`$if / $repeat / $set / $switch / $raw`）与内置函数库，生产环境可打包为单个同源容器部署。

<p align="center">
  <img src="docs/showcase/assets/zh/hero.gif" alt="SimMock 工作台演示" width="900" />
</p>

**它能给你：**

- ⚡ **30 秒跑起来**：`./dev-start.sh` 一键拉起 MySQL、后端与前端
- 🧩 **数据银行**：SQL / HTTP 操作资产（默认只读；自建数据源可显式开启写入）与接口 / 全局变量（`${vars.interface.*}` / `${vars.global.*}`）
- 🤖 **AI 模板助手**：兼容 OpenAI 的多供应商接入、会话式模板生成与修复、思考开关自动探测
- 🛡️ **模板安全护栏**：`repeat` 上限、递归深度上限、渲染超时，以及统一出站 SSRF 策略（黑名单优先；AI / HTTP / 数据源 / 透传 / S3 默认拦截私网与保留地址段，除非显式启用并配白名单；直连已解析 IP 防 DNS 重绑）
- 🔄 **历史版本**：每次保存自动生成示例快照；可查看并回滚（每个模板保留最近 50 版）

---

## 目录

1. [快速开始](#快速开始)
2. [它能做什么](#它能做什么)
3. [界面速览](#界面速览)
4. [架构](#架构)
5. [文档](#文档)
6. [开源协议](#开源协议)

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

## 它能做什么

| 能力 | 你得到什么 | 位置 |
|---|---|---|
| **接口 Mock** | 项目 → 目录 → 接口 → 模板，多级匹配条件与响应策略 | 工作台 |
| **模板引擎** | `$if/$repeat/$set/$switch/$raw` JSON 指令与 30+ 内置函数，在 Jinja2 沙箱中执行 | 接口响应体 |
| **数据银行** | SQL / HTTP 操作资产（默认只读）、全局变量与接口变量 | `数据银行` |
| **AI 配置** | 系统配置（默认全员可用 / 按用户授权）及个人配置 | `系统设置` / `个人中心` |
| **AI 模板助手** | 会话式模板生成与修复、语法解释、思考开关 | `工作台` |
| **历史版本** | 每次保存自动快照；可查看与回滚（50 版） | `历史版本` |
| **调用日志** | 完整请求 / 响应以及命中的规则记录 | `调用日志` |
| **安全** | bcrypt、JWT、登录限流、secret_box 加密、SSRF 防护、渲染护栏 | 全局 |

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
| 模板引擎 | Jinja2 沙箱 + 自定义 JSON 指令扩展 |
| 容器 | Docker（单容器：前端 dist + 后端 + Mock 引擎 + uvicorn） |

---

## 文档

- 英文 README：[README.en.md](README.en.md)
- 中文用户手册：[docs/user-manual.md](docs/user-manual.md)
- 英文用户手册：[docs/user-manual.en.md](docs/user-manual.en.md)
- 生产部署指南：[DEPLOY.md](DEPLOY.md) · [English](DEPLOY.en.md)
- 数据库架构与表结构文档：[docs/database.md](docs/database.md) · [English](docs/database.en.md)

---

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。
