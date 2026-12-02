"""上传校验与配额（规格 §5、§4）。

覆盖等价类/边界：文件名注入、资源名非法、脚本类、单文件上限、URL scheme。
纯校验部分不碰 DB，只有配额用例需要 session。
"""
import pytest

from app.services.asset_store import (
    check_batch_size,
    sanitize_filename,
    sanitize_asset_name,
    check_single_file_limit,
    project_quota_bytes,
    encode_asset,
)


class TestSanitizeFilename:
    def test_plain(self):
        assert sanitize_filename("avatar.png") == "avatar.png"

    def test_crlf_injection_rejected(self):
        """filename 会进 Content-Disposition，CRLF 即响应头注入（规格 §5-4）。"""
        with pytest.raises(ValueError) as e:
            sanitize_filename('a\r\nX-Injected: 1.png')
        assert "文件名" in str(e.value)

    def test_quote_stripped(self):
        assert '"' not in sanitize_filename('a"b.png')
        assert sanitize_filename('a"b.png') == "ab.png"

    def test_path_traversal_stripped(self):
        assert "/" not in sanitize_filename("../../etc/passwd")
        assert ".." not in sanitize_filename("../../etc/passwd")

    def test_empty_falls_back(self):
        assert sanitize_filename("") == "file"

    def test_truncated_to_255(self):
        assert len(sanitize_filename("a" * 400 + ".png")) == 255


class TestSanitizeAssetName:
    def test_plain(self):
        assert sanitize_asset_name("头像") == "头像"

    def test_latin_and_dash(self):
        assert sanitize_asset_name("my-avatar_1") == "my-avatar_1"

    def test_rejects_space(self):
        with pytest.raises(ValueError):
            sanitize_asset_name("my avatar")

    def test_rejects_too_long(self):
        with pytest.raises(ValueError):
            sanitize_asset_name("a" * 101)

    def test_rejects_empty(self):
        with pytest.raises(ValueError):
            sanitize_asset_name("   ")


class TestCheckSingleFileLimit:
    def test_exactly_at_limit_ok(self):
        check_single_file_limit("a.png", 10 * 1024 * 1024, 10)

    def test_one_byte_over_rejected(self):
        with pytest.raises(ValueError) as e:
            check_single_file_limit("a.png", 10 * 1024 * 1024 + 1, 10)
        assert "10MB" in str(e.value) and "a.png" in str(e.value)


class TestCheckBatchSize:
    def test_at_limit_ok(self):
        check_batch_size(10, 10)

    def test_over_rejected(self):
        with pytest.raises(ValueError) as e:
            check_batch_size(11, 10)
        assert "11" in str(e.value) and "10" in str(e.value)


class TestEncodeAsset:
    def test_png_roundtrip(self):
        import base64
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
        enc = encode_asset(raw)
        assert base64.b64decode(enc) == raw
        assert enc  # 非空

    def test_html_rejected(self):
        with pytest.raises(ValueError) as e:
            encode_asset(b"<!DOCTYPE html><script>x</script>")
        assert "安全" in str(e.value)

    def test_svg_rejected(self):
        with pytest.raises(ValueError):
            encode_asset(b'<svg xmlns="http://www.w3.org/2000/svg"/>')


class TestProjectQuotaBytes:
    async def test_sum_upload_only(self, session):
        """URL 型 size_bytes=0 不占配额。"""
        from app.models.asset import Asset
        session.add(Asset(project_id=1, kind="upload", name="a", mime="image/png",
                          filename="a.png", size_bytes=100, delivery="attachment"))
        session.add(Asset(project_id=1, kind="url", name="b", mime="image/png",
                          filename="b", size_bytes=0, delivery="attachment"))
        session.add(Asset(project_id=2, kind="upload", name="c", mime="image/png",
                          filename="c.png", size_bytes=999, delivery="attachment"))
        await session.flush()
        assert await project_quota_bytes(session, 1) == 100

    async def test_dedupes_same_object_within_project_and_meters_cross_project(self, session):
        """同项目内共用 object_id 只计一次配额；跨项目各自独立计费。"""
        from app.models.asset import Asset
        from app.services.storage import save_object

        payload = b"x" * 256
        obj = await save_object(session, data=payload, mime="text/plain", kind="asset")
        session.add(Asset(project_id=1, kind="upload", name="a1", mime="text/plain",
                          filename="a1.txt", size_bytes=len(payload), delivery="attachment",
                          object_id=obj.id))
        session.add(Asset(project_id=1, kind="upload", name="a2", mime="text/plain",
                          filename="a2.txt", size_bytes=len(payload), delivery="attachment",
                          object_id=obj.id))
        session.add(Asset(project_id=2, kind="upload", name="b1", mime="text/plain",
                          filename="b1.txt", size_bytes=len(payload), delivery="attachment",
                          object_id=obj.id))
        await session.flush()
        assert await project_quota_bytes(session, 1) == 256
        assert await project_quota_bytes(session, 2) == 256

    async def test_empty_project_zero(self, session):
        assert await project_quota_bytes(session, 99999) == 0


