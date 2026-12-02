#!/usr/bin/env bash
# Dev environment launcher: starts MySQL (if needed), backend, and frontend.
# Usage: ./dev-start.sh
#
# 2026-11-03 硬化（起因：用户「项目设置菜单打不开」——旧标签页引用了上一代
# prebundle chunk；排查同时发现本脚本四个会让故障更难定位的口子）：
#   ① 启动前预检 8000/5173：占用就退出。原来端口被占时 uvicorn 直接报错、
#      vite 静默漂到 5310/5311，用户以为服务在跑，其实开的是另一个实例。
#   ② 每个服务独立进程组：退出时整组回收。原来只 kill npm，vite 孙进程会
#      变成孤儿占住 5173，下次启动又漂端口（实测 kill npm 后孙进程存活）。
#   ③ 等健康检查通过再宣布启动成功；任一服务先退出就报错并回收另一个。
#      原来裸 `wait` 在 bash 3.2 下即使子进程失败也返回 0，单服务崩溃被吞。
#   ④ prebundle 缓存本轮被重建时提示硬刷新：旧标签页会报
#      "Failed to fetch dynamically imported module"。
set -euo pipefail
set -m  # 后台任务各自成进程组，cleanup 才能 kill -- -PID 带走孙进程

ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
BACKEND_PID=""
FRONTEND_PID=""
CLEANED=0

cleanup() {
  [ "$CLEANED" = 1 ] && return 0
  CLEANED=1
  trap - EXIT INT TERM
  local touched=0 pid alive_any
  for pid in "$FRONTEND_PID" "$BACKEND_PID"; do
    [ -n "$pid" ] || continue
    touched=1
    # 有进程组就整组 TERM（npm/vite/uvicorn reloader/worker 都在组里）
    if kill -0 -- "-$pid" 2>/dev/null; then
      kill -TERM -- "-$pid" 2>/dev/null || true
    else
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done
  # 最多等 5 秒优雅退出，超时整组 KILL
  for _ in 1 2 3 4 5; do
    alive_any=0
    for pid in "$FRONTEND_PID" "$BACKEND_PID"; do
      [ -n "$pid" ] || continue
      if kill -0 -- "-$pid" 2>/dev/null || kill -0 "$pid" 2>/dev/null; then
        alive_any=1
      fi
    done
    [ "$alive_any" = 1 ] || break
    sleep 1
  done
  for pid in "$FRONTEND_PID" "$BACKEND_PID"; do
    [ -n "$pid" ] || continue
    kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  done
  wait "$FRONTEND_PID" "$BACKEND_PID" 2>/dev/null || true
  [ "$touched" = 1 ] && echo "Stopped."
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

port_owner() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1 || true
}

require_free_port() {
  local port="$1" name="$2" pid
  pid="$(port_owner "$port")"
  if [ -n "$pid" ]; then
    echo "ERROR: $name 端口 $port 已被占用（PID ${pid}）：" >&2
    ps -o pid=,command= -p "$pid" >&2 || true
    echo "先停掉旧进程再启动（可能是上一次 dev-start 留下的孤儿）。" >&2
    exit 1
  fi
}

wait_http() {
  local url="$1" name="$2" seconds="$3" i=0
  while [ "$i" -lt "$seconds" ]; do
    if curl -sf --max-time 2 -o /dev/null "$url"; then
      return 0
    fi
    i=$((i + 1))
    sleep 1
  done
  echo "ERROR: $name 在 ${seconds}s 内未就绪（${url}）" >&2
  return 1
}

# 注意：直接 `kill -0` 对僵尸进程也返回 0，必须看 ps 的 stat 前缀。
alive() {
  local stat
  stat="$(ps -o stat= -p "$1" 2>/dev/null || true)"
  [ -n "$stat" ] && [ "${stat#Z}" = "$stat" ]
}

file_mtime() {
  stat -f %m "$1" 2>/dev/null || stat -c %Y "$1" 2>/dev/null || echo 0
}

echo "=== 1. 端口预检 ==="
require_free_port "$BACKEND_PORT" "backend"
require_free_port "$FRONTEND_PORT" "frontend"
echo "ports free: backend=$BACKEND_PORT frontend=$FRONTEND_PORT"

