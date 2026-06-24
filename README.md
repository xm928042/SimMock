# MockPlant

面向测试工程师的企业级 Mock 数据平台。后端 FastAPI + SQLAlchemy 2.x，前端 Vue 3 + Vite + Element Plus，模板引擎在 Jinja2 沙箱之上扩展了 JSON 指令（`$if / $repeat / $set / $switch / $raw`）以及覆盖随机 / 时间 / faker / 编码 / HTTP 的内置函数库。

## 仓库结构

```
backend/        FastAPI 服务，包含 alembic 迁移 / CLI / 模板引擎 / Mock 引擎
frontend/       Vue 3 工作台（项目 → 目录 → 接口 → Example → 日志）
docs/           需求 / 设计 / 计划 / 用户手册
```

## 开发态启动手册

本地推荐配置：Python 3.13 + Node 18+。数据库可用 SQLite（联调首选，无依赖）或 MySQL（生产）。

### 1. 启动后端

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e .

# 准备 .env：默认 SQLite，避免装 MySQL
cat > .env <<'ENV'
MOCKPLANT_DB_URL=sqlite+aiosqlite:///./mockplant_dev.db
MOCKPLANT_JWT_SECRET=dev-secret-please-change-in-production-32+
MOCKPLANT_JWT_EXPIRES_MIN=720
ENV

# 跑迁移
alembic upgrade head

# 初始化管理员账号（CLI 用法：init-admin <username> <password>）
python -m app.cli init-admin admin admin123

# 启服务
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
# 健康检查：curl http://127.0.0.1:8000/api/v1/health
```

### 2. 启动前端

```bash
cd frontend
npm install
npm run dev
# 浏览器访问 http://localhost:5173 → 用 admin / admin123 登录
# Vite 已经把 /api/* 反代到 http://localhost:8000，无需另外配 CORS
```

### 3. 跑一遍端到端

登录后：

1. 新建项目，例如 `code=demo, name=Demo, base_path=/demo`
2. 进工作台，右键侧栏新建目录 / 接口（`GET /orders/list`，匹配规则 `exact`）
3. 在接口详情里编辑默认 Example，把模板填成：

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
4. 命令行命中 mock：

   ```bash
   curl -i -H 'X-Trace-Id: trace-001' http://127.0.0.1:8000/demo/orders/list
   ```
5. 回工作台「日志」面板，能看到这次请求与响应明细。

## 测试

```bash
cd backend && source .venv/bin/activate && pytest -q   # 应当 166 passed
cd frontend && npm run build                            # 类型 / 打包检查
```

## 常见问题

- **`NOT NULL constraint failed: request_logs.id`**：旧版 alembic 迁移在 SQLite 上把 `id` 写成 BIGINT，无法成为 rowid 别名；已在 `backend/alembic/versions/0005_m2_request_logs.py` 修复，对应有回归测试 `backend/tests/test_migrations.py`。如果你拉到旧库，删 `mockplant_dev.db` 重新跑 `alembic upgrade head`。
- **前端 `npm run dev` 看不到接口数据**：确认 `vite.config.ts` 的 `server.proxy['/api']` 还在；否则浏览器会因为跨域被拦。
- **CLI 报 `error reading bcrypt version`**：来自 passlib 与新版 bcrypt 的兼容警告，不影响功能，可通过 `pip install 'bcrypt<4.1'` 消除。

## 文档

- 设计规范：`docs/superpowers/specs/2026-06-23-mockplant-v1-design.md`
- 模板用户手册（前端「手册」抽屉直读）：`docs/user-manual.md`
- 里程碑计划：`docs/superpowers/plans/`