# ======================================================================
# 以下为 Task 4 审查（C1/I1/I2）后补的用例；简报原有的 20 例一字未改。
# ======================================================================

from urllib.parse import unquote  # noqa: E402

from app.services.asset_store import (  # noqa: E402
    ascii_fallback_filename, check_quota, content_disposition, decode_asset,
    describe_upload,
)

# str.isspace() 为真的 9 个码位 —— 曾经的静默剥除漏洞（I1）
_EDGE_WS = [0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F]


class TestFilenameControlCharsRejected:
    """控制字符必须**拒绝**，不是静默剥掉（硬约束 1）。

    原实现把 _CTRL_RE 排在 .strip() 之后，而 str.strip() 按 isspace() 剥，
    0x09/0x0A/0x0B/0x0C/0x0D/0x1C/0x1D/0x1E/0x1F 这 9 个码位出现在
    **首尾**时会被静默剥掉。安全结果相同（产物无控制字符）但违反契约。
    """

    @pytest.mark.parametrize("cp", _EDGE_WS)
    @pytest.mark.parametrize("template", ["{c}a.png", "a.png{c}", "a{c}b.png"])
    def test_edge_and_mid_control_chars_rejected(self, cp, template):
        with pytest.raises(ValueError) as e:
            sanitize_filename(template.format(c=chr(cp)))
        assert "文件名" in str(e.value)

    def test_all_ascii_control_chars_rejected(self):
        for cp in range(0x20):
            with pytest.raises(ValueError):
                sanitize_filename(f"a{chr(cp)}b.png")
        with pytest.raises(ValueError):
            sanitize_filename("a\x7fb.png")  # DEL

    def test_spaces_still_normalized_not_rejected(self):
        """纯空白是合法输入（走归一化），不能被误伤成拒绝。"""
        assert sanitize_filename("  a.png  ") == "a.png"
        assert sanitize_filename("   ") == "file"


