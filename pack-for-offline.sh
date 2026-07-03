#!/usr/bin/env bash
# 用法: ./pack-for-offline.sh [目标架构]
# 架构可选: amd64(默认/Intel) | arm64(ARM/苹果M/树莓派)
set -euo pipefail
ARCH="${1:-amd64}"
echo "=== 目标架构: linux/${ARCH} ==="
# 构建
docker build --platform linux/${ARCH} -t mockapi-platform:latest .
# 导出
docker save mockapi-platform:latest | gzip > mockapi-platform-${ARCH}.tar.gz
echo "=== 完成: mockapi-platform-${ARCH}.tar.gz ==="
