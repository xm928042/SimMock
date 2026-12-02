"""接口请求正文的格式分支（0047）。

``_http_request_sync`` 是**同步**且没有 session 的（跑在 ``asyncio.to_thread``
里），所以「按格式准备要发的东西」被拆成两步：

* :func:`build_http_body_plan` —— **异步**，唯一允许碰 session 的地方。它负责把
  数据库里的 JSON 行翻成 httpx 能吃的形状，并在需要时取资产字节。
* :func:`apply_body_kwargs` —— **纯函数**，把计划翻成 ``httpx.request`` 的 kwargs。

拆开的理由不只是「同步不能 await」：纯函数那半可以直接单测到每一种格式发出的
确切参数，而不必真的发一次 HTTP。

## Content-Type 由这里裁定，不由前端

httpx 在 ``data=`` / ``files=`` 时会**自己**写 Content-Type（multipart 还要带
boundary）。此时用户头里若残留一个 ``Content-Type: application/json``，它会
把 httpx 那个**盖掉**，服务端收到的就是一个带错 boundary 的 multipart —— 请求
直接不可解析，而错误信息往往在很远的地方才出现。

反过来，``content=str`` 这条路 httpx **什么 Content-Type 都不写**（改造前就是
这样：用户不手写头，服务端就收不到 CT）。

所以本模块连 headers 一起收、一起还：multipart 与 urlencoded **删掉**用户 CT，
raw 在缺失时**补上**。前端也会写 CT（为了界面一致、为了给人看），但
真正的权威在这里 —— API 可以被直接调用，前端不是唯一写入口。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.schemas.bank import HttpFormRow
from app.services.asset_store import load_asset_payload

RAW = "raw"
URLENCODED = "urlencoded"
FORM_DATA = "form_data"
NONE = "none"

_CT_BY_RAW_TYPE = {
    "json": "application/json",
    "text": "text/plain",
    "xml": "application/xml",
}


@dataclass
class HttpBodyPlan:
    """要发出去的东西。三个入参对应 httpx 的三种发法，同时只会有一种。"""

    # content：整串/整块发（raw 的文本）
    content: str | bytes | None = None
    # content 形态下「缺失时才补」的 Content-Type
    content_type: str | None = None
    # data：表单字段（urlencoded / multipart 的文本部分）。**必须是 Mapping** ——
    # httpx 的 encode_request 第一句就是 `if data is not None and not isinstance(
    # data, Mapping): return encode_content(data)`，传 list of tuple 会被当成 raw
    # content：urlencoded 直接 TypeError 变 400，form-data 则静默丢掉 files 发个空 body。
    # 同键多值靠 dict[str, list[str]] 保住（httpx 会把 list 值展开成重复键）。
    data: dict[str, list[str]] | None = None
    # files：multipart 的文件部分。同样用 list of tuple，理由同上
    files: list[tuple[str, tuple[str, bytes, str]]] | None = None


def _drop_content_type(headers: dict[str, str]) -> None:
    """删掉用户头里的 Content-Type（大小写不敏感地找）。"""
    for k in [k for k in headers if k.lower() == "content-type"]:
        del headers[k]


def _ensure_content_type(headers: dict[str, str], ct: str | None) -> None:
    """缺失时才补 Content-Type —— 用户显式写了就照他的发。"""
    if not ct:
        return
    if not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = ct


def apply_body_kwargs(
    plan: HttpBodyPlan, method: str | None, headers: dict[str, str] | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """计划 → httpx kwargs + 裁定后的 headers。

    GET/HEAD 一律不发 body（改造前就在 ``step_runner`` 里抑制，这里保持）：
    即便用户在 form-data 里配了字段，也不该发出一个空 multipart。调用方负责把
    「为什么没发」告诉用户 —— 执行端只保证不发。
    """
    out = dict(headers or {})
    m = (method or "GET").upper()
    if m in ("GET", "HEAD"):
        return {}, out
    if plan.files is not None:
        # boundary 由 httpx 生成，用户的 CT 必须让位。
        # data 给 {} 而不是省掉：只有文件行时省掉 data 也能正确发出 multipart，
        # 但给个空 dict 更直白，且两种形态走同一条分支、少一个特例。
        _drop_content_type(out)
        return {"data": plan.data or {}, "files": plan.files}, out
    if plan.data is not None:
        # urlencoded：httpx 会写 application/x-www-form-urlencoded
        _drop_content_type(out)
        return {"data": plan.data}, out
    if plan.content is not None:
        _ensure_content_type(out, plan.content_type)
        return {"content": plan.content}, out
    return {}, out


def form_dict(rows: list[HttpFormRow]) -> dict[str, list[str]]:
    """行 → httpx 的 form data。同键多值合成 list（httpx 会展开成重复键）。

    空 key 的行跳过：``?=value`` / ``=value`` 没有意义，前端预览与 Params 的
    URL 重建也都跳过它。两边口径不一致会出现「预览说发 a=1、线上发 =value&a=1」。
    """
    out: dict[str, list[str]] = {}
    for r in rows:
        if not r.enabled or r.key == "":
            continue
        out.setdefault(r.key, []).append(r.value)
    return out


def _rows(raw: Any) -> list[HttpFormRow]:
    """把 JSON 列里的行翻成 HttpFormRow。

    两条来路都要接：已存操作从数据库读出来是 **dict**（JSON 列），草稿试运行
    从 schema 过来已经是 **HttpFormRow**。

    存量脏数据在这一层转 400 而不是让它爬到执行期：JSON 列可能被手工改过，
    也可能是本功能上线前写进去的旧形状。schema 层已经拦过新写入（第一发就
    422），这里是第二道 —— 与 ``capture_rules`` 的正则同一条策略。
    """
    if not raw:
        return []
    out: list[HttpFormRow] = []
    for i, item in enumerate(raw):
        try:
            out.append(item if isinstance(item, HttpFormRow)
                       else HttpFormRow.model_validate(item))
        except ValidationError as e:
            # 不把 pydantic 的英文 msg 透出去（仓库要求文案中性）；位置信息足够定位
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"第 {i + 1} 个字段的配置不合法，请到编辑弹窗里修正后重试",
                key="errors.body.badField",
                params={"p1": str(i + 1)},
            ) from e
    return out


async def build_http_body_plan(
    op: Any, session: AsyncSession | None,
) -> HttpBodyPlan:
    """按 ``op.http_body_format`` 准备要发的东西。

    ``op`` 是 op-like：ORM 实例（已存操作）或 ``run_operation_fields`` 的
    SimpleNamespace（草稿）。所有字段一律 ``getattr`` 兜底 ——
    ``execute_steps_detailed`` 的测试替身没有这些属性，直接读会 AttributeError
    把整个执行路径打穿。

    NULL 一律回落成 raw：这是 0047 的安全红线，存量行的发送行为因此与改造前
    逐字节一致。
    """
    fmt = getattr(op, "http_body_format", None) or RAW
    project_id = getattr(op, "project_id", None)

    if fmt == NONE:
        return HttpBodyPlan()

    if fmt == RAW:
        body = getattr(op, "http_body", None)
        if not body:
            # 空正文 = 不发（与改造前一致：那时发的是空串，同样没有 Content-Type）
            return HttpBodyPlan()
        raw_type = getattr(op, "http_raw_type", None) or "json"
        return HttpBodyPlan(
            content=body,
            content_type=_CT_BY_RAW_TYPE.get(raw_type, "application/json"))

    if fmt == URLENCODED:
        return HttpBodyPlan(data=form_dict(_rows(getattr(op, "http_urlencoded", None))))

    if fmt == FORM_DATA:
        text_rows: list[HttpFormRow] = []
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        for r in _rows(getattr(op, "http_form_data", None)):
            if not r.enabled:
                continue
            if r.type == "file":
                raw, mime, filename = await load_asset_payload(
                    session, project_id, r.asset_id)
                files.append((r.key, (filename, raw, mime)))
            else:
                text_rows.append(r)
        if not text_rows and not files:
            # 全是停用行/空配置：发一个空 multipart 只会让服务端多解析一次空报文
            return HttpBodyPlan()
        return HttpBodyPlan(data=form_dict(text_rows), files=files)

    # 不认识的格式必须炸，不能静默按 raw 发 —— 用户配了 form-data 却发出 raw，
    # 是那种「界面看着对、发出去不对」的静默错。schema 层已封闭取值，这里防的是
    # 手工改库/导入写进来的值。
    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"不支持的正文格式：{fmt}",
        key="errors.body.unsupportedFormat",
        params={"p1": str(fmt)},
    )
