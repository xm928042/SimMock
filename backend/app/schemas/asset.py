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
    """改名 / 改展示方式 / 改网址。三个字段都可空 → 空 body 是合法 no-op。

    delivery 不给 Literal 枚举而给自由 str：要在路由层**手写**白名单判定，
    这样非法值的报错文案由我们自己控制（枚举会吐英文/Pydantic 的
    "Input should be 'inline' or 'attachment'"，违反规格 §9 的 vendor-neutral）。

    ## `url` 为什么也不给 `Field(max_length=2048)`（与 `AssetUrlCreate` 分道扬镳）

    创建侧的 `AssetUrlCreate.url` 走 pydantic 长度约束 → 超长是 **422 + 英文文案**
    （"String should have at most 2048 characters"）。这里刻意**不**照抄：
    url 的长度与 scheme 是**同一类**闸门（都在回答「这个地址能不能安全地
    原样搬进 302 的 Location」），却要由两套机制产出两种状态码与两种语言的
    文案 —— 用户改一次地址看到 400 中文、创建时看到 422 英文，没法解释。
    所以更新侧三条闸门全部落在路由层、全部是中文 400，判据（`_URL_RE`）
    与文案（`_URL_SHAPE_MSG`）都与创建端**共用同一个模块常量**。

    ⚠️ 因此 `url` 没有 pydantic 层的长度兜底：**长度检查在路由里**，
    漏加就是长地址入库撞 DataError → 500。改这条 schema 时记得它有三个伴生
    检查在 `routers/assets.py::update_asset`（kind / 长度 / scheme）。

    ## 三态语义：`url=None` 是「本次不改」，不是「清空网址」

    `name` / `delivery` 都用 `is not None` 判「本次不改」，`url` 同语义 ——
    于是**显式传 `{"url": null}` 也表示不改**。这是刻意的：清空网址等于把一条
    URL 型资源变成「有 kind、无地址」的坏行，而运行时那条 302 分支会拿它去
    判「地址是否损坏」，结果是免认证端点上的受控 500。要清空只有一条正路：
    删掉这个资源。

    ## ⚠️ 规格 §7 的 PUT 行原写「本地↔URL 互转」，那一半已从本 schema 移走（D16）

    互转**不是「改属性」**，它是**换类型 + 丢字节**的一步：
    - 本地 → URL：走**独立端点** `POST /assets/{id}/convert-to-url`
      （`AssetConvertToUrl`），已实现。
    - URL → 本地：**不实现，且不留任何钩子** —— 那需要服务端代抓，
      突破规格 §6/D9 的「绝不代抓」不变式（见 D16）。

    为什么不能挂在 PUT 上：PUT 的语义是「改属性」，客户端**可以安全重试**。
    把一个不可逆的丢数据动作混进去，等于让「改个名字」这条最无害的路径
    也带上了丢数据的可能（同一个 body 里既改名字又转类型时，谁丢了字节
    说不清）。转换是**换动作**，动作就该有自己的端点。
    """

    name: str | None = Field(None, max_length=100)
    delivery: str | None = None
    # 只有 url 型能改（路由层判 kind）。**刻意没有 max_length**：见上面
    # 「为什么不与 AssetUrlCreate 分道扬镳」一节，长度由路由层出中文 400。
    url: str | None = None


class AssetConvertToUrl(BaseModel):
    """把已上传的资源转成外部链接（规格 §7、决策 D16）。**只做本地 → URL 一个方向。**

    只有 `url` 一个字段，因为转换**不碰名字、不碰 delivery**：
    那两件是「改属性」，属于 PUT。转换只换类型，别的都不动。

    ## 为什么**没有** `confirm: true` 字段（这是被论证否掉的，不是漏做）

    一个「所有调用方都会无脑填 `true`」的布尔**不是确认**，它只是把一次
    破坏性调用变成两次调用，并额外制造一个「忘了填 → 400」的失败模式
    （而那条 400 的文案对用户毫无信息量）。真正的确认在**UI 弹窗**里，
    而**这个端点本身**就是那道显式确认：

    - 它与 `PUT /assets/{id}` **不是同一个 URL**，请求方法也从幂等的 PUT 变成 POST；
    - PUT 可安全重试，转换不可逆 —— 把它放在与「改属性」同一个端点上，
      等于让最无害的那条路径也带上丢数据的可能。

    ⚠️ 因此 `content_b64` 会被**真的清空**（不是归档、不是留副本）：本仓没有
    软删除/回收站这一层，唯一的回收路径是「重新上传一次」。
    """

    url: str = Field(..., max_length=2048)


class AssetInstantUploadIn(BaseModel):
    """SHA-256 预检秒传请求。语义校验在路由层完成以保持中文 400 口径，仅设防 DoS 长度上界。"""

    sha256: str = Field(..., max_length=128)
    filename: str = Field(..., max_length=1024)
    size_bytes: int
    name: str | None = Field(None, max_length=256)


class AssetInstantUploadOut(BaseModel):
    """秒传结果：命中时返回新创建的 AssetRead；未命中时 matched=False。"""

    matched: bool
    asset: AssetRead | None = None
