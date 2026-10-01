"""资源上传校验与配额（规格 §5、§4）。

纯函数为主，只有 project_quota_bytes 需要 session。校验顺序即纵深防御
的顺序，**不得调换**：先大小（最便宜的拒绝）→ 再类型嗅探（最贵的解析）
→ 再文件名净化（防响应头注入）→ 最后配额。
"""

from __future__ import annotations

import base64
import re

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

DEFAULT_QUOTA_MB = 200
DEFAULT_MAX_FILE_MB = 10
DEFAULT_BATCH_FILES = 10


def sanitize_filename(raw: str | None) -> str:
    """净化 filename：它会进 Content-Disposition，CRLF/引号即响应头注入。"""
    name = (raw or "").strip()
    if not name:
        return "file"
    if _CTRL_RE.search(name):
        raise ValueError("文件名含非法控制字符")
    # 去路径分隔符与穿越片段：只取最后一段并剥 ../
    name = name.replace("\\", "/").split("/")[-1]
    while name.startswith(".."):
        name = name[2:]
    name = _FILENAME_STRIP_RE.sub("", name).strip()
    if not name:
        return "file"
    return name[:255]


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
