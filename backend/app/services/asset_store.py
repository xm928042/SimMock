"""资源上传校验与配额（规格 §5、§4）。

纯函数为主，只有 project_quota_bytes 需要 session。校验顺序即纵深防御
的顺序，**不得调换**：先大小（最便宜的拒绝）→ 再类型嗅探（最贵的解析）
→ 再文件名净化（防响应头注入）→ 最后配额。

## 两个「出库再净化」的出口也在这里（`safe_asset_mime` / `url_header_problem`）

`mime` 与 `url` 是**从库里读出来、直接进响应头**的两个字段（预览端点的
Content-Type、mock 端点的 Location）。入库路径上它们必然干净（mime 来自
嗅探、url 过 `_URL_RE` + `_ascii_url`），但那一层只保证「写入时」——
手工改库、迁移脚本写错、将来的导入功能都能塞进别的东西进来。

为什么必须是**这一份**而不是各写一遍：`asset_refs` 的模块 docstring 已经
把「同一规则散落多处必然分叉」写成过教训，而这里的分叉代价是
**未捕获异常 = 500**（全仓只注册 `AppError`，`ValueError` 逃出去没人接），
且 mock 端点是**免认证公开**的。两个出口（管理端预览 / 公开端点下发）
判的是同一批字段，口径必须一致。
"""

from __future__ import annotations

import base64
from collections.abc import Iterable
import re
from urllib.parse import quote, urlsplit

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.asset_errors import AssetError
from app.errors import AppError, ErrorCode
from app.models.asset import Asset
from app.services.asset_sniff import (
    IMAGE_MIME_WHITELIST, SCRIPT_MIME_DENYLIST, image_size, sniff_mime,
)


async def read_asset_bytes(session, row: Asset) -> bytes:
    """资源字节读取的**单一入口**。

        放在本模块而不是 assets.py：管理端预览（assets.py 的 /raw 与
        example_image）和**免认证的 mock 端点**（mock.py）都必须走同一份，
        而 assets.py 与 mock.py 之间没有既有的互相 import——放路由层会逼出
        一条新依赖或一份复制品（教训：两份手写实现必漂移）。

        读序：``object_id`` 非空 → 统一存储层（open_object；先整读再返回
        open_object 是 async generator 且校验延迟到首次迭代，直接进
        StreamingResponse 会把字节缺失漏成响应头已发出的半截流，R2-5）；
        ``object_id`` 为空 → 旧 content_b64 兼容读。

        字节取不到/解不出 → AppError 400（contentCorrupt，与两条旧路径同文案
        同键）；kind != upload → dataCorrupt（fail-closed 兜底，调用方在
        进来之前应已各自判过 kind）。
    """
    from app.models.storage_object import StorageObject
    from app.services.storage import open_object

    if row.kind != "upload":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源数据已损坏，无法预览，请重新上传",
            key="errors.asset.dataCorrupt",
        )
    if row.object_id is not None:
        obj = await session.get(StorageObject, row.object_id)
        if obj is None:
            # 对象行没了（GC/手工删库）＝内容坏了，不是服务炸了
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "资源内容已损坏，无法预览，请重新上传",
                key="errors.asset.contentCorrupt",
            )
        chunks: list[bytes] = []
        try:
            async for chunk in open_object(session, obj):
                chunks.append(chunk)
        except (FileNotFoundError, ValueError) as e:
            # 字节缺失（GC 已清/local 文件丢）与未知 source/非法键：同口径 400
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "资源内容已损坏，无法预览，请重新上传",
                key="errors.asset.contentCorrupt",
            ) from e
        return b"".join(chunks)
    try:
        return decode_asset(row.content_b64 or "")
    except ValueError as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "资源内容已损坏，无法预览，请重新上传",
            key="errors.asset.contentCorrupt",
        ) from e

# 资源名：字母数字/下划线/连字符/中文，1~100
_NAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$")
# 任何控制字符（含 CR/LF）出现在 filename 里即拒绝
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
# Content-Disposition 里的危险字符
_FILENAME_STRIP_RE = re.compile(r'["\\\r\n/]')
# 非 ASCII 或不可打印的码位（转写 fallback 时压成 _）
_NON_PRINTABLE_RE = re.compile(r"[^\x20-\x7e]+")
# RFC 5987 attr-char：filename* 里唯一允许不 percent-encode 的 ASCII 字符
_ATTR_SAFE = "!#$&+^`_|~"
# Content-Disposition 的 disposition-type 白名单
_DELIVERY_TYPES = ("attachment", "inline")
# 合法 mime 形态：type/subtype，token 集按 RFC 9110 §5.6.2 的 tchar。
# 不用 `[^/]+`：那会放过含 CR/LF 与引号的脏值，而 mime 要直接进 Content-Type。
MIME_TOKEN_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")

