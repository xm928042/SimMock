"""模板工具接口（M3-E）。

给前端"模板编辑器 + 调试 + 用户手册"提供 5 个端点：

- POST /api/v1/template/preview   渲染一段模板（不真正命中 mock），返回结果。
- POST /api/v1/template/validate  静态校验：合法 JSON？占位符配对？$if/$switch 用法对？
- POST /api/v1/template/try       单表达式试用：跑一句表达式，方便"试一试"按钮。
- GET  /api/v1/template/functions 函数清单 + 分类，给函数库面板。
- GET  /api/v1/template/manual    返回中文用户手册的章节数据。

所有接口都要求登录（沿用 get_current_user 依赖）；
这些是"研发自用"接口，故意不挂到 Mock 域名下，避免和业务 mock 路径冲突。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from pathlib import Path

from app.deps import get_current_user
from app.template import (
    TemplateRenderError,
    render_json,
    render_text,
)
from app.template.context import build_default_context
from app.template.engine import _scan_placeholders  # 内部 API：复用占位符扫描
from app.template.manual import (
    list_categories,
    list_functions,
)
from app.template.sandbox import eval_expression


router = APIRouter(prefix="/template", tags=["template"])


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class _RequestCtx(BaseModel):
    """前端传过来的"模拟请求上下文"。

    所有字段都可选，缺省值与 build_default_context 一致。
    """

    method: str = "GET"
    path: str = "/"
    headers: dict[str, Any] = Field(default_factory=dict)
    query: dict[str, Any] = Field(default_factory=dict)
    body: str | None = None
    path_params: dict[str, Any] = Field(default_factory=dict)
    client_ip: str | None = None


class PreviewRequest(BaseModel):
    template: str
    mode: str = "auto"  # auto / json / text
    request: _RequestCtx = Field(default_factory=_RequestCtx)


class PreviewResponse(BaseModel):
    ok: bool
    mode: str
    output: str | None = None
    error: dict[str, Any] | None = None


class ValidateRequest(BaseModel):
    template: str
    mode: str = "auto"


class ValidateIssue(BaseModel):
    level: str  # error / warning
    code: str
    message: str
    path: str | None = None
    # 行 / 列 / 区间：让前端编辑器能直接 setMarkers 高亮。
    # 1-based；None 表示该 issue 无法定位（默认会落在第 1 行）。
    # 当前主要给 JSON 解析失败用，其它静态校验先留空。
    line: int | None = None
    column: int | None = None
    end_line: int | None = None
    end_column: int | None = None


class ValidateResponse(BaseModel):
    ok: bool
    mode: str
    issues: list[ValidateIssue] = Field(default_factory=list)


class TryRequest(BaseModel):
    expression: str
    request: _RequestCtx = Field(default_factory=_RequestCtx)


class TryResponse(BaseModel):
    ok: bool
    value: Any = None
    type: str | None = None
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

def _detect_mode(template: str, declared: str) -> str:
    """mode='auto' 时按"看起来像 JSON 就用 JSON 模式"。"""
    if declared in ("json", "text"):
        return declared
    stripped = (template or "").lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    return "text"


def _build_ctx(req: _RequestCtx) -> dict[str, Any]:
    return build_default_context(
        method=req.method,
        path=req.path,
        headers=req.headers,
        query=req.query,
        body=req.body,
        path_params=req.path_params,
        client_ip=req.client_ip,
    )


def _err_dict(e: Exception) -> dict[str, Any]:
    """统一错误打包：模板异常 vs 普通异常。"""
    if isinstance(e, TemplateRenderError):
        return {"code": e.code, "message": e.message, "path": e.path}
    return {
        "code": "internal_error",
        "message": f"{type(e).__name__}: {e}",
        "path": None,
    }


# ---------------------------------------------------------------------------
# 端点实现
# ---------------------------------------------------------------------------

@router.post("/preview", response_model=PreviewResponse)
async def preview(
    payload: PreviewRequest,
    _user=Depends(get_current_user),
) -> PreviewResponse:
    """渲染一段模板。前端编辑器实时预览用。"""
    mode = _detect_mode(payload.template, payload.mode)
    ctx = _build_ctx(payload.request)
    try:
        if mode == "json":
            try:
                output = render_json(payload.template, ctx)
            except TemplateRenderError as e:
                # auto 模式下：声明 json 但实际不是，回退文本，便于排查
                if e.code == "json_parse_error" and payload.mode == "auto":
                    output = render_text(payload.template, ctx)
                    mode = "text"
                else:
                    raise
        else:
            output = render_text(payload.template, ctx)
    except Exception as e:  # noqa: BLE001 - 预览要把所有错误返回给前端
        return PreviewResponse(ok=False, mode=mode, error=_err_dict(e))
    return PreviewResponse(ok=True, mode=mode, output=output)


def _walk_validate(node: Any, path: str, issues: list[ValidateIssue]) -> None:
    """递归校验 JSON 模板里的指令用法。仅做"形状对不对"，不真求值。"""
    if isinstance(node, dict):
        if "$if" in node and not isinstance(node["$if"], str):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="if_must_be_str",
                    message="$if 的值必须是字符串表达式",
                    path=path,
                )
            )
        if "$switch" in node:
            sw = node["$switch"]
            if not isinstance(sw, list):
                issues.append(
                    ValidateIssue(
                        level="error",
                        code="switch_must_be_list",
                        message="$switch 的值必须是数组",
                        path=path,
                    )
                )
            else:
                for i, branch in enumerate(sw):
                    if (
                        not isinstance(branch, dict)
                        or "case" not in branch
                        or "then" not in branch
                    ):
                        issues.append(
                            ValidateIssue(
                                level="error",
                                code="switch_branch_shape",
                                message="$switch 的每个分支必须包含 case 和 then",
                                path=f"{path}.$switch[{i}]",
                            )
                        )
        if "$set" in node and not isinstance(node["$set"], dict):
            issues.append(
                ValidateIssue(
                    level="error",
                    code="set_must_be_dict",
                    message="$set 的值必须是对象",
                    path=path,
                )
            )
        for k, v in node.items():
            if k.startswith("$"):
                continue
            _walk_validate(v, f"{path}.{k}", issues)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk_validate(v, f"{path}[{i}]", issues)


@router.post("/validate", response_model=ValidateResponse)
async def validate(
    payload: ValidateRequest,
    _user=Depends(get_current_user),
) -> ValidateResponse:
    """静态校验：JSON 结构、占位符配对、$if/$switch/$set 形状。"""
    template = payload.template
    mode = _detect_mode(template, payload.mode)
    issues: list[ValidateIssue] = []

    # 占位符扫描（手写状态机不会抛，留 try 防御）
    try:
        _scan_placeholders(template or "")
    except Exception as e:  # pragma: no cover
        issues.append(
            ValidateIssue(
                level="error",
                code="placeholder_scan_error",
                message=f"占位符扫描失败：{e}",
            )
        )

    if mode == "json" and (template or "").strip():
        try:
            tree = json.loads(template)
        except json.JSONDecodeError as e:
            issues.append(
                ValidateIssue(
                    level="error",
                    code="json_parse_error",
                    message=f"不是合法 JSON: {e.msg} (line {e.lineno}, col {e.colno})",
                    line=e.lineno,
                    column=e.colno,
                )
            )
        else:
            _walk_validate(tree, "$", issues)

    return ValidateResponse(
        ok=not any(i.level == "error" for i in issues),
        mode=mode,
        issues=issues,
    )


@router.post("/try", response_model=TryResponse)
async def try_expression(
    payload: TryRequest,
    _user=Depends(get_current_user),
) -> TryResponse:
    """单表达式试用。前端"试一试"按钮调这里。"""
    ctx = _build_ctx(payload.request)
    try:
        value = eval_expression(payload.expression, ctx)
    except Exception as e:  # noqa: BLE001
        return TryResponse(ok=False, error=_err_dict(e))
    # 转为可 JSON 化的形式：datetime / set 等会兜底转 str
    try:
        serialized = json.loads(json.dumps(value, default=str, ensure_ascii=False))
    except Exception:
        serialized = str(value)
    return TryResponse(ok=True, value=serialized, type=type(value).__name__)


@router.get("/functions")
async def functions(
    category: str | None = None,
    _user=Depends(get_current_user),
) -> dict[str, Any]:
    """返回内置函数清单。可选按 category 过滤。"""
    return {
        "categories": list_categories(),
        "functions": list_functions(category),
    }


# ---------------------------------------------------------------------------
# 用户手册（中文 markdown）
# ---------------------------------------------------------------------------

# 手册文件相对位置：仓库根 docs/user-manual.md
# 启动时一次性读到内存里；改动后需要重启服务（这是个低频文档）
_MANUAL_PATH = Path(__file__).resolve().parents[3] / "docs" / "user-manual.md"


def _load_manual() -> str:
    """读取手册 markdown。文件不存在时返回占位提示。"""
    try:
        return _MANUAL_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "# 用户手册\n\n手册文件未找到，请联系管理员部署 docs/user-manual.md"


_MANUAL_CACHE: str | None = None


def _get_manual() -> str:
    """带轻量缓存，避免每次请求都读盘。"""
    global _MANUAL_CACHE
    if _MANUAL_CACHE is None:
        _MANUAL_CACHE = _load_manual()
    return _MANUAL_CACHE


@router.get("/manual")
async def manual(
    _user=Depends(get_current_user),
) -> dict[str, Any]:
    """返回用户手册原始 markdown 文本，前端自己渲染（marked / md-editor）。"""
    return {"format": "markdown", "content": _get_manual()}
