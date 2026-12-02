#!/usr/bin/env bash
# 用法: ./pack-for-offline.sh [目标架构]
# 架构可选: amd64(默认/Intel) | arm64(ARM/苹果M/树莓派)
set -euo pipefail
ARCH="${1:-amd64}"
case "$ARCH" in
  amd64|arm64) ;;
  *)
    echo "错误: 不支持的架构 '$ARCH'（可选: amd64 | arm64）" >&2
    echo "用法: $0 [amd64|arm64]" >&2
    exit 2
    ;;
esac
echo "=== 目标架构: linux/${ARCH} ==="
# 构建
docker build --platform "linux/${ARCH}" -t simmock-platform:latest .
# 导出
docker save simmock-platform:latest | gzip -9 > "simmock-platform-${ARCH}.tar.gz"
echo "=== 完成: simmock-platform-${ARCH}.tar.gz ==="
echo "请连同根目录的 simmock_schema.sql 一起拷贝到目标服务器（部署详见 DEPLOY.md）。"