DEFAULT_QUOTA_MB = 200
DEFAULT_MAX_FILE_MB = 10
DEFAULT_BATCH_FILES = 10


def sanitize_filename(raw: str | None) -> str:
    """净化 filename：它会进 Content-Disposition，CRLF/引号即响应头注入。"""
    name = raw or ""
    # 控制字符检查必须排在任何 strip() **之前**，且判的是**原始输入**：
    # str.strip() 无参时按 str.isspace() 剥，而 isspace() 为真的码位有 9 个
    # （0x09 0x0A 0x0B 0x0C 0x0D 0x1C 0x1D 0x1E 0x1F）。若先 strip 再查，
    # 这 9 个码位出现在首尾时会被**静默剥掉**而不是拒绝 —— 违反硬约束
    # 「控制字符必须拒绝，不得静默剥」。安全结果相同（产物里确实没有
    # 控制字符），但契约是「拒绝」，所以顺序不能反。
    if _CTRL_RE.search(name):
        raise ValueError("文件名含非法控制字符")
    name = name.strip()
    if not name:
        return "file"
    # 去路径分隔符与穿越片段：只取最后一段并剥 ../
    name = name.replace("\\", "/").split("/")[-1]
    while name.startswith(".."):
        name = name[2:]
    name = _FILENAME_STRIP_RE.sub("", name).strip()
    if not name:
        return "file"
    return name[:255]


def ascii_fallback_filename(filename: str | None) -> str:
    """把文件名压成**纯 ASCII 且可读**的 fallback（RFC 6266 的 filename= 项）。

    为什么需要：h11 0.16 的 bytesify 对 str 头值做 s.encode("ascii")，
    Starlette 的 MutableHeaders 做 s.encode("latin-1")。于是：
    - CJK/emoji（>U+00FF）在 Starlette 就 UnicodeEncodeError → 500；
    - 拉丁1 区间字符（Ü/ï/é）在 Starlette 静默通过，到 h11 仍是裸高位
      字节，直接落到响应线上成为畸形头（h11 自己的注释就说这条
      "still has lots of cross-browser problems"）。
    所以**整个头值必须是纯 ASCII**，光是不抛异常不够。

    刻意不做「把文件名限制成 ASCII」：中文产品里中文文件名是日常，
    那是拿功能换实现。真实名字走 filename*，这里只负责给老浏览器一个
    仍然像样子的名字。
    """
    name = sanitize_filename(filename)
    if name.isascii():
        return name
    # 每段连续非 ASCII 压成单个 _，保留 ASCII 骨架（尤其扩展名，
    # 保住它 OS 还能靠扩展名关联文件类型）
    out = _FILENAME_STRIP_RE.sub("", _NON_PRINTABLE_RE.sub("_", name)).strip()
    # 压完可能是空串、全标点、或点开头的隐藏文件名（.png）—— 补一个底名
    if not out or not out.strip("._ ") or out.startswith("."):
        stem = out.lstrip("._ ")
        ext = f".{stem.rsplit('.', 1)[-1]}" if "." in stem else ""
        out = f"file{ext}"
    return out[:255]


def content_disposition(filename: str | None, delivery: str = "attachment") -> str:
    """拼 Content-Disposition 头值。**路由层拼这个头必须走本函数。**

    产出恒为纯 ASCII，可被 Starlette(latin-1) 与 h11(ascii) 同时接受：
    - 纯 ASCII 文件名 → 与历史行为逐字节相同（`attachment; filename="a.png"`），
      不给无谓的兼容性变更；
    - 含非 ASCII → 同时给两项：可读 fallback 给老客户端，RFC 5987 的
      `filename*=UTF-8''<percent-encoded>` 给现代客户端（后者优先，RFC 6266 §4.3）。

    delivery 走白名单而不是直接拼：它来自 DB（Column(String(10))），
    脏值若原样拼进去就是第二个响应头注入面。
    """
    if delivery not in _DELIVERY_TYPES:
        raise ValueError(
            f"delivery 只能是 {'/'.join(_DELIVERY_TYPES)}，收到 {delivery!r}"
        )
    name = sanitize_filename(filename)
    if name.isascii():
        return f'{delivery}; filename="{name}"'
    # quote 的 always-safe 是 alnum + _.-~，加上 RFC 5987 attr-char 即为全集；
    # 引号/反斜杠/空格都会落到 %22 / %5C / %20，天然不可逃逸出 quoted-string
    ext_value = quote(name, safe=_ATTR_SAFE, encoding="utf-8")
    return (
        f'{delivery}; filename="{ascii_fallback_filename(name)}"; '
        f"filename*=UTF-8''{ext_value}"
    )


