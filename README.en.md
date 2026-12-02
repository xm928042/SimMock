# SimMock — Self-Hosted Dynamic API Mocking Platform

[简体中文](README.md) | English

> **Self-Hosted Dynamic API Mocking Platform** · Programmable Templates (`$if` / `$repeat` / `$set` / `$switch` / `$raw`) · Data Bank (SQL / HTTP) · Upstream Proxy & Recording · OpenAPI 3 / 3.1 & CI CLI · 93-Locale Faker · AI Assistant

<p align="center">
  <img src="frontend/public/logo.svg" alt="SimMock" width="140" />
</p>

> Built from years of hands-on QA work to solve real pain points across upstream/downstream connectivity, dynamic mocking, environment isolation, and test data—delivering flexible dynamic responses that support development, testing, and team management.

**SimMock** is an **open-source, self-hosted Web API Mocking Platform** designed for developers, QA engineers, and multi-team collaboration. It unifies **API management, multi-stub rule-based routing, a programmable template engine, live SQL/HTTP data sources (Data Bank), fallback upstream proxy & traffic recording, OpenAPI 3 & CI CLI contract gates, a global AI assistant, call logs, and team RBAC with audit trails** in one workbench.

The backend runs on **FastAPI (async) + MySQL 8.0** with a **Vue 3 + TypeScript + Element Plus** frontend. Its template engine extends a **Jinja2 sandbox** with JSON directives and 93-locale Faker support, and production ships as a **single same-origin Docker container** ready for air-gapped or private intranet deployment.

<p align="center">
  <img src="docs/showcase/assets/en/hero.gif" alt="SimMock workbench demo" width="900" />
</p>

**Highlights:**

- 🎯 **Multi-Response Rule Routing per API**: Configure multiple response templates (stubs) per endpoint with Header / Query / Path / Body match conditions (equals, regex, existence; `all` / `any` match modes), priority ordering, and default fallback—plus fixed/random/weak-network latency simulation (800–3000ms) and binary/image asset responses
- ⚡ **Programmable Template Engine + 93-Locale Faker**: Jinja2 sandbox extended with `$if / $repeat / $set / $switch / $raw` directives, 30+ built-in functions, and full Faker locales (e.g., `${faker_zh.name()}`, `${faker.mobile()}`), supporting Python arithmetic/expressions on generated values (`${random_int(1, 100) - 1}`) and cross-API upstream chaining (`${upstream.api[id].body.*}`)
- 🧩 **Data Bank (SQL / HTTP) & Pre/Post Steps**: Connect real MySQL / PostgreSQL / SQLite / HTTP upstream sources (read-only by default; self-hosted sources can opt into writes) and inject query results via `${vars.interface.*}` / `${vars.global.*}` or pre/post execution steps
- 🔀 **Fallback Upstream Proxy & Traffic Recording**: Set an upstream `base_url` to proxy unmatched requests to a real backend for gradual migration; enable automatic miss recording or one-click "Record as template" directly from call logs
- 📜 **OpenAPI 3 / 3.1 Import/Export & CI Contract CLI**: Bidirectional native JSON and OpenAPI 3/3.1 import/export (`rename / skip / overwrite` conflict strategies) plus `python -m app.cli openapi export / import / lint / diff` for CI contract gating
- 🤖 **Global AI Assistant**: OpenAI-compatible multi-provider setup with automatic reasoning-switch detection; chat-driven template generation/repair, selection editing, vision-to-template from screenshots, Data Bank SQL/HTTP generation, and call-log anomaly / P95-P99 latency diagnostics
- 🛡️ **Team Governance, Audit & Security**: 6-tier RBAC roles, 50-version snapshots with field-level diff/rollback, comments, optimistic locking (`ETag`/`If-Match`), audit logs with restore, Prometheus `/metrics`, unified outbound SSRF protection (denylist-first private/reserved blocking + IP pinning against DNS rebinding), `secret_box` encryption, and render guardrails

---

## Table of Contents

