# SimMock

[简体中文](README.md) | English

<p align="center">
  <img src="frontend/public/logo.svg" alt="SimMock" width="140" />
</p>

> Built from years of hands-on QA work to solve real pain points across upstream/downstream connectivity, dynamic mocking, environment isolation, and test data—delivering flexible dynamic responses that support development, testing, and team management.

SimMock brings APIs, response templates, the template engine, data bank, AI assistant and call logs into a single workbench.
The backend is FastAPI (async) with a Vue 3 frontend. The template engine extends a Jinja2 sandbox with JSON
directives (`$if / $repeat / $set / $switch / $raw`) and a built-in function library. Production ships as one
same-origin container.

<p align="center">
  <img src="docs/showcase/assets/en/hero.gif" alt="SimMock workbench demo" width="900" />
</p>

**What you get:**

- ⚡ **Up in 30 seconds**: `./dev-start.sh` starts MySQL, the backend and the frontend in one go
- 🧩 **Data bank**: SQL / HTTP operation assets (read-only by default; self-hosted sources can opt into writes) and interface / global variables (`${vars.interface.*}` / `${vars.global.*}`)
- 🤖 **AI template assistant**: OpenAI-compatible providers, chat-driven template generation and repair, automatic reasoning-switch detection
- 🛡️ **Template guardrails**: repeat limits, recursion-depth limits, render timeouts, unified outbound SSRF policy (denylist-first; private/reserved ranges blocked by default unless enabled with allowlist across AI, HTTP, data sources, passthrough and S3; IP pinning against DNS rebinding)
- 🔄 **Version history**: every save snapshots the example; view and roll back (latest 50 versions per template)

---

## Table of Contents

1. [Quickstart](#quickstart)
2. [What it does](#what-it-does)
3. [UI tour](#ui-tour)
4. [Architecture](#architecture)
5. [Documentation](#documentation)
6. [License](#license)

---

## Quickstart

### Local Development

> **Fastest path**: with Docker, Python 3.13 and Node 22.18+ installed, `./dev-start.sh` starts MySQL, the backend (:8000) and the frontend (:5173) in one go.

```bash
./dev-start.sh
# frontend http://localhost:5173  backend http://localhost:8000  login admin / admin123
```

| Service | Address | Notes |
|---------|---------|-------|
| Frontend | `http://localhost:5173` | Vue 3 + Vite workbench (Vite proxies `/api` to the backend) |
| Backend | `http://localhost:8000` | FastAPI, `/docs` serves the generated API reference |
| MySQL | `127.0.0.1:13306` | container `simmock-mysql`, database `simmock` / `mockuser` / `mockpass` |

### Production Deployment (Docker)

Production packages the frontend dist, backend API, and mock engine into a single same-origin container exposing port `80` (requires **MySQL 8.0+**):

1. **Create the database and initialize the schema** ([simmock_schema.sql](simmock_schema.sql) includes `DROP TABLE` and is for fresh initialization only; it creates 41 `simmock_*` tables and seeds `admin` / `admin123`):

```bash
mysql -h <MySQL-IP> -P 3306 -u <user> -p -e \
  "CREATE DATABASE IF NOT EXISTS simmock CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
mysql -h <MySQL-IP> -P 3306 -u <user> -p simmock < simmock_schema.sql
```

2. **Create a read-only database connection file** (keeps credentials out of `docker inspect`):

```bash
mkdir -p /opt/simmock/secrets
echo 'mysql+aiomysql://mockuser:your-password@<MySQL-IP>:3306/simmock' > /opt/simmock/secrets/db_url
chmod 600 /opt/simmock/secrets/db_url
```

3. **Build the image and start the container**:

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

4. **Verify readiness and sign in**:

```bash
curl -f http://localhost/api/v1/health/ready
```

Open `http://<server-ip>`, sign in as `admin` / `admin123`, and change the password immediately.

> For air-gapped environments, run `./pack-for-offline.sh [amd64|arm64]` to export an offline archive; see [DEPLOY.en.md](DEPLOY.en.md) for TLS/HTTPS, encryption keys, and full operations guidance.

---

## What it does

| Capability | What you get | Where |
|------------|--------------|-------|
| **API mocking** | Project → directory → API → template, multi-level match conditions and response strategies | Workbench |
| **Template engine** | `$if/$repeat/$set/$switch/$raw` JSON directives plus 30+ built-in functions, executed in a Jinja2 sandbox | API response body |
| **Data bank** | SQL / HTTP operation assets (read-only by default), global and interface variables | `Data bank` |
| **AI configuration** | System config (everyone by default / per-user grants) plus personal config per user | `System settings` / `Profile` |
| **AI template assistant** | Chat-driven template generation and repair, syntax explanations, reasoning switch | `Workbench` |
| **Version history** | Automatic snapshot on every save; view and roll back (50 versions) | `Version history` |
| **Call logs** | Full request / response plus the matched rules | `Call logs` |
| **Security** | bcrypt, JWT, login rate limiting, secret_box encryption, SSRF protection, render guardrails | Global |

## UI tour

Recorded from the running system (English UI, data from the showcase project):

**Dynamic templates: `$repeat` / `$if` / variables**

<p align="center">
  <img src="docs/showcase/assets/en/template.gif" alt="Dynamic templates: $repeat / $if / variables" width="880" />
</p>

**Send a request, inspect the response and log**

<p align="center">
  <img src="docs/showcase/assets/en/try-log.gif" alt="Try runner and call logs" width="880" />
</p>

**Data bank: SQL queries and reusable variables**

<p align="center">
  <img src="docs/showcase/assets/en/databank.gif" alt="Data bank: SQL queries and reusable variables" width="880" />
</p>

| APIs & template matching | Call logs |
|---|---|
| ![APIs and template matching](docs/showcase/assets/en/shots/shot-api-stub.png) | ![Call logs](docs/showcase/assets/en/shots/shot-logs.png) |

| AI assistant | Projects |
|---|---|
| ![AI template assistant](docs/showcase/assets/en/shots/shot-ai.png) | ![Projects](docs/showcase/assets/en/shots/shot-projects.png) |

| Template editor and live preview | Data bank and variables |
|---|---|
| ![Template editor and live preview](docs/showcase/assets/en/shots/shot-template.png) | ![Data bank and variables](docs/showcase/assets/en/shots/shot-databank.png) |

> Assets are recorded and generated from the real system by `scripts/showcase/run.sh`; see
> [docs/showcase/README.md](docs/showcase/README.md) to re-run them.

---

## Architecture

| Layer | Technology |
|-------|------------|
| Backend | FastAPI (Python 3.13) · SQLAlchemy 2.x (async) |
| Database | MySQL 8.0 (production and tests, the only dialect) |
| Frontend | Vue 3 + TypeScript + Vite + Element Plus |
| Template engine | Jinja2 sandbox + custom JSON directive extensions |
| Container | Docker (single container: frontend dist + backend + mock engine + uvicorn) |

---

## Documentation

- Chinese README: [README.md](README.md)
- English user manual: [docs/user-manual.en.md](docs/user-manual.en.md)
- Chinese user manual: [docs/user-manual.md](docs/user-manual.md)
- Production deployment guide: [DEPLOY.en.md](DEPLOY.en.md) · [简体中文](DEPLOY.md)
- Database architecture & schema guide: [docs/database.en.md](docs/database.en.md) · [简体中文](docs/database.md)

---

## License

This project is licensed under the [Apache License 2.0](LICENSE).
