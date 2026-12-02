# SimMock Deployment Guide

English | [简体中文](DEPLOY.md)

This guide covers single-container production deployment for **SimMock**. For database architecture, the 41-table catalog, and partition maintenance, see the [Database Guide](docs/database.en.md).

## Prerequisites

- A Linux server (`x86_64` or `arm64`) with Docker installed
- **MySQL 8.0+** (log percentile analytics require window functions not available in 5.7; requires JSON and RANGE partitioning support)

---

## Step 1: Create the MySQL Database

```sql
CREATE DATABASE IF NOT EXISTS simmock CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'mockuser'@'%' IDENTIFIED BY 'your-password-here';
GRANT ALL PRIVILEGES ON simmock.* TO 'mockuser'@'%';
FLUSH PRIVILEGES;
```

- **Configure UTC timezone**: Set MySQL’s default time zone to UTC (`--default-time-zone='+00:00'` or `default-time-zone = '+00:00'`). The application writes UTC timestamps; aligning database defaults prevents time-offset issues.
- **Shared-schema compatibility**: All tables use the `simmock_` prefix. [simmock_schema.sql](simmock_schema.sql) creates **zero foreign key constraints**, so the database account does not need the `REFERENCES` privilege (cascading cleanup is enforced by `app/services/cascade.py`), and no external migration metadata table is created.

---

## Step 2: Initialize Schema and Admin User

The container image does **not** initialize tables on startup. The repository-root [simmock_schema.sql](simmock_schema.sql) is the single DDL source of truth (keep the leading `SET NAMES utf8mb4;` intact so UTF-8 comments and display names are not corrupted). It creates 41 `simmock_*` tables and seeds the initial administrator `admin` / `admin123` (**change the password immediately after first login**).

```bash
mysql -h MySQL-IP -P 3306 -u your-user -p simmock < simmock_schema.sql
```

> ⚠️ **For fresh installation or empty-database rebuild only**
> `simmock_schema.sql` starts with `DROP TABLE IF EXISTS` for all 41 tables. **Never run it against an existing database containing live data.** For future incremental upgrades, back up first and follow the [Database Guide](docs/database.en.md).

To create an additional administrator after the container starts:

```bash
docker exec simmock-app sh -c \
  'SIMMOCK_JWT_SECRET=$(cat /app/data/jwt_secret) \
   python -m app.cli init-admin <username> <password>'
```

> **Note on `docker exec` and `SIMMOCK_JWT_SECRET`**: When `-e SIMMOCK_JWT_SECRET` is omitted at startup, `docker-entrypoint.sh` generates and persists it to `/app/data/jwt_secret`, which is not automatically exported to `docker exec` shells. Read it via `sh -c` as shown above (or pass `-e SIMMOCK_JWT_SECRET=...` explicitly at `docker run`).

---

## Step 3: Create the Database Connection File

Store the database connection string in a host file mounted read-only into the container so credentials never appear in `docker inspect` or process arguments:

```bash
mkdir -p /opt/simmock/secrets
echo 'mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/simmock' > /opt/simmock/secrets/db_url
chmod 600 /opt/simmock/secrets/db_url
```

> The container reads `/app/secrets/db_url` on every start/restart. Keep this file on the host for the lifetime of the container, protected with `chmod 600` and `:ro` mount.

---

## Step 4: Deploy

### Online Deployment

```bash
# 1) Upload source and build the image
scp -r /path/to/SimMock user@your-server:/opt/simmock
cd /opt/simmock
docker build -t simmock-platform:latest .

# 2) Start the container (after Step 1–3)
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 80:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  simmock-platform:latest

# 3) Verify readiness, version, and tables
curl -f http://localhost/api/v1/health/ready
mysql -h MySQL-IP -P 3306 -u your-user -p simmock -e \
  "SELECT COUNT(*) AS business_tables FROM information_schema.tables
     WHERE table_schema = DATABASE() AND table_name LIKE 'simmock\_%';"
```

> `/api/v1/health` is a liveness probe only; `/api/v1/health/ready` checks database connectivity, render pools, and the log queue (returning HTTP 200 and readiness status). Before opening traffic, confirm `business_tables = 41`, then open `http://<server-ip>`, sign in as `admin` / `admin123`, and change the password.

### Offline Deployment

For air-gapped environments, build and export the image archive from the repository root:

```bash
# Package on build machine (amd64 or arm64)
./pack-for-offline.sh amd64

# Copy archive and schema SQL to target server
scp simmock-platform-amd64.tar.gz simmock_schema.sql user@server:/opt/simmock/

# Load on target server
cd /opt/simmock
docker load < simmock-platform-amd64.tar.gz
```

