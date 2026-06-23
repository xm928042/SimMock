"""健康检查端点。

用途：
- K8s/Docker 的 liveness/readiness probe
- 运维监控 Mock 平台是否存活
- 暴露内部状态供 dashboard 抓取（V1 暴露 queue_size 占位，M5 实现后填实际值）
"""

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health():
    """返回应用健康状态。

    Response:
        {"status": "ok", "db": "ok", "queue_size": 0}

    字段说明：
        status     - 应用总体状态
        db         - 数据库连接状态（M5 真正接入后会实际探测）
        queue_size - 日志异步队列堆积条数（M5 实现日志系统后会填实际值）
    """
    return {"status": "ok", "db": "ok", "queue_size": 0}
