# Mock API Platform 生产单容器镜像（方案 B）
#
# 三阶段构建：
#   1) frontend-builder：Node 打包前端 dist
#   2) backend-builder：Python 装依赖 + 编译源码
#   3) runtime：拷贝 venv、后端源码、前端 dist 到一个瘦身镜像，只暴露 80 端口
#
# 运行时特性：
#   - docker-entrypoint.sh 首次启动自动生成 JWT_SECRET 并持久化到 /app/data/jwt_secret
#   - 数据库表需在部署前手动执行 DDL（见 DEPLOY.md），镜像启动不自动迁移
#   - 前端静态资源 + 后端 API + Mock 引擎共用 uvicorn，同源零跨域

# ---------- 阶段 1：前端打包 ----------
FROM node:20-alpine AS frontend-builder
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---------- 阶段 2：后端依赖 ----------
FROM python:3.13-slim AS backend-builder
WORKDIR /build
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc pkg-config libmariadb-dev && \
    rm -rf /var/lib/apt/lists/*
COPY backend/pyproject.toml ./
# 先装依赖（利用层缓存，源码变了不会重装依赖）
RUN python -m venv /venv && \
    /venv/bin/pip install --upgrade pip setuptools wheel && \
    /venv/bin/pip install --no-deps .
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
RUN /venv/bin/pip install -e .

# ---------- 阶段 3：运行时 ----------
FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && \
    apt-get install -y --no-install-recommends libmariadb3 curl openssl && \
    rm -rf /var/lib/apt/lists/*

# 后端 venv 和源码
COPY --from=backend-builder /venv /venv
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini ./
COPY docs ./docs
COPY backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# 前端 dist（生产静态资源）
COPY --from=frontend-builder /fe/dist ./static

# 持久化目录（首次启动生成的 jwt_secret 写在这里）
RUN mkdir -p /app/data
VOLUME ["/app/data"]

ENV PATH="/venv/bin:$PATH" \
    MOCKAPI_SERVE_STATIC=true \
    MOCKAPI_STATIC_DIR=/app/static

EXPOSE 80

# 健康检查兼容 HTTP / HTTPS（TLS 开启时走 https，自签名证书用 -k 忽略）
HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
  CMD curl -kf https://localhost:80/api/v1/health || curl -kf http://localhost:80/api/v1/health || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
