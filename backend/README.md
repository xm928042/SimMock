# Mock API Platform - Backend

后端基于 FastAPI + SQLAlchemy 2.x（异步），提供 RESTful Mock 服务。

## 本地开发

详见项目根目录 `README.md` 的「开发环境快速启动」章节。

简要步骤：
1. `docker compose up -d mysql`（启动 MySQL）
2. `cd backend && source .venv/bin/activate && pip install -e ".[dev]"`
3. 配置 `backend/.env`：`MOCKAPI_DB_URL=mysql+aiomysql://mockapi:mockapi@127.0.0.1:3306/mockapi`
4. `alembic upgrade head`（建表）
5. `python -m app.cli init-admin admin admin123`（初始化管理员）
6. `uvicorn app.main:app --reload --host 127.0.0.1 --port 8000`

## 测试

```bash
source .venv/bin/activate
pytest -q   # 应当 215 passed
```

## 目录结构

```
app/
  main.py         FastAPI 应用工厂
  config.py       配置（MOCKAPI_* 环境变量）
  db.py           数据库引擎 / Session 工厂
  models/         ORM 模型（user, project, api, example, log...）
  routers/        路由（auth, users, projects, apis, logs, mock...）
  templates/      模板引擎（Jinja2 + 自定义 JSON 指令）
  security.py     密码哈希 / JWT
alembic/          数据库迁移
tests/            测试（pytest + httpx）