def safe_asset_mime(raw: str | None) -> str:
    """库里的 mime 能不能安全进 Content-Type 头。不能就**降级**，不抛。

    **降级而不是抛**：判不出来时给 `application/octet-stream`，浏览器就只会
    下载而不渲染，这正是安全侧想要的后果；抛错会把一条「数据坏了」升级成
    「请求失败」—— 而这张图在库里明明是能看的。

    与 `content_disposition` 同属「响应头拼装的唯一出口」：任何要把
    `Asset.mime` 写进响应头的地方都必须走它，否则脏值（含 CR/LF）就是
    响应头注入面 + h11 `field_value` 报错 = 500 逃逸。
    """
    mime = (raw or "").strip()
    if not MIME_TOKEN_RE.match(mime):
        return "application/octet-stream"
    return mime


def is_bitmap_mime(mime: str | None) -> bool:
    """这个 mime 是不是**平台认可、可直接内联渲染**的位图。

    ⚠️ 判据是「在 `IMAGE_MIME_WHITELIST` 里」，**不是** `mime.startswith("image/")`。
    后者是**前缀判定**，会把 `image/svg+xml` 划进「可内联渲染」那一侧，而
    `nosniff` **不阻止**浏览器执行一个自称 svg 的 SVG 里的 `<script>` ——
    nosniff 只禁止「纠正 CT」，不禁止「按 CT 解释内容」。所以在前缀判定下，
    一行 `mime=image/svg+xml` 的资源会被**内联下发**在平台域名上：存储型 XSS。

    **为什么这不是「引入漏洞」而是「把既有赌注放大」**：`mime` 的两条写路径
    都来自 `sniff_mime`，而 svg 在 `SCRIPT_MIME_DENYLIST` 里被拒 → **API 不可达**；
    只有直改库 / 迁移脚本写错 / 将来的导入功能能造出这种行（同 `safe_asset_mime`
    docstring 里列的三类）。但预览端点（需成员权限）与 mock 端点（**免认证公开**）
    读的是**同一批字段**，判据必须只有一份，而且必须是精确的那一份。

    ⚠️ 对**合法行**（mime 只能来自 `sniff_mime`）两种写法**完全等价** ——
    `sniff_mime` 能产出的 `image/*` 只有 png/gif/jpeg/webp/bmp/x-icon（都在白名单里）
    与 svg+xml（在 denylist 里、存不进来）。所以把调用点切到本函数
    **不改变任何合法存量行的行为**，改变的只是脏行的下场。

    刻意**不**管的另一处：`describe_upload` 里 `image_size(raw) if mime.startswith("image/")`
    只决定要不要解析宽高（`image_size` 对非 png/gif/jpeg/bmp 本就返回 None），
    不是「能不能内联下发」的安全判定，保持原样。
    """
    return (mime or "") in IMAGE_MIME_WHITELIST


