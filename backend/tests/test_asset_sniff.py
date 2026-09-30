"""资源类型嗅探：magic number 优先，不信扩展名（规格 §5-2、§3.1）。

覆盖等价类：真图片 / 伪装扩展名 / 脚本类 / 未知二进制 / 空输入。
"""
import pytest

from app.services.asset_sniff import sniff_image_mime, sniff_mime, image_size


def _png(w: int = 3, h: int = 2) -> bytes:
    """构造最小合法 PNG 头。

    **必须带 chunk header**：PNG 规范是
    0..8 签名 / 8..12 chunk 长度 / 12..16 "IHDR" / 16..20 宽 / 20..24 高。
    漏掉 chunk header 会让宽高落到 8..16，而 image_size 按规范读 16..24。
    """
    import struct
    ihdr_body = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)   # 13 字节
    return (b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", len(ihdr_body)) + b"IHDR" + ihdr_body
            + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def _gif(w: int = 5, h: int = 4) -> bytes:
    return b"GIF89a" + w.to_bytes(2, "little") + h.to_bytes(2, "little") + b"\x00" * 7


def _jpeg(w: int = 7, h: int = 6) -> bytes:
    return b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9 + b"\xff\xc0" + \
        b"\x00\x11\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big") + b"\x03" + b"\x00" * 9


def _bmp(w: int = 11, h: int = 9, dib: int = 40) -> bytes:
    """构造 BMP：0..2 "BM" / 2..6 文件大小 / 14..18 DIB 头长度 / 18..22 宽 / 22..26 高。

    默认 40 = BITMAPINFOHEADER，宽高是有符号 int32（负值表示自上而下）。
    """
    import struct
    return (b"BM" + struct.pack("<I", 54 + 4) + b"\x00" * 8
            + struct.pack("<I", dib) + struct.pack("<i", w) + struct.pack("<i", h)
            + b"\x01\x00\x18\x00" + b"\x00" * 24)


class TestSniffMime:
    def test_png(self):
        assert sniff_mime(_png()) == "image/png"

    def test_gif(self):
        assert sniff_mime(_gif()) == "image/gif"

    def test_jpeg(self):
        assert sniff_mime(_jpeg()) == "image/jpeg"

    def test_pdf(self):
        assert sniff_mime(b"%PDF-1.7\n...") == "application/pdf"

    def test_zip(self):
        assert sniff_mime(b"PK\x03\x04" + b"\x00" * 26) == "application/zip"

    def test_html_disguised_as_png(self):
        """扩展名说 png，magic 说 html —— 脚本类必须被认出。"""
        assert sniff_mime(b"<!DOCTYPE html><script>alert(1)</script>") == "text/html"

    def test_svg_disguised_as_png(self):
        assert sniff_mime(b'<svg xmlns="http://www.w3.org/2000/svg"/>') == "image/svg+xml"

    def test_unknown_binary(self):
        assert sniff_mime(b"\x00\x01\x02\x03") == "application/octet-stream"

    def test_empty(self):
        assert sniff_mime(b"") == "application/octet-stream"

    def test_none_input(self):
        assert sniff_mime(None) == "application/octet-stream"

    def test_bmp_detected(self):
        """bmp 在白名单里，就必须真能被嗅出来（否则文案骗人）。"""
        assert sniff_mime(_bmp()) == "image/bmp"

    def test_random_binary_not_bmp(self):
        """以 BM 开头但 DIB 头长度非法 → 不得误判成 bmp（弱前缀要靠二次确认挡住）。"""
        import struct
        fake = b"BM" + b"\x11\x22\x33\x44" + b"\x00" * 8 + struct.pack("<I", 9999) + b"\x00" * 20
        assert sniff_mime(fake) != "image/bmp"
        assert image_size(fake) is None

    def test_html_lead_detected(self):
        """前导空白 + 大小写混写也必须认出 HTML，否则 denylist 漏防。"""
        assert sniff_mime(b"  <!DOCTYPE HTML><p>x</p>") == "text/html"


class TestImageSize:
    def test_png_size(self):
        assert image_size(_png(30, 20)) == (30, 20)

    def test_gif_size(self):
        assert image_size(_gif(50, 40)) == (50, 40)

    def test_jpeg_size(self):
        assert image_size(_jpeg(70, 60)) == (70, 60)

    def test_non_image_returns_none(self):
        assert image_size(b"%PDF-1.7") is None

    def test_truncated_png_returns_none(self):
        """截断的 PNG 不许猜宽高，否则前端拿到垃圾尺寸。"""
        assert image_size(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4) is None

    def test_truncated_bmp_returns_none(self):
        """截断的 BMP 同理：半截 header 不许读出假尺寸。"""
        assert image_size(_bmp(800, 600)[:23]) is None
        assert image_size(_bmp(800, 600)[:25]) is None

    def test_bmp_top_down_height_abs(self):
        """BMP 高度为负（自上而下存储）→ 取绝对值，宽高对调不影响。"""
        assert image_size(_bmp(800, -600)) == (800, 600)

    def test_bmp_core_header_not_accepted(self):
        """BITMAPCOREHEADER（biSize 是 uint16）不在支持集：宁可 None 也不给假尺寸。"""
        import struct
        core = (b"BM" + struct.pack("<I", 26) + b"\x00" * 8
                + struct.pack("<H", 12) + struct.pack("<H", 800)
                + struct.pack("<H", 600) + struct.pack("<H", 1) + struct.pack("<H", 24))
        assert image_size(core) is None
        assert sniff_mime(core) != "image/bmp"


class TestSniffImageMime:
    def test_whitelist_png(self):
        assert sniff_image_mime(_png()) == "image/png"

    def test_rejects_svg(self):
        """SVG 即使在位图白名单逻辑里也必须被拒（规格 §2-D3）。"""
        with pytest.raises(ValueError) as e:
            sniff_image_mime(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
        assert "暂不支持" in str(e.value)

    def test_rejects_html(self):
        with pytest.raises(ValueError):
            sniff_image_mime(b"<!DOCTYPE html>")

    def test_rejects_pdf(self):
        """PDF 不是图片，走资源库而非 image 格式。"""
        with pytest.raises(ValueError):
            sniff_image_mime(b"%PDF-1.7")

    def test_empty(self):
        with pytest.raises(ValueError) as e:
            sniff_image_mime("")
        assert "不能为空" in str(e.value)
