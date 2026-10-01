"""资源上传校验与配额（规格 §5、§4）。

纯函数为主，只有 project_quota_bytes 需要 session。校验顺序即纵深防御
的顺序，**不得调换**：先大小（最便宜的拒绝）→ 再类型嗅探（最贵的解析）
→ 再文件名净化（防响应头注入）→ 最后配额。
"""

from __future__ import annotations

import base64
import re
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset import Asset
from app.services.asset_sniff import (
    SCRIPT_MIME_DENYLIST, image_size, sniff_mime,
)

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


def encode_asset(raw: bytes) -> str:
    """校验并 base64 编码。脚本类一律拒（规格 §5-3）。"""
    if not raw:
        raise ValueError("上传内容为空")
    mime = sniff_mime(raw)
    if mime in SCRIPT_MIME_DENYLIST:
        raise ValueError(
            f"出于安全考虑不支持存放 {mime}（浏览器会执行其中的脚本）"
        )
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
        raise ValueError("资源内容不是合法的 base64") from e


async def project_quota_bytes(session: AsyncSession, project_id: int) -> int:
    """项目已用配额（原始字节口径，规格 §3.1）。URL 型 size_bytes=0 不占。"""
    stmt = select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
        Asset.project_id == project_id,
        Asset.kind == "upload",
    )
    return int((await session.execute(stmt)).scalar() or 0)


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
