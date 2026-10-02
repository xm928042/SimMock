"""资源库 schema（规格 §7）。

⚠️ **承重不变量：`content_b64` 永不出现在任何响应体里。**
它是**入库形态**不是 API 契约：base64 只是为了塞进 MEDIUMTEXT 而存在的编码，
一旦进了 JSON 契约，前端就会开始缓存它、diff 它、把它当"资源本体"，
届时 base64 的 ×1.33 膨胀会一路传导到前端内存与响应体积上。
对外只给元数据 + 预览地址，字节走 `GET .../assets/{id}/raw` 按需取。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class AssetRead(BaseModel):
    """资源元数据。**没有 content_b64 字段**，这是刻意的（见模块 docstring）。"""

    id: int
    project_id: int
    # upload = 存字节；url = 只存地址，运行时 302（不代抓）
    kind: str
    name: str
    mime: str
    filename: str
    size_bytes: int
    url: str | None = None
    delivery: str
    width: int | None = None
    height: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AssetListItem(AssetRead):
    """列表项 = 资源元数据 + 引用数（规格 §7「列表含引用数」）。

    **`ref_count` 刻意不给默认值**：pydantic 少填一个必填字段会直接抛错，
    而给了默认值就等于「漏填时静默变成 0」——那是个**看起来像数出来的假 0**
    （前端会拿它渲染「0 处引用」，用户据此以为删不掉的东西其实能删）。
    必填把「必须真的查一次」变成类型系统的事。

    单条返回（建/改）用的仍是 `AssetRead`，**没有** `ref_count` —— 那两条路径
    没查过引用数，给了就是假信息。
    """

    ref_count: int


class AssetList(BaseModel):
    """列表 + 配额概览。

    used_bytes / quota_bytes 一起给，前端资源库页不必自己算，
    也就不必把「URL 型 size_bytes=0 不占配额」这条口径复制一份到前端。
    """

    items: list[AssetListItem]
    total: int
    used_bytes: int
    quota_bytes: int


class AssetUrlCreate(BaseModel):
    """URL 型资源。注意 url 上限 2048 与 DB 列宽 String(2048) 一致，
    超长在 pydantic 层就 422，不会走到 DB 报 DataError。"""

    name: str = Field(..., max_length=100)
    url: str = Field(..., max_length=2048)


class AssetUpdate(BaseModel):
    """改名 / 改展示方式。两个字段都可空 → 空 body 是合法 no-op。

    delivery 不给 Literal 枚举而给自由 str：要在路由层**手写**白名单判定，
    这样非法值的报错文案由我们自己控制（枚举会吐英文/Pydantic 的
    "Input should be 'inline' or 'attachment'"，违反规格 §9 的 vendor-neutral）。

    ## ⚠️ 规格 §7 列的第三件事「本地↔URL 互转」**不在本 schema 里**，是有意的

    规格 §7 的 PUT 行写「重命名 / 改 delivery / 本地↔URL 互转」，前两项实现了、
    第三项**未实现**（自 A5 起就是待决项，见 `.superpowers/sdd/…/progress.md`
    「任务 5 延后 Minor」）。转换不是「改属性」，它是**换类型且破坏性**的一步：

    | 方向 | 破坏什么 |
    |---|---|
    | 本地 → URL | 刚上传的**字节消失**（content_b64 不再被引用，且 URL 型不存字节）|
    | URL → 本地 | 服务端必须去抓那个 URL 才能拿到字节 —— **那正是规格 §6 禁止的代抓** |

    所以它不能挂在 PUT 上（PUT 的语义是改属性，客户端可安全重试），也不该在
    没有产品决策的情况下由我补一个 POST 端点：要不要二次确认、字节是留档还是
    丢弃、URL→本地 是否允许代抓（以及如何处理 SSRF），这三条都属于产品裁定。
    **本轮验收按「已登记的规格偏差」上报，不擅自实现。**

    要实现的话，形状应是独立的 `POST /assets/{id}/convert`（换类型=换动作），
    且 URL→本地 方向需要一次显式的「允许代抓」授权与 SSRF 闸门——
    那会**突破**规格 §6 的「绝不代抓」不变式，必须先改规格。
    """

    name: str | None = Field(None, max_length=100)
    delivery: str | None = None
