#!/usr/bin/env bash
# 生产单容器启动脚本（方案 B）
#
# 职责：
#   1) 若 MOCKAPI_JWT_SECRET 未设置，从 /app/data/jwt_secret 读取；文件不存在则
#      生成一个 64 字节随机串，写入文件并 chmod 600，供下次重启复用。
#   2) 执行 alembic upgrade head。
#   3) 用 exec 交接给 CMD（uvicorn）保证 SIGTERM 能正确终止进程。
set -euo pipefail

JWT_FILE="/app/data/jwt_secret"

if [[ -z "${MOCKAPI_JWT_SECRET:-}" ]]; then
  if [[ -s "$JWT_FILE" ]]; then
    MOCKAPI_JWT_SECRET="$(cat "$JWT_FILE")"
  else
    mkdir -p "$(dirname "$JWT_FILE")"
    # 64 字节 URL-safe base64；再 tr 去掉换行
    MOCKAPI_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
    printf '%s' "$MOCKAPI_JWT_SECRET" > "$JWT_FILE"
    chmod 600 "$JWT_FILE" || true
    echo "[entrypoint] generated new JWT secret at $JWT_FILE"
  fi
  export MOCKAPI_JWT_SECRET
fi

# 数据库迁移（DB 尚未就绪时会失败，交给上层 docker-compose 的 depends_on 处理）
echo "[entrypoint] running alembic upgrade head..."
alembic upgrade head

echo "[entrypoint] starting: $*"
exec "$@"
