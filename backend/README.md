# Mock API Platform Backend

## Quick start with Docker

一键起完整开发环境（MySQL + FastAPI）：

```bash
docker compose up -d
# 等待 ~30 秒，MySQL 完成初始化、backend 健康检查通过

# 创建初始管理员账号
docker compose exec backend python -m app.cli init-admin admin admin123

# 打开 http://localhost:8000/docs 看 OpenAPI 文档
```

## Local dev setup (no Docker)

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# adjust .env if needed; for dev tests you can use SQLite
alembic upgrade head
python -m app.cli init-admin admin admin123
uvicorn app.main:app --reload
```

## Tests

```bash
pytest -v
```