class TestContentDisposition:
    """C1：头值必须**纯 ASCII**，否则下载即 500。

    Starlette 的 MutableHeaders 用 s.encode("latin-1")，h11 的 bytesify 用
    s.encode("ascii")。CJK(>U+00FF) 在 Starlette 就 UnicodeEncodeError；
    拉丁1 区间字符(Ü/ï) 在 Starlette 静默通过、到 h11 仍是裸高位字节，
    落上响应线成为畸形头。所以「不抛异常」不够，整个头值必须是纯 ASCII。
    """

    NON_ASCII = ["头像.png", "Ünïcode.png", "报告 2024.pdf", "naïve.zip",
                 "🙂.png", "测试 100%.txt", "日本語のファイル.txt"]

    @pytest.mark.parametrize("name", ["a.png", "avatar.png", "a b.png"] + NON_ASCII)
    def test_value_is_pure_ascii(self, name):
        """最关键的不变量：Starlette(latin-1) 与 h11(ascii) 都必须接受。"""
        value = content_disposition(name)
        assert value.isascii(), f"non-ascii header value: {value!r}"
        # 真跑一遍两个编码器，别只断言 isascii()
        import h11
        from starlette.datastructures import MutableHeaders
        h11._headers.bytesify(value)
        headers = MutableHeaders(raw=[])
        headers["content-disposition"] = value

    @pytest.mark.parametrize("name", NON_ASCII)
    def test_filename_star_roundtrips_original(self, name):
        """filename* 必须能无损还原真实文件名（percent-encoding 正确）。"""
        value = content_disposition(name)
        assert "filename*=UTF-8''" in value
        ext = value.split("filename*=UTF-8''", 1)[1]
        assert unquote(ext) == name
        assert ext.isascii()

    @staticmethod
    def _quoted_segment(value):
        """抠出 filename="..." 里的内容（不含分隔引号）。

        不能直接断言 '"' not in value —— 引号正是 quoted-string 的定界符，
        合法存在于头值里。真正的不变量是「引号无法从文件名里逃逸出去」，
        即段内没有引号/反斜杠/CRLF，且段数恰好为 1。
        """
        assert value.count('filename="') == 1, value
        start = value.index('filename="') + len('filename="')
        end = value.index('"', start)
        return value[start:end]

    @pytest.mark.parametrize("name", NON_ASCII)
    def test_ascii_fallback_readable_not_percent_soup(self, name):
        fb = ascii_fallback_filename(name)
        assert fb.isascii() and fb
        # 真正的「% 一串」判定：不是把 fallback 拿去 percent-decode 看，
        # 而是它必须保留 ASCII 骨架（尤其扩展名，OS 靠它关联文件类型）
        assert not fb.startswith("."), f"dotfile fallback: {fb!r}"
        assert fb.strip("._ "), f"meaningless fallback: {fb!r}"
        if "." in sanitize_filename(name):
            assert "." in fb, f"lost extension: {name!r} -> {fb!r}"

    def test_pure_ascii_output_unchanged(self):
        """纯 ASCII 走老路径，输出与历史行为逐字节相同（不做无谓变更）。"""
        assert content_disposition("a.png") == 'attachment; filename="a.png"'
        assert content_disposition("a b.png") == 'attachment; filename="a b.png"'

    def test_quote_in_name_cannot_escape_quoted_string(self):
        """引号在 sanitize 阶段就被剥掉，压根到不了拼头这步。"""
        value = content_disposition('带"引号".png')
        assert value.isascii()
        segment = self._quoted_segment(value)
        for ch in '"\r\n\\':
            assert ch not in segment, f"{ch!r} leaked into quoted-string: {segment!r}"
        # 真实名字里的引号确实没了（不是被编码，而是被剥离）
        assert sanitize_filename('带"引号".png') == "带引号.png"

    @pytest.mark.parametrize("payload", [
        'a\r\nX-Injected: 1.png', "a\nb.png", "a\rb.png", "a\x00b.png",
    ])
    def test_crlf_injection_never_reaches_header(self, payload):
        """注入载荷必须在 sanitize 阶段就被拒，到不了拼头这一步。"""
        with pytest.raises(ValueError):
            content_disposition(payload)

    def test_crlf_cannot_be_smuggled_via_delivery(self):
        """delivery 来自 DB，脏值原样拼进去就是第二个注入面。"""
        for bad in ["attachment\r\nX-Evil: 1", "inline; x=1", "", None, "ATTACHMENT"]:
            with pytest.raises(ValueError):
                content_disposition("a.png", bad)

    @pytest.mark.parametrize("delivery", ["attachment", "inline"])
    def test_delivery_allowlist(self, delivery):
        assert content_disposition("a.png", delivery).startswith(delivery + ";")

    @pytest.mark.parametrize("raw", [None, "", "   ", "头像", "../../etc/passwd",
                                    '带"引号".png', "a" * 400 + ".png"])
    def test_never_raises_and_never_non_ascii(self, raw):
        """净化 + 拼头在下载路径上，不该因文件名而 500。"""
        value = content_disposition(raw)
        assert value.isascii()
        segment = self._quoted_segment(value)
        for ch in '"\r\n\\\x00\x7f':
            assert ch not in segment, f"{ch!r} in {segment!r}"


