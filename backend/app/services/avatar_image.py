"""头像预处理：格式白名单 + 最长边压缩（项目 C）。

只在服务端解码后判格式（`Image.format`），**不信任扩展名与 Content-Type**。
GIF / WebP / BMP / 动图一律拒绝；JPEG 转 RGB 后重编码（丢弃 alpha），PNG 保留
透明通道。最长边超过 200 时等比缩到 200（不做裁剪，避免用户头像被切头）。
"""

from __future__ import annotations

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_AVATAR_PX = 200
_ALLOWED = {"PNG": "image/png", "JPEG": "image/jpeg"}


def prepare_avatar(data: bytes) -> tuple[bytes, str, int, int]:
    """返回 `(字节, mime, width, height)`；格式不支持/文件损坏抛 `ValueError`。"""
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            if fmt not in _ALLOWED:
                raise ValueError(f"不支持的头像格式：{fmt}")
            img.load()
            out = ImageOps.exif_transpose(img).copy()
            if max(out.size) > MAX_AVATAR_PX:
                out.thumbnail((MAX_AVATAR_PX, MAX_AVATAR_PX), Image.LANCZOS)
            buf = io.BytesIO()
            if fmt == "JPEG":
                if out.mode != "RGB":
                    out = out.convert("RGB")
                out.save(buf, format="JPEG", quality=88, optimize=True)
            else:
                out.save(buf, format="PNG", optimize=True)
            return buf.getvalue(), _ALLOWED[fmt], out.width, out.height
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("头像文件损坏或像素超限") from exc
