"""请求日志相关 Pydantic Schema。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

# steps_detail 只认这两个阶段键：写入侧（mock.py）就是按 pre / post 落的，
# 其它键一律是脏数据，不外泄给前端。
_STEP_PHASES = ("pre", "post")


def normalize_steps_detail(raw: Any) -> dict[str, list[dict[str, Any]]] | None:
    """把 JSON 列 steps_detail 归一成 ``{阶段: [单步, ...]}``，认不出就降级。

    为什么读侧必须有这层：steps_detail 是 JSON 列，值的形态不由本进程掌控。
    自 0037 起写入侧就一直是 ``{"pre": [...], "post": [...]}``（见 mock.py 与
    log_writer.write_log），但历史行 / 手工改过的库里真实存在 SQL NULL、JSON
    字面量 null、顶层不是 dict、pre 或 post 不是 list、元素不是 dict，甚至整个
    值是一段 JSON 字符串。任一形态处理错，GET /logs/{id} 就 500——而日志详情
    恰恰是排障的最后一站，它挂了等于把问题藏起来。故此处只做一件事：
    认得的原样给，认不出的丢掉，绝不抛异常、绝不放任坏值进响应。
    """
    if raw is None:
        return None
    # bytes/bytearray 同字符串处理：驱动或手工塞进去的编码 JSON 都算字符串形态
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        # 必须宽 catch：json.loads 的失败形态不止 ValueError/TypeError 一族。
        # 实测深嵌套串（'[' * 20000）抛的是 RecursionError，而它是
        # RuntimeError 的子类、不属于 ValueError——只 catch (ValueError,
        # TypeError) 会让这个异常逃出去，把 GET /logs/{id} 打成 500。
        # tests/test_logs.py::test_deep_json_really_triggers_recursion_error
        # 专门盯着这条防线，退化成窄 catch 会让那条用例变红。
        except Exception:
            return None
    if not isinstance(raw, dict):
        return None
    out: dict[str, list[dict[str, Any]]] = {}
    for phase in _STEP_PHASES:
        steps = raw.get(phase)
        if not isinstance(steps, list):
            # 阶段缺失或形态不对：整个键丢掉，不让坏值外泄
            continue
        clean = [s for s in steps if isinstance(s, dict)]
        # 清洗后为空等价于「这一步没配步骤」，不造空盒给前端渲染
        if clean:
            out[phase] = clean
    return out or None


class LogBrief(BaseModel):
    """日志列表项 - 不返回大字段 body，减小响应体。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    api_id: int | None
    api_name: str | None = None
    example_id: int | None
    example_name: str | None = None
    request_method: str | None
    request_path: str | None
    response_status: int | None
    latency_ms: int | None
    delay_ms: int | None = None
    total_ms: int | None = None
    client_ip: str | None
    matched_rule: str | None
    created_at: datetime


class LogDetail(BaseModel):
    """单条日志详情 - 返回所有字段。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    api_id: int | None
    api_name: str | None = None
    example_id: int | None
    example_name: str | None = None
    request_method: str | None
    request_path: str | None
    request_headers: dict[str, Any] | None
    request_query: dict[str, Any] | None
    request_body: str | None
    response_status: int | None
    response_headers: dict[str, Any] | None
    response_body: str | None
    latency_ms: int | None
    delay_ms: int | None = None
    total_ms: int | None = None
    client_ip: str | None
    matched_rule: str | None
    # 步骤执行明细一行合记（0037 写入，任务 7 才补上读路径）：用户手册承诺
    # 「步骤明细里记着每步实际生效的超时毫秒数」「变量值只记掩码」，此前只写
    # 不读，界面无处可看。变量值后端写入时已掩码，这里原样透传、不二次脱敏。
    # 只加在详情不加在列表：列表每行都挂一坨步骤明细会放大整个列表 payload。
    steps_detail: dict[str, list[dict[str, Any]]] | None = None
    created_at: datetime

    @field_validator("steps_detail", mode="before")
    @classmethod
    def _coerce_steps_detail(cls, v: Any) -> Any:
        """读路径唯一的防线：任何形态的 steps_detail 都先过归一，绝不放行坏值。

        收在 schema 而非路由里，是为了给将来可能的写入侧复用兜底：目前实际
        消费方只有 routers/logs.py 的 GET /logs/{id} 一处（同一文件
        logs.py:131 那处 model_validate 走的是 LogBrief，不经过本字段），
        但归一规则挂在模型上，才能保证将来谁再写一条读这条列的路径时，
        不会因为漏抄归一而把坏值放出去。
        """
        return normalize_steps_detail(v)


class LogDeleteResult(BaseModel):
    """日志清理结果。"""

    deleted: int