1. [10-Second Template Tour](#10-second-template-tour)
2. [What it does](#what-it-does)
3. [Quickstart](#quickstart)
4. [UI tour](#ui-tour)
5. [Architecture](#architecture)
6. [Documentation](#documentation)
7. [License](#license)

---

## 10-Second Template Tour

### 1. Request-Driven Dynamic Rendering (Locals, Random Arithmetic, 93-Locale Faker, Loops & Conditions)

**1. Request** (project `demo`, endpoint `/orders/preview`):

```bash
curl 'http://localhost:8000/mock/demo/orders/preview?vip=1'
```

**2. Response template** (combines `$set`, `${raw_score - 1}`, multi-locale Faker, `$repeat`, `$if`, and `default()` for optional query params):

```json
{
  "$set": {
    "count": "${random_int(1, 3)}",
    "raw_score": "${random_int(80, 100)}"
  },
  "env": "${vars.global.env}",
  "score_adjusted": "${raw_score - 1}",
  "user": {
    "id": "${snowflake()}",
    "name": "${faker('en_US').name()}",
    "phone": "${faker('en_US').phone_number()}"
  },
  "items": [
    "${repeat(count)}",
    {
      "seq": "${index1}",
      "sku": "${uuid_short()}"
    }
  ],
  "vip_notice": {
    "$if": "default(request.query.vip, '') == '1'",
    "$then": "VIP priority lane",
    "$else": "Standard lane"
  }
}
```

**3. Live preview / actual response** (assuming `vars.global.env="staging"`, `count=2`, and `raw_score=95`):

```json
{
  "env": "staging",
  "score_adjusted": 94,
  "user": {
    "id": 807271079524433921,
    "name": "Sarah Miller",
    "phone": "555-019-2834"
  },
  "items": [
    { "seq": 1, "sku": "9c570f8a" },
    { "seq": 2, "sku": "e573f59f" }
  ],
  "vip_notice": "VIP priority lane"
}
```

> Without `?vip=1`, `vip_notice` switches to `"Standard lane"`; every request re-evaluates random values, Snowflake IDs, Faker fields, and the `items` count.

---

### 2. Cross-API Upstream Response Chaining (Stateful via `X-Mock-Session`)

**1. Call API A first (create order, `id=12`)**:

```bash
curl -H 'X-Mock-Session: s-1001' 'http://localhost:8000/mock/demo/orders/create'
```

API A template:

```json
{
  "order_id": "${uuid_short()}",
  "pay_status": "${random_choice(['paid', 'unpaid'])}",
  "amount": "${random_int(10, 99)}"
}
```

Suppose API A returns:

```json
{
  "order_id": "a93e71b2",
  "pay_status": "paid",
  "amount": 68
}
```

**2. Call API B with the same `X-Mock-Session` (query order status, `id=13`)**:

```bash
curl -H 'X-Mock-Session: s-1001' 'http://localhost:8000/mock/demo/orders/status'
```

API B template (reads API A's actual response in the same session and branches accordingly):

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

**3. API B actual response**:

```json
{
  "code": 0,
  "order_id": "a93e71b2",
  "upstream_http_status": 200,
  "paid": true
}
```

> If API A randomly returned `"unpaid"`, API B takes `$else` and returns `{"code": 404, "order_id": "a93e71b2", "paid": false}`. If API A has not been called yet, `default()` falls back `order_id` to `""` without raising an error.

---

## What it does

| Capability | What you get | Manual |
|------------|--------------|--------|
| **API mocking & multi-stub routing** | Project → directory → API → multiple stubs; Header / Query / Path / Body match conditions (equals, regex, existence; `all`/`any`), priority routing & default fallback | [§4](docs/user-manual.en.md#4-apis-and-templates-api-and-stubs) · [§5](docs/user-manual.en.md#5-match-conditions-match-conditions) |
| **Fallback proxy & recording** | Forward unmatched requests to a real upstream `base_url` for gradual mocking; auto-record misses or convert any call log into a default stub | [§4.5](docs/user-manual.en.md#45-fallback-upstream-proxy-and-recording-fallback-upstream) |
| **Programmable templates & Faker** | Jinja2 sandbox + `$if / $repeat / $set / $switch / $raw` JSON directives + 30+ built-in functions + 93-locale Faker + Python expressions | [§7](docs/user-manual.en.md#7-template-syntax-template-syntax) · [§8](docs/user-manual.en.md#8-built-in-function-library-functions) |
| **Cross-API chaining & pre/post steps** | Reference prior API responses via `${upstream.api[id].*}` in the same session; execute pre/post SQL or HTTP steps per response | [§7.9b](docs/user-manual.en.md#79b-upstream-response-references-upstream-response) |
| **Data bank & variables** | SQL / HTTP operation assets (read-only by default; opt-in writes for self-hosted sources) plus interface and global variables (`${vars.*}`) | [§7.9](docs/user-manual.en.md#79-variables-and-data-bank-data-bank) |
| **OpenAPI 3 & CI CLI** | Native JSON and OpenAPI 3/3.1 import/export (`rename/skip/overwrite`); `python -m app.cli openapi export / import / lint / diff` for CI gates | [§17](docs/user-manual.en.md#17-import-and-export-port) · [§22](docs/user-manual.en.md#22-command-line-openapi--ci-cli-openapi) |
| **Latency & binary assets** | Fixed, ranged random, and weak-network latency profiles (800–3000ms); inline image and attachment responses from the asset library | [§7.12](docs/user-manual.en.md#712-latency-simulation-delay) · [§7.13](docs/user-manual.en.md#713-asset-library-and-asset-responses-assets) |
| **Global AI assistant** | OpenAI-compatible multi-provider config with reasoning-switch probing; template generation/repair, selection edits, screenshot-to-template, SQL/HTTP generation, log & P95/P99 triage | [§23](docs/user-manual.en.md#23-ai-assistant-ai-assistant) |
| **Collaboration, RBAC & audit** | 6-tier RBAC roles, 50-version snapshots with diff/rollback, comments, optimistic locking (`If-Match` / `ETag`), audit logs with restore | [§4.7](docs/user-manual.en.md#47-collaboration-comments-version-diff-and-optimistic-locking-collaboration) · [§16](docs/user-manual.en.md#16-members-and-permissions-members) · [§18](docs/user-manual.en.md#18-audit-log-and-change-history-audit) |
| **Try It & observability** | Smart-prefilled Try It drawer with 4 body formats; full request/response call logs, matched-rule tracing & Prometheus `/metrics` | [§9](docs/user-manual.en.md#9-try-it-drawer-try-runner) · [§10](docs/user-manual.en.md#10-call-logs-log-rules) |
| **Security & render guardrails** | bcrypt, JWT, login rate limiting, `secret_box` encryption, unified outbound SSRF protection (IP pinning against DNS rebinding), repeat/depth/timeout limits | [§13](docs/user-manual.en.md#13-ssrf-and-security-safety) |
| **Single-container deployment** | `./dev-start.sh` for local dev; production ships as one same-origin Docker image (`port 80`) with `./pack-for-offline.sh` air-gap export | [DEPLOY.en.md](DEPLOY.en.md) |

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
| Template engine | Jinja2 sandbox + custom JSON directive extensions + 93-locale Faker |
| Container | Docker (single container: frontend dist + backend + mock engine + uvicorn) |

---

## Documentation

- Chinese README: [README.md](README.md)
- English user manual (23 chapters): [docs/user-manual.en.md](docs/user-manual.en.md)
- Chinese user manual (23 chapters): [docs/user-manual.md](docs/user-manual.md)
- Production deployment guide: [DEPLOY.en.md](DEPLOY.en.md) · [简体中文](DEPLOY.md)
- Database architecture & schema guide: [docs/database.en.md](docs/database.en.md) · [简体中文](docs/database.md)

---

## License

This project is licensed under the [Apache License 2.0](LICENSE).