def url_unparseable(url: str | None) -> bool:
    """这个地址的形态**本身就坏掉**（客户端会拒收，且日志脱敏会失效）→ True。

        与 `app/utils/redact.py` 是**同一个判据域**，这一点是刻意的：那个函数有
        **两处无条件 `return raw`**（已登记的取舍：宁可漏一条日志，也不要把 URL
        记成空串），而它正是日志侧唯一的脱敏出口：

        | `redact_url` 的 fail-open 分支 | 后果 |
        |---|---|
        | `except ValueError`（`urlsplit` 抛，如 `https://[cdn.example.com]/a`） | 坏跳转（客户端 `RemoteProtocolError: Invalid URL in location header`）+ **query 明文入库** |
        | `if not parts.scheme or not parts.netloc: return raw` | 同上，且**更容易撞到** |

        第二处的实测形态：
        ```
        notaurl?access_token=LEAK LEAK 明文
        mailto:a@b?access_token=LEAK LEAK 明文
        https:cdn.example.com/a?access_token=LEAK LEAK 明文（scheme 有、netloc 空）
        javascript:alert(1)//x?access_token=LEAK LEAK 明文
        //evil.com/a?access_token=LEAK LEAK 明文（scheme 空）
        ```
        只覆盖第一处 = I-2 只关了一半，所以本函数**必须同时覆盖两处**：
        `urlsplit` 抛异常，**或** parse 出来没有 scheme / 没有 netloc。

        可达性：写路径**全拒**（`assets.py` 的 `_URL_RE` 要求 `^https?://`），所以只剩
        直改库 / 迁移写错 / 将来的导入功能 —— 与 `is_bitmap_mime` 那个 svg 同一威胁模型。

        **永不抛**（判据与文案分开，调用方自己映射）。
    """
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return True
    return not (parts.scheme and parts.netloc)


def url_header_problem(url: str | None) -> str | None:
    """URL 能否**原样**放进响应头（`Location`）。不能就返回原因码。

    判据 = 「不能上响应线的字符集」，即 **C0 全集（0x00-0x1f）+ DEL + 非 ASCII**
    （含**拉丁 1 区间 0x80-0xFF**：Starlette 用 latin-1 编码，放它们过去不会有任何
    异常，只会把裸高位字节写上响应线）。

    ## ⚠️ 为什么判据要比任何一层都严：**生产上没有一层会拦**

    | 层 | 对 `\\x01` / 内部空格 / 拉丁 1 | 生产上跑吗 |
    |---|---|---|
    | Starlette `MutableHeaders` | `latin-1` 编码，**全部放行** | 是 |
    | h11 `field_value` | 只排 `\\x00` 与 `\\s`，`\\x01`/`\\x1b`/`\\x7f` **放行且不报错** | **否**（见下） |
    | httptools | 响应头是裸 `b\"\".join(...)`，**零校验** | **是** |

    uvicorn 默认 `--http auto`，而 `auto` 在 **httptools 可 import 时选
    `HttpToolsProtocol`**（本仓实测：httptools 0.8.0 已装、uvicorn 0.32，
    `uvicorn/protocols/http/auto.py` 就是这个 try/except）—— 所以**生产路径上
    根本没有 h11**。结论：这类畸形头**原样上响应线，不报错、不变红**，
    「跑起来没 500」完全不构成「它安全」。

    **凡是拿「X 库会报错」当理由的防御，都要先问一句「生产上跑的是 X 吗」** ——
    判据本身的价值不因此改变（本函数按「比所有层都严」写），但理由错了会让人
    以为可以放松判据。

    ⚠️ **本函数不含空白（0x20 / 0x09）**：那一条是**入库路径**上 `_URL_RE`
    的职责（`[^\\s]+`），两层合起来才无缝。任务 5 已把「我们拦的集合恰为
    C0 + DEL」钉成显式断言（tests/test_assets_api.py），所以不要在这里
    把空白也加进来 —— 会打破那条分层契约。
    **没有 `_URL_RE` 那一层的调用方（mock 端点的 302）必须自己补空白判定**，
    否则脏 URL 里的空格会原样上响应线。

    返回 `"non_ascii"` / `"control"` / `"empty"` 而不是抛异常：调用方要按自己的
    场景映射文案（管理端 400 带「请用浏览器地址栏复制」，公开端点 500 脱敏），
    判定与文案分开才不会分叉。判定顺序固定：先非 ASCII 后控制字符 ——
    非 ASCII 的检查是 O(1) 的 `isascii()`，且一条 URL 同时坏两样时报哪一个
    是**确定的**（不确定会让测试按运行顺序飘）。
    """
    if not url:
        return "empty"
    if not url.isascii():
        return "non_ascii"
    for ch in url:
        # C0 全集（0x00-0x1f）+ DEL(0x7f)
        if ord(ch) < 0x20 or ord(ch) == 0x7F:
            return "control"
    return None


