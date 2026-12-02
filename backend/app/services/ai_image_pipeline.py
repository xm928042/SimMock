"""AI 图片压缩管线（纯函数，无 DB / 无网络）。

口径：

**不信扩展名 / 客户端 Content-Type**：先 `asset_sniff.sniff_mime` 嗅探，
  白名单只有 PNG / JPEG / WebP（SVG、GIF、BMP 等一律拒）。
**真解码校验**：Pillow `Image.open` + `load`，解不出来就是不可接受输入。
**动图拒**：`is_animated` 为真即拒（GIF 已在白名单外，两帧 WebP 走这里）。
**像素上限 40MP**：`width * height > 40_000_000` 拒。
**方向与隐私**：`ImageOps.exif_transpose` 应用 Orientation，随后剥掉
  `info["exif"]`；保存时不传 `exif=`，输出不含 EXIF 段。
**输出**：长边缩至 2048（不放大）→ WebP q82；缩略图长边 480 → WebP q70。
任何解码失败统一转 `ValueError`（路由转 400 `errors.ai.imageUnsupported`）。
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps

from app.services.asset_sniff import sniff_mime

# 白名单：只接受静态位图
ALLOWED_MIME = frozenset({"image/png", "image/jpeg", "image/webp"})
MAX_PIXELS = 40_000_000
ORIGINAL_MAX_EDGE = 2048
THUMB_MAX_EDGE = 480
ORIGINAL_QUALITY = 82
THUMB_QUALITY = 70


class ImageInputError(ValueError):
    """输入不是可接受的静态位图；路由层统一转 400。"""


def _fit_long_edge(img: Image.Image, max_edge: int) -> Image.Image:
    """长边缩到 max_edge（不放大）；返回新图或原图。"""
    if max(img.size) <= max_edge:
        return img
    out = img.copy()
    out.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return out


def _to_rgb_or_rgba(img: Image.Image) -> Image.Image:
    """转 RGB；带 alpha 的保持 RGBA（透明背景不能被压成黑底）。"""
    has_alpha = img.mode in ("RGBA", "LA") or (
        img.mode == "P" and "transparency" in img.info
    )
    target = "RGBA" if has_alpha else "RGB"
    if img.mode == target:
        return img
    converted = img.convert(target)
    # convert 之后 info 会丢一部分键；把可能残留的 exif 再清一次
    converted.info.pop("exif", None)
    return converted


def _encode_webp(img: Image.Image, quality: int) -> bytes:
    buf = BytesIO()
    # 刻意不传 exif=：保存参数是 EXIF 泄漏的唯一入口
    img.save(buf, format="WEBP", quality=quality)
    return buf.getvalue()


def compress_image(data: bytes) -> tuple[bytes, bytes, dict]:
    """把任意上传字节压成 (原图 WebP, 缩略图 WebP, 元信息)。

    元信息形状：``{"mime": "image/webp", "width": int, "height": int,
    "size_bytes": int, "thumb_size_bytes": int}``。
    宽高是**应用方向并缩放后**的实际输出尺寸。
    """
    raw = bytes(data)
    mime = sniff_mime(raw)
    if mime not in ALLOWED_MIME:
        raise ImageInputError(f"不支持的图片格式：{mime}")

    try:
        with Image.open(BytesIO(raw)) as probe:
            # 动图判定必须在 load 之前：Pillow 对 WebP 的 is_animated 由容器头决定
            if getattr(probe, "is_animated", False):
                raise ImageInputError("不支持动图")
            if probe.width * probe.height > MAX_PIXELS:
                raise ImageInputError(
                    f"图片像素超限：{probe.width}x{probe.height}"
                )
            probe.load()

            oriented = ImageOps.exif_transpose(probe)
            # 双层剥离：info 里残留的 exif 段 + 保存时不传 exif 参数。
            # 只做其中一层都可能在某个 Pillow 版本上漏出 EXIF。
            oriented.info.pop("exif", None)
            oriented = _to_rgb_or_rgba(oriented)
            oriented.info.pop("exif", None)

            original_img = _fit_long_edge(oriented, ORIGINAL_MAX_EDGE)
            thumb_img = _fit_long_edge(oriented, THUMB_MAX_EDGE)

            original = _encode_webp(original_img, ORIGINAL_QUALITY)
            thumb = _encode_webp(thumb_img, THUMB_QUALITY)
            width, height = original_img.size
    except ImageInputError:
        raise
    except Exception as e:  # 解码失败 / Pillow 炸弹告警转错误 / 模式不支持
        raise ImageInputError(f"图片无法解码：{e}") from e

    return original, thumb, {
        "mime": "image/webp",
        "width": int(width),
        "height": int(height),
        "size_bytes": len(original),
        "thumb_size_bytes": len(thumb),
    }
