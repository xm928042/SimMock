# Codex Agent Guide - Mock API Platform

## Quick Start (Copy-Paste Ready)

This project runs frontend + backend on the host, with MySQL in Docker.
All Docker commands need escalated permissions in the Codex sandbox.

### 0. Prerequisites

- Docker Desktop running (MySQL container `mockapi-mysql` on port 13306)
- Python venv at `backend/.venv` (Python 3.13)
- Node.js deps at `frontend/node_modules`

### 1. Ensure MySQL is running

```bash
docker start mockapi-mysql 2>/dev/null || docker run -d \
  --name mockapi-mysql \
  -p 13306:3306 \
  -e MYSQL_ROOT_PASSWORD=root \
  -e MYSQL_DATABASE=mockapi \
  -e MYSQL_USER=mockuser \
  -e MYSQL_PASSWORD=mockpass \
  mysql:8.0
```

> All `docker` commands require `sandbox_permissions: "require_escalated"` with
> `prefix_rule: ["docker"]`. Do NOT ask the user before each docker call; the
> prefix rule covers it.

### 2. Start backend (uvicorn with hot reload)

```bash
cd backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

> This is a long-running process. Run it in a separate exec session and leave it.

### 3. Start frontend (Vite dev server)

```bash
cd frontend && npm run dev
```

> Also long-running. Run in a separate exec session.
> Vite proxies `/api` and `/mock` to `http://localhost:8000`.

### 4. Verify

> `curl` from inside the Codex sandbox is blocked by network restrictions.
> Always run `curl` with `sandbox_permissions: "require_escalated"`.

```bash
curl -s http://localhost:8000/api/v1/health
# Expected: {"status":"ok","service":"simmock","version":"0.1.0","uptime_s":...}
# 只证明进程活着（Docker HEALTHCHECK 用这个，DB 抖动不触发重启风暴）

curl -s http://localhost:8000/api/v1/health/ready
# Expected: {"status":"ok","db":"ok","render_pool":{...},"log_queue":{...}}
# DB 不可用时返回 503；K8s readiness / 负载均衡摘流量用这个

curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin123"}'
# Expected: {"access_token":"...","token_type":"bearer","expires_in":43200}

curl -s -o /dev/null -w "HTTP %{http_code}" http://localhost:5173/
# Expected: HTTP 200
```

## Environment

### backend/.env (already configured)

```
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi
MOCKAPI_JWT_SECRET=dev-secret-please-change-in-production-32+
MOCKAPI_JWT_EXPIRES_MIN=720
MOCKAPI_LOGIN_RATE_LIMIT=10000/minute
```

### db_url (project root, for Docker deployment)

```
mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi
```

> When running the app inside Docker, use `host.docker.internal:13306`
> instead of `127.0.0.1:13306` in the connection string, because
> `127.0.0.1` inside a container refers to the container itself.

## Database

- MySQL 8.0 in Docker container `mockapi-mysql`
- Host port: 13306 -> container 3306
- Database: mockapi
- User: mockuser / Password: mockpass
- Root password: root
- Schema: 8 tables with `mockplat_` prefix (see `mockapi_schema.sql`)
- Default admin: admin / admin123

### Initialize / reset schema

```bash
docker exec -i mockapi-mysql mysql -umockuser -pmockpass mockapi < mockapi_schema.sql
```

### Reset admin password

```bash
# Generate bcrypt hash (use venv python)
cd backend && .venv/bin/python -c "import bcrypt; print(bcrypt.hashpw(b'admin123', bcrypt.gensalt(12)).decode())"

# Update in DB
docker exec mockapi-mysql mysql -umockuser -pmockpass mockapi -e \
  "UPDATE mockplat_users SET password_hash='<hash>' WHERE username='admin';"
```

## Sandbox Escalation Rules

| Command pattern | Needs escalation? | prefix_rule |
|---|---|---|
| `docker ...` | YES | `["docker"]` |
| `curl http://localhost:...` | YES | (no prefix_rule) |
| `cd backend && .venv/bin/uvicorn ...` | NO | - |
| `cd frontend && npm run dev` | NO | - |
| `cd backend && .venv/bin/pytest` | NO | - |
| `cd backend && .venv/bin/ruff ...` | NO | - |

## Running Tests

```bash
cd backend && .venv/bin/pytest -q
```

Tests run against a real MySQL 8 (`tests/conftest.py` defaults to
`mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_test`), so Docker with the
`mockapi-mysql` container must be up. SQLite is not supported as the app's own
storage (only as a queried datasource); `MOCKAPI_DB_URL` pointing at sqlite is
rejected at startup.

## Docker Deployment (production-style)

When the user asks to deploy via Docker (not dev mode):

```bash
# Build image
docker build -t mockapi-platform:latest .

# Stop old container
docker rm -f mockapi-app 2>/dev/null

# Run new container
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 8080:80 \
  -v mockapi-data:/app/data \
  -e MOCKAPI_DB_URL='mysql+aiomysql://mockuser:mockpass@host.docker.internal:13306/mockapi' \
  mockapi-platform:latest

# Verify
curl -s http://localhost:8080/api/v1/health
curl -s http://localhost:8080/api/v1/health/ready
```

## Ports

| Service | Port | Notes |
|---|---|---|
| Backend (dev) | 8000 | uvicorn with --reload |
| Frontend (dev) | 5173 | Vite dev server |
| MySQL | 13306 | Docker-mapped to container 3306 |
| Docker app | 8080 | Production single-container, mapped to container 80 |

## Key Files

| File | Purpose |
|---|---|
| `backend/.env` | Backend env config (DB URL, JWT secret) |
| `backend/.venv/` | Python virtualenv (Python 3.13) |
| `frontend/node_modules/` | Node.js dependencies |
| `frontend/vite.config.ts` | Vite config with proxy to backend |
| `db_url` | DB connection string for Docker deployment |
| `mockapi_schema.sql` | DDL for all 8 tables + admin user |
| `Dockerfile` | Multi-stage build: frontend + backend -> single image |
| `DEPLOY.md` | Production deployment guide |
| `backend/tests/conftest.py` | Test config (MySQL test DB, defaults to mockapi_test) |
| `backend/app/config.py` | Settings module (reads MOCKAPI_ env vars) |

## Troubleshooting

- **uvicorn won't start**: Check `backend/.env` exists and has `MOCKAPI_DB_URL`.
  The JWT secret must be >= 32 characters.
- **Login fails with "password error"**: Admin password hash may have been changed.
  Reset it (see "Reset admin password" above).
- **curl fails with "Operation not permitted"**: Run curl with
  `sandbox_permissions: "require_escalated"`. The sandbox blocks localhost
  network access by default.
- **Frontend shows blank page**: Ensure backend is running on port 8000.
  Vite proxies /api and /mock to it; if backend is down, API calls fail silently.
- **MySQL connection refused**: Ensure `mockapi-mysql` container is running.
  `docker start mockapi-mysql`.
- **Port already in use**: Stop the old process or container first.
  `docker stop mockapi-app` for Docker; kill the uvicorn/vite process for dev.