Then complete Steps 1–4 above (create DB → import `simmock_schema.sql` → create `db_url` → `docker run` → verify readiness and table count).

---

## Security & TLS (HTTPS)

HTTP is enabled by default. Enable TLS in production to protect login credentials and JWTs in transit.

### Self-Signed TLS

```bash
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 443:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  -e SIMMOCK_TLS_ENABLED=true \
  simmock-platform:latest
```

When no custom certificate is supplied, `docker-entrypoint.sh` generates a 10-year self-signed certificate persisted to `/app/data/tls.crt` and `/app/data/tls.key`.

### Custom Certificate (Recommended)

```bash
docker run -d \
  --name simmock-app \
  --restart unless-stopped \
  -p 443:80 \
  -v simmock-data:/app/data \
  -v /opt/simmock/secrets/db_url:/app/secrets/db_url:ro \
  -v /opt/simmock/certs:/app/certs:ro \
  -e SIMMOCK_DB_URL_FILE=/app/secrets/db_url \
  -e SIMMOCK_TLS_ENABLED=true \
  -e SIMMOCK_TLS_CERT=/app/certs/server.crt \
  -e SIMMOCK_TLS_KEY=/app/certs/server.key \
  simmock-platform:latest
```

### Security & Network Environment Variables

| Variable | Default | Description |
|---|---|---|
| `SIMMOCK_TLS_ENABLED` | `false` | Enable HTTPS |
| `SIMMOCK_TLS_CERT` | empty | Custom cert path (auto-generated at `/app/data/tls.crt` when empty and TLS is enabled) |
| `SIMMOCK_TLS_KEY` | empty | Custom key path (auto-generated at `/app/data/tls.key` when empty and TLS is enabled) |
| `SIMMOCK_TLS_HOST` | `localhost` | CN/SAN hostname for auto-generated self-signed certs |
| `SIMMOCK_PORT` | `80` | Container listen port (also used by `HEALTHCHECK`) |
| `SIMMOCK_LOGIN_RATE_LIMIT` | `10/minute` | Login rate-limit threshold |
| `SIMMOCK_CORS_ORIGINS` | empty | Comma-separated allowed CORS origins; keep empty for same-origin deployment |
| `SIMMOCK_CONFIRM_SECRET` | empty | Signing secret for write-confirmation tokens; required across multiple workers/replicas unless sharing `/app/data` |
| `SIMMOCK_CONFIRM_SECRET_FILE` | `/app/data/confirm_secret` | Persisted auto-generated confirmation secret path |

### Built-In Security Guardrails