echo ""
echo "=== 2. MySQL ==="
if docker ps --format '{{.Names}}' | grep -q '^simmock-mysql$'; then
  echo "simmock-mysql already running"
else
  docker start simmock-mysql 2>/dev/null || docker run -d \
    --name simmock-mysql \
    -p 13306:3306 \
    -e MYSQL_ROOT_PASSWORD=root \
    -e MYSQL_DATABASE=simmock \
    -e MYSQL_USER=mockuser \
    -e MYSQL_PASSWORD=mockpass \
    mysql:8.0
  echo "Started simmock-mysql (waiting for readiness...)"
fi
i=0
until MYSQL_PWD=root docker exec simmock-mysql mysqladmin ping -h 127.0.0.1 -uroot --silent >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -ge 60 ]; then
    echo "ERROR: MySQL 60s 内未就绪" >&2
    exit 1
  fi
  sleep 1
done
echo "MySQL ready"

DEPS_META="$ROOT/frontend/node_modules/.vite/deps/_metadata.json"
DEPS_MTIME_BEFORE="$(file_mtime "$DEPS_META")"

echo ""
echo "=== 3. Backend (uvicorn :$BACKEND_PORT) ==="
# 统一存储 local 后端的对象目录：默认 data/ai-images 相对进程 cwd（容器 cwd=/app
# 时即 /app/data/ai-images）；开发机沿用仓库内的 backend/.local/ai-images，避免
# 对象落进 backend/data/ 之外的临时位置。
# macOS 本地不可写；开发环境固定指向仓库内目录（可用环境变量覆盖）。
export SIMMOCK_AI_IMAGE_LOCAL_DIR="${SIMMOCK_AI_IMAGE_LOCAL_DIR:-$ROOT/backend/.local/ai-images}"
cd "$ROOT/backend"
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port "$BACKEND_PORT" --reload &
BACKEND_PID=$!
echo "Backend PID: $BACKEND_PID"
echo "Waiting for backend readiness..."
if ! wait_http "http://localhost:$BACKEND_PORT/api/v1/health/ready" "backend" 90; then
  echo "后端启动失败，查看上面的 uvicorn 日志。" >&2
  exit 1
fi

echo ""
echo "=== 4. Frontend (vite :$FRONTEND_PORT) ==="
cd "$ROOT/frontend"
# --strictPort：端口被占时直接失败，不再静默漂到 5310/5311
npm run dev -- --strictPort --port "$FRONTEND_PORT" &
FRONTEND_PID=$!
echo "Frontend PID: $FRONTEND_PID"
echo "Waiting for frontend readiness..."
if ! wait_http "http://localhost:$FRONTEND_PORT/" "frontend" 60; then
  echo "前端启动失败（strictPort 下端口被占会直接报错，不会漂端口）。" >&2
  exit 1
fi

DEPS_MTIME_AFTER="$(file_mtime "$DEPS_META")"
if [ "$DEPS_MTIME_BEFORE" != "$DEPS_MTIME_AFTER" ]; then
  echo ""
  echo "⚠️  Vite 依赖预构建缓存本轮被重建（node_modules/.vite/deps）。"
  echo "   已经打开的旧标签页必须硬刷新（Cmd+Shift+R），否则会报"
  echo "   'Failed to fetch dynamically imported module'。"
fi

echo ""
echo "=== All services ready ==="
echo "Backend:  http://localhost:$BACKEND_PORT"
echo "Frontend: http://localhost:$FRONTEND_PORT"
echo "Login:    admin / admin123"
echo ""
echo "Press Ctrl+C to stop backend and frontend."

while :; do
  if ! alive "$BACKEND_PID"; then
    rc=0
    wait "$BACKEND_PID" 2>/dev/null || rc=$?
    echo "" >&2
    echo "ERROR: backend 进程已退出（rc=${rc}），停止前端。" >&2
    exit "$rc"
  fi
  if ! alive "$FRONTEND_PID"; then
    rc=0
    wait "$FRONTEND_PID" 2>/dev/null || rc=$?
    echo "" >&2
    echo "ERROR: frontend 进程已退出（rc=${rc}），停止后端。" >&2
    exit "$rc"
  fi
  sleep 1
done
