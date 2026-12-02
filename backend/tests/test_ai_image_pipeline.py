"""AI 图片压缩管线（Task 11）。

纯函数测试，不依赖 DB / 网络：

    pytest tests/test_ai_image_pipeline.py -q --noconftest

覆盖 brief Step 1 的五条：PNG→WebP 且长边≤2048、EXIF 方向应用并剥离、
>40MP 拒绝、SVG/动图拒绝（GIF 白名单外 + 两帧 WebP 走 is_animated 路径）。
"""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from app.services.ai_image_pipeline import compress_image
from app.services.asset_sniff import sniff_mime


def _png(size: tuple[int, int] = (64, 32), mode: str = "RGB", color=0) -> bytes:
    buf = BytesIO()
    Image.new(mode, size, color).save(buf, format="PNG")
    return buf.getvalue()


def _animated_gif() -> bytes:
    frames = [Image.new("RGB", (20, 20), c) for c in ("red", "blue")]
    buf = BytesIO()
    frames[0].save(
        buf, format="GIF", save_all=True, append_images=frames[1:],
        duration=50, loop=0,
    )
    return buf.getvalue()


def _animated_webp() -> bytes:
    frames = [Image.new("RGB", (20, 20), c) for c in ("red", "blue")]
    buf = BytesIO()
    frames[0].save(
        buf, format="WEBP", save_all=True, append_images=frames[1:],
        duration=50, loop=0,
    )
    return buf.getvalue()


def _exif_oriented_jpeg(direction: int = 6) -> bytes:
    """40x20 JPEG，EXIF Orientation=6（顺时针转 90° → 展示为 20x40）。"""
    img = Image.new("RGB", (40, 20), "red")
    exif = Image.Exif()
    exif[274] = direction
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def test_png_becomes_webp_with_long_edge_capped():
    raw = _png((3000, 100))
    original, thumb, meta = compress_image(raw)

    assert meta["mime"] == "image/webp"
    # 长边缩到 2048，短边按比例（100 * 2048 / 3000 = 68.27 → 68）
    assert (meta["width"], meta["height"]) == (2048, 68)
    assert meta["size_bytes"] == len(original)
    assert meta["thumb_size_bytes"] == len(thumb)
    assert sniff_mime(original) == "image/webp"
    assert sniff_mime(thumb) == "image/webp"

    with Image.open(BytesIO(original)) as im:
        assert im.format == "WEBP"
        assert im.size == (2048, 68)
    with Image.open(BytesIO(thumb)) as im:
        assert max(im.size) <= 480
        assert im.size == (480, 16)


def test_small_image_is_not_upscaled():
    original, thumb, meta = compress_image(_png((40, 20)))
    assert (meta["width"], meta["height"]) == (40, 20)
    with Image.open(BytesIO(thumb)) as im:
        assert im.size == (40, 20)


def test_exif_orientation_applied_and_exif_stripped():
    raw = _exif_oriented_jpeg()
    assert b"Exif" in raw, "样本必须真的带 EXIF，否则这条断言是空跑"

    original, _thumb, meta = compress_image(raw)

    # 方向 6 = 顺时针 90°，宽高必须互换（40x20 → 20x40）
    assert (meta["width"], meta["height"]) == (20, 40)

    out = BytesIO(original)
    with Image.open(out) as im:
        assert im.size == (20, 40)
        assert dict(im.getexif()) == {}, "输出仍带 EXIF"
    assert b"Exif" not in original, "输出字节里仍有 EXIF 段"


def test_over_40_megapixels_rejected():
    # 7000*6000 = 42MP > 40MP；1-bit 模式让样本只占约 5MB 内存
    buf = BytesIO()
    Image.new("1", (7000, 6000)).save(buf, format="PNG")
    with pytest.raises(ValueError):
        compress_image(buf.getvalue())


def test_svg_rejected():
    raw = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    assert sniff_mime(raw) == "image/svg+xml"
    with pytest.raises(ValueError):
        compress_image(raw)


def test_gif_rejected_by_mime_whitelist():
    raw = _animated_gif()
    assert sniff_mime(raw) == "image/gif"
    with pytest.raises(ValueError):
        compress_image(raw)


def test_animated_webp_rejected_by_is_animated():
    raw = _animated_webp()
    assert sniff_mime(raw) == "image/webp"
    with pytest.raises(ValueError):
        compress_image(raw)


def test_corrupt_png_rejected_as_value_error():
    # magic 是 PNG，但内容无法解码：必须变成 ValueError（路由转 400）
    raw = b"\x89PNG\r\n\x1a\n" + b"not-a-real-png-body"
    assert sniff_mime(raw) == "image/png"
    with pytest.raises(ValueError):
        compress_image(raw)


def test_static_webp_accepted():
    buf = BytesIO()
    Image.new("RGB", (100, 60), "green").save(buf, format="WEBP")
    original, _thumb, meta = compress_image(buf.getvalue())
    assert meta["mime"] == "image/webp"
    assert (meta["width"], meta["height"]) == (100, 60)
    assert sniff_mime(original) == "image/webp"


def test_alpha_channel_preserved():
    img = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0, 255))
    buf = BytesIO()
    img.save(buf, format="PNG")

    original, _thumb, meta = compress_image(buf.getvalue())
    with Image.open(BytesIO(original)) as im:
        assert im.mode == "RGBA"
        assert im.getpixel((0, 0))[3] == 255
        assert im.getpixel((29, 29))[3] == 0
