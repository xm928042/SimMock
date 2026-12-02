"""API 接口相关 Pydantic Schema。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.bilingual import BilingualValueError, en_of

# 与 ORM 中常量保持一致；改动时改 model + schema 两处
_ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
_ALLOWED_MATCH_TYPES = {"exact", "template", "contains", "regex"}


class ApiStepIn(BaseModel):
    """接口级前后置步骤项（请求体校验用）。

    - extra="ignore"：历史数据里可能带 id 等无关键，保存时丢弃而不是报错。
    - timeout_ms 缺省为 None（不落库），执行时按 10s 处理；显式写值才
      夹在 [100, 30000]，与 step_runner 的运行时 clamp 同区间。
    """

    model_config = ConfigDict(extra="ignore")

    op_id: int = Field(..., gt=0, description="数据银行操作 id（必须属于本项目）")
    required: bool | None = Field(None, description="false=失败继续；缺省/true=必填")
    fallback: dict[str, Any] | None = Field(None, description="失败继续时用的兜底变量")
    timeout_ms: int | None = Field(
        None, ge=100, le=30_000, description="本步骤超时（毫秒），缺省 10000"
    )

    @field_validator("op_id", "timeout_ms", mode="before")
    @classmethod
    def _human_msg(cls, v, info):  # type: ignore[no-untyped-def]
        """把 pydantic 的英文区间报错换成中文结论句（前端 422 直出 msg）。

        mode="before" 是关键：默认 after 模式下 ge/le 先拦下，这个校验器
        根本轮不到跑，冒出来的还是英文 "Input should be greater than..."。
        """
        if v is None:
            return v
        if info.field_name == "op_id":
            if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                raise BilingualValueError("op_id 必须是正整数", "op_id must be a positive integer")
            return v
        if isinstance(v, bool) or not isinstance(v, int):
            raise BilingualValueError(
                "单步超时需为整数毫秒",
                "Step timeout must be an integer number of milliseconds",
            )
        if not (100 <= v <= 30_000):
            raise BilingualValueError(
                "单步超时需在 100ms ~ 30000ms 之间",
                "Step timeout must be between 100ms and 30000ms",
            )
        return v


def dump_steps(steps: list[ApiStepIn] | None) -> list[dict[str, Any]] | None:
    """步骤列表 → 落库 dict 列表（去掉 None 值，避免 JSON 里堆一堆 null）。

    只用于 create 路径；update 走 model_dump(exclude_unset=True)，天然不带默认值。
    """
    if steps is None:
        return None
    return [s.model_dump(exclude_none=True) for s in steps]


class ApiBase(BaseModel):
    """API 创建/更新共享字段。"""

    method: str = Field(..., max_length=10)
    path: str = Field(..., min_length=1, max_length=255)
    match_type: Literal["exact", "template", "contains", "regex"] = "exact"
    priority: int = Field(0, ge=0, le=1_000_000)
    directory_id: int = Field(0, ge=0)
    name: str | None = Field(None, max_length=100)
    description: str | None = None
    # Api 级前后置步骤（0037）：[{"op_id": 5}, ...]，渲染前/后按序执行；
    # 上限 10 步：公开 mock 端点上防止超长步骤列表串行放大外部调用时长。
    # 空=未配置（前置回落模板级 pre_steps；后置无回落）。
    pre_steps: list[ApiStepIn] | None = Field(None, max_length=10)
    post_steps: list[ApiStepIn] | None = Field(None, max_length=10)

    @field_validator("method")
    @classmethod
    def _method_upper(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in _ALLOWED_METHODS:
            raise BilingualValueError(
                f"method 必须是 {sorted(_ALLOWED_METHODS)} 之一",
                f"method must be one of {sorted(_ALLOWED_METHODS)}",
            )
        return v

    @field_validator("path", mode="before")
    @classmethod
    def _path_leading_slash(cls, v):  # type: ignore[no-untyped-def]
        if not isinstance(v, str):
            if v is None:
                raise BilingualValueError("path 不能为空", "path must not be empty")
            return v
        v = v.strip()
        if not v:
            raise BilingualValueError("path 不能为空", "path must not be empty")
        v = v if v.startswith("/") else "/" + v
        if len(v) > 255:
            raise BilingualValueError(
                "path 长度不能超过 255", "path must be at most 255 characters",
            )
        return v


class ApiCreate(ApiBase):
    """创建 API 请求体。"""

    @field_validator("path")
    @classmethod
    def _validate_regex_if_needed(cls, v, info):  # type: ignore[no-untyped-def]
        # 注意：match_type 校验放在模型层后置检查里；这里先验 path
        return v


class ApiUpdate(BaseModel):
    """更新 API 请求体；所有字段可选。"""

    method: str | None = Field(None, max_length=10)
    path: str | None = Field(None, min_length=1, max_length=255)
    match_type: Literal["exact", "template", "contains", "regex"] | None = None
    priority: int | None = Field(None, ge=0, le=1_000_000)
    directory_id: int | None = Field(None, ge=0)
    name: str | None = Field(None, max_length=100)
    description: str | None = None
    # Api 级前后置（0037）：部分更新；显式传空表示清空（前置清空后回落模板级）。
    pre_steps: list[ApiStepIn] | None = Field(None, max_length=10)
    post_steps: list[ApiStepIn] | None = Field(None, max_length=10)

    @field_validator("method")
    @classmethod
    def _method_upper(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            raise BilingualValueError(
                f"method 必须是 {sorted(_ALLOWED_METHODS)} 之一",
                f"method must be one of {sorted(_ALLOWED_METHODS)}",
            )
        v = v.strip().upper()
        if v not in _ALLOWED_METHODS:
            raise BilingualValueError(
                f"method 必须是 {sorted(_ALLOWED_METHODS)} 之一",
                f"method must be one of {sorted(_ALLOWED_METHODS)}",
            )
        return v

    @field_validator("path", mode="before")
    @classmethod
    def _path_leading_slash(cls, v):  # type: ignore[no-untyped-def]
        if not isinstance(v, str):
            if v is None:
                raise BilingualValueError("path 不能为空", "path must not be empty")
            return v
        v = v.strip()
        if not v:
            raise BilingualValueError("path 不能为空", "path must not be empty")
        v = v if v.startswith("/") else "/" + v
        if len(v) > 255:
            raise BilingualValueError(
                "path 长度不能超过 255", "path must be at most 255 characters",
            )
        return v

    @field_validator("match_type")
    @classmethod
    def _match_type_not_null(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            raise BilingualValueError(
                f"match_type 必须是 {sorted(_ALLOWED_MATCH_TYPES)} 之一",
                f"match_type must be one of {sorted(_ALLOWED_MATCH_TYPES)}",
            )
        return v

    @field_validator("priority")
    @classmethod
    def _priority_not_null(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            raise BilingualValueError(
                "priority 不能为 null", "priority cannot be null",
            )
        return v

    @field_validator("directory_id")
    @classmethod
    def _directory_id_not_null(cls, v):  # type: ignore[no-untyped-def]
        if v is None:
            raise BilingualValueError(
                "directory_id 不能为 null", "directory_id cannot be null",
            )
        return v


class ApiRead(BaseModel):
    """API 响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    directory_id: int
    method: str
    path: str
    match_type: str
    priority: int
    sort_order: int = 0
    name: str | None
    description: str | None
    pre_steps: list[dict[str, Any]] | None = None
    post_steps: list[dict[str, Any]] | None = None
    created_at: datetime
    updated_at: datetime