class TestCheckQuota:
    """I2：唯一的配额闸门，简报与任务 5 的测试块都漏了它。

    规格 §10.1-1：配额边界正反向。关键是 `>` 与 `>=` 必须能区分 ——
    写成 `>=` 会把「恰好用满」误判成超限，而仓库里没有别的用例能抓到。
    """

    @staticmethod
    async def _seed(session, used_mb, project_id=7):
        from app.models.asset import Asset
        session.add(Asset(project_id=project_id, kind="upload", name="big",
                          mime="image/png", filename="big.png",
                          size_bytes=used_mb * 1024 * 1024, delivery="attachment"))
        await session.flush()

    async def test_exactly_at_limit_ok(self, session):
        """used + incoming == limit 必须放行（证明是 `>` 不是 `>=`）。"""
        await self._seed(session, 200)
        await check_quota(session, 7, 0, 200)                 # 用满但不新增
        await self._seed(session, 199, project_id=8)
        await check_quota(session, 8, 1024 * 1024, 200)        # 199MB + 1MB = 200MB
        await self._seed(session, 0, project_id=10)
        await check_quota(session, 10, 200 * 1024 * 1024, 200)  # 空项目 + 恰好 200MB

    async def test_one_byte_over_limit_rejected(self, session):
        await self._seed(session, 200)
        with pytest.raises(ValueError):
            await check_quota(session, 7, 1, 200)              # 超 1 字节
        with pytest.raises(ValueError):
            await check_quota(session, 7, 200 * 1024 * 1024 + 1, 200)  # 空项目超 1 字节

    async def test_spec_boundary_199mb_plus_1_5mb_ok(self, session):
        """规格 §10.1-1 正向：199MB 存量 + 1MB 增量 = 恰好 200MB 放行。"""
        await self._seed(session, 199)
        await check_quota(session, 7, 1024 * 1024, 200)

    async def test_spec_boundary_over_quota_message(self, session):
        """规格 §10.1-1 反向：201MB 存量 + 1KB 增量被拒，文案含「上限」与当前用量。"""
        await self._seed(session, 201)
        with pytest.raises(ValueError) as e:
            await check_quota(session, 7, 1024, 200)
        msg = str(e.value)
        assert "上限" in msg
        assert "201MB" in msg, msg
        assert "项目资源已用" in msg

    async def test_url_kind_does_not_consume_quota(self, session):
        """URL 型不占配额，所以它不该把项目推到超限。"""
        from app.models.asset import Asset
        session.add(Asset(project_id=9, kind="url", name="u", mime="image/png",
                          filename="u", size_bytes=0, delivery="attachment"))
        await session.flush()
        await check_quota(session, 9, 200 * 1024 * 1024, 200)


class TestDecodeAsset:
    """I2：畸形 base64 必须归一为 ValueError，否则路由漏接 → 500。"""

    @pytest.mark.parametrize("bad", [
        "!!!!", "a" * 5, "YWJj=", "YWJ", "中文", "not base64 at all",
    ])
    def test_malformed_raises_value_error(self, bad):
        with pytest.raises(ValueError) as e:
            decode_asset(bad)
        assert "base64" in str(e.value)

    def test_roundtrip(self):
        import base64
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
        assert decode_asset(base64.b64encode(raw).decode("ascii")) == raw

    def test_valid_padded_input_is_not_malformed(self):
        """回归：'YWJjZA==' 是 b'abcd' 的合法编码，不能被误判成畸形。"""
        assert decode_asset("YWJjZA==") == b"abcd"


class TestDescribeUpload:
    """I2：CT 一律以嗅探为准，且宽高不得越界（否则 MySQL DataError → 500）。"""

    PNG_HDR = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"

    def test_png_dimensions(self):
        raw = self.PNG_HDR + (100).to_bytes(4, "big") + (200).to_bytes(4, "big") + b"\x00" * 8
        assert describe_upload(raw) == ("image/png", (100, 200))

    def test_non_image_has_no_dimensions(self):
        mime, dims = describe_upload(b'{"k":"v"}')
        assert not mime.startswith("image/")
        assert dims is None

    def test_ct_ignores_extension_and_client_type(self):
        """文件名/扩展名说 png、内容是 HTML → mime 必须听嗅探的。"""
        mime, dims = describe_upload(b"<!DOCTYPE html><script>x</script>")
        assert mime == "text/html"
        assert dims is None

    @pytest.mark.parametrize("w,h", [(0, 0), (10**9, 200), (200, 10**9)])
    def test_absurd_dimensions_become_none_not_500(self, w, h):
        raw = self.PNG_HDR + w.to_bytes(4, "big") + h.to_bytes(4, "big")
        assert describe_upload(raw)[1] is None

    def test_truncated_png_has_no_dimensions(self):
        assert describe_upload(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4)[1] is None