- **Authentication**: Passwords hashed with bcrypt, JWT secret ≥ 32 chars, login rate-limiting with uniform failure responses, fail-closed CORS.
- **Encryption at Rest & Headers**: Data source passwords, AI API keys, and S3 credentials are encrypted with `secret_box` (Fernet). Platform APIs emit `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, `CSP frame-ancestors 'none'`, and HSTS over HTTPS.
- **Mock Fidelity & XSS Isolation**: `/mock/*` responses preserve custom headers and `Content-Type` while enforcing `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and script-blocking CSP.
- **One-Time Confirmation Tokens & Multi-Replica Safety**: High-risk write operations require a single-use token backed by a DB unique constraint. Multi-worker (`--workers > 1`) or multi-replica setups must share `/app/data` or configure an identical `SIMMOCK_CONFIRM_SECRET`.

---

## Configuration & Operations

### Encryption Master Key

Sensitive secrets derive their encryption key from `SIMMOCK_JWT_SECRET` by default. For an independent key or key rotation:

| Variable | Default | Description |
|---|---|---|
| `SIMMOCK_ENC_MASTER_KEY` | empty | Independent master encryption key |
| `SIMMOCK_ENC_LEGACY_KEYS` | empty | Comma-separated previous master keys retained during key rotation to decrypt existing ciphertext |

### Unified Outbound Policy (SSRF Protection)

AI calls, template `http_get`/`http_post`, Data Bank HTTP/database sources, fallback passthrough, and S3 storage all share the unified outbound guard (`app/services/outbound_guard.py`) with DNS-rebinding-safe IP pinning:

| Variable | Default | Description |
|---|---|---|
| `SIMMOCK_OUTBOUND_ALLOW_PRIVATE` | `false` | Allow internal/loopback/reserved/CGNAT addresses |
| `SIMMOCK_OUTBOUND_ALLOWLIST` | empty | Comma-separated allowlist (IP / CIDR / domain + optional `:port`; `[::1]:8080` for IPv6; `/0` forbidden) |
| `SIMMOCK_OUTBOUND_DENYLIST` | empty | Comma-separated denylist (highest priority; applies to both public and private targets) |
| `SIMMOCK_SQLITE_DATA_DIR` | empty | Allowed directory boundary for SQLite Data Bank files |

Evaluation order: **`outbound_denylist` > public targets allowed if not denied > private targets require both `outbound_allow_private=true` and an `outbound_allowlist` match (empty allowlist denies all, fail-closed)**. Values saved under **System Settings → Outbound Security** override environment variables.

### Auth, Body Limits & Performance

| Variable | Default | Description |
|---|---|---|
| `SIMMOCK_JWT_EXPIRES_MIN` | `720` | JWT expiration (minutes) |
| `SIMMOCK_BCRYPT_ROUNDS` | `12` | bcrypt cost factor |
| `SIMMOCK_TEMPLATE_RATE_LIMIT` | `600/minute` | Template debug/render rate limit |
| `SIMMOCK_TEMPLATE_MAX_BODY_MB` | `8` | Template endpoint max request body (MB) |
| `SIMMOCK_MAX_REQUEST_BODY_MB` | `0` | Global max request body (MB, `0` = unlimited) |

See [docs/user-manual.en.md](docs/user-manual.en.md) §21 for render pool (`SIMMOCK_RENDER_WORKERS` / `SIMMOCK_STATIC_RENDER_CACHE_*`), mock cache, rate-limit, and async log-queue tuning.

### Prometheus Metrics (`/metrics`)

`GET /metrics` (no `/api/v1` prefix) exposes Prometheus text metrics in **fail-closed** mode: returns `404` unless `SIMMOCK_METRICS_TOKEN` is set.

```bash
curl -fsS -H "Authorization: Bearer <token>" http://localhost/metrics | head
```

### Request Log Partition Maintenance (Monthly Recommended)

`simmock_request_logs` is monthly `RANGE`-partitioned through `2028-12` plus `pmax`. Run the container script monthly via cron so rows never spill into `pmax` (details in [Database Guide §4.1](docs/database.en.md#41-monthly-partition-maintenance-for-simmock_request_logs)):

```bash
# Preview changes
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --dry-run

# Create missing partitions for the next 12 months
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py

# Optional: purge partitions older than N months (permanent deletion)
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --retention-months 24
```

### Unified Object Storage (Avatars / Assets / AI & Comment Images)

Object metadata lives in `simmock_storage_objects`. Administrators can configure storage backends under **System Settings → Storage** for avatars (`db` default), asset files (`db` default), and AI/comment images (`local` default). Changing a backend applies only to new writes; existing objects remain readable from their recorded `source`.

| Backend | Payload Location | Operational Notes |
|---|---|---|
| `db` | `simmock_storage_objects.content_b64` | Included in `mysqldump` (~1.33× size); check `max_allowed_packet` and reverse-proxy upload limits |
| `local` | `SIMMOCK_AI_IMAGE_LOCAL_DIR` (`/app/data/ai-images`) | Persist and back up `/app/data` |
| `s3` | S3-compatible bucket (OSS / MinIO) | Configure bucket policy and backups; migrate existing objects before changing buckets/prefixes |

- **`db` backend limits**: `MEDIUMTEXT` caps single files at `11 MB` (~`15.4 MB` Base64). Ensure `max_allowed_packet` is ≥ `16M` (`64M` recommended) and reverse proxies allow at least `client_max_body_size 12m;`.
- **`/app/data` volume contents**:

  | Path | Purpose | Impact if Lost |
  |---|---|---|
  | `/app/data/jwt_secret` | Auto-generated JWT secret | Invalidates issued tokens |
  | `/app/data/confirm_secret` | Confirmation token signing secret | Cross-worker/existing tokens fail verification |
  | `/app/data/tls.crt`, `/app/data/tls.key` | Auto-generated self-signed TLS cert/key | Regenerated when TLS is enabled |
  | `/app/data/ai-images` | `local` backend object files | Stored images/files become unreadable |

---

## Multi-Arch Builds & Common Commands

```bash
# Enable cross-arch emulation (Intel Mac ↔ ARM server)
docker run --privileged --rm tonistiigi/binfmt --install all

# Export offline archive
./pack-for-offline.sh arm64   # or amd64

# Container lifecycle
docker logs -f simmock-app
docker restart simmock-app
docker stop simmock-app
docker start simmock-app
docker rm -f simmock-app
docker build -t simmock-platform:latest .
```
