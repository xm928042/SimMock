# 易摹 SimMock - Codex Agent Guide

See [.codex/AGENTS.md](.codex/AGENTS.md) for the full guide.

## TL;DR - Dev Mode

1. Start MySQL: `docker start mockapi-mysql` (needs escalated perms)
2. Start backend: `cd backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`
3. Start frontend: `cd frontend && npm run dev`
4. Verify (needs escalated perms for curl): `curl -s http://localhost:8000/api/v1/health/ready`（DB/渲染池/日志队列；`/health` 只是 liveness）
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
| Frontend (dev) | **5173（唯一前端入口）** |
| MySQL | 13306 |
| Docker app | 80（`Dockerfile` `EXPOSE 80` / `--port 80`，entrypoint `${MOCKAPI_PORT:-80}`；对外映射如 `-p 80:80`）|

## 前端只认 5173（2026-09-27 强制执行）

**全项目只有一个前端 dev server：主工作区的 5173。所有验证、截图、页面效果一律以 5173 为准。**

背景教训：本仓库用 git worktree 并行开发（`.worktrees/*`），worktree 是**独立代码副本**。
曾出现 worktree 里另起 `vite --port 5174`，导致两个 agent 各看一个端口、页面效果不一致，
排查半天才发现"改动没生效"其实是看错了代码副本。

硬性规则：

1. **禁止在 worktree 内启动 dev server**（`.worktrees/*/frontend` 一律不许 `npm run dev`）。
   要测 worktree 的代码，先把改动落到主工作区，或提交后合并到主分支再测。
2. **禁止手动指定非 5173 端口**（`--port 5174` 之类）。vite 在 5173 被占用时会自动跳端口，
   静默换端口正是分歧的根源；要占位就显式失败，不要换端口。
3. **验证前先自检端口**：`lsof -nP -iTCP -sTCP:LISTEN | grep 517`，确认只有主工作区一个 vite。
   发现多出来的 vite，先杀掉再测。
4. **报告结论时必须写明访问的是哪个端口**。若代码明明在磁盘上却"没生效"，先查端口和
   worktree 副本归属，再怀疑代码——硬刷新（Cmd+Shift+R）后再下结论，HMR 对 teleport
   出去的弹层/抽屉不可靠。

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
   **测试库唯一性（2026-09-14 起强制执行；2026-10-13 起升级为"唯一方言"）**：应用自身存储
   只支持 MySQL —— SQLite 已从存储、迁移链与测试基线中移除，不再是一个"可以放行的次选"：
   `app/config.py` 的 db_url 校验会直接拒绝 sqlite 连接串，`tests/conftest.py` 默认注入
   `mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_test` 并在启动期检查可达性/库是否存在
   （报错会给出照做即可的命令）。**SQLite 仅作为"被查询的数据源"保留**（数据银行数据源配置），
   与本条无关，不要连它一起清。
   所以通常不再需要设 `MOCKAPI_DB_URL`：`cd backend && .venv/bin/pytest <文件> -q` 就跑在
   `mockapi_test`（先 `docker start mockapi-mysql`，库不存在时用 root 建）。
   写 SQL 仍按 MySQL 口径：排序用 `Model.col.is_(None), Model.col.asc()` 代替 `nulls_last()`
   （MySQL 1064）；裸 SQL 中保留字（key/value）用反引号包裹。
   历史原因：方言差异曾导致漏检 —— 实测沉淀 `NULLS LAST`（MySQL 1064）、保留字裸写 `key`
   （MySQL 1064）、`is_(True)` 布尔语义等问题在 sqlite 下全绿。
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
