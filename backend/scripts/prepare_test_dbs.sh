#!/usr/bin/env bash
# 为 pytest-xdist 并行准备每worker 独立的 MySQL 测试库。
#
# 为什么要单独一步：mockuser 只有「对具体库」的权限，没有 CREATE DATABASE，
# 建库必须用 root。并行时 conftest 会把 SIMMOCK_DB_URL 的库名改成
# <原库名>_<worker>，所以这里要把 gw0..gwN-1 都建出来并授权。
#
# 授权前先 CREATE USER IF NOT EXISTS 自建账号：裸 GRANT 靠 root 隐式建号在
# MySQL 上会撞 1410「You are not allowed to create a user with GRANT」——
# 本容器（dev-start.sh 起的 simmock-mysql 带 MYSQL_USER）碰不到，但同一段
# 语义在 tests/_mysql_probe.py 的脚手架上是实打实的 CI 故障（C-1）。两处
# 保持同一模式：先建号、再授权。
#
# 用法：
#   scripts/prepare_test_dbs.sh                  # 默认 simmock_test + 8 worker
#   scripts/prepare_test_dbs.sh mydb 16          # 自定义库名 + 16 worker
# 之后：
#   SIMMOCK_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/<库名> \
#     .venv/bin/pytest -n 8 --dist loadfile

set -euo pipefail

BASE_DB="${1:-simmock_test}"
WORKERS="${2:-8}"
MYSQL_ROOT_PASSWORD="${MYSQL_ROOT_PASSWORD:-root}"
MYSQL_HOST="${MYSQL_HOST:-127.0.0.1}"
MYSQL_PORT="${MYSQL_PORT:-13306}"
TEST_USER="${TEST_USER:-mockuser}"
TEST_PASSWORD="${TEST_PASSWORD:-mockpass}"

for i in $(seq 0 $((WORKERS - 1))); do
  db="${BASE_DB}_gw${i}"
  docker exec simmock-mysql mysql -uroot -p"${MYSQL_ROOT_PASSWORD}" \
    -e "CREATE DATABASE IF NOT EXISTS \`${db}\`;
        CREATE USER IF NOT EXISTS '${TEST_USER}'@'%' IDENTIFIED BY '${TEST_PASSWORD}';
        GRANT ALL PRIVILEGES ON \`${db}\`.* TO '${TEST_USER}'@'%';
        FLUSH PRIVILEGES;" 2>/dev/null
  echo "  就绪 ${db}"
done

echo "已准备 ${WORKERS} 个 worker 库（基库 ${BASE_DB}）"