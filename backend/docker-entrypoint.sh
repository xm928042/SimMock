#!/usr/bin/env bash
set -euo pipefail

# ---- 安全读取 DB 连接串：优先从文件读，再导出为环境变量 ----
DB_URL_FILE="${SIMMOCK_DB_URL_FILE:-}"
if [[ -n "$DB_URL_FILE" ]]; then
  if [[ ! -s "$DB_URL_FILE" ]]; then
    echo "[entrypoint] ERROR: SIMMOCK_DB_URL_FILE ($DB_URL_FILE) does not exist or is empty" >&2
    exit 1
  fi
  export SIMMOCK_DB_URL="$(cat "$DB_URL_FILE")"
  echo "[entrypoint] read DB_URL from $DB_URL_FILE"
elif [[ -z "${SIMMOCK_DB_URL:-}" ]]; then
  echo "[entrypoint] ERROR: provide SIMMOCK_DB_URL or SIMMOCK_DB_URL_FILE" >&2
  exit 1
fi

JWT_FILE="/app/data/jwt_secret"

if [[ -z "${SIMMOCK_JWT_SECRET:-}" ]]; then
  if [[ -s "$JWT_FILE" ]]; then
    SIMMOCK_JWT_SECRET="$(cat "$JWT_FILE")"
  else
    mkdir -p "$(dirname "$JWT_FILE")"
    SIMMOCK_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    printf '%s' "$SIMMOCK_JWT_SECRET" > "$JWT_FILE"
    chmod 600 "$JWT_FILE" || true
    echo "[entrypoint] generated new JWT secret at $JWT_FILE"
  fi
  export SIMMOCK_JWT_SECRET
fi

# ---- 写操作确认票据的签名密钥 ----
# 与 jwt_secret 同一 volume、同一套逻辑：多副本共享同一个 /app/data 时天然
# 拿到同一把密钥。不做这件事的话每个副本各自 os.urandom(32)，A 签的票在 B
# 上一张都验不过（确认功能 100% 不可用）。见 app/services/confirm_token.py。
CONFIRM_FILE="${SIMMOCK_CONFIRM_SECRET_FILE:-/app/data/confirm_secret}"

if [[ -z "${SIMMOCK_CONFIRM_SECRET:-}" ]]; then
  if [[ -s "$CONFIRM_FILE" ]]; then
    SIMMOCK_CONFIRM_SECRET="$(cat "$CONFIRM_FILE")"
  else
    mkdir -p "$(dirname "$CONFIRM_FILE")"
    SIMMOCK_CONFIRM_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
    printf '%s' "$SIMMOCK_CONFIRM_SECRET" > "$CONFIRM_FILE"
    chmod 600 "$CONFIRM_FILE" || true
    echo "[entrypoint] generated new confirm-ticket secret at $CONFIRM_FILE"
  fi
  export SIMMOCK_CONFIRM_SECRET
fi

# 数据库表结构由部署文档中的 DDL 手动创建，启动时不再自动迁移

# ---- 仅在主命令为 uvicorn 时注入端口（SIMMOCK_PORT）与可选 TLS 参数 ----
CMD_BIN="$(basename "${1:-}")"
if [[ "$CMD_BIN" == "uvicorn" ]]; then
  # 统一 HTTP 与 HTTPS 的 SIMMOCK_PORT 生效逻辑，与 Dockerfile HEALTHCHECK 对齐
  TARGET_PORT="${SIMMOCK_PORT:-80}"
  NEW_ARGS=()
  HAS_PORT=0
  SKIP_NEXT=0
  for arg in "$@"; do
    if [[ "$SKIP_NEXT" == "1" ]]; then
      SKIP_NEXT=0
      continue
    fi
    if [[ "$arg" == "--port" ]]; then
      NEW_ARGS+=("--port" "$TARGET_PORT")
      HAS_PORT=1
      SKIP_NEXT=1
    elif [[ "$arg" == --port=* ]]; then
      NEW_ARGS+=("--port" "$TARGET_PORT")
      HAS_PORT=1
    else
      NEW_ARGS+=("$arg")
    fi
  done
  if [[ "$HAS_PORT" == "0" ]]; then
    NEW_ARGS+=("--port" "$TARGET_PORT")
  fi

  if [[ "${SIMMOCK_TLS_ENABLED:-false}" == "true" ]]; then
    TLS_CERT_IN="${SIMMOCK_TLS_CERT:-}"
    TLS_KEY_IN="${SIMMOCK_TLS_KEY:-}"
    if [[ ( -n "$TLS_CERT_IN" && -z "$TLS_KEY_IN" ) || ( -z "$TLS_CERT_IN" && -n "$TLS_KEY_IN" ) ]]; then
      echo "[entrypoint] ERROR: SIMMOCK_TLS_CERT and SIMMOCK_TLS_KEY must both be set when providing custom certs" >&2
      exit 1
    fi
    if [[ -n "$TLS_CERT_IN" ]]; then
      if [[ ! -s "$TLS_CERT_IN" || ! -s "$TLS_KEY_IN" ]]; then
        echo "[entrypoint] ERROR: TLS cert/key file missing or empty ($TLS_CERT_IN, $TLS_KEY_IN)" >&2
        exit 1
      fi
      CERT="$TLS_CERT_IN"
      KEY="$TLS_KEY_IN"
    else
      CERT="/app/data/tls.crt"
      KEY="/app/data/tls.key"
      if [[ ! -s "$CERT" || ! -s "$KEY" ]]; then
        mkdir -p "$(dirname "$CERT")" "$(dirname "$KEY")"
        TLS_HOST="${SIMMOCK_TLS_HOST:-localhost}"
        if [[ "$TLS_HOST" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
          SAN="IP:$TLS_HOST,DNS:localhost,IP:127.0.0.1"
        else
          SAN="DNS:$TLS_HOST,DNS:localhost,IP:127.0.0.1"
        fi
        echo "[entrypoint] generating self-signed TLS cert for $TLS_HOST ($SAN)"
        openssl req -x509 -newkey rsa:2048 -nodes \
          -keyout "$KEY" -out "$CERT" -days 3650 \
          -subj "/CN=$TLS_HOST" \
          -addext "subjectAltName=$SAN" >/dev/null 2>&1
        chmod 600 "$KEY" || true
      fi
    fi
    export SIMMOCK_TLS_CERT="$CERT" SIMMOCK_TLS_KEY="$KEY"
    NEW_ARGS+=("--ssl-certfile" "$CERT" "--ssl-keyfile" "$KEY")
  fi

  set -- "${NEW_ARGS[@]}"
fi

exec "$@"
