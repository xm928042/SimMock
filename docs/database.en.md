# SimMock Database Guide

English | [简体中文](database.md)

This guide documents the database architecture, initialization contract, categorized catalog of all 41 business tables, request-log partition maintenance, and backup procedures for **SimMock**.

---

## 1. Database Requirements

- **MySQL 8.0+ Only**: SimMock’s application storage supports **MySQL 8.0+** exclusively (SQLite is not supported for application storage; SQLite is supported only as an external Data Bank query target).
  - Log percentile analytics rely on MySQL 8.0 window functions (MySQL 5.7 is not supported).
  - The schema relies on `JSON`, `MEDIUMTEXT`, and MySQL `RANGE` partitioning.
- **Charset & Collation**: Databases and all tables must use `utf8mb4` / `utf8mb4_unicode_ci`. Keep `SET NAMES utf8mb4;` at the top of initialization SQL scripts.
- **Time Zone**: Configure MySQL with UTC (`--default-time-zone='+00:00'`) so database defaults align with application UTC timestamps.
- **`max_allowed_packet`**: When storing uploaded objects or large payloads in the `db` storage backend, set `max_allowed_packet >= 64M` (minimum `16M`).
- **Table Prefix & Shared-Schema Compatibility**: Every table uses the `simmock_` prefix. [simmock_schema.sql](../simmock_schema.sql) does not create any generic migration metadata table (`alembic_version`), making it safe for both dedicated and shared databases.

---

## 2. Core Design Conventions

### 2.1 Zero Foreign Keys & Application-Layer Cascade

[simmock_schema.sql](../simmock_schema.sql) intentionally creates **zero database foreign keys**:

1. Shared database accounts often lack the `REFERENCES` privilege.
2. Circular references (e.g., `simmock_users` ↔ `simmock_ai_configs`) and MySQL restrictions against cascading FKs on base columns of `STORED` generated columns (`simmock_bank_variables.api_id`) are avoided cleanly.
3. Audit trails and historical records remain intact after parent entities are deleted.

All cascading deletes and reference nullification when deleting projects, users, directories, APIs, data sources, or conversations are enforced explicitly in [cascade.py](../backend/app/services/cascade.py).

### 2.2 Pure-SQL Schema Governance

SimMock manages its database schema in **pure SQL** (no Alembic runtime or `alembic_version` table):

- **Fresh installation / empty-DB rebuild**: [simmock_schema.sql](../simmock_schema.sql) is the single DDL source of truth.
- **Two-way sync (ORM ↔ DDL)**: Any change to models in `backend/app/models/*.py` must match [simmock_schema.sql](../simmock_schema.sql) table-for-table and column-for-column, verified by static and live-MySQL checks in [test_schema_sql_guards.py](../backend/tests/test_schema_sql_guards.py).
- **Never re-run `simmock_schema.sql` on an existing database**: It starts with `DROP TABLE IF EXISTS` for all 41 tables. Future incremental upgrades on live databases must back up first and apply standalone incremental SQL scripts.

---

## 3. Complete Catalog of 41 Business Tables

### 3.1 Users, Permissions & System Settings (4)

| Table | Purpose |
|---|---|
| `simmock_users` | Platform users (`session_version` revocation, `locale`, `default_ai_config_id`, avatar pointer) |
| `simmock_user_ai_permissions` | Per-user AI write/query capability flags (`user_id` non-auto-increment PK; all 4 flags default to `0`) |
| `simmock_system_settings` | Key-value global settings (storage backend, outbound SSRF policy, AI cleanup parameters) |
| `simmock_audit_logs` | Platform audit log (`BIGINT` PK, before/after snapshots, optional `ai_step_id` attribution) |

### 3.2 Projects, APIs & Template Versions (7)

| Table | Purpose |
|---|---|
| `simmock_projects` | Mock projects (globally unique `code`, global headers, CORS origins, Faker locale, fallback upstream/recording) |
| `simmock_project_members` | Project membership and roles (project admin / member / viewer) |
| `simmock_project_tokens` | Project API tokens for CI/automation (`sha256` token hash, `read`/`write` scopes) |
| `simmock_directories` | Hierarchical API directory tree (unique name per project & parent directory) |
| `simmock_apis` | Mock API endpoints (method, path, match type, priority, API-level pre/post steps) |
| `simmock_api_examples` | Response stubs/templates (match rules, body, `asset_refs`/`upstream_refs`, `latest_version_no`) |
| `simmock_example_versions` | Automatic template save snapshots supporting diff inspection and rollback |

### 3.3 Call Logs & Upstream Snapshots (2)

| Table | Purpose |
|---|---|
| `simmock_request_logs` | Mock call logs (**monthly RANGE-partitioned**, composite PK `(id, created_at)`, step details, miss diagnostics, raw/redacted bodies) |
| `simmock_upstream_snapshots` | Short-lived upstream response snapshots keyed by `(project_id, session_key, api_id, example_id)` |

