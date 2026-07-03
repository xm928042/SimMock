#!/usr/bin/env bash
set -euo pipefail

# ---- 安全读取 DB 连接串：优先从文件读，再导出为环境变量 ----
DB_URL_FILE="${MOCKAPI_DB_URL_FILE:-}"
if [[ -n "$DB_URL_FILE" && -s "$DB_URL_FILE" ]]; then
  export MOCKAPI_DB_URL="$(cat "$DB_URL_FILE")"
  echo "[entrypoint] read DB_URL from $DB_URL_FILE"
elif [[ -z "${MOCKAPI_DB_URL:-}" ]]; then
  echo "[entrypoint] ERROR: provide MOCKAPI_DB_URL or MOCKAPI_DB_URL_FILE"
  exit 1
fi

JWT_FILE="/app/data/jwt_secret"

if [[ -z "${MOCKAPI_JWT_SECRET:-}" ]]; then
  if [[ -s "$JWT_FILE" ]]; then
    MOCKAPI_JWT_SECRET="$(cat "$JWT_FILE")"
  else
    mkdir -p "$(dirname "$JWT_FILE")"
    MOCKAPI_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    printf '%s' "$MOCKAPI_JWT_SECRET" > "$JWT_FILE"
    chmod 600 "$JWT_FILE" || true
    echo "[entrypoint] generated new JWT secret at $JWT_FILE"
  fi
  export MOCKAPI_JWT_SECRET
fi

echo "[entrypoint] running alembic upgrade head..."
alembic upgrade head

exec "$@"
