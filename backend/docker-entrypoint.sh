#!/usr/bin/env bash
set -euo pipefail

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
