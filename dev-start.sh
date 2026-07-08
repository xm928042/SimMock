#!/usr/bin/env bash
# Dev environment launcher: starts MySQL (if needed), backend, and frontend.
# Usage: ./dev-start.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"

echo "=== 1. MySQL ==="
if docker ps --format '{{.Names}}' | grep -q '^mockapi-mysql$'; then
  echo "mockapi-mysql already running"
else
  docker start mockapi-mysql 2>/dev/null || docker run -d \
    --name mockapi-mysql \
    -p 13306:3306 \
    -e MYSQL_ROOT_PASSWORD=root \
    -e MYSQL_DATABASE=mockapi \
    -e MYSQL_USER=mockuser \
    -e MYSQL_PASSWORD=mockpass \
    mysql:8.0
  echo "Started mockapi-mysql (waiting for healthcheck...)"
  sleep 5
fi

echo ""
echo "=== 2. Backend (uvicorn :8000) ==="
cd "$ROOT/backend"
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload &
BACKEND_PID=$!
echo "Backend PID: $BACKEND_PID"

echo ""
echo "=== 3. Frontend (vite :5173) ==="
cd "$ROOT/frontend"
npm run dev &
FRONTEND_PID=$!
echo "Frontend PID: $FRONTEND_PID"

echo ""
echo "=== All services started ==="
echo "Backend:  http://localhost:8000"
echo "Frontend: http://localhost:5173"
echo "Login:    admin / admin123"
echo ""
echo "Press Ctrl+C to stop backend and frontend."

trap "kill $BACKEND_PID $FRONTEND_PID 2>/dev/null; echo 'Stopped.'" EXIT INT TERM
wait
