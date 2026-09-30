"""资源类型嗅探与图片宽高解析（纯函数，无 IO、无 DB）。

三条硬性口径（规格 §5-2、§6）：
- **不信扩展名、不信客户端 Content-Type**：一律 magic number 说了算。
- **CT 一律以嗅探为准**：`data:` URI 里声明的 mime 只做交叉校验。
  理由是 `X-Content-Type-Options: nosniff` 会禁止浏览器纠正 CT ——
  一张 JPEG 被声明成 image/png 再加 nosniff，Chrome 直接不渲染。
- **脚本类（html/svg/xml/xsl）一律拒**：这些字节将来在 mock 站点上
  原样发给客户端就是给自己开 XSS。

不引 Pillow：PNG/GIF/JPEG 的宽高都在文件头固定位置，手写解析足够，
为一张缩略图引入二进制依赖不划算。
"""

from __future__ import annotations

import re

# 允许的位图 mime（image 格式的白名单，规格 §9）
IMAGE_MIME_WHITELIST = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp",
    "image/bmp", "image/x-icon",
})

# 存储期一律拒的脚本类（浏览器会执行其中的脚本）
SCRIPT_MIME_DENYLIST = frozenset({
    "text/html", "image/svg+xml", "application/xhtml+xml",
    "application/xml", "text/xml", "application/xslt+xml",
})

# 展示给用户的白名单文案（与规格 §9 逐字一致）
_WHITELIST_HINT = "png / jpeg / gif / webp / bmp / ico"

# (magic 前缀, mime) —— 按特异性从高到低排，先匹配到的胜出。
# ZIP 放最后：PK\x03\x04 也是 xlsx/docx 的头，放前面会误判。
_MAGIC_TABLE: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "application/octet-stream"),  # 下面按 WEBP 精修
    (b"%PDF-", "application/pdf"),
    (b"{\\rtf", "application/rtf"),
    (b"\x00\x00\x01\x00", "image/x-icon"),
    (b"PK\x03\x04", "application/zip"),
)

# HTML 识别：magic 表里没有 HTML 条目的话，_looks_like_text 会把它判成
# text/plain，SCRIPT_MIME_DENYLIST 里的 "text/html" 就成了死条目 ——
# 改名成 .png 的 .html 会被静默存库，用户承诺的「脚本类一律拒」落空。
# 只认确定的前导标记，避免误伤正常的文本/配置文件。
_HTML_LEAD_RE = re.compile(
    rb"^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b|<script\b|<iframe\b"
    rb"|<svg\b|<style\b)",
    re.IGNORECASE,
)

# BMP：magic 只有 2 字节，弱前缀。用 DIB 头长度（偏移 14 的 uint32）做二次确认，
# 标准取值集合见 BITMAPINFOHEADER 及其后继结构。
#
# 不含 12/16（BITMAPCOREHEADER / OS/2 v2）：那两种的 biSize 是 **uint16**，
# 偏移 14 读 uint32 必然混入 biWidth 的高 16 位，这两个值在 _is_bmp 里根本不可达。
# 与其留两个骗人的死值，不如只收 int32 biSize 的布局 —— 认不出就老实退回
# octet-stream 走 400，而不是给前端一个错位读出来的假尺寸。
_BMP_DIB_SIZES = frozenset({40, 52, 56, 64, 108, 124})


def _is_bmp(data: bytes) -> bool:
    if len(data) < 18 or data[:2] != b"BM":
        return False
    return int.from_bytes(data[14:18], "little") in _BMP_DIB_SIZES

_OCTET = "application/octet-stream"


def sniff_mime(data: bytes | None) -> str:
    """magic number 嗅探真实 mime；认不出返回 application/octet-stream。

    永不抛异常：未知类型是合法情况（用户可能传任意文件），由调用方
    按策略决定放不放。
    """
    if not data:
        return _OCTET
    head = data[:64]
    # WebP：RIFF....WEBP，magic 必须看到偏移 8..12
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    # SVG 是文本，magic 是前导标签
    stripped = head.lstrip()[:256].lower()
    if stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in stripped
    ):
        return "image/svg+xml"
    for prefix, mime in _MAGIC_TABLE:
        if head.startswith(prefix):
            return mime
    if _is_bmp(data):
        return "image/bmp"
    # 没有魔数：先认 HTML（否则脚本类 denylist 形同虚设），再当普通文本
    if _HTML_LEAD_RE.match(data[:64]):
        return "text/html"
    if _looks_like_text(head):
        return "text/plain"
    return _OCTET


def _looks_like_text(head: bytes) -> bool:
    """全段可打印且不含 NUL → 文本。判不准就当二进制（更安全的一侧）。"""
    if not head or b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def image_size(data: bytes | None) -> tuple[int, int] | None:
    """从文件头解析 (width, height)；非图片或截断返回 None。"""
    if not data:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        # IHDR 固定在 8..16，宽高是 16..24 两个大端 uint32
        if len(data) < 24:
            return None
        w = int.from_bytes(data[16:20], "big")
        h = int.from_bytes(data[20:24], "big")
        return (w, h) if w > 0 and h > 0 else None
    if data[:6] in (b"GIF87a", b"GIF89a"):
        # 逻辑屏描述符在 6..10，小端 uint16
        if len(data) < 10:
            return None
        w = int.from_bytes(data[6:8], "little")
        h = int.from_bytes(data[8:10], "little")
        return (w, h) if w > 0 and h > 0 else None
    if data[:3] == b"\xff\xd8\xff":
        return _jpeg_size(data)
    if _is_bmp(data):
        # BITMAPINFOHEADER：宽高是**有符号 int32**（负值表示图像自上而下）。
        # 必须先卡长度：18 字节 header 之后宽高才完整。不卡的话 23 字节的截断文件
        # 会被读成 (800, 88) 这种假尺寸，前端拿它排版就歪了 —— 与 PNG 分支
        # 的 len<24 闸门同理。
        if len(data) < 26:
            return None
        w = int.from_bytes(data[18:22], "little", signed=True)
        h = int.from_bytes(data[22:26], "little", signed=True)
        return (abs(w), abs(h)) if w and h else None
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """逐段扫 JPEG 找 SOFn 标记（n 在 C0..CF，排除 C4/C8/CC）。"""
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xD9:  # EOI
            break
        if i + 4 > n:
            break
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 > n:
                break
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return (w, h) if w > 0 and h > 0 else None
        i += 2 + max(seg_len, 2)
    return None


def sniff_image_mime(data: bytes | None) -> str:
    """嗅探并要求是**位图白名单内**的 mime，否则抛 ValueError。

    错误文案与规格 §9 逐字一致，调用方（路由层）转 400。
    """
    if not data or not data.strip():
        raise ValueError("图片格式下模板不能为空")
    mime = sniff_mime(data)
    if mime in SCRIPT_MIME_DENYLIST:
        raise ValueError(
            f"暂不支持 {mime}，可用：{_WHITELIST_HINT}"
        )
    if mime not in IMAGE_MIME_WHITELIST:
        raise ValueError(
            f"暂不支持 {mime}，可用：{_WHITELIST_HINT}"
        )
    return mime