class ApiBatchMove(BaseModel):
    """批量移动 API 到目标目录。"""

    api_ids: list[int] = Field(..., min_length=1)
    target_directory_id: int = Field(..., ge=0)


_TEMPLATE_PARAM = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def validate_template_path(path: str) -> None:
    """template 类型的 path：**参数名必须唯一**。

        ⚠️ `/a/{id}/{id}` 会让 `_template_to_regex` 生成重复的命名组 → `re.error`
        （`redefinition of group name`）。`re.error` 不是 `AppError`，会一路逃出
        `/mock` → **裸 500**、不写调用日志。
    """
    seen: set[str] = set()
    matches = list(_TEMPLATE_PARAM.finditer(path or ""))
    for m in matches:
        name = m.group(1)
        if name in seen:
            raise BilingualValueError(
                f"path 里的参数名 `{name}` 重复了，每个参数只能出现一次",
                f"Duplicate path parameter `{name}`; each may appear only once",
            )
        seen.add(name)
    # ⚠️ **相邻参数**（`{a}{b}`，中间没有字面量）是歧义的：生成的
    # `(?P<a>[^/]+)(?P<b>[^/]+)` 会让切分点组合爆炸 —— 8 个相邻参数 + 61 字符实测
    # 17.5s 事件循环冻结。运行时已走子进程兜底，这里在保存期拒掉。
    for prev, cur in zip(matches, matches[1:]):
        between = path[prev.end():cur.start()]
        # `-` 会被 `[^/]+` 吞掉，切分点仍然组合爆炸（8 参数 + 61 字符 + 尾部
        # `/` 实测 3279ms，n 更大时 >60s；而 `/` 分隔的 5280 例最坏 0.08ms）。
        # 结构性判据：参数之间必须含 `/` —— `[^/]+` 跨不过去，切分唯一。
        if "/" not in between:
            raise BilingualValueError(
                f"path 里的参数 `{prev.group(1)}` 与 `{cur.group(1)}` 之间"
                f"必须用 `/` 分隔（当前是 {between!r}）。段内的点号或连字符会被"
                "参数本身吞掉，匹配时要枚举所有切分点；请把它们改成 `/`，"
                f"例如把 `/x/{{a}}-{{b}}` 写成 `/x/{{a}}/{{b}}`",
                f"Path parameters `{prev.group(1)}` and `{cur.group(1)}` must be "
                f"separated by `/` (currently {between!r}); characters inside a "
                "segment get swallowed by the parameter, forcing the matcher to "
                "enumerate every split. Rewrite `/x/{a}-{b}` as `/x/{a}/{b}`",
            )
    if len(matches) > 32:
        raise BilingualValueError(
            f"path 里的参数过多（{len(matches)} 个，上限 32）",
            f"Too many path parameters ({len(matches)}; limit 32)",
        )


