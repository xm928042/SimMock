"""请求日志相关 Pydantic Schema。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.services.log_writer import (
    redact_body,
    redact_query,
    redact_request_headers,
    redact_response_headers,
    redact_steps_detail,
)
from app.services.match_diagnostics import normalize_match_diagnostics
from app.utils.redact import redact_path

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

    @field_validator("request_path")
    @classmethod
    def _clean_path(cls, v: str | None) -> str | None:
        return redact_path(v)

    response_status: int | None
    latency_ms: int | None
    delay_ms: int | None = None
    total_ms: int | None = None
    client_ip: str | None
    matched_rule: str | None
    ai_step_id: int | None = None
    ai_actor: str | None = None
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

    @field_validator("request_path")
    @classmethod
    def _clean_path(cls, v: str | None) -> str | None:
        return redact_path(v)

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
    # 不读，界面无处可看。写入侧的变量值已掩码，但历史行/失败异常里的
    # url/error/sql 仍可能带 userinfo 或 token，读侧必须再过一层。
    # 只加在详情不加在列表：列表每行都挂一坨步骤明细会放大整个列表 payload。
    steps_detail: dict[str, list[dict[str, Any]]] | None = None
    # 本次响应引用到的上游快照（0053）：[{"kind":"api"|"example","id":12,
    # "snapshot_id":5,"at":"..."}]。只记引用关系，不存上游响应体、不含会话 key。
    upstream_refs: list[dict[str, Any]] | None = None
    # 406 未匹配响应模板 / 404 接口未命中的原因（0088）：只含分组 / 键名 /
    # 算子 / 失败类别 / 未定义变量名 / 已配置方法名，**不含任何条件值或请求值**。
    # 写入侧只在该类状态写，历史行为 NULL；这里再归一一次，脏 JSON 只降级不 500。
    match_diagnostics: dict[str, Any] | None = None
    ai_step_id: int | None = None
    ai_actor: str | None = None
    created_at: datetime

    @field_validator("request_headers", mode="before")
    @classmethod
    def _mask_request_headers(cls, v: Any) -> Any:
        # 写入侧从 起脱敏；读侧再兜一层，防止历史行里的
        # Authorization/Cookie 继续被 viewer 或公开项目访客读到。
        return redact_request_headers(v if isinstance(v, dict) else None)

    @field_validator("request_query", mode="before")
    @classmethod
    def _mask_request_query(cls, v: Any) -> Any:
        # 查询串同样可能带 ?token= / ?api_key=，历史行也要读侧兜底。
        return redact_query(v if isinstance(v, dict) else None)

    @field_validator("response_headers", mode="before")
    @classmethod
    def _mask_response_headers(cls, v: Any) -> Any:
        return redact_response_headers(v if isinstance(v, dict) else None)

    @model_validator(mode="after")
    def _mask_bodies(self):
        # 历史行 body 可能是脱敏上线前写入的：读侧按 Content-Type 再兜一层。
        # 头已由字段级 validator 掩码，但 Content-Type 本身不敏感，仍可用于判断。
        self.request_body = redact_body(self.request_body, self.request_headers)
        self.response_body = redact_body(self.response_body, self.response_headers)
        return self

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
        return redact_steps_detail(normalize_steps_detail(v))

    @field_validator("match_diagnostics", mode="before")
    @classmethod
    def _coerce_match_diagnostics(cls, v: Any) -> Any:
        """结构、上界与脏形态归一都在 services/match_diagnostics（单一真源）。"""
        return normalize_match_diagnostics(v)

    @field_validator("upstream_refs", mode="before")
    @classmethod
    def _coerce_upstream_refs(cls, v: Any) -> Any:
        """读路径归一 upstream_refs：脏数据只丢坏项，绝不 500。

        与 `normalize_steps_detail` 同一条理由：这是 JSON 列，历史行/手改库可能
        出现字符串、非 list、元素非 dict、kind 拼错等形态；日志详情是排障最后
        一站，不能因为它挂掉。规则：
        - 字符串 → 尝试 json.loads（失败即 None）
        - 只保留 dict 且 kind ∈ {api, example} 的项；id 必须能转 int
        - snapshot_id/at 缺失就置 None（前端按缺省渲染）
        """
        if v is None:
            return None
        if isinstance(v, (bytes, bytearray)):
            try:
                v = v.decode("utf-8")
            except UnicodeDecodeError:
                return None
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except Exception:
                return None
        if not isinstance(v, list):
            return None
        out: list[dict[str, Any]] = []
        for item in v:
            if not isinstance(item, dict):
                continue
            kind = item.get("kind")
            if kind not in ("api", "example"):
                continue
            try:
                ref_id = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            out.append({
                "kind": kind,
                "id": ref_id,
                "snapshot_id": item.get("snapshot_id"),
                "at": item.get("at"),
            })
        return out or None


class LastRequestContext(BaseModel):
    """编辑器实时预览回显用的「该接口最近一次调用」请求上下文。

    只读、已脱敏。字段与日志详情同源（`redact_request_headers` /
    `redact_query` / `redact_body` / `redact_path`），历史行即使写入时
    未脱敏，也会在读侧再兜一层。只保留预览真正需要的请求项，不返回
    响应体/步骤明细，避免把整条日志内容带进编辑器。

    `client_ip` 与日志列表同口径直出：预览模板可能引用 `${request.client_ip}`，
    不回显会让一个本可用的变量永远判成未定义；可见性面与日志列表一致
    （同为项目成员可见），没有新增泄漏面。
    """

    log_id: int
    created_at: datetime
    request_method: str | None
    request_path: str | None
    request_headers: dict[str, Any] | None
    request_query: dict[str, Any] | None
    request_body: str | None
    client_ip: str | None = None

    @field_validator("request_path")
    @classmethod
    def _clean_path(cls, v: str | None) -> str | None:
        return redact_path(v)

    @field_validator("request_headers", mode="before")
    @classmethod
    def _mask_request_headers(cls, v: Any) -> Any:
        # 与 LogDetail 共用同一真源；历史行（脱敏上线前写入）也能兜住。
        return redact_request_headers(v if isinstance(v, dict) else None)

    @field_validator("request_query", mode="before")
    @classmethod
    def _mask_request_query(cls, v: Any) -> Any:
        return redact_query(v if isinstance(v, dict) else None)

    @model_validator(mode="after")
    def _mask_body(self):
        # model validator 在字段级 validator 之后执行，这里拿到的是已掩码的头，
        # Content-Type 本身不敏感，仍可用于判断 body 的脱敏方式。
        self.request_body = redact_body(self.request_body, self.request_headers)
        return self


class LogDeleteResult(BaseModel):
    """日志清理结果。"""

    deleted: int


class LogToExampleRequest(BaseModel):
    """录成模板的可选确认。

    日志详情展示的是脱敏副本，而录制优先使用 ``response_body_raw``。两者
    有差异时，调用方必须显式确认「将发布未脱敏原文」；无差异或已存在同
    正文模板时保持原静默幂等行为。
    """

    confirm_raw: bool = False


class LogStatsSummary(BaseModel):
    total: int
    matched: int
    unmatched: int
    errors: int
    error_rate: float
    qps: float
    avg_ms: float | None = None
    p50_ms: int | None = None
    p95_ms: int | None = None
    p99_ms: int | None = None


class LogStatsPoint(BaseModel):
    bucket: str
    total: int
    errors: int
    unmatched: int
    avg_ms: float | None = None


class LogStatusCount(BaseModel):
    status: int
    count: int


class LogUnmatchedPath(BaseModel):
    path: str
    count: int


class LogSlowApi(BaseModel):
    api_id: int
    api_name: str | None = None
    method: str | None = None
    path: str | None = None
    count: int
    avg_ms: float | None = None
    max_ms: int | None = None


class LogNeverHitStub(BaseModel):
    id: int
    name: str
    api_id: int
    api_name: str | None = None
    method: str | None = None
    path: str | None = None


class LogStatsResponse(BaseModel):
    since: datetime
    until: datetime
    bucket: str
    summary: LogStatsSummary
    timeline: list[LogStatsPoint]
    status_codes: list[LogStatusCount]
    top_unmatched: list[LogUnmatchedPath]
    top_slow: list[LogSlowApi]
    never_hit_stubs: list[LogNeverHitStub]