def sanitize_asset_name(raw: str | None) -> str:
    """资源名：项目内唯一，进 URL 与日志，必须严格。"""
    name = (raw or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError(
            f"资源名不合法：{name!r}（字母开头，可用字母/数字/下划线/连字符/中文，1~100 字符）"
        )
    return name


def check_single_file_limit(filename: str, size: int, max_mb: int) -> None:
    """单文件大小闸门。超限文案必须带上文件名与上限（规格 §9）。"""
    limit = max_mb * 1024 * 1024
    if size > limit:
        raise ValueError(
            f"{filename} 为 {size / 1024 / 1024:.1f}MB，超过单文件上限 {max_mb}MB"
        )


def check_batch_size(count: int, max_files: int) -> None:
    """单次上传文件数闸门。"""
    if count > max_files:
        raise ValueError(f"一次最多上传 {max_files} 个文件，本次 {count} 个")


def validate_upload_raw(raw: bytes) -> tuple[str, tuple[int, int] | None]:
    """校验上传字节并一次性嗅探 MIME 与图片尺寸（不编码 base64）。"""
    if not raw:
        raise ValueError("上传内容为空")
    mime = sniff_mime(raw)
    if mime in SCRIPT_MIME_DENYLIST:
        raise ValueError(
            f"出于安全考虑不支持存放 {mime}（浏览器会执行其中的脚本）"
        )
    dims = image_size(raw) if mime.startswith("image/") else None
    return mime, dims


def encode_asset(raw: bytes) -> str:
    """校验并 base64 编码。脚本类一律拒（规格 §5-3）。"""
    validate_upload_raw(raw)
    return base64.b64encode(raw).decode("ascii")


def describe_upload(raw: bytes) -> tuple[str, tuple[int, int] | None]:
    """返回 (嗅探出的 mime, (宽,高) 或 None)。CT 一律以嗅探为准。"""
    mime = sniff_mime(raw)
    return mime, (image_size(raw) if mime.startswith("image/") else None)


def decode_asset(content_b64: str) -> bytes:
    """base64 解码。非法输入抛 ValueError（不抛 binascii.Error，路由层统一转 400）。"""
    try:
        return base64.b64decode(content_b64, validate=True)
    except Exception as e:  # noqa: BLE001 —— 任何解码异常都归一为 ValueError
        raise AssetError(
            "资源内容不是合法的 base64",
            "The asset content is not valid base64",
        ) from e


# 缩略图长边上限
_THUMB_MAX_EDGE = 480
_THUMB_MAX_PIXELS = 25_000_000
# 只对这三种位图生成缩略图；sniff_mime 的 image/* 产出里 GIF 动图/BMP/ICO
# 缩略价值低（前两者帧序复杂、后者本就小），跳过省 CPU，失败也不该阻塞上传。
_THUMB_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})


def make_thumbnail(data: bytes, mime: str) -> bytes | None:
    """位图 → 480px 长边缩略图（保持原格式）；非位图/失败返回 None，不抛。

    调用方（上传路径）拿 None 就不发 thumb——**缩略图失败永不阻塞上传**。
    纯同步函数（Pillow 阻塞调用，路由层如在高并发热区可自行 to_thread）。
    """
    if mime not in _THUMB_MIMES:
        return None
    try:
        from io import BytesIO

        from PIL import Image

        with Image.open(BytesIO(data)) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or w * h > _THUMB_MAX_PIXELS:
                return None
            im.load()
            im.thumbnail((_THUMB_MAX_EDGE, _THUMB_MAX_EDGE))
            fmt = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}[mime]
            out = BytesIO()
            # PNG 保持 RGBA 透明；JPEG 无 alpha，转 RGB 防 OSError
            if fmt == "JPEG" and im.mode in ("RGBA", "P", "LA"):
                im = im.convert("RGB")
            im.save(out, format=fmt)
            return out.getvalue()
    except Exception:
        return None


