# Mock API Platform - Codex Agent Guide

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