def validate_regex_path(path: str) -> None:
    """校验 regex 类型的 path：**能编译 + 不会灾难性回溯**。

        ⚠️ 只判可编译是不够的：`(a+)+$` 配 22 个 `a` 就 0.14s、
        30 个就数十秒，而这条正则在**免认证**的 `/mock` 热路径上对每个候选接口求值。
        复用 `regex_guard.ensure_safe_regex`（与 `matches` 条件同一道体检）。
    """
    # 语法错误也要**中文、vendor-neutral**：
    # 原来直接抄 `re.error` 的英文原文（"unterminated character set at position 1"），
    # 换个 Python 版本就变、且不可操作。`ensure_compilable_regex` 给"第 N 个字符附近"。
    from app.services.regex_guard import (
        RegexRejected,
        ensure_compilable_regex,
        ensure_safe_regex,
    )

    try:
        ensure_compilable_regex(path)
    except RegexRejected as exc:
        raise BilingualValueError(
            f"path 正则语法有误：{exc}",
            f"Invalid path regex: {en_of(exc, 'syntax error')}",
        ) from exc
    try:
        ensure_safe_regex(path)
    except RegexRejected as exc:
        raise BilingualValueError(
            f"path 正则不安全：{exc}",
            f"Unsafe path regex: {en_of(exc, 'rejected by the safety check')}",
        ) from exc
    # ⚠️ **试跑作为第二道闸**：静态判据在对抗语料上漏 3/41、
    # 试跑漏 2/24，**并集漏 0**。保存期两道都跑（静态 13–21ms、试跑 ~0.4s/条，
    # 只有 regex path 才走到这里）。
    from app.services.mock_router import _regex_trial_safe

    if not _regex_trial_safe(path):
        raise BilingualValueError(
            "path 正则疑似灾难性回溯（或安全试跑超时），已拒绝"
            "（请简化后重试；若是环境抖动，约 1 分钟后重试）",
            "Path regex looks like catastrophic backtracking (or the safety trial "
            "timed out); rejected. Simplify it and retry, or retry in a minute if "
            "this was a transient environment issue",
        )
