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

# ---- 写操作确认票据的签名密钥 ----
# 与 jwt_secret 同一 volume、同一套逻辑：多副本共享同一个 /app/data 时天然
# 拿到同一把密钥。不做这件事的话每个副本各自 os.urandom(32)，A 签的票在 B
# 上一张都验不过（确认功能 100% 不可用）。见 app/services/confirm_token.py。
CONFIRM_FILE="${MOCKAPI_CONFIRM_SECRET_FILE:-/app/data/confirm_secret}"

if [[ -z "${MOCKAPI_CONFIRM_SECRET:-}" ]]; then
  if [[ -s "$CONFIRM_FILE" ]]; then
    MOCKAPI_CONFIRM_SECRET="$(cat "$CONFIRM_FILE")"
  else
    mkdir -p "$(dirname "$CONFIRM_FILE")"
    MOCKAPI_CONFIRM_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
    printf '%s' "$MOCKAPI_CONFIRM_SECRET" > "$CONFIRM_FILE"
    chmod 600 "$CONFIRM_FILE" || true
    echo "[entrypoint] generated new confirm-ticket secret at $CONFIRM_FILE"
  fi
  export MOCKAPI_CONFIRM_SECRET
fi

# 数据库表结构由部署文档中的 DDL 手动创建，启动时不再自动迁移

# ---- 可选 TLS：MOCKAPI_TLS_ENABLED=true 时为 uvicorn 注入 SSL 参数 ----
if [[ "${MOCKAPI_TLS_ENABLED:-false}" == "true" ]]; then
  CERT="${MOCKAPI_TLS_CERT:-/app/data/tls.crt}"
  KEY="${MOCKAPI_TLS_KEY:-/app/data/tls.key}"
  if [[ -z "${MOCKAPI_TLS_CERT:-}" || -z "${MOCKAPI_TLS_KEY:-}" ]]; then
    if [[ ! -s "$CERT" || ! -s "$KEY" ]]; then
      mkdir -p "$(dirname "$CERT")" "$(dirname "$KEY")"
      TLS_HOST="${MOCKAPI_TLS_HOST:-localhost}"
      echo "[entrypoint] generating self-signed TLS cert for $TLS_HOST"
      openssl req -x509 -newkey rsa:2048 -nodes \
        -keyout "$KEY" -out "$CERT" -days 3650 \
        -subj "/CN=$TLS_HOST" \
        -addext "subjectAltName=DNS:$TLS_HOST,DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
      chmod 600 "$KEY" || true
    fi
  fi
  export MOCKAPI_TLS_CERT="$CERT" MOCKAPI_TLS_KEY="$KEY"
  set -- uvicorn app.main:app --host 0.0.0.0 --port "${MOCKAPI_PORT:-80}" \
    --ssl-certfile "$CERT" --ssl-keyfile "$KEY"
fi

exec "$@"
