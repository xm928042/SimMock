"""资源（asset）格式响应的 body 解析。**运行时与预览端点共用这一份** ——
两处各写一遍解析会让同一份正文在两个出口得到不同结果。

这里只剩一件事：把正文里的 `asset:<资源ID>` 解析成资源 id。

## ⚠️ 2026-10-09 删掉了内联 base64（「图片」格式）那套

原来这里还有 `parse_image_body` / `check_inline_text_len` / `INLINE_MAX_*`
一整套：把 base64 塞进正文，运行时解出字节，配 64KB 双重体积闸门。
**现已全部删除**，因为那个格式下线了（见 `alembic/versions/0044`）。

删的理由不是「代码没人调用」，而是**它与「资源」格式在界面上无法区分**：
两者都是「正文里放点东西、响应里出一张图」，区别只是「内联本体」vs「引用」，
用户必须先想清要哪种才能选对。内联那条还额外背着一套 base64 解析与体积上限，
而它的正文在编辑器里是**一大坨看不出是什么的字符串**（下游要为此加折叠条、
要限长、要防它把版本表撑爆）。

**连带放弃的能力**：按请求动态出图（`${…}` 生效）。资源格式的正文**不做模板
渲染** —— 渲染后 `asset:${…}` 会变成合法引用，从而绕过「还有谁在用它」的删除
保护。需要按请求变化时，正确做法是在资源库里放多条素材、用匹配条件分流。

想加回来之前请先回答：它在界面上比「资源」多给了用户什么？如果答案是「能少上传
一个文件」，那资源库已经做到了。

## 三条保留下来的口径

1. **资源引用只认静态数字**（规格 §2-D12）。`asset:<数字>`，不接受插值。
2. **必须整串**：`asset:12 后面还有字`、`asset:0`、`asset:1 asset:2` 一律拒。
3. **解析口径只有一份**：直接复用 `asset_refs.parse_asset_ref`，与 `asset_refs`
   派生列的提取、删除保护的判定**是同一套正则**，不会分叉。文案也取自
   `asset_refs.ASSET_REF_ERROR_MSG`（规格 §9 逐字）—— 各写一份文案，
   改一处就会留下「两个出口报不同的错」。

## ⚠️ 删除保护是「一致性由写路径维护」，**不是无条件硬保证**

有绕过 ORM 的写库、存量脏数据、用户直接改库三类例外，见 `asset_refs`
模块 docstring。解析层只保证「**能解析出来的**引用，删除保护一定看得到」，
反过来不成立。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.services.asset_refs import parse_asset_ref


@dataclass(frozen=True)
class RedirectResponse:
    """资源引用。运行时按 kind 决定 302 还是吐字节。"""

    asset_id: int


def parse_redirect_body(body: str | None) -> RedirectResponse:
    """解析 asset 格式的 body → 资源 id。

    必须**整串**就是一个 `asset:<数字>`；`asset:12 后面还有字`、`asset:0`、
    插值引用一律拒（v1 只认静态数字，规格 §2-D12）。

    复用 `asset_refs.parse_asset_ref` 而不是自己写一遍解析 —— `asset_refs`
    派生列（`asset_refs`）与删除保护用的是同一套口径，两处各写一遍必然分叉。
    文案同样取自 `asset_refs.ASSET_REF_ERROR_MSG`（规格 §9 逐字）。

    注：删除保护本身是「一致性由写路径维护」，**不是无条件硬保证**（有绕过
    ORM 的写库、存量脏数据、用户直接改库三类例外，见 asset_refs 模块 docstring）。
    """
    return RedirectResponse(asset_id=parse_asset_ref(body))