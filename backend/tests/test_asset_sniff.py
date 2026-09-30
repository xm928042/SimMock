"""资源类型嗅探：magic number 优先，不信扩展名（规格 §5-2、§3.1）。

覆盖等价类：真图片 / 伪装扩展名 / 脚本类 / 未知二进制 / 空输入。
"""
import pytest

from app.services.asset_sniff import (
    SCRIPT_MIME_DENYLIST, image_size, sniff_image_mime, sniff_mime,
)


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


# 用户可见文案，规格 §9 逐字。断言逐字相等而不是 in，
# 否则 mime 从 text/html 退化成 text/plain 时测试照样绿 —— 而那正是
# 「承诺落空」的表现（C2/I4 都是这样逃掉的）。
_WHITELIST_HINT = "png / jpeg / gif / webp / bmp / ico"


def _expected_reject(mime: str) -> str:
    return f"暂不支持 {mime}，可用：{_WHITELIST_HINT}"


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

    def test_bom_html_detected(self):
        """UTF-8 BOM 不能让 HTML 逃过拒绝。

        bytes.lstrip() 无参只剥 ASCII 空白，剥不掉 \\xef\\xbb\\xbf；
        Windows 编辑器存的 HTML 正是这个形态。
        """
        assert sniff_mime(b"\xef\xbb\xbf<!DOCTYPE html><p>x") == "text/html"

    def test_bom_svg_detected(self):
        """BOM 也不能让 SVG 逃逸（SVG 可带 script，浏览器会执行）。"""
        data = b"\xef\xbb\xbf" + b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        assert sniff_mime(data) == "image/svg+xml"

    def test_bom_then_whitespace(self):
        """BOM 与空白任意次序出现都要剥（编辑器拼接、模板渲染都常见）。"""
        assert sniff_mime(b"  \r\n\xef\xbb\xbf  <!doctype html>") == "text/html"

    def test_xhtml_detected(self):
        """带 <html> 的 XML 声明 → xhtml，必须命中 denylist 而非落到 text/plain。"""
        data = b'<?xml version="1.0"?><!DOCTYPE html><html><body><script>x</script>'
        assert sniff_mime(data) == "application/xhtml+xml"

    def test_xsl_detected(self):
        """带 <?xml-stylesheet?> 的 XML → XSLT，能在浏览器里执行脚本。"""
        data = b'<?xml-stylesheet type="text/xsl" href="e.xsl"?><root/>'
        assert sniff_mime(data) == "application/xslt+xml"

    def test_plain_xml_detected(self):
        data = b'<?xml version="1.0"?><root><item/></root>'
        assert sniff_mime(data) == "application/xml"

    def test_denylist_all_reachable(self):
        """denylist 六项都必须有 sniff_mime 的产出路径。

        死条目 = denylist 判断形同虚设，改名成 .png 的 .html 会被静默存库。
        这条测试是 C1 那类缺陷（只修了 6 项中的 1 项）的通用看守。
        """
        probes = {
            "text/html": b"<!DOCTYPE html><script>x</script>",
            "image/svg+xml": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
            "application/xhtml+xml": b'<?xml version="1.0"?><html><body><script>x</script>',
            "application/xml": b'<?xml version="1.0"?><root/>',
            "application/xslt+xml": b'<?xml-stylesheet type="text/xsl" href="a.xsl"?><r/>',
        }
        produced = {sniff_mime(d) for d in probes.values()}
        # text/xml 不产出：XML 家族一律细分到更精确的 application/xml，
        # 两者都在 denylist 里，行为等价，保留在集合里只是兼容既有引用。
        assert probes.keys() <= produced
        for mime in probes:
            assert mime in SCRIPT_MIME_DENYLIST

    def test_cjk_text_not_binary(self):
        """中文是日常上传物：窗口末尾切在汉字中间不能判成二进制。

        必须构造得**超过 256 字节窗口**才有意义 —— 数据不足窗口时
        head 就是整份数据、末尾没有截断点，退回严格 decode() 也照样绿。
        这里的 250 个 ASCII 让末尾 6 字节落在「中文内容」的多字节序列中间。
        """
        data = b"a" * 250 + "中文内容".encode()
        assert len(data) > 256
        assert data[256:257] != b"\x00"
        assert sniff_mime(data) == "text/plain"

    def test_cjk_boundary_sweep(self):
        """把 ASCII 前缀长度扫一遍，确保任一落点都不误判。

        单点用例只能覆盖一个落点；扫 200 个落点才能证明这不是巧合。
        """
        for pad in range(200, 260):
            assert sniff_mime(b"a" * pad + "中文内容".encode()) == "text/plain", pad

    def test_real_binary_still_rejected(self):
        """修 CJK 误伤不能把闸门放宽成什么都算文本。

        注意别拿带已知 magic 的样本当反例 —— PK\\x03\\x04 会被 magic 表先命中
        判成 application/zip，走不到文本闸门，用它做反例只会测错东西。
        反例要选「没有 magic、但字节非法」的那类。
        """
        # 含 NUL → 二进制
        assert sniff_mime(b"\x00\x01\x02\x03") == "application/octet-stream"
        # 非法 UTF-8 起始字节 → 二进制（无 NUL，但解码不合法）
        assert sniff_mime(b"key=" + b"\xff\xfe\xfd") == "application/octet-stream"
        # 非法字节落在窗口**之内**（非法字节必须在 0..256 内，否则压根看不见）
        assert sniff_mime(b"\x80\x81 broken utf8" + b"a" * 300) == "application/octet-stream"

    def test_markup_after_64_bytes_detected(self):
        """带 XML 声明 + 长注释的 SVG：标记落在 64 字节之后也要认出来。"""
        data = b'<?xml version="1.0"?>\n<!--' + b"x" * 120 + b'-->\n<svg xmlns="http://www.w3.org/2000/svg"/>'
        assert sniff_mime(data) == "image/svg+xml"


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
        """截断的 PNG 不许猜宽高，否则前端拿到垃圾尺寸。

        23 字节这条是 len<24 闸门的真正看守：删掉闸门会读出 (30, 4660) 的假高度。
        12 字节那条守的是「连 IHDR 都不全」，两者是不同的失败模式，都留。
        """
        assert image_size(_png(30, 0x123456)[:23]) is None
        assert image_size(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4) is None

    def test_truncated_gif_returns_none(self):
        """9 字节 GIF（宽到齐、高只差一半）：删掉 len<10 闸门会读出 (50, 40)。"""
        assert image_size(_gif(50, 40)[:9]) is None

    def test_truncated_bmp_returns_none(self):
        """截断的 BMP 同理：半截 header 不许读出假尺寸。"""
        assert image_size(_bmp(800, 600)[:23]) is None
        assert image_size(_bmp(800, 600)[:25]) is None

    def test_zero_dimension_returns_none(self):
        """0 宽/0 高是脏数据，不是合法尺寸（闸门 `if w and h` 的看守）。"""
        assert image_size(_bmp(0, 600)) is None
        assert image_size(_bmp(800, 0)) is None
        assert image_size(_png(0, 20)) is None
        assert image_size(_png(30, 0)) is None
        assert image_size(_gif(0, 40)) is None
        assert image_size(_gif(50, 0)) is None

    def test_oversized_dimension_returns_none(self):
        """超上限的宽高必须丢弃。

        下游 Asset.width 是 Column(Integer)（MySQL 有符号 INT 上限 2147483647），
        越界抛 DataError 而非 IntegrityError，路由 except 接不住 → 500 逃逸。
        PNG 是 uint32 直出，BMP 的 abs(INT32_MIN) 仍是 2147483648，两者都要挡。
        """
        assert image_size(_png(0xFFFFFFFF, 0xFFFFFFFF)) is None
        assert image_size(_png(65536, 100)) is None
        assert image_size(_png(100, 65536)) is None
        assert image_size(_bmp(-2 ** 31, 600)) is None      # abs(INT32_MIN) 越界
        assert image_size(_bmp(800, -2 ** 31)) is None
        assert image_size(_bmp(65536, 600)) is None

    def test_max_dimension_boundary_accepted(self):
        """上限本身合法：65535 是 GIF uint16 的最大值，也是统一口径的边界。"""
        assert image_size(_png(65535, 65535)) == (65535, 65535)
        assert image_size(_gif(65535, 65535)) == (65535, 65535)
        assert image_size(_bmp(65535, 65535)) == (65535, 65535)

    def test_jpeg_dimension_boundary(self):
        """JPEG 的 SOFn 宽高是 uint16，天生 ≤65535，上限边界必须放行。

        注意这里没有「JPEG 超上限」的用例可写：字段只有 2 字节，
        构造不出 >65535 的值。JPEG 走的是同一个 _dims 闸门（代码路径可见），
        边界值放行即证明闸门没有把它误杀。
        """
        import struct
        body = (b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9
                + b"\xff\xc0" + b"\x00\x11\x08"
                + struct.pack(">H", 65535) + struct.pack(">H", 65535)
                + b"\x03" + b"\x00" * 9)
        assert image_size(body) == (65535, 65535)

    def test_truncated_jpeg_returns_none(self):
        """截断的 JPEG：找不到 SOFn 就返回 None，不许沿用残留字节当宽高。"""
        assert image_size(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00") is None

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
        """逐字断言文案：mime 从 text/html 退化成 text/plain 时必须变红。

        用 pytest.raises 不带断言的话，抛任何 ValueError 都算绿 ——
        而 C2（BOM 逃逸）恰恰就是抛了 ValueError 但 mime 报错了。
        """
        with pytest.raises(ValueError) as e:
            sniff_image_mime(b"<!DOCTYPE html>")
        assert str(e.value) == _expected_reject("text/html")

    def test_rejects_pdf(self):
        """PDF 不是图片，走资源库而非 image 格式。"""
        with pytest.raises(ValueError) as e:
            sniff_image_mime(b"%PDF-1.7")
        assert str(e.value) == _expected_reject("application/pdf")

    def test_whitelist_hint_wording(self):
        """白名单提示文案是用户可见口径，逐字钉住（含全角冒号与分隔斜杠）。"""
        with pytest.raises(ValueError) as e:
            sniff_image_mime(b"\x00\x01\x02\x03")
        msg = str(e.value)
        assert "暂不支持 application/octet-stream" in msg
        assert "可用：png / jpeg / gif / webp / bmp / ico" in msg

    def test_rejects_xhtml(self):
        """XHTML 带 <script>，必须被拒且 mime 报得准。"""
        data = b'<?xml version="1.0"?><html><body><script>x</script>'
        with pytest.raises(ValueError) as e:
            sniff_image_mime(data)
        assert str(e.value) == _expected_reject("application/xhtml+xml")

    def test_rejects_xsl(self):
        data = b'<?xml-stylesheet type="text/xsl" href="a.xsl"?><r/>'
        with pytest.raises(ValueError) as e:
            sniff_image_mime(data)
        assert str(e.value) == _expected_reject("application/xslt+xml")

    def test_rejects_plain_xml(self):
        data = b'<?xml version="1.0"?><root><item/></root>'
        with pytest.raises(ValueError) as e:
            sniff_image_mime(data)
        assert str(e.value) == _expected_reject("application/xml")

    def test_rejects_bom_html(self):
        """BOM 变体也要走同一文案（用户看到的是同一句解释）。"""
        with pytest.raises(ValueError) as e:
            sniff_image_mime(b"\xef\xbb\xbf<!DOCTYPE html>")
        assert str(e.value) == _expected_reject("text/html")

    def test_empty(self):
        with pytest.raises(ValueError) as e:
            sniff_image_mime("")
        assert "不能为空" in str(e.value)
