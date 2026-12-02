"""头像预处理纯函数（项目 C）：格式白名单 + 最长边压缩。"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.services.avatar_image import MAX_AVATAR_PX, prepare_avatar


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 30, 40)).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def test_png_is_capped_to_max_side_preserving_ratio():
    raw, mime, w, h = prepare_avatar(_png(400, 100))
    assert mime == "image/png"
    assert (w, h) == (200, 50)
    assert MAX_AVATAR_PX == 200
    with Image.open(io.BytesIO(raw)) as img:
        assert img.size == (200, 50)


def test_small_image_keeps_original_size():
    _, mime, w, h = prepare_avatar(_png(64, 64))
    assert mime == "image/png"
    assert (w, h) == (64, 64)


def test_jpeg_stays_jpeg_and_is_capped():
    _, mime, w, h = prepare_avatar(_jpeg(500, 300))
    assert mime == "image/jpeg"
    assert max(w, h) <= MAX_AVATAR_PX


def test_gif_and_garbage_are_rejected():
    buf = io.BytesIO()
    Image.new("P", (10, 10)).save(buf, format="GIF")
    with pytest.raises(ValueError):
        prepare_avatar(buf.getvalue())
    with pytest.raises(ValueError):
        prepare_avatar(b"not an image at all")
