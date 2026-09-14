# 易摹 SimMock - Codex Agent Guide

See [.codex/AGENTS.md](.codex/AGENTS.md) for the full guide.

## TL;DR - Dev Mode

1. Start MySQL: `docker start mockapi-mysql` (needs escalated perms)
2. Start backend: `cd backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
3. Start frontend: `cd frontend && npm run dev`
4. Verify (needs escalated perms for curl): `curl -s http://localhost:8000/api/v1/health`
5. Open http://localhost:5173, login with admin / admin123

## Sandbox Escalation

| Command | Escalate? | prefix_rule |
|---|---|---|
| `docker ...` | YES | `["docker"]` |
| `curl http://localhost:...` | YES | none |
| `.venv/bin/uvicorn ...` | NO | - |
| `npm run dev` | NO | - |
| `.venv/bin/pytest` | NO | - |

## Key Ports

| Service | Port |
|---|---|
| Backend (dev) | 8000 |
| Frontend (dev) | 5173 |
| MySQL | 13306 |
| Docker app | 8080 |

## DB Connection

`mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi`

In Docker containers, use `host.docker.internal:13306` instead of `127.0.0.1:13306`.

## Definition of Done（修改完成标准，2026-09-12 起强制执行）

任何代码修改在声称“完成”前，必须依次通过以下三关，全程用证据说话，不许跳过、不许口头放行：

1. **质疑者审计（challenger）**：以对抗视角审查本次 diff——协议/语义正确性、安全（SSRF/密钥/注入面）、
   存量兼容与迁移可逆、前后端契约、错误文案（vendor-neutral、无整页倾倒、无 500 逃逸）。
   发现的问题必须修复并补回归测试；找不到问题也要逐项写“已核查，未发现”，不许笼统过关。
2. **实际验证（verification-before-completion）**：先跑命令再下结论。
   后端 `cd backend && .venv/bin/pytest <相关测试文件> -q` 全过；
   前端改动必跑 `cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净；
   迁移脚本必须在临时库试跑 upgrade/downgrade（绝不碰开发/生产库）。
   **测试库唯一性（2026-09-14 起强制执行）**：验证测试统一使用 MySQL，拒绝使用 sqlite。
   命令：`MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test pytest <文件> -q`
   （先建库 `mockapi_test`）。原因：sqlite 与 MySQL 方言差异会导致漏检——实测沉淀
   `NULLS LAST`（MySQL 1064）、保留字裸写 `key`（MySQL 1064）、`is_(True)` 布尔语义等三类问题在 sqlite 下全绿。
   双库兼容写法：排序用 `Model.col.is_(None), Model.col.asc()` 代替 `nulls_last()`；
   裸 SQL 中保留字（key/value）用反引号包裹。
3. **测试工程师测试**：用等价类/边界值方法覆盖 spec 测试计划矩阵之外至少 5 个边界用例
   （脏数据、空值、截断、SSRF 拦截、跨协议字段串扰等），临时脚本一律放 /tmp，不污染工作区；
   输出含命令、退出码、PASS/FAIL 证据的测试报告，缺陷按阻塞/严重/一般分级。

`git commit` 前自查：三关证据齐全才能提交；工作区有无关未提交改动时，只提交本次文件。

## 表结构与 DDL 同步（2026-09-14 起强制执行）

表结构有更新时必须同步以下三处，保持一致，审计时逐项核对：
1. `backend/app/models/*.py`（ORM 定义，唯一真源）
2. `backend/alembic/versions/NNNN_*.py`（迁移脚本，upgrade/downgrade 可逆，临时库试跑）
3. `mockapi_schema.sql`（全量 DDL，含 DROP TABLE、字段、索引、默认值——与模型逐字段核对）

## 用户手册同步（2026-09-14 起强制执行）

有新功能或功能变更时，必须同步更新用户手册说明（位置：前端手册/帮助页对应章节；
若手册在后端 `app/services/ai_knowledge.py` 知识条目或 `docs/` 下，同步改）。
只改代码不改手册视为未完成，DoD 审计时单独列项。
