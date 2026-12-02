# SimMock 生产单容器镜像（方案 B）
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
# Node 版本必须满足 frontend/package.json 的 engines（>=22.18.0）。
# 用 node:20 会在 npm ci 时报 EBADENGINE，且与开发/测试所用运行时不一致。
FROM node:22-alpine AS frontend-builder
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json* ./
ARG NPM_REGISTRY=https://registry.npmmirror.com
RUN npm ci --registry="${NPM_REGISTRY}"
COPY frontend/ ./
RUN npm run build

# ---------- 阶段 2：后端依赖 ----------
FROM python:3.13-slim AS backend-builder
WORKDIR /build
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc pkg-config && \
    rm -rf /var/lib/apt/lists/*
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL="${PIP_INDEX_URL}" \
    PIP_DEFAULT_TIMEOUT=60 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
COPY backend/pyproject.toml ./
# 先装第三方依赖（利用层缓存，源码变了不会重装依赖）
RUN python -m venv /venv && \
    /venv/bin/pip install --no-cache-dir --retries 5 setuptools wheel && \
    mkdir -p app && \
    /venv/bin/pip install --no-cache-dir --retries 5 --no-build-isolation . && \
    rm -rf app
COPY backend/app ./app
RUN /venv/bin/pip install --no-cache-dir --no-deps --no-build-isolation -e . && \
    /venv/bin/pip uninstall -y pip setuptools wheel && \
    find /venv/lib/python*/site-packages -maxdepth 3 -type d -name tests -exec rm -rf {} + && \
    find /venv/lib/python*/site-packages -type f \( -name '*.pyi' -o -name '*.a' -o -name '*.h' -o -name '*.c' -o -name '*.pyx' -o -name '*.pxd' \) -delete && \
    { find /venv/lib/python*/site-packages -type f -name '*.so*' -exec strip --strip-unneeded {} + 2>/dev/null || true; }

# ---------- 阶段 3：运行时 ----------
FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl openssl && \
    rm -rf /var/lib/apt/lists/*

# 后端 venv 和源码
COPY --from=backend-builder /venv /venv
COPY backend/app ./app
# 分区维护脚本随镜像发布：离线部署的服务器没有源码，只能从容器里跑。
COPY backend/scripts/maintain_request_log_partitions.py ./scripts/
# 运行时只读中/英两份用户手册（template_tools / ai_knowledge / manual_index），
# 不把 docs/showcase（20MB GIF）与 docs/audit 打进生产镜像。
COPY docs/user-manual.md docs/user-manual.en.md ./docs/
COPY backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# 前端 dist（生产静态资源）
COPY --from=frontend-builder /fe/dist ./static

# 构建期自检：确认瘦身后的 /venv 能完整导入应用并实例化全部 Faker 语言（仅本条 RUN 临时注入 env，不落入镜像层）
RUN SIMMOCK_DB_URL=mysql+aiomysql://u:p@127.0.0.1:3306/d \
    SIMMOCK_JWT_SECRET=build-check-secret-0123456789abcdef \
    PYTHONPATH=/app \
    /venv/bin/python -c "import app.main; from faker import Faker; from app.template.faker_locales import all_codes; codes = all_codes(); assert len(codes) >= 90; [Faker(c) for c in codes]"

# 持久化目录（首次启动生成的 jwt_secret 写在这里）
RUN mkdir -p /app/data
VOLUME ["/app/data"]

# PYTHONPATH=/app 显式声明应用源码位置：
#   backend-builder 里 `pip install -e .` 生成的 editable 路径指向 /build，而运行镜像
#   只带 /app；显式 PYTHONPATH 让 `docker exec -w <其它目录>` 或自定义入口运行 CLI 时同样能导入 app。
ENV PATH="/venv/bin:$PATH" \
    PYTHONPATH=/app \
    SIMMOCK_SERVE_STATIC=true \
    SIMMOCK_STATIC_DIR=/app/static

EXPOSE 80

# 健康检查。
#
# ⚠️ 必须探 /health/ready，不能探 /health：后者只是 liveness（app/routers/health.py
#    注释明写"不碰 DB"），DB 连不上时照样 200 —— 于是 `docker ps` 一直显示 healthy，
#    用户却每个请求都 500。这正是审计里那条"假绿灯"。
#    start-period 给足 40s：容器刚起来时 DB 连接池 / 日志队列还在预热，
#    太早判死会让 --restart 策略把容器反复重启。
#    协议按 SIMMOCK_TLS_ENABLED 选择：不要写成"先试 https 再试 http"——那样每 15 秒
#    都会往容器日志里丢一条 `WARNING: Invalid HTTP request received.`（明文端口收到
#    TLS 握手），日志被淹掉。自签名证书用 -k 忽略校验。
HEALTHCHECK --interval=15s --timeout=5s --retries=3 --start-period=40s \
  CMD if [ "${SIMMOCK_TLS_ENABLED:-false}" = "true" ]; then \
        curl -kf "https://localhost:${SIMMOCK_PORT:-80}/api/v1/health/ready"; \
      else \
        curl -f "http://localhost:${SIMMOCK_PORT:-80}/api/v1/health/ready"; \
      fi || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