async def load_asset_payload(
    session: AsyncSession, project_id: int, asset_id: int | None,
) -> tuple[bytes, str, str]:
    """按 id 取资产的 (字节, mime, filename)，供「把资产当请求体发出去」用。

    为什么单独一个出口：调用方是接口请求操作的 binary / form-data 文件字段
    （0047）。那条路径要把字节交给 httpx，而**四种取不到字节的情况都必须在发请求
    之前就变成 400** —— 发一个空 body 出去，服务端收到的是一次「看起来成功的
    残缺请求」，比明确失败难查得多。

    四道闸，缺一不可（全部 fail-closed）：

    1. ``asset_id`` 为空 → 400。None 是「没配」，不是「配了 0」。
    2. 不存在或**不属于本项目** → 同一条 400。跨项目 id 与不存在**不可区分**：
       区分开就等于给了一个跨项目存在性探测口（与 ``referencing_examples``
       的作用域注释同一条理由）。
    3. ``kind != 'upload'`` → 400。URL 型只存地址不存字节，服务端不代抓
       （``models/asset.py`` 的 docstring），拿它当请求体没有内容可发。
    4. ``content_b64`` 为空或解不出来 → 400。``decode_asset`` 只抛 ValueError，
       这里接住转成 AppError（ValueError 逃出去没人接，见本模块 docstring）。

    mime 取库里那一列：它由 magic number 嗅探得出，不采信扩展名与客户端
    Content-Type（``models/asset.py``）。filename 同样取库里的净化值。
    """
    if asset_id is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "该请求的文件字段还没有选择资源",
            key="errors.asset.fileFieldEmpty",
        )
    row = (await session.execute(
        select(Asset).where(Asset.id == asset_id, Asset.project_id == project_id)
    )).scalar_one_or_none()
    if row is None:
        # 不提「跨项目」：那会泄露别的项目有没有这个 id
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "请求体引用的资源不存在或不属于本项目",
            key="errors.asset.bodyRefMissing",
        )
    if row.kind != "upload":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"资源 {row.name} 是外部链接，不保存文件内容，不能作为请求体",
            key="errors.asset.urlKindHasNoBytes",
            params={"p1": str(row.name)},
        )
    if row.object_id is not None:
        raw = await read_asset_bytes(session, row)
        return raw, row.mime, row.filename
    if not row.content_b64:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"资源 {row.name} 没有可发送的文件内容",
            key="errors.asset.noBytes",
            params={"p1": str(row.name)},
        )
    try:
        raw = decode_asset(row.content_b64)
    except ValueError as e:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"资源 {row.name} 的内容无法解码：{e}",
            key="errors.asset.undecodable",
            params={"p1": str(row.name), "p2": str(e)},
        ) from e
    return raw, row.mime, row.filename


async def project_quota_bytes(session: AsyncSession, project_id: int) -> int:
    """项目已用配额（按物理存储对象去重计费；旧行与 NULL object_id 按逻辑行计）。

    URL 型 size_bytes=0 不占配额。同项目内多条资源指向同一个 `object_id` 时，
    只计一次该对象的字节数；跨项目仍各自独立计费。
    """
    deduped_subq = (
        select(func.max(Asset.size_bytes).label("obj_bytes"))
        .where(
            Asset.project_id == project_id,
            Asset.kind == "upload",
            Asset.object_id.is_not(None),
        )
        .group_by(Asset.object_id)
        .subquery()
    )
    deduped_total = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(deduped_subq.c.obj_bytes), 0))
            )
        ).scalar()
        or 0
    )
    legacy_total = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                    Asset.project_id == project_id,
                    Asset.kind == "upload",
                    Asset.object_id.is_(None),
                )
            )
        ).scalar()
        or 0
    )
    return deduped_total + legacy_total


async def project_existing_digests(
    session: AsyncSession,
    project_id: int,
    backend: str,
    digests: Iterable[str],
) -> set[str]:
    """查出本项目已持有的、当前存储后端下的对象 sha256 集合。"""
    from app.models.storage_object import StorageObject

    unique = {d for d in digests if d}
    if not unique:
        return set()
    res = await session.execute(
        select(StorageObject.sha256)
        .join(Asset, Asset.object_id == StorageObject.id)
        .where(
            Asset.project_id == project_id,
            Asset.kind == "upload",
            StorageObject.source == backend,
            StorageObject.sha256.in_(unique),
        )
    )
    scalars_fn = getattr(res, "scalars", None)
    if not callable(scalars_fn):
        return set()
    return set(scalars_fn().all())


async def check_quota(
    session: AsyncSession, project_id: int, incoming: int, quota_mb: int
) -> None:
    """配额闸门。调小配额后不自动删、不阻断已有资源，只拦新上传。"""
    used = await project_quota_bytes(session, project_id)
    limit = quota_mb * 1024 * 1024
    if used + incoming > limit:
        raise ValueError(
            f"项目资源已用 {used / 1024 / 1024:.0f}MB / 上限 {quota_mb}MB，请先清理"
        )