### 3.4 Data Bank & Asset Library (7)

| Table | Purpose |
|---|---|
| `simmock_data_sources` | Project data sources (project-owned or preset-backed; passwords encrypted via `secret_box` Fernet) |
| `simmock_datasource_presets` | Global administrator-managed data source presets with connectivity test status |
| `simmock_datasource_preset_grants` | Project-level grants for global data source presets |
| `simmock_datasource_user_grants` | Per-user grants for preset-backed data sources within a project |
| `simmock_bank_operations` | Reusable Data Bank operations (`db_query` read-only/controlled-write SQL, `http_request` payloads & JSONPath capture rules) |
| `simmock_bank_variables` | Global and interface-scoped variables (uses `STORED` generated `api_key` slot; controlled source enum) |
| `simmock_assets` | Project static assets (uploaded files or external 302 URLs, linked to `simmock_storage_objects`) |

### 3.5 Unified Object Storage & Comments (4)

| Table | Purpose |
|---|---|
| `simmock_storage_objects` | Unified object metadata & DB byte store (`db`/`local`/`s3` backends; deduplicated by `(source, sha256)`) |
| `simmock_ai_images` | AI chat & workflow image references with `expires_at` TTL |
| `simmock_comments` | Collaboration comments attached to projects, APIs, or stubs |
| `simmock_comment_images` | Image attachments for comments linked to unified storage objects |

### 3.6 AI Configs, Conversations & Workflows (17)

| Table | Purpose |
|---|---|
| `simmock_ai_configs` | System (`scope=system`) and personal (`scope=personal`) AI provider configs with encrypted API keys and vision/thinking metadata |
| `simmock_ai_config_user_grants` | Per-user grants for system AI configurations |
| `simmock_ai_config_user_prefs` | Per-user enable/disable preferences for granted system AI configurations |
| `simmock_ai_conversations` | AI assistant conversations (`project` workbench and `global` assistant scopes) |
| `simmock_ai_messages` | Conversation messages with page context snapshots and resolved AI config ID |
| `simmock_ai_capability_grants` | Session-scoped capability approvals deduplicated via SHA-256 `scope_key` |
| `simmock_ai_actions` | Single-step AI action lifecycle audit and undo snapshots |
| `simmock_ai_usage` | Token usage and estimated cost ledger |
| `simmock_confirm_token_uses` | One-time write-confirmation token replay guard |
| `simmock_confirm_token_bindings` | Target version bindings for delete confirmation tokens |
| `simmock_ai_workflow_tasks` | Durable AI workflow tasks (`lease_token` fencing, plan revision optimistic locking, replan proposals) |
| `simmock_ai_workflow_steps` | Workflow execution steps (`idempotency_key` and step-level lease fencing) |
| `simmock_ai_workflow_plan_history` | Audit trail of workflow plan revisions |
| `simmock_ai_workflow_approval_records` | Multi-digest approval snapshots bound at approval time |
| `simmock_ai_workflow_effect_scopes` | Effect scope state and epoch tracking |
| `simmock_ai_workflow_effects` | Idempotent effect ledger preventing duplicate execution and supporting timeout reconciliation |
| `simmock_ai_workflow_effect_generations` | Generation transition tokens for superseded workflow effects |

---

## 4. Operational Maintenance

### 4.1 Monthly Partition Maintenance for `simmock_request_logs`

`simmock_request_logs` is partitioned by month using `PARTITION BY RANGE (TO_DAYS(created_at))`. [simmock_schema.sql](../simmock_schema.sql) pre-creates monthly partitions from `2025-01` through `2028-12` plus the trailing `pmax` catch-all partition.

Schedule the idempotent maintenance script (protected by MySQL `GET_LOCK`) monthly so data never spills into `pmax`:

```bash
# Preview changes without modifying the database
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --dry-run

# Ensure 12 months of future partitions exist
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py

# Optional: drop partitions older than N months (permanent deletion)
docker exec simmock-app python /app/scripts/maintain_request_log_partitions.py --retention-months 24
```

### 4.2 Unified Storage & Size Limits

- Objects support `db` (`simmock_storage_objects.content_b64`), `local` (`/app/data/ai-images`), and `s3` backends.
- With the `db` backend, each file is capped at **11 MB** (approx. 15.4 MB Base64) to stay safely inside MySQL `MEDIUMTEXT` (16 MB) row limits.

### 4.3 Backup & Restore

```bash
# Full logical backup
mysqldump -h MySQL-IP -P 3306 -u your-user -p \
  --single-transaction --default-character-set=utf8mb4 \
  simmock > simmock-backup-$(date +%F-%H%M).sql

# Restore from backup
mysql -h MySQL-IP -P 3306 -u your-user -p --default-character-set=utf8mb4 simmock < simmock-backup-YYYY-MM-DD-HHMM.sql
```
