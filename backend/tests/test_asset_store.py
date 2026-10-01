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

    async def test_empty_project_zero(self, session):
        assert await project_quota_bytes(session, 99999) == 0
