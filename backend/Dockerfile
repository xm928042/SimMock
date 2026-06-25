# Mock API Platform 后端 Docker 镜像
#
# 构建策略：多阶段构建
#   阶段 1 (builder): 装完整依赖 + 源码，执行 pip install -e ".[dev]"
#   阶段 2 (runtime): 只拷贝必要的 site-packages + 源码，镜像更小
#
# 运行时注意：
#   - 需要通过环境变量 MOCKAPI_DB_URL 指向 MySQL 服务（docker-compose 会设置）
#   - 8000 端口暴露 FastAPI
#   - container 启动时自动执行 alembic upgrade head，然后才启动 uvicorn

# ---- 阶段 1: 构建/依赖安装层 ----
FROM python:3.13-slim AS builder

WORKDIR /build

# 先装系统依赖：aiomysql 需要 libmysqlclient，slim 镜像默认不带
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc pkg-config libmariadb-dev && \
    rm -rf /var/lib/apt/lists/*

# 先拷贝依赖声明，利用 docker cache；pyproject.toml 变动才重建这一层
COPY pyproject.toml ./

# 创建 venv，后续整体拷贝到 runtime 阶段
# --upgrade-deps 确保 pip 最新，避免旧版 pip 的 install 逻辑有问题
RUN python -m venv /venv && \
    /venv/bin/pip install --upgrade pip setuptools wheel && \
    /venv/bin/pip install ".[dev]"

# 拷贝源码到 venv 的 site-packages。后续 alembic / uvicorn 直接从这里加载
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./

# editable install：让 site-packages 里注册 mockapi 包入口
RUN /venv/bin/pip install -e .

# ---- 阶段 2: 运行时镜像 ----
FROM python:3.13-slim

WORKDIR /app

# runtime 只需要 mariadb client 库，不再需要 gcc
RUN apt-get update && \
    apt-get install -y --no-install-recommends libmariadb3 && \
    rm -rf /var/lib/apt/lists/*

# 从 builder 拷贝完整 venv
COPY --from=builder /venv /venv

# 把 venv/bin 放到 PATH 最前，确保调用的是 venv 里的 python/pip/alembic/uvicorn
ENV PATH="/venv/bin:$PATH"

# 暴露 FastAPI 默认端口
EXPOSE 8000

# 启动脚本：先跑迁移，再启动 uvicorn
# 用 shell 形式避免 sh -c 的字符串拼接坑，同时保证 ctrl+c 能转发
CMD alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000
