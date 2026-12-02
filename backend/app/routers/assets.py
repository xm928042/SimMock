"""资源库路由（规格 §7）。

三条硬性口径（改本文件前先读，删任何一条之前先想清楚）：

1. **URL 型只存地址不代抓**：服务端**永不**请求它，运行时由 mock 端点 302。
   所以本模块没有任何 httpx/fetch 调用、也没有 SSRF 闸门 —— 这正是选 URL 型的
   理由（规格 §10.1-8：私网地址允许存）。`tests/test_assets_api.py` 里有源码级
   断言守着这条：模块里一旦出现出站原语，那条断言立刻红。

2. **`content_b64` 永不出现在任何响应体**：它是入库形态（base64 只是为了塞进
   MEDIUMTEXT），不是 API 契约。字节走 `GET .../assets/{id}/raw` 按需取。
   响应模型 AssetRead 里刻意没有这个字段。

3. **跨项目一律 404**：`_get_or_404` 用 `id + project_id` 联合过滤，且不存在与
   「属于别的项目」返回**逐字相同**的 404 —— 区分开就是资源存在性探测接口。

权限：读走 `require_member`（公开项目可读），写走 `require_member_strict`
（公开项目访客不可写），与 bank.py 同口径。

第四条口径：**转换只做「本地 → URL」一个方向**。
`POST .../assets/{id}/convert-to-url` 是独立端点而非 PUT 的字段，理由见该
handler 的 docstring；「URL → 本地」**不实现**（它要服务端代抓，而 mock 端点
免认证公开 ⇒ 等于开一个开放代理，规格 §6/D9 的不变式不许破）。本模块因此
**零出站调用**，转换的「零网络 I/O」不是顺带的性质，是它能安全存在的原因。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field
from fastapi import Response as FastAPIResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.db import get_session
from app.deps import (
    get_current_user,
    member_only_dep,
    require_member,
    require_member_strict,
)
from app.errors import (
    AppError,
    ErrorCode,
    app_error_from_value_error,
)
from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project, ProjectMember
from app.models.storage_object import StorageObject
from app.models.user import User
from app.schemas.asset import (
    AssetConvertToUrl, AssetInstantUploadIn, AssetInstantUploadOut,
    AssetList, AssetListItem, AssetRead, AssetUpdate, AssetUrlCreate,
)
from app.services.asset_refs import (
    ref_counts, referencing_examples, referencing_operations,
)
from app.services.asset_response import parse_redirect_body
from app.services.asset_sniff import SCRIPT_MIME_DENYLIST
from app.services.audit_writer import write_audit
from app.services.asset_store import (
    DEFAULT_BATCH_FILES,
    DEFAULT_MAX_FILE_MB,
    DEFAULT_QUOTA_MB,
    check_batch_size,
    check_quota,
    check_single_file_limit,
    content_disposition,
    is_bitmap_mime,
    make_thumbnail,
    project_existing_digests,
    project_quota_bytes,
    read_asset_bytes as _read_asset_bytes,
    safe_asset_mime,
    sanitize_asset_name,
    sanitize_filename,
    url_header_problem,
    url_unparseable,
    validate_upload_raw,
)
from app.services.storage import (
    delete_object,
    effective_backend,
    object_bytes_present,
    save_object,
)
from app.services.system_settings import get_int_setting
from app.utils.like import LIKE_ESCAPE, like_pattern
from app.utils.pagination import MAX_PAGE, page_offset

router = APIRouter()

# ---- 依赖别名：本地定义，不从 app.deps import ----
# 照 routers/bank.py:70-74 的既有写法：bank.py 就是这么定义的，
# deps.py 只导出 require_member 本体，没有 ProjectDep 这个名字。
SessionDep = Annotated[AsyncSession, Depends(get_session)]
ProjectDep = Annotated[Project, Depends(require_member)]
# 资源库管理面只对真实成员（含 viewer）开放；访客连列表/字节都不可读。
# `example_image` 仍用 ProjectDep（见该端点 docstring 的刻意不对称）。
ProjectAssetReadDep = Annotated[Project, Depends(member_only_dep(domain="assets"))]
# 写操作守卫：公开项目访客不可过（读接口继续用 ProjectAssetReadDep）
ProjectWriteDep = Annotated[Project, Depends(require_member_strict)]
UserDep = Annotated[User, Depends(get_current_user)]

# ---- Content-Disposition 的唯一出口 ----
# ⚠️ **绝不要自己拼这个头**。它有两种失效模式，f-string 只能挡住第一种：
#   1. `头像.png` → Starlette/h11 走 latin-1/ascii 编码 → UnicodeEncodeError → **500**
#   2. `Ünïcode.png` → latin-1 **编码成功**，裸高位字节 \xdc\xef 直接**上响应线**
#      → 畸形头，**连报错都没有**
# 所以解不是「别抛异常」，而是**整个头值恒为纯 ASCII**：
#   content_disposition(filename, delivery) 内部输出
#   `attachment; filename="<ascii fallback>"; filename*=UTF-8''<percent-encoded>`
# 并对 delivery 走白名单（它来自 DB Column(String(10))，脏值是第二个注入面）。
# 扩展名保留在 fallback 末尾，OS 的应用关联才认得。

# 只收 http/https。
#
# 用 \Z 不用 $：Python 的 `$` 会在**末尾换行之前**匹配，于是 "http://x/a\n"
# 能通过 —— 而 CRLF 随后会被 B3 原样搬进 Location 头。
# 形状判据与文案已下沉到 app/services/asset_urls：AI 助手 V2 的
# asset.create / asset.update 与这里的三条写路径必须判断同一个集合。
from app.services.asset_urls import (  # noqa: E402 —— 保持在原常量位置
    URL_RE as _URL_RE,
    URL_SHAPE_MSG as _URL_SHAPE_MSG,
)

_DELIVERIES = ("inline", "attachment")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
# 删除被拦截的 400 文案里最多点名几处。超过就只列前 N 条 + 给真实总数：
_NAME_LIMIT = 10
# 单条点名里 path / name 各自的截断长度。
#
# ⚠️ 这两个长度是**由 DB 列宽推出来的上界，不是随手取的**：`Api.path` 是
# String(255)、`ApiExample.name` 是 String(100)，于是「10 条 × 355 字符」
# 的文案最坏能到 3.5KB —— 撞规格 §9「不整页倾倒」那条（AGENTS.md 也重申）。
# 用户手输 200 字路径 + 100 字模板名是能发生的，所以必须截，不能指望
# 「正常情况下名字都很短」。截断后仍保留足够定位的前缀。
_LABEL_CHARS = 60
# 合法 mime 形态的判定已下沉到 asset_store.MIME_TOKEN_RE（见 _safe_mime）。
# 本模块不再留一份正则：两处各写一遍必然分叉，而分叉的代价是 500 逃逸。
_PAGE_SIZE = 20
# 分页上界与 offset 兜底已下沉到 `app/utils/pagination.py`（全仓唯一一份）。
# 本模块只保留「每页 20 条」这个本端点自己的口径；页码上界与夹逼逻辑不要
# 在这里重写一遍 —— 全仓 7 个分页端点各自写一份就是 7 个能各自漂移的副本。
# 前端 `api/assets.ts` 的 MAX_PAGE 必须与 `pagination.MAX_PAGE` 一致。
# LIKE 的转义（`_LIKE_ESCAPE` / `_like_pattern`）已下沉到 `app/utils/like.py`：
# 全局变量的变量名筛选也走同一份，两处各写一个转义表必然分叉 ——
# 只改一处的后果是另一个搜索框里敲 `%` 会列出全部行，且不报错。


def _size_reject_message(filename: str, size: int | None, max_mb: int) -> str | None:
    """单文件超限文案；未超限（含 size 未知）返回 None。

    抽成纯函数是为了能直接单测「按 .size 提前拒」这条路径 —— 它在端到端
    用例里与「读后复判」观察到的结果完全一样（同为 400 + 同一条文案），
    端到端根本区分不出到底是哪一层拒的。

    读前/读后**两道都要有**：
    - 读前（按 `UploadFile.size`）：省内存。`asset_batch_files` 上限 50 ×
      `asset_max_file_mb` 上限 11MB = 550MB 原始字节，不提前拒就是 550MB
      先全进内存（base64 再膨胀到 ~733MB）才轮到大小闸门说话。
    - 读后（按实际长度）：`.size` 是解析器的账，理论上可与实际字节数不符，
      而 size_bytes / 配额 / base64 三处都按**实际长度**记账 —— 取严的一边。
    """
    if size is None or size <= max_mb * 1024 * 1024:
        return None
    return f"{filename} 为 {size / 1024 / 1024:.1f}MB，超过单文件上限 {max_mb}MB"


def _url_pointer(row: Asset) -> dict:
    r"""URL 型资源的预览指针 `{"kind":"url","url":…}`。**绝不代抓。**

        ## 空地址判为**损坏数据**，不是「一个没有链接的指针」

        这条判据是被「同一份损坏数据不允许在一个端点是 200、在另一个是错误」
        逼出来的：mock 端点对 `kind="url"` 且地址为空的行走的是**受控 500**
        （`mock.py` 的三道判定），而两个预览端点原来直接把这个指针发出去
        前端拿到 `{"kind":"url","url":null}` 只会渲染一个点不动的链接，
        **没有任何信号让用户去重建这个资源**。三处里两处 200、一处报错，
        真相只有一个却有两个答案。

        ## ⚠️ 判据是「非空 **且** 解析得出 scheme+netloc」，不是只查「空」

        第一版这里**只查空**，理由写的是「url 只进 JSON 体、不进任何头，
        畸形地址的后果只是用户点不开，不是安全问题」。**那个理由是错的**，
        它漏了第二跳：前端把它变成 `ImagePreviewCard` 里的
        `<a :href="externalUrl">`，**渲染在平台自己的域名下**
        脏行 `javascript:alert(1)` 的后果是**点击即执行**，不是「点不开」。

        修法是**并入 `url_unparseable`**（而不是在前端另加一道 scheme 白名单）：
        它恰好覆盖危险的那些形态 —— `javascript:` / `data:` 走 urlsplit 得到
          scheme 有、**netloc 空**，所以都落进 `not (scheme and netloc)` 那一支；
          `//evil.com/a` 则 scheme 为空。也就是说不必新造判据，
          mock 运行时已经在用的那个出口**恰好就是**能堵住第二跳的那个。
        不照抄另外两道（`url_header_problem` / 空白补判）：那两道拦的是
          **响应头注入**与 **`Location` 畸形**，而这里既不发头也不发跳转
          照抄会把一个判据统一问题变成三个入口各自演进。
        合法存量行**不受影响**：写路径的 `_URL_RE = ^https?://\S+$` 产出的地址
          必然带 scheme 与 netloc。

        ⚠️ 这**不是新增面**：`AssetLibraryView.vue` 早就在 `:href="row.url"` 上渲染
        同一个字段，脏行只能绕过 ORM 写库进来（与 `image/svg+xml` 同一威胁模型，
        见 `asset_store` 模块 docstring 列的三类例外）。本函数只是不再假装
        「url 形态在这边没有安全含义」。

        返回的是**库里那个原样地址**（不 strip）：strip 只用来判空，指针不能被改写。
    """
    if not (row.url or "").strip() or url_unparseable(row.url):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源地址已损坏，无法预览，请重新创建该资源",
            key="errors.asset.urlCorrupt",
        )
    return {"kind": "url", "url": row.url}


def _safe_mime(raw: str | None) -> str:
    """库里的 mime 能不能安全进 Content-Type 头。不能就**降级**，不抛。

    **判定已下沉到 `asset_store.safe_asset_mime`**（本函数只做转发）：
    B3 的 mock 端点（**免认证公开**）也要把 `Asset.mime` 写进 Content-Type，
    两处判同一批字段，规则必须只有一份 —— 分叉的代价是其中一处漏掉 CRLF 判定，
    而那一处的后果是 h11 报错 = 未捕获异常 = 500 逃逸。

    入库路径上 mime 一定是 sniff_mime 的产物（永远是干净的），但那一层保证的是
    「上传时」——手工改库、迁移脚本写错、未来的导入功能都能塞进别的东西进来。
    Content-Type 是响应头，CRLF 与引号落在里面就是注入面，所以出库再卡一次。
    """
    return safe_asset_mime(raw)


def _ascii_url(url: str) -> str:
    r"""URL 必须能**原样放进 HTTP 响应头**：B3 会把它塞进 302 的 `Location`，
        而那个 mock 端点是**免认证公开**的。

        ⚠️ **判据不是「非 ASCII」，是「h11 的 field_value 正则不容的字符集」。**
        这一点是被坑出来的：修 I1 时把「非 ASCII」当成了全部风险面，于是
        `\x00` 从 `_URL_RE` 的 `[^\s]+` 与本函数的 `isascii()` **两道门一起穿过**
        （`\x00` 不是 `\s`，`\x00` 是 ASCII），一路入库，到 B3 才炸成公开端点的 500。
        只想到「非 ASCII」就会漏掉控制字符 —— 所以判据要写成与 h11 对齐的样子：

        | 字符类 | h11 的行为 | 我们为什么也拦 |
        |---|---|---|
        | 非 ASCII（CJK/emoji） | `bytesify` 的 ascii 编码 → UnicodeEncodeError | 500（公开端点） |
        | 拉丁 1（Ü/ï/é） | latin-1 静默通过，到 ascii 编码才炸 | 500 |
        | `\x00`、VT 等 `\s` | `field_value` 正则 → LocalProtocolError | 500 |
        | 其它 C0（`\x01`-`\x08`、`\x0e`-`\x1b`）、DEL | **h11 接受并原样上线** | 畸形头，**连报错都没有** |

        最后一行最阴：它不报错，所以「跑起来没 500」不构成「它安全」。
        实测 `field_value` 的正则是 `([^\\x00\\s]+(?:[ \\t]+[^\\x00\\s]+)*)?`
        只排 `\x00` 与 `\s`，`\x01`/`\x1b`/`\x7f` 一律放行。故判定按
        **C0 全集 + DEL** 拦，而不是照抄 h11 的集合：宁可多拦那些 h11 不报的，
        也不能让畸形头有机会上响应线。

        **判定本身已下沉到 `asset_store.url_header_problem`**（本函数只做
        「原因码 → 本端点的 400 文案」的映射）：B3 的 mock 端点也会把 URL 塞进
        `Location`，那里判的是同一批字段，只是文案口径不同（公开端点不能回显
        库里那行地址）。规则一份、映射两处。

        为什么**拒绝**而不是自动 percent-encode：URL 型资源的信息量就是「这个地址」，
        Location 是要给人看的（用户点开资源要能对上自己填的东西）。

        （若将来真要改成自动转义：**只转义 path / query / fragment 段**，
        scheme 与 host 必须原样保留 —— IDN 主机名要保留 `xn--` punycode 形态，
        对它做 percent-encode 会得到一个解析不了的 host。）
    """
    problem = url_header_problem(url)
    if problem == "non_ascii":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "网址不能含中文或特殊字符，请用浏览器地址栏复制已转义的完整网址"
            "（如 %E4%BD%A0%E5%A5%BD）",
            key="errors.asset.urlNonAscii",
        )
    if problem == "control":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "网址不能含控制字符或空格，请检查是否粘贴完整",
            key="errors.asset.urlControlChar",
        )
    if problem == "empty":
        # 形状正则 `_URL_RE` 已挡住空串。走到这里是「判定被改窄了」的显式信号，
        # 静默放行会把空 Location 发上响应线（h11 允许空 Location，但浏览器
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "网址不能为空",
            key="errors.asset.urlEmpty",
        )
    return url


def _truncate_label(raw: str | None, limit: int = _LABEL_CHARS) -> str:
    """点名文案里的单段标签截断。

        **截断长度由 DB 列宽决定**：path 最长 255、name 最长 100，不截的话
        10 条点名最坏 3.5KB，一条 toast 糊满屏（规格 §9 禁「整页倾倒」）。

        顺带处理 None / 空串：反查那侧已把空 name 回退成「默认响应」，这里仍
        兜一层 —— 文案里出现「/x · 」比出现一个空段更难读。
    """
    s = (raw or "").strip()
    if not s:
        return "（未命名）"
    return s if len(s) <= limit else s[:limit] + "…"


def asset_name_from(filename: str | None, explicit: str | None = None) -> str:
    """决定上传资源的缺省名：显式指定优先，否则用**归一化后**的文件名 stem。

        不能把原始 stem 直接丢给 sanitize_asset_name：`我的照片 1.png` /
        `photo (1).png` / `Ünïcode.png` 的 stem 含空格、括号或非 ASCII 字母，
        而白名单只收字母数字下划线连字符与中文 —— 中文产品里这类文件名是日常，
        直接用会让它们一律 400，而 multipart 端点没有改名入口，用户无路可绕。

        文件名对得上。

        返回值保证非空且**一定能过 sanitize_asset_name**：全部由非法字符组成时
        （`☺.png`）回退到 `file`。注意**不能**回退到 sanitize_filename 的产物
        那正是上面刚被白名单拒掉的那个含空格的串，回喂一遍必然再拒一次。
    """
    if explicit and explicit.strip():
        return explicit.strip()
    stem = Path(filename or "").stem.strip()
    if not stem:
        return "file"
    # `\\` 与 `/` 都可能出现在 multipart 的原始文件名里；控制字符已在上游被拒
    stem = stem.replace("\\", "/").split("/")[-1]
    out = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fa5-]+", "_", stem).strip("_")
    return out or "file"


async def _limits(session: AsyncSession) -> tuple[int, int, int]:
    """读三项闸门（管理员可配）。读不到就回默认，绝不因配置问题炸上传。"""
    quota = await get_int_setting(session, "asset_quota_mb", DEFAULT_QUOTA_MB)
    max_file = await get_int_setting(session, "asset_max_file_mb", DEFAULT_MAX_FILE_MB)
    batch = await get_int_setting(session, "asset_batch_files", DEFAULT_BATCH_FILES)
    return quota, max_file, batch


async def _get_or_404(session: AsyncSession, project_id: int, asset_id: int) -> Asset:
    row = (await session.execute(
        select(Asset).where(Asset.id == asset_id,
                            Asset.project_id == project_id))).scalar_one_or_none()
    if row is None:
        # 跨项目与不存在返回同一句，不区分（规格 §9）—— 区分开就是存在性探测接口
        raise AppError(
            ErrorCode.NOT_FOUND,
            "资源不存在",
            key="errors.asset.notFound",
        )
    return row


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------


def _asset_audit_snapshot(row: Asset) -> dict[str, object]:
    """快照只放识别、体积与展示方式，绝不放字节/base64/URL 原文。"""
    return {
        "name": row.name,
        "kind": row.kind,
        "mime": row.mime,
        "size": int(row.size_bytes or 0),
        "delivery": row.delivery,
    }


@router.get("/projects/{project_id}/assets", response_model=AssetList)
async def list_assets(
    project: ProjectAssetReadDep,
    session: SessionDep,
    page: int = Query(1, ge=1, le=MAX_PAGE, description="页码，从 1 开始"),
    page_size: int = Query(_PAGE_SIZE, ge=1, le=200, description="每页条数"),
    keyword: str | None = Query(None, description="按资源名模糊搜索"),
    kind: Literal["upload", "url"] | None = Query(None, description="按类型筛选；不传=全部"),
    asset_id: int | None = Query(None, ge=1, description="按资源 ID 精确匹配；不传=不限"),
):
    """列表：默认 20 条/页。缩略图不生成，字节走预览端点（规格 §3.1）。

        `page_size` 开放（此前**刻意不开放**，前端 assets.ts 的注释
        用户管理三页早就有每页条数档位，资源库没有就显得少一块。上界 200 与
        `bank.py::list_variables` 逐字相同，也与前端五个页面的 `[20, 50, 100, 200]`
        对齐。

        `page` 用 ge=1 而不是 `max(page-1, 0)`：后者让 page=0 / page=-999 静默
        返回第一页，是「答非所问」而不是报错。上界 `le=MAX_PAGE` 与下面
        `page_offset()` 的夹逼是**两道互不依赖的防线**，理由见
        `app/utils/pagination.py` 的模块 docstring（越界 offset 是 1064 语法错 →
        未捕获 → 500，而触发它只需要一个 query 参数）。

        ## 筛选为什么必须落在这一层（而不是前端过滤 rows）

        本端点是**服务端分页**：先 count 再 offset/limit。前端过滤只能筛当前
        这 20 条，`total` 仍是未筛前的数，翻页还会漏项 —— 用户搜一个存在的
        资源 ID 却看到空列表，还以为资源没了。所以 kind / asset_id 都进 where。

        ## 三个条件是 AND，不是 OR

        「搜名字里带 logo 的**本地上传**且 **id=12**」是一句话，不是三个候选集。

        ## `asset_id` 精确匹配而不是 LIKE

        用户手上是 `asset:12` 这个引用串，扒下数字粘进来就要**那一条**。
        模糊匹配（`LIKE '%1%'`）会把 id 13/31/135 全拽出来，反而更难找。

        ## `ge=1` 与 `page` 同一哲学：宁可报错也不静默忽略

        传 `asset_id=abc` 若被当成「不限」，用户会以为筛选生效了；
        传 `asset_id=0` 同理。两条都是「答非所问」，所以交给 422。

        `kind` 用 `Literal` 而非 `str`：非法值自动 422，且 OpenAPI 自文档化
        （全仓既有约定，见 `routers/project_tokens.py`、`routers/ai_providers.py`）。
    """
    where = [Asset.project_id == project.id]
    if keyword and keyword.strip():
        where.append(Asset.name.like(like_pattern(keyword), escape=LIKE_ESCAPE))
    if kind is not None:
        where.append(Asset.kind == kind)
    if asset_id is not None:
        where.append(Asset.id == asset_id)
    total = int((await session.execute(
        select(func.count()).select_from(Asset).where(*where))).scalar() or 0)
    rows = (await session.execute(
        select(Asset).options(defer(Asset.content_b64)).where(*where)
        .order_by(Asset.created_at.desc(), Asset.id.desc())
        .offset(page_offset(page, page_size)).limit(page_size)
    )).scalars().all()
    quota_mb, _, _ = await _limits(session)
    # 引用数按**当前页**的 id 批量查（一次查询，不是 per-id N+1）：
    # 传全项目 id 会把 OR 条件撑到几百个 JSON_CONTAINS，白扫一遍全表。
    counts = await ref_counts(session, project.id, [r.id for r in rows])
    return AssetList(
        items=[
            AssetListItem(
                **AssetRead.model_validate(r, from_attributes=True).model_dump(),
                ref_count=counts.get(r.id, 0),
            )
            for r in rows
        ],
        total=total,
        used_bytes=await project_quota_bytes(session, project.id),
        quota_bytes=quota_mb * 1024 * 1024,
    )


# ---------------------------------------------------------------------------
# 上传（multipart）
# ---------------------------------------------------------------------------


def _inspect_upload_sync(raw: bytes) -> tuple[str, tuple[int, int] | None, str]:
    """同步执行字节校验、MIME 嗅探、尺寸提取与 SHA256（由 to_thread 调度）。"""
    mime, dims = validate_upload_raw(raw)
    digest = hashlib.sha256(raw).hexdigest()
    return mime, dims, digest


@router.post("/projects/{project_id}/assets", status_code=201)
async def upload_assets(
    project: ProjectWriteDep,
    session: SessionDep,                       # 无默认值，必须排在有默认值之前
    user: UserDep,
    files: list[UploadFile] = File(...),
    name: str | None = Form(None),   # 显式资源名；缺省用归一化 stem
) -> list[AssetRead]:
    """批量上传。**校验顺序即纵深防御顺序，不得调换。**

    实际顺序：文件名净化 → 大小 → 类型嗅探 → 配额。净化排第一不是因为它最重要，
    而是因为它最便宜（纯正则）、且**先做才能让后面两条的报错文案带上净化后的
    文件名**（规格 §9 的 `{name} 为 11.2MB，超过单文件上限 10MB` 要的就是用户
    真正会上传的那个名字）。三步里任何一步失败都在 try 内转 AppError。
    """
    quota_mb, max_file_mb, max_files = await _limits(session)
    try:
        check_batch_size(len(files), max_files)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    # 先全部读进内存做校验，**全部通过再落库**：避免半个批次入库后失败，
    # 留下「用户没打算存的东西」。
    #
    # ⚠️ 净化与校验**全部必须在 try 内**：本模块抛的是 ValueError，而全仓只注册了
    #   AppError（app/errors.py:67），ValueError 逃出去就是未捕获异常 = 500
    #   （撞规格 §9 的 500 禁令）。
    #
    # ⚠️ 局部变量**不能叫 name**：它会遮蔽同名 Form 字段，导致显式资源名在第一轮
    #   就被净化后的文件名覆盖 —— 客户端指定的资源名被静默忽略。
    #
    # ⚠️ size 闸门**先按 f.size 判、读进内存后再按实际长度判一次**。
    # UploadFile 有解析期就知道的 .size，在 `await f.read()` 之前就能拒：
    # 不这么做的话，「单请求 50 个文件 × 11MB」= 550MB 原始字节全部读进
    # 进程内存才轮到 check_single_file_limit 说话（base64 再膨胀到 ~733MB）。
    # 读后复判不是冗余：.size 是解析器的账，理论上可与实际字节数不符，
    # 而 size_bytes / 配额 / base64 三处都按**实际长度**记账。取严的一边。
    pending: list[tuple[str, str, str, int, bytes, str, int | None, int | None]] = []
    seen_names: dict[str, str] = {}   # 归一化后的资源名 -> 第一个占用它的文件名
    for f in files:
        try:
            safe_filename = sanitize_filename(f.filename)
            # 读之前先按 .size 拒（M5）：见下方注释。size 为 None 时跳过，
            # 由读之后的实际长度兜底。
            too_big = _size_reject_message(safe_filename, f.size, max_file_mb)
            if too_big:
                raise ValueError(too_big)
            raw = await f.read()
            check_single_file_limit(safe_filename, len(raw), max_file_mb)
            mime, dims, digest = await asyncio.to_thread(_inspect_upload_sync, raw)
            asset_name = sanitize_asset_name(
                asset_name_from(f.filename, name)
            )
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
        # 批内撞名单独判：它与「跨请求的真重复」是两回事，必须给不同文案。
        # `logo.png` 与 `logo.jpg` 归一化后都是 `logo` —— 拖两个同名不同扩展名的
        # 文件进上传框是日常操作，让它整批 409「资源名已存在」既是误导（库里
        # 之前什么都没有）又是死路（multipart 端点没有改名入口）。
        if asset_name in seen_names:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"{safe_filename} 与 {seen_names[asset_name]} 归一化后得到同一个"
                f"资源名「{asset_name}」，请一次只上传其中一个，或用 name 字段指定不同名字",
                key="errors.asset.duplicateNameInUpload",
                params={"p1": str(safe_filename), "p2": str(seen_names[asset_name]), "p3": str(asset_name)},
            )
        seen_names[asset_name] = safe_filename
        pending.append(
            (asset_name, safe_filename, mime, len(raw), raw, digest, *(dims or (None, None)))
        )

    backend = await effective_backend("asset", session)
    existing_digests = await project_existing_digests(
        session, project.id, backend, [item[5] for item in pending]
    )
    seen_digests: set[str] = set()
    net_incoming = 0
    for _asset_name, _fn, _mime, size, _raw, digest, _w, _h in pending:
        if digest in existing_digests or digest in seen_digests:
            continue
        seen_digests.add(digest)
        net_incoming += size

    try:
        # ⚠️ **必须 await**：check_quota 是 async。漏掉 await 时它返回一个从未被
        # await 的协程对象，**配额闸门静默失效**（只留一条 RuntimeWarning），
        # 上传量再大都拦不住 —— 而这不是能靠测试红出来的类型错，最容易蒙混过关。
        await check_quota(session, project.id, net_incoming, quota_mb)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    dup_name = (await session.execute(
        select(Asset.name).where(
            Asset.project_id == project.id,
            Asset.name.in_(list(seen_names.keys())),
        ).limit(1)
    )).scalar_one_or_none()
    if dup_name is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            "资源名已存在，请换一个名字",
            key="errors.asset.nameTaken",
        )

    pre_existing_digests: set[str] = set()
    all_digests = {item[5] for item in pending if item[5]}
    if backend in ("local", "s3") and all_digests:
        pre_existing_digests = set(
            (await session.execute(
                select(StorageObject.sha256).where(
                    StorageObject.source == backend,
                    StorageObject.sha256.in_(all_digests),
                )
            )).scalars().all()
        )

    # 先写入 Asset 行并 flush 占住 (project_id, name) 唯一约束，再调 save_object 落盘：
    # 重名 409 直接在落盘前快速失败，避免并发同 SHA256 上传触发回滚误删他人在途文件（F-2）。
    created: list[Asset] = []
    created_physical: list[tuple[str, str | None, str | None, str]] = []

    async def _cleanup_created_physical() -> None:
        for src, skey, tkey, sha in created_physical:
            try:
                owner_exists = (await session.execute(
                    select(StorageObject.id)
                    .where(StorageObject.source == src, StorageObject.sha256 == sha)
                    .limit(1)
                    .with_for_update()
                )).scalar_one_or_none()
                if owner_exists is None:
                    await delete_object(
                        session,
                        StorageObject(
                            source=src,
                            mime="application/octet-stream",
                            size_bytes=0,
                            sha256=sha,
                            storage_key=skey,
                            thumb_key=tkey,
                        ),
                    )
            except Exception:
                pass

    try:
        for asset_name, filename, mime, size, _raw_bytes, _digest, w, h in pending:
            row = Asset(
                project_id=project.id, kind="upload", name=asset_name, mime=mime,
                filename=filename, size_bytes=size, content_b64=None,
                delivery="inline" if is_bitmap_mime(mime) else "attachment",
                width=w, height=h, created_by=user.id,
                object_id=None,
            )
            session.add(row)
            created.append(row)
        await session.flush()

        for (asset_name, filename, mime, size, raw_bytes, _digest, w, h), row in zip(pending, created):
            thumb = await asyncio.to_thread(make_thumbnail, raw_bytes, mime)
            obj = await save_object(
                session,
                data=raw_bytes,
                mime=mime,
                kind="asset",
                thumb=thumb,
                thumb_mime=mime,
                width=w,
                height=h,
                created_by=user.id,
            )
            if obj.source in ("local", "s3") and obj.sha256 not in pre_existing_digests:
                created_physical.append((obj.source, obj.storage_key, obj.thumb_key, obj.sha256))
                pre_existing_digests.add(obj.sha256)
            row.object_id = obj.id

        await session.flush()
        for row in created:
            await write_audit(
                session,
                project_id=project.id,
                user=user,
                action="create",
                resource_type="asset",
                resource_id=row.id,
                resource_name=row.name,
                snapshot_before=None,
                snapshot_after=_asset_audit_snapshot(row),
            )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        await _cleanup_created_physical()
        # 只说「资源名已存在」，不把 DB 原文（含表名/列名/索引名）倾倒给用户
        # （规格 §9 的 vendor-neutral）。`from None` 顺手掐掉 __cause__，
        # 免得 traceback 里还挂着一条带表名的 IntegrityError。
        raise AppError(
            ErrorCode.CONFLICT,
            "资源名已存在，请换一个名字",
            key="errors.asset.nameTaken",
        ) from None
    except Exception:
        await session.rollback()
        await _cleanup_created_physical()
        raise
    return [AssetRead.model_validate(r, from_attributes=True) for r in created]


@router.post("/projects/{project_id}/assets/instant", response_model=AssetInstantUploadOut)
async def instant_upload_asset(
    project: ProjectWriteDep,
    body: AssetInstantUploadIn,
    session: SessionDep,
    user: UserDep,
    response: FastAPIResponse,
) -> AssetInstantUploadOut:
    """SHA-256 预检秒传：仅复用当前用户有权限访问的 Asset 存储对象，杜绝跨项目哈希探测。"""
    quota_mb, max_file_mb, _ = await _limits(session)
    try:
        safe_filename = sanitize_filename(body.filename)
        if body.size_bytes <= 0:
            raise ValueError("上传内容为空")
        check_single_file_limit(safe_filename, body.size_bytes, max_file_mb)
        asset_name = sanitize_asset_name(
            asset_name_from(body.filename, body.name)
        )
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    digest = (body.sha256 or "").strip().lower()
    if not _SHA256_RE.match(digest):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "文件哈希格式不合法",
            key="errors.asset.invalidSha256",
        )

    backend = await effective_backend("asset", session)
    auth_filter = []
    if not user.is_admin:
        member_pids = select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id
        )
        owned_pids = select(Project.id).where(Project.owner_id == user.id)
        auth_filter.append(
            or_(
                Asset.project_id == project.id,
                Asset.project_id.in_(member_pids),
                Asset.project_id.in_(owned_pids),
            )
        )

    candidate_id = (
        await session.execute(
            select(StorageObject.id)
            .join(Asset, Asset.object_id == StorageObject.id)
            .where(
                Asset.kind == "upload",
                StorageObject.source == backend,
                StorageObject.sha256 == digest,
                StorageObject.size_bytes == body.size_bytes,
                *auth_filter,
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if candidate_id is None:
        return AssetInstantUploadOut(matched=False, asset=None)

    obj = (
        await session.execute(
            select(StorageObject)
            .where(StorageObject.id == candidate_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if (
        obj is None
        or obj.mime in SCRIPT_MIME_DENYLIST
        or not await object_bytes_present(obj, session=session)
    ):
        return AssetInstantUploadOut(matched=False, asset=None)

    already_in_project = (
        await session.execute(
            select(Asset.id)
            .where(
                Asset.project_id == project.id,
                Asset.kind == "upload",
                Asset.object_id == obj.id,
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None
    net_incoming = 0 if already_in_project else int(obj.size_bytes)
    try:
        await check_quota(session, project.id, net_incoming, quota_mb)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e

    mime = safe_asset_mime(obj.mime)
    row = Asset(
        project_id=project.id,
        kind="upload",
        name=asset_name,
        mime=mime,
        filename=safe_filename,
        size_bytes=int(obj.size_bytes),
        content_b64=None,
        delivery="inline" if is_bitmap_mime(mime) else "attachment",
        width=obj.width,
        height=obj.height,
        created_by=user.id,
        object_id=obj.id,
    )
    session.add(row)
    try:
        await session.flush()
        await write_audit(
            session,
            project_id=project.id,
            user=user,
            action="create",
            resource_type="asset",
            resource_id=row.id,
            resource_name=row.name,
            snapshot_before=None,
            snapshot_after=_asset_audit_snapshot(row),
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            "资源名已存在，请换一个名字",
            key="errors.asset.nameTaken",
        ) from None
    response.status_code = 201
    return AssetInstantUploadOut(
        matched=True,
        asset=AssetRead.model_validate(row, from_attributes=True),
    )


# ---------------------------------------------------------------------------
# URL 型（只存地址不代抓）
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/assets/url", status_code=201)
async def create_url_asset(
    project: ProjectWriteDep,
    body: AssetUrlCreate,
    session: SessionDep,
    user: UserDep,
) -> AssetRead:
    """URL 型：只存地址。scheme 只允许 http/https（拒 file/javascript/data/gopher）。

        **不代抓** ⇒ 没有 SSRF 面 ⇒ 私网/环回地址允许存（规格 §10.1-8）。也正因如此
        本端点不做任何出站探测，URL 会在 B3 被**原样**搬进 302 的 `Location` 头，
        所以凡是搬不进 HTTP 头的东西必须在这里挡掉：
        CRLF / 空白：`_URL_RE` 用 `\\Z` 而非 `$`（`$` 会在末尾换行前匹配）
        非 ASCII：见下面的 `_ascii_url`

        ⚠️ 「不代抓」不等于「无风险」：规格把 URL 型定位成「平台域名能当钓鱼跳板」，
        其风险边界**正是「只有项目成员能创建这种资源」**。所以 `created_by` 必须记
    """
    url = body.url.strip()
    if not _URL_RE.match(url):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            _URL_SHAPE_MSG,
            key="errors.asset.urlScheme",
        )
    url = _ascii_url(url)
    try:
        name = sanitize_asset_name(body.name)
    except ValueError as e:
        raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    row = Asset(
        project_id=project.id, kind="url", name=name,
        # URL 型不存字节，mime 没有嗅探依据。**固定给 octet-stream**：绝不按
        # 扩展名猜 `image/png` —— 那等于对着 URL 尾缀做类型判断，B3 的 302
        # 之后由真正的目标站决定类型，这里猜错就是错的信息。
        mime="application/octet-stream",
        # filename 列宽 255（String(255)），url 列宽 2048：截断必须发生在入库前，
        # 否则长 URL 会撞 DataError → 500（MySQL 严格模式）。
        filename=url[:255],
        size_bytes=0, url=url, delivery="inline",
        # 见 docstring：URL 型是钓鱼跳板面，创建者就是这条防线本身
        created_by=user.id,
    )
    session.add(row)
    try:
        await session.flush()
        await write_audit(
            session,
            project_id=project.id,
            user=user,
            action="create",
            resource_type="asset",
            resource_id=row.id,
            resource_name=row.name,
            snapshot_before=None,
            snapshot_after=_asset_audit_snapshot(row),
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            "资源名已存在，请换一个名字",
            key="errors.asset.nameTaken",
        ) from None
    return AssetRead.model_validate(row, from_attributes=True)


# ---------------------------------------------------------------------------
# 改名 / 改展示方式 / 改网址（规格 §7、决策 D16）
#
# 三者都是「改属性」：不丢字节、不换类型，所以共用一个幂等 PUT。
# 「换类型」不在这里 —— 见下方 convert-to-url 的 docstring。
# ---------------------------------------------------------------------------


@router.put("/projects/{project_id}/assets/{asset_id}")
async def update_asset(
    project: ProjectWriteDep,
    asset_id: int,
    body: AssetUpdate,
    session: SessionDep,
    user: UserDep,
) -> AssetRead:
    row = await _get_or_404(session, project.id, asset_id)
    before = _asset_audit_snapshot(row)
    before_url = row.url
    if body.name is not None:
        try:
            row.name = sanitize_asset_name(body.name)
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
    if body.delivery is not None:
        if body.delivery not in _DELIVERIES:
            # 不给 pydantic 枚举的理由：枚举吐的是英文 "Input should be
            # 'inline' or 'attachment'"，违反规格 §9 的 vendor-neutral
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "展示方式只能是「直接显示」或「下载」",
                key="errors.asset.badDisplayMode",
            )
        # mime 配对守卫：**非位图不允许 inline**。否则非位图可以从「强制下载」
        # 退化成 inline，而 mock 端点是免认证公开的；且嗅探只读前 256 字节，
        # 脚本类可能已被判成 text/plain。留个口子就等于把防线开在响应侧。
        #
        # URL 型豁免：它不存字节，`/raw` 只回一个 JSON 指针，delivery 在
        # 「服务端回字节」的路径上根本没人读 —— 守卫的前提对它不成立，
        # 硬拦只会让用户在资源库页改不动一个纯外链资源的开关。
        #
        # **不变式（与 mock 端点同一条）：不允许「看不懂的 kind 参与语义决策」。**
        # 这里问的是「**谁豁免**」—— 只有 url 型豁免（上面已说明理由），答不上
        # 来的 kind 不豁免 → 谓词落在否定的右侧（`!= "url"`）。
        # mock 端点问的是「**这是**谁」，答不上来就不发 → 白名单（`== "upload"`）。
        # 两侧的枚举位置**由问题形态导出，不是风格**；两处都对，改任何一处都要
        # 重新推导而不是照抄另一处 —— 照抄会让这处真的 fail-open。
        if (body.delivery == "inline"
                and row.kind != "url"
                and not is_bitmap_mime(_safe_mime(row.mime))):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"非图片资源（{row.mime}）只能用下载方式展示",
                key="errors.asset.nonImageDownloadOnly",
                params={"p1": str(row.mime)},
            )
        row.delivery = body.delivery
    if body.url is not None:
        # ⚠️ 判据/文案/截断**逐字复用**模块顶部的 `_URL_RE` / `_URL_SHAPE_MSG`
        # 与 `_ascii_url`：同一个地址在「创建」「转链接」「改地址」三条路上必须
        # 给出同一句结论，三处各判一遍必然分叉（分叉的后果是「新建时能填的地址，
        # 改不了」）。
        #
        # ## 第一条闸门：只有 url 型能改网址（**不变式：不许看不懂的 kind 参与决策**）
        #
        # 这里问的是「**这是** url 吗」→ 白名单式 `== "url"`（与 `convert_asset_to_url`
        # 的 `!= "upload"` 问法相反，见那处的注释：两处的枚举位置**由问题形态导出**，
        # 不是风格）。写成 `kind != "upload"` 就 fail-open：第三种（脏）kind 会被
        # 当成可改网址的资源，而它连「地址」这个概念都不成立。
        #
        # 为什么不把「改网址」也做成 upload → url 的入口：那是**换类型 + 丢字节**，
        # D16 已经论证过它必须走独立端点（`convert-to-url`）。这里只回答
        # 「已经是指向外部的资源，把指针挪到另一个外部地址」—— 不丢任何东西。
        if row.kind != "url":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "只有外部链接类型的资源可以修改网址"
                "（上传的资源请先转为链接类型）",
                key="errors.asset.urlEditNeedsUrlKind",
            )
        url = body.url.strip()
        # 第二条闸门：长度对齐 DB 列宽 String(2048)。**必须在入库前判**，
        # 否则 MySQL 严格模式下是 DataError → 500（用户改个地址看到服务器错误）。
        # 与 `AssetUrlCreate` 的 pydantic 约束是同一个上限，但**刻意不在同一层**：
        # 见 `schemas/asset.py::AssetUpdate` 「为什么不与 AssetUrlCreate 分道扬镳」。
        if len(url) > 2048:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "网址过长，请粘贴一个不超过 2048 个字符的完整网址",
                key="errors.asset.urlTooLong",
            )
        # 第三条闸门：scheme + 空白/CRLF。URL 会被 B3 **原样**搬进 302 的
        # Location（那个端点免认证公开），所以搬不进头的东西必须在这里挡掉。
        if not _URL_RE.match(url):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                _URL_SHAPE_MSG,
                key="errors.asset.urlScheme",
            )
        url = _ascii_url(url)
        row.url = url
        # filename 跟着地址一起更新（截断到 255 = 该列列宽）：url 型的 filename
        # 在创建与转换两条路上都等于 `url[:255]`，PUT 若只改 url 不改它，这一行
        # 就成了三条写路径里唯一形状不一致的那种，而列表页展示的文件名会与
        # 实际地址对不上。
        row.filename = url[:255]
    after = _asset_audit_snapshot(row)
    # URL 原文不入（隐私口径见 _asset_audit_snapshot），但「改过网址」
    # 必须可否则只改 url、或只改 delivery 的更新会被快照比较漏掉。
    url_changed = row.url != before_url
    if after != before or url_changed:
        snapshot_before = before
        if url_changed:
            snapshot_before = {**before, "url_changed": False}
            after = {**after, "url_changed": True}
        await write_audit(
            session,
            project_id=project.id,
            user=user,
            action="update",
            resource_type="asset",
            resource_id=row.id,
            resource_name=row.name,
            snapshot_before=snapshot_before,
            snapshot_after=after,
        )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError(
            ErrorCode.CONFLICT,
            "资源名已存在，请换一个名字",
            key="errors.asset.nameTaken",
        ) from None
    return AssetRead.model_validate(row, from_attributes=True)


# ---------------------------------------------------------------------------
# 本地 → URL 转换（规格 §7、决策 D16）
# ---------------------------------------------------------------------------


@router.post("/projects/{project_id}/assets/{asset_id}/convert-to-url")
async def convert_asset_to_url(
    project: ProjectWriteDep,
    asset_id: int,
    body: AssetConvertToUrl,
    session: SessionDep,
    user: UserDep,
) -> AssetRead:
    """把已上传的资源转成外部链接。**不可逆**：`content_b64` 被真的清空。

    ## 为什么是独立端点，而不是 PUT 的第三个字段（D16）

    PUT 的语义是「改属性」，客户端**可以安全重试**。转换是「换类型 + 丢字节」：
    同一个 body 里既改名字又转类型时，丢没丢字节说不清，而「改个名字」是
    本文件里最无害的路径 —— 不该让它也带上丢数据的可能。换动作就该换端点，
    且方法从幂等的 PUT 变成 POST。

    ⚠️ **刻意没有 `confirm: true` 字段**：一个所有调用方都会无脑填 `true` 的
    布尔不是确认，只是把一次调用变两次，并多造一个「忘了填 → 400」的失败模式。
    确认在该做的地方做（UI 弹窗）；服务端这边的显式性由「独立 URL + POST」提供。
    详见 `schemas/asset.py::AssetConvertToUrl` 的 docstring。

    ## 只做「本地 → URL」这一个方向 ——「URL → 本地」被**砍掉**（D16）

    那半个方向必须由**服务端代抓**外部地址才能拿到字节，而规格 §6/D9 把
    「绝不代抓」定为**不变式**，理由是一条安全边界：

        mock 端点是**免认证公开**的（`/mock/{code}/**` 无需任何 token）。
        一旦平台提供「把任意外部 URL 抓成字节」的原语，**任何匿名请求者
        都能让本平台替他访问内网 / 元数据服务 / 带 token 的内部系统** ——
        那就是**开放代理**。

    所以本端点**零出站调用**：整个模块没有任何 httpx/fetch
    （`tests/test_assets_api.py::test_router_module_never_imports_a_fetch_primitive`
    守着这条）。也因此**私网/环回地址允许存** —— 没有 SSRF 面就没有理由拦。
    「URL → 本地」需要一次显式的「允许代抓」授权与 SSRF 闸门，那是**改规格**，
    不是本端点该顺手带的东西；本仓**不留任何「未来可以」的钩子**。

    ## 为什么转换后 mock 端点**仍然可用**（这是「不加引用闸门」的根据）

    `response_body` 里写的是 `asset:<id>`，与资源自身的 kind **无关**，
    而 mock 端点的分派读的是**当前那一行**的 kind：转成 url 型后它走
    302 分支、`Location` 原样。也就是「原来出图的接口变成跳外链」，
    **不是坏图、不是 500**。删除之所以要闸门，是因为删掉之后引用会悬空
    （运行时 404/500）；转换没有悬空，所以再加一道闸门只会挡住一个
    用户有权做的、且后果可见可逆（重新上传即可）的操作。

    ## 逐字段：哪些必须动、哪些必须不动

    | 字段 | 本地 → URL 后 | 为什么 |
    |---|---|---|
    | `kind` | `"url"` | 运行时分派就靠它 |
    | `url` | 新地址（已过两道闸门） | 302 的 `Location` 原样取它 |
    | `content_b64` | **NULL** | 不代抓 ⇒ 没有字节可存。留着它等于既占 MEDIUMTEXT 又让「丢字节」这件事名不副实 |
    | `size_bytes` | `0` | 不代抓 ⇒ 大小未知且不该猜（与 `create_url_asset` 同口径）|
    | `width` / `height` | `NULL` | 尺寸是对**字节**的描述；字节没了，尺寸是谎报 |
    | `mime` | `application/octet-stream` | 同上：mime 是对**字节**的描述。留着 `image/png` 等于**断言**那个外链的站会返回 PNG —— 而我们拒绝去问它。与 `create_url_asset` 收敛成同一形态，两条建 URL 型的路产出同样的行 |
    | `name` / `delivery` / `created_by` / `asset_refs` | **不动** | 见下方「三样刻意不动」 |

    ### 三样刻意不动（以及为什么）

    - **`name`**：转换不是改名。改了会让「我转个类型，怎么资源名也变了」。
    - **`delivery`**：它是**用户设的展示偏好**，不是从类型推出来的。对 url 型
      它本来就不参与任何判断（`update_asset` 的内联守卫显式豁免 url 型；
      mock 的 url 分支与 `/raw` 都不读它），所以保留它只是保留用户的偏好，
      重置它才是在一个与展示无关的动作里悄悄改设置。
    - **`created_by`**：保留**原上传者**。⚠️ 这里有一个已知缺口：转换之后
      「谁把这个 URL 设上去的」在库里查不到（`created_by` 仍指原上传者）。
      补它要加一列 ⇒ 迁移 + 三处 DDL 同步，超出本轮范围（见报告「遗留缺口」）。
      不覆盖 `created_by` 是因为那会**销毁**「谁上传的」这条线索，
      而销毁一条已有线索换一条半线索是净亏。

    ### `asset_refs` 为什么不动（确认过，不是「顺手没碰」）

    `api_examples.asset_refs` 是从 `response_body` 派生的列，由
    `models/example.py` 末尾注册的 `set` 事件维护。转换**不写
    `response_body`**，事件不触发，派生列就必然保持原值 —— 它与
    `Asset` 自身任何字段都无关。所以引用关系、引用数、删除保护在转换后
    **全部照旧**（引用它的响应仍然引用着它，只是运行时从「发字节」
    变成「302」）。

    ⚠️ **配额确实会退回**：`project_quota_bytes` 聚合条件是
    `project_id + kind == "upload"`。转换后本行 `kind` 变成 `"url"` **且**
    `size_bytes=0` —— 两个条件**各自都足以**让它不计入（任缺其一结论不变：
    只改 kind 也退、只清 size_bytes 也退）。
    ⚠️ 所以别把「两个条件同时成立」写成「互为保险」：配额回落**证明不了**
    任何一个字段被正确重置了。`size_bytes=0` 的理由是独立的 —— 它是
    `AssetRead` 对外的一个数字，21 配 0 字节是谎报（见上方逐字段表）。
    两个字段各自被谁守着见 `tests/test_assets_api.py`：
    `test_convert_local_to_url_clears_bytes_and_metadata`（逐字段）
    与 `test_convert_frees_quota_bytes`（只断可观察的回落）。
    """

    row = await _get_or_404(session, project.id, asset_id)
    before = _asset_audit_snapshot(row)

    # 已是 url 型 → 明确 400 而不是静默 no-op：
    # 静默成功会让用户以为「转换生效了」，而实际什么都没发生
    # （这条与「第三种 kind」分开判，因为两者的用户处境不同：
    #  一个是「重复操作」，一个是「数据坏了」）。
    if row.kind == "url":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该资源已经是链接类型，无需转换",
            key="errors.asset.alreadyLink",
        )

    # 不变式：**不允许「看不懂的 kind 参与语义决策」**。这里问的是
    # 「**这是** upload 吗」→ 白名单式 `== "upload"`（与 mock.py 分派处
    # 同问法、同枚举位置）。写成 `!= "url"` 就 fail-open：第三种 kind
    # 会被当成可转换的资源，而它根本没有「已上传的字节」可丢。
    if row.kind != "upload":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该资源类型无法转换，请重新上传后再试",
            key="errors.asset.unconvertible",
        )

    # 与 `create_url_asset` **逐字复用**同一套 URL 校验，不另写一份：
    # 同一批输入在两个端点给出同一句文案，是可预期的；两处各判一遍必然分叉。
    url = body.url.strip()
    if not _URL_RE.match(url):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            _URL_SHAPE_MSG,
            key="errors.asset.urlScheme",
        )
    url = _ascii_url(url)

    row.kind = "url"
    row.url = url
    # 截断必须发生在入库前：url 列宽 2048、filename 列宽 255，
    # 不截会撞 DataError → 500（MySQL 严格模式）。与 create_url_asset 同理。
    row.filename = url[:255]
    # 0047：转成外链会清空 content_b64，而接口请求操作的 binary / form-data
    # 文件字段要的就是这些字节。不拦的后果是那个操作在运行期静默发一个空 body。
    op_hits = await referencing_operations(session, project.id, asset_id)
    if op_hits:
        listed = "、".join(_truncate_label(h["name"]) for h in op_hits[:_NAME_LIMIT])
        if len(op_hits) > _NAME_LIMIT:
            listed += f" 等 {len(op_hits)} 处"
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"该资源正被接口请求操作用作请求体：{listed}。"
            f"转成外部链接后会清空文件内容、请求体跟着变空，请先改掉这些操作。",
            key="errors.asset.inUseByRequestBodyConvert",
            params={"p1": str(listed)},
        )
    row.content_b64 = None
    # 新格式行的字节在对象行——转 URL 同样必须切断关联。
    # 只置空 object_id、不删存储行（R2-2：业务删除不碰存储行；该对象行
    # 变孤儿，归 GC）。
    row.object_id = None
    row.size_bytes = 0
    row.width = None
    row.height = None
    # mime 与宽高同类：都是对**字节**的描述，而字节已经没了。留着
    # `image/png` 是在替那个外链的站断言它会返回 PNG —— 我们拒绝去问它
    # （不代抓），所以那是谎报。清成 octet-stream 与 `create_url_asset`
    # 收敛成同一形态，让两条建 URL 型的路产出**同样的一行**。
    row.mime = "application/octet-stream"
    # 刻意**不**重置 delivery / name / created_by —— 见 docstring
    # 「三样刻意不动」。PUT 才是它们的正路。
    await write_audit(
        session,
        project_id=project.id,
        user=user,
        action="update",
        resource_type="asset",
        resource_id=row.id,
        resource_name=row.name,
        snapshot_before=before,
        snapshot_after=_asset_audit_snapshot(row),
    )
    await session.commit()
    return AssetRead.model_validate(row, from_attributes=True)


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------


@router.delete("/projects/{project_id}/assets/{asset_id}", status_code=204)
async def delete_asset(
    project: ProjectWriteDep,
    asset_id: int,
    session: SessionDep,
    user: UserDep,
):
    """被响应引用时 → 400 且逐个点名（规格 §2-D10/D12、§9）。

    **口径（重要，别按「硬保证」去宣传）**：一致性由**写路径**维护 ——
    每次给 `response_body` 赋值都会重推 `asset_refs`（见
    `services/asset_refs.py`），迁移 0042 的 backfill 保证存量行一开始
    就一致。所以对本仓代码写出来的数据，删除判定是完整的。但它**不是**
    无条件保证：绕过 ORM 的写库（core bulk UPDATE / `bulk_update_mappings` /
    裸 SQL `text()`）不触发事件，会让派生列失准。用
    `services.asset_refs.find_unreconciled_examples()` 自检。

    放行的后果不是「多一个孤儿资源」，而是那个模板的运行时响应直接坏掉，
    而用户从「删了个资源」到「某个接口返回坏图」之间没有任何线索可循。
    这也是为什么上面那几条绕过路径值得查而不是放着。

    判定读 `api_examples.asset_refs` 这个派生列（小 JSON 列 +
    JSON_CONTAINS），**不扫 response_body**：后者是 MEDIUMTEXT，每行可达
    16MB，几百行就是 GB 级扫描。

    点名到「接口路径 · 响应名」粒度（截断到 60 字符，见 `_truncate_label`），
    用户照着就能找到要改的地方。别的项目的模板即使引用了这个 id 也不拦
    （资源是项目级的），且绝不在文案里出现别的项目的路径/名字 —— 那等于
    开了跨项目存在性探测口。
    """
    row = await _get_or_404(session, project.id, asset_id)
    # 操作引用判定**排在响应引用之前**，两个理由：
    # ① 它更便宜（一次按 project_id 的查询 + Python 判嵌套），且不依赖 MySQL 专有的
    #    json_contains —— 两条判定路径彼此独立，谁也不该被谁拖住。排在前面至少让
    #    「被操作引用」这一种在 json_contains 出任何岔子时仍能被拦下、也被测到。
    # ② 它的文案更能指路：「去数据银行改这几个操作」比「改响应里的 asset:」具体。
    # 代价：一个资源同时被两类引用时，用户先看到操作那条，改完才会看到响应那条。
    op_hits = await referencing_operations(session, project.id, asset_id)
    if op_hits:
        listed = "、".join(_truncate_label(h["name"]) for h in op_hits[:_NAME_LIMIT])
        if len(op_hits) > _NAME_LIMIT:
            listed += f" 等 {len(op_hits)} 处"
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"该资源正被接口请求操作用作请求体：{listed}。"
            f"请先到数据银行把这些操作的正文改成别的格式或别的资源，再删本资源。",
            key="errors.asset.inUseByRequestBody",
            params={"p1": str(listed)},
        )
    hits = await referencing_examples(session, project.id, asset_id)
    if hits:
        listed = "、".join(
            f"{_truncate_label(h['api_path'])} · {_truncate_label(h['name'])}"
            for h in hits[:_NAME_LIMIT]
        )
        if len(hits) > _NAME_LIMIT:
            listed += f" 等 {len(hits)} 处"
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"该资源正被响应引用：{listed}。"
            f"请先改掉这些响应里的 asset:{asset_id}，或改成别的文本，再删本资源。",
            key="errors.asset.inUseByResponses",
            params={"p1": str(listed), "p2": str(asset_id)},
        )
    snapshot = _asset_audit_snapshot(row)
    await write_audit(
        session,
        project_id=project.id,
        user=user,
        action="delete",
        resource_type="asset",
        resource_id=row.id,
        resource_name=row.name,
        snapshot_before=snapshot,
        snapshot_after=None,
    )
    await session.delete(row)
    await session.commit()


class AssetBatchDeleteIn(BaseModel):
    """批量删除资源。逐条判定、逐条回报，不做整批原子。"""

    ids: list[int] = Field(..., min_length=1, max_length=200)


class BatchDeleteFailure(BaseModel):
    id: int
    reason: str


class BatchDeleteOut(BaseModel):
    deleted: list[int]
    failed: list[BatchDeleteFailure]


@router.post("/projects/{project_id}/assets/batch-delete", response_model=BatchDeleteOut)
async def batch_delete_assets(
    project: ProjectWriteDep,
    payload: AssetBatchDeleteIn,
    session: SessionDep,
    user: UserDep,
):
    """批量删除资源：逐条跑与单删**完全相同**的引用判定，逐条回报。

    **为什么不做成整批原子**：删除的拦截条件是逐条的（某个资源被引用就删不掉，
    别的资源照样能删）。做成原子只有两种下场 —— ① 一个被引用就整批回滚，
    用户选中 20 条只为一个删不掉而全部失败；② 忽略判定硬删，那正是单删
    拚命要拦的事（模板运行时直接坏掉，且从「删了资源」到「接口返回坏图」
    之间没有任何线索）。所以这里逐条提交、逐条记账，`failed` 里点名失败原因。

    上限 200：与前端一页最大 page_size 对齐，够用又不至于把请求体撑大。
    """
    deleted: list[int] = []
    failed: list[BatchDeleteFailure] = []

    for asset_id in payload.ids:
        # ⚠️ `_get_or_404` 是**抛 AppError** 而不是返回 None（跨项目与不存在
        #    返回同一句，不区分 —— 区分开就是存在性探测接口）。所以这里必须
        #    try 住；写成 `if row is None` 是死代码，永远进不去。
        try:
            row = await _get_or_404(session, project.id, asset_id)
        except AppError:
            failed.append(BatchDeleteFailure(id=asset_id, reason="资源不存在"))
            continue
        # 同单删：操作引用判定在前（便宜、不依赖 MySQL 专有的 json_contains）
        op_hits = await referencing_operations(session, project.id, asset_id)
        if op_hits:
            listed = "、".join(
                _truncate_label(h["name"]) for h in op_hits[:_NAME_LIMIT])
            if len(op_hits) > _NAME_LIMIT:
                listed += f" 等 {len(op_hits)} 处"
            failed.append(
                BatchDeleteFailure(
                    id=asset_id,
                    reason=f"正被接口请求操作用作请求体：{listed}。请先到数据银行"
                    f"把这些操作的正文改成别的格式或别的资源。",
                )
            )
            continue
        hits = await referencing_examples(session, project.id, asset_id)
        if hits:
            listed = "、".join(
                f"{_truncate_label(h['api_path'])} · {_truncate_label(h['name'])}"
                for h in hits[:_NAME_LIMIT]
            )
            if len(hits) > _NAME_LIMIT:
                listed += f" 等 {len(hits)} 处"
            failed.append(
                BatchDeleteFailure(
                    id=asset_id,
                    reason=f"正被响应引用：{listed}。请先改掉这些响应里的 "
                    f"asset:{asset_id}，或改成别的文本。",
                )
            )
            continue
        snapshot = _asset_audit_snapshot(row)
        await write_audit(
            session,
            project_id=project.id,
            user=user,
            action="delete",
            resource_type="asset",
            resource_id=row.id,
            resource_name=row.name,
            snapshot_before=snapshot,
            snapshot_after=None,
        )
        await session.delete(row)
        await session.commit()
        deleted.append(asset_id)

    return BatchDeleteOut(deleted=deleted, failed=failed)


# ---------------------------------------------------------------------------
# 预览 / 下载
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/assets/{asset_id}/raw")
async def raw_asset(
    project: ProjectAssetReadDep,
    asset_id: int,
    session: SessionDep,
):
    """资源预览：图片/文件字节。仅真实项目成员（含 viewer）可读。"""
    row = await _get_or_404(session, project.id, asset_id)
    if row.kind == "url":
        # 不代抓：只回一个 JSON 指针告诉前端「这是外链」，不碰那个 URL。
        # 空地址在 _url_pointer 里判为损坏数据（与 mock 端点一致，见其 docstring）
        return _url_pointer(row)
    # ⚠️ **同一份损坏数据不允许在一个端点是 200、在另一个是错误。**
    # 第三种 kind（既不是 url 也不是 upload）原来落进下面的字节分支，而
    # `content_b64` 是 NULL 时 `decode_asset("")` 给 `b""` → 资源库 UI 拿到
    # **200 + 0 字节附件**，只能显示一个坏预览，**没有任何信号让用户重传**；
    # 同一行在 mock 端点却是「受控 500 +『资源数据已损坏…』」。
    # 这里复用下面那个 `except ValueError → AppError` 脚手架（同一份坏数据
    # 同一类 400），**不是**为了与 mock.py 对称。
    if row.kind != "upload":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源数据已损坏，无法预览，请重新上传",
            key="errors.asset.dataCorrupt",
        )
    # ⚠️ **decode_asset 的 ValueError 必须接住**。库里的 content_b64 只有两个来源：
    # 本模块上传时 encode_asset 的产物（必然合法），以及手工改库的脏数据。脏数据
    # 一旦走到这里，ValueError 逃出去就是未捕获异常 = 500，撞规格 §9 的 500 禁令。
    # 回 400 而不是 500：字节取不出来是**这行数据坏了**，不是服务炸了。
    try:
        data = await _read_asset_bytes(session, row)
    except AppError as e:
        if e.key == "errors.asset.dataCorrupt":
            raise
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源内容已损坏，无法预览，请重新上传",
            key="errors.asset.contentCorrupt",
        ) from e
    # mime / filename 同样来自库，可能是被手工改坏的脏值。两者都要直接进响应头，
    # 所以出库再净化一次（第二道防线，第一道是入库时的嗅探 + sanitize_filename）。
    #
    # 这里先调一次 content_disposition 只为「让它抛」：filename 含控制字符时它抛
    # ValueError，而全仓只注册 AppError —— 不接住就是 500。即便本行最终走 inline
    # 分支不发这个头，也照样先验一遍：filename 是脏的就该在预览处说清，
    # 而不是让下一次有人改成交付 attachment 时才炸成 500。
    try:
        mime = _safe_mime(row.mime)
        content_disposition(row.filename, "attachment")
    except ValueError as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源元数据已损坏，无法预览，请重新上传",
            key="errors.asset.metaCorrupt",
        ) from e
    headers = {
        "Content-Type": mime,
        "X-Content-Type-Options": "nosniff",
    }
    # ⚠️ 安全不变量，别删：`not is_bitmap_mime(mime)` 这一半承载 XSS 防线。
    # 两层理由，缺一层都不够：
    # 1) 嗅探只读文件前 256 字节，所以「大量空白填充 + <script>」会被判成
    #    text/plain 而不进脚本类 denylist（已接受的边界）。正因如此，**任何
    #    非位图资源都必须强制 attachment**：即便 mime 判错，浏览器也只会下载
    #    而不会执行。
    # 2) 判据是**白名单**（`asset_sniff.IMAGE_MIME_WHITELIST`）而不是
    #    `mime.startswith("image/")`。前缀判定会把 `image/svg+xml` 划进
    #    「可内联渲染」那一侧，而 nosniff 只禁止「纠正 CT」、**不禁止**浏览器
    #    按 CT 去执行 SVG 里的 `<script>` —— 落在平台域名上就是存储型 XSS。
    #    合法存量行两种写法**完全等价**（mime 只能来自 sniff_mime，其 image/*
    #    产出要么在白名单里、要么 svg 被 denylist 拒收），变的只是脏行的下场。
    # 删掉 `or not ...` 不会让任何测试变红 —— 补测试或先想清楚再动。
    #
    # 判的是**净化后的** mime 而不是 row.mime：两者不一致时（脏值被降级成
    # octet-stream），响应头里的 CT 与这个判定必须是同一个来源，否则会出现
    # 「CT 说 image/png、判定说不是位图」或反过来的错配。
    #
    # delivery 传**字面量 "attachment"**，不透传 row.delivery：本端点要求成员权限，
    # 而 B3 的 mock 端点是**免认证公开**的。让这个唯一出口的入参在这里恒为最保守值，
    # 公开端点那边只需要复用同一个函数、抄不错。
    if row.delivery == "attachment" or not is_bitmap_mime(mime):
        headers["Content-Disposition"] = content_disposition(row.filename, "attachment")
    return FastAPIResponse(content=data, headers=headers)


# ---------------------------------------------------------------------------
# 响应模板预览（规格 §7）—— 编辑器与调用日志共用这一条
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/examples/{example_id}/image")
async def example_image(
    project: ProjectDep,
    example_id: int,
    session: SessionDep,
):
    """从 example **当前**的 response_body 现取现解码。三个消费方：编辑器预览卡、
        资源选择器插入后的即时核对、调用日志的「查看图片」。

        访客可读：字节与匿名 mock 同源，管理面收紧不改变内容可见性。

        内联 base64 的「图片」格式已下线，本端点现在只处理
        `asset:<id>` 一种格式，`parse_image_body` 那条分支随之删除（原来在这里
        先解 base64、再按 `fmt` 分派）。曾经只有「图片」格式的端点会与资源格式
        完全失灵 —— 那正是它必须解 `asset:<id>` 的原因，如今该格式本身没了。

        ## 为什么日志侧只有 example_id 也够用

        调用日志里存的不是响应正文，而是 `CT · 字节数 · sha256 前 8 位`（不存全文，
        否则免认证端点会把日志表灌爆）。日志详情手上只有 example_id —— **没有
        body 可解**，所以字节要从**当前**这一行现取。这也是本端点存在的全部理由。

        ## ⚠️ 三条口径都不是本文件定的，改这里之前先读被判据的那一份

        | 判据 | 唯一真源 |
        |---|---|
        | body 解析（`asset:<id>`） | `services/asset_response` |
        | 附件头（头名见下方代码） | `services/asset_store.content_disposition()` |
        | 位图白名单（非前缀判定） | `services/asset_store.is_bitmap_mime` |
        | 库里的 mime 能否进响应头 | `services/asset_store.safe_asset_mime` |

        （表格里刻意不写那个头名：`tests/test_assets_api.py` 的
        `test_router_never_builds_content_disposition_by_hand` 把「提到头名的行
        必须同时出现唯一出口」当守卫，它跳过 `#` 注释行但**不跳过 docstring 行**
        在表格里点名头名会被判成手写头。写「头名见下方代码」不是绕过守卫，
        守卫要拦的是**赋值语句**，不是散文。）

        规格 §6 明令「运行时与预览端点共用同一份解析」。本文件是**第三个**消费方
        （第一个是 `mock.py` 的运行时，第二个是 `/raw`），**不许**在这里写第四份
        解析：分叉的代价是「同一个 body 在一个端点 200、在另一个报错」。

        ## ⚠️ 同一份损坏数据不允许在一个端点是 200、在另一个是错误

        **五类**脏数据在本端点必须是 400，与 `/raw` 逐条对齐：第三种 kind、坏 base64、
        脏 mime、脏 filename、**空地址的 url 型资源**。前端预览卡把 400 的文案原样
        显示给用户（那是让他重传资源的唯一线索），而 200 + 坏预览只会让人以为图裂了。
        五类里最后一类是本任务补上的（见 `_url_pointer` 的 docstring）：此前 `/raw`
        与本端点都把 `{"kind":"url","url":null}` 当正常指针发出去，而 mock 端点对
        同一行是受控 500 —— 三处里两处 200、一处报错。

        ## 不渲染模板（与运行时的一处**已知**差异，别当成 bug 修掉）

        运行时下发的是 `body_out`（渲染 `${…}` 之后），本端点读的是**库里那一行**。
        资源格式本身不做模板渲染，所以两边今天恰好一致；但这条契约仍在：若将来
        允许插值引用（`asset:${…}`），本端点会因「整串解析」拒掉，运行时却能出图。
        这是「预览读的是已保存版本」这条契约的推论：编辑器那张卡本来就是给「保存后
        看一眼」用的，未保存的草稿由 UI 置灰。强行渲染会让本端点多一份模板引擎的
        依赖，而它的唯一用途（核对一张图）不需要那个能力。
    """
    # ⚠️ 单条 join 查询，而不是「先查 example 再查 api」：后者要把
    # 「example 不存在」与「example 存在但 api 指向别的项目」写成两条
    # 分支，而它们必须返回**同一句 404** —— 分开写迟早漏一处，那一处就是
    # 一个跨项目存在性探测口。join + where 把两种情况在 SQL 里就合成一种。
    row = (await session.execute(
        select(ApiExample, Api)
        .join(Api, Api.id == ApiExample.api_id)
        .where(ApiExample.id == example_id, Api.project_id == project.id)
    )).first()
    if row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "响应不存在",
            key="errors.asset.responseNotFound",
        )
    ex = row[0]

    fmt = (ex.response_format or "").lower()
    if fmt == "asset":
        try:
            ref = parse_redirect_body(ex.response_body)
        except ValueError as e:
            raise app_error_from_value_error(e, ErrorCode.BAD_REQUEST) from e
        asset = (await session.execute(
            select(Asset).where(Asset.id == ref.asset_id,
                                Asset.project_id == project.id)
        )).scalar_one_or_none()
        # 跨项目与「不存在」返回**同一句**，不区分（与 mock.py 逐字一致）
        #
        # ⚠️ `ref.asset_id` 插进文案是有界的：上面那行 `parse_redirect_body`
        # 走 `parse_asset_ref`，它的正则把数字串限死在 10 位（`Asset.id` 是 INT）
        # （`asset_refs._STRICT_RE` 旁有为什么是 19 的推导）。限长之前，
        # 超长串在 `int()` 处抛的 `ValueError` 与「不是引用」的 ValueError
        # 同型，会被上面那个 `except ValueError` 接住、把 CPython 原文回显
        # 给用户。限长之后 `ref.asset_id` 至多 10 位。
        if asset is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                f"引用的资源 #{ref.asset_id} 不存在或已被删除",
                key="errors.asset.refMissing",
                params={"p1": str(ref.asset_id)},
            )
        if asset.kind == "url":
            # ⚠️ **只回一个 JSON 指针，绝不代抓**：服务端永不请求那个 URL。
            # 有 fetch 就是 SSRF 原语（哪怕出网前校验过 scheme 也一样）。
            # 形态与 `/raw` **调用同一个函数**（`_url_pointer`）—— 前端因此
            # 只需要一套「字节 or 外链」的判读逻辑（`utils/assetLibrary.ts`
            # 的 readExampleImagePayload），后端也只有一处「空地址算不算坏」的判据。
            return _url_pointer(asset)
        # ⚠️ 不变式：**不允许「看不懂的 kind 参与语义决策」**（枚举位置由问题形态
        # 导出，不是风格）：这里问「**这是**谁」，答不上来就不发字节 → 白名单式
        # `!= "upload"` 的反面。`/raw` 问「**谁豁免**」才写成 `!= "url"`。
        # 照抄另一处会让这里真的 fail-open：第三种 kind 会掉进字节分支，
        # 而 content_b64 为 NULL 时 `decode_asset("")` 给 **200 + 0 字节**，
        # 前端预览卡拿到的是一张坏图、没有任何信号让用户重传。
        if asset.kind != "upload":
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "资源数据已损坏，无法预览，请重新上传",
                key="errors.asset.dataCorrupt",
            )
        try:
            data = await _read_asset_bytes(session, asset)
        except AppError as e:
            if e.key == "errors.asset.dataCorrupt":
                raise
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "资源内容已损坏，无法预览，请重新上传",
                key="errors.asset.contentCorrupt",
            ) from e
        # mime / filename 同样来自库、同样要直接进响应头，出库再净化一次。
        # 先调一次 content_disposition 只为「让它抛」：filename 含控制字符时
        # 它抛 ValueError，不接住就是 500 逃逸；即便本行最终走 inline 分支
        # 不发这个头，也照样先验一遍（与 `/raw` 同理由）。
        try:
            mime = _safe_mime(asset.mime)
            content_disposition(asset.filename, "attachment")
        except ValueError as e:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "资源元数据已损坏，无法预览，请重新上传",
                key="errors.asset.metaCorrupt",
            ) from e
        headers = {
            "Content-Type": mime,
            "X-Content-Type-Options": "nosniff",
        }
        # ⚠️ 承重安全分支，别删 `or not is_bitmap_mime(mime)` 那一半，也别把它
        # 改回 `mime.startswith("image/")`：前缀判定会把 `image/svg+xml` 划进
        # 「可内联渲染」那一侧，而 nosniff 只禁止「纠正 CT」、**不禁止**浏览器按
        # CT 执行 SVG 里的 `<script>`。另一半理由：嗅探只读文件前 256 字节，
        # 空白填充的 `<script>` 会被判成 text/plain 而不进脚本类 denylist，
        # 所以任何非位图都必须强制下载 —— 即便 mime 判错，浏览器也只会下载。
        # 判的是**净化后的** mime，与上面响应头里的 CT 同一个来源。
        # delivery 传**字面量 "attachment"**，不透传 asset.delivery：本端点要成员
        # 权限，而 mock 端点免认证公开，让唯一出口的入参恒为最保守值。
        if asset.delivery == "attachment" or not is_bitmap_mime(mime):
            headers["Content-Disposition"] = content_disposition(
                asset.filename, "attachment")
        return FastAPIResponse(content=data, headers=headers)

    raise AppError(
        ErrorCode.BAD_REQUEST,
        "该响应不是图片格式",
        key="errors.asset.responseNotImage",
    )
