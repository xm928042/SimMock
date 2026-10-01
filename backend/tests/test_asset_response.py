"""图片/资源响应的解析（规格 §6）。运行时与预览端点共用这一份。

**test_jpeg_declared_as_png 是本文件最重要的一条**：
nosniff 下声明 mime 与真实字节不符 → 浏览器直接不渲染（而不是"猜出来能显示"）。
所以 CT 一律以 magic number 为准，data: URI 声明的 mime 只做交叉校验。

**64KB 上限的判定是「排他」的**：`INLINE_MAX_BYTES` 是**首个被拒**的字节数，
不是「最后一个被接受的字节数」。理由见 `INLINE_MAX_BYTES` 的定义处注释
（规格 §10.1-11「内联 65535B / 65536B → 前者成功，后者 400」）。计划原文的
`len(raw) > INLINE_MAX_BYTES` 恰好差一个字节，会让 65536 通过 —— 那是假的闸门。

⚠️ 本文件里凡「跨协议 / 跨形态」的用例都必须**断到消息文本**而不是只断「抛错」：
本文件有多条用例的**拒绝路径不同、结果同样是非图片 ValueError**（嗅探白名单、
脚本类 denylist、base64 非法），只断 raises 会让「判据比它要防的更窄」，
变异测试直接失效。

断言清单（`pytest --collect-only` 实测 67 条；改动时一起改，别让清单漂移）：
`TestParseImageBody` 10 · `TestInlineLimitBoundary` 8 · `TestRuntimeGate` 4 ·
`TestBase64Tolerance` 5 · `TestSniffRejection` 5 · `TestDimensions` 6 ·
`TestDeclaredMime` 3 · `TestImageResponseShape` 2 · `TestParseRedirectBody` 9 ·
`TestSharedWithAssetRefs` 2 · `TestSaveTimeGate` 13

**变异测试 31 条：KILLED 27 / 等价变异 4**（M12、M13、M17、M25a —— 每一条都有一条
KILLED 的「真·同款变异」作伴证，对照表见任务 8 报告）。
"""

from __future__ import annotations

import base64

import pytest

from app.schemas.example import ExampleCreate, ExampleUpdate
from app.services.asset_response import (
    EMPTY_BODY_MSG, INLINE_MAX_BYTES, INLINE_MAX_TEXT_CHARS, INLINE_TOO_LARGE_MSG,
    INVALID_BASE64_MSG, ImageResponse, check_inline_text_len, parse_image_body,
    parse_redirect_body,
)

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9 + \
       b"\xff\xc0\x00\x11\x08\x00\x06\x00\x07\x03" + b"\x00" * 9 + b"\xff\xd9"
B64_PNG = base64.b64encode(PNG).decode()
B64_JPEG = base64.b64encode(JPEG).decode()

# 头是 12 字节的 RIFF/WEBP：image_size 只认 png/gif/jpeg/bmp，webp 返回 None。
# 这不是「格式不支持」，而是本项目刻意不引图像库（见 asset_sniff 模块 docstring）。
WEBP = b"RIFF" + (4).to_bytes(4, "little") + b"WEBP" + b"VP8 "
GIF = b"GIF89a" + (5).to_bytes(2, "little") + (7).to_bytes(2, "little") + b"\x00" * 9
# BMP：14 字节文件头（其中 data[14:18] 是 DIB 头长度，必须是 40）+
# BITMAPINFOHEADER。宽高在 18/22，是有符号 int32。
BMP = (b"BM" + (58).to_bytes(4, "little") + b"\x00" * 4 + (14).to_bytes(4, "little")
       + (40).to_bytes(4, "little")
       + (9).to_bytes(4, "little", signed=True) + (11).to_bytes(4, "little", signed=True)
       + b"\x00" * 4 + b"\x00" * 24)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _png_of_size(n: int) -> bytes:
    """恰好 n 字节、以 PNG magic 开头、头 24 字节里带合法 IHDR 的载荷。

    宽高填 3x2，与 `PNG` fixture 同一组值：`image_size` 必须读得出 (3, 2)，
    免得「嗅探过了但尺寸读不出」被误判成正常。
    """
    head = (b"\x89PNG\r\n\x1a\n"
            + bytes.fromhex("0000000D4948445200000003000000020806000000"))
    assert len(head) == 29
    return head[:n] if n <= len(head) else head + b"\x00" * (n - len(head))


class TestParseImageBody:
    def test_data_uri_png(self):
        r = parse_image_body(f"data:image/png;base64,{B64_PNG}")
        assert r.mime == "image/png"
        assert r.data == PNG
        assert r.width == 3 and r.height == 2

    def test_bare_base64_png(self):
        r = parse_image_body(B64_PNG)
        assert r.mime == "image/png"

    def test_jpeg_declared_as_png(self):
        """⚠️ 核心用例：声明 png、实际 JPEG → 必须派发 image/jpeg。"""
        r = parse_image_body(f"data:image/png;base64,{B64_JPEG}")
        assert r.mime == "image/jpeg"
        assert r.data == JPEG

    def test_declared_svg_but_bytes_png(self):
        """声明 svg、实际 PNG → 以嗅探为准，仍放行（字节是安全的位图）。"""
        r = parse_image_body(f"data:image/svg+xml;base64,{B64_PNG}")
        assert r.mime == "image/png"

    def test_declared_png_but_bytes_svg_rejected(self):
        """⚠️ 反向：声明 png、实际 SVG → 必须拒（否则在自己站点上开 XSS）。"""
        svg = base64.b64encode(
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        ).decode()
        with pytest.raises(ValueError) as e:
            parse_image_body(f"data:image/png;base64,{svg}")
        assert "暂不支持" in str(e.value)

    def test_whitespace_tolerated(self):
        assert parse_image_body(f"  {B64_PNG}\n").mime == "image/png"

    def test_empty(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("")
        assert str(e.value) == EMPTY_BODY_MSG
        assert "不能为空" in str(e.value)

    def test_invalid_base64(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("!!!not base64!!!")
        assert "base64" in str(e.value)

    def test_over_inline_limit(self):
        """超过 64KB 上限（保存时与运行时各查一次，规格 §6）。"""
        big = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * (INLINE_MAX_BYTES)).decode()
        with pytest.raises(ValueError) as e:
            parse_image_body(big)
        assert "64KB" in str(e.value)

    def test_just_under_limit_ok(self):
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * (INLINE_MAX_BYTES - 64)
        assert parse_image_body(base64.b64encode(raw).decode()).mime == "image/png"


class TestInlineLimitBoundary:
    """规格 §10.1-11：内联 65535B 成功 / 65536B 400（保存时与运行时各测一次）。

    这组是**上界夹逼**用例。计划原文的 `>` 比这里的 `<` 差一个字节，
    而 `test_just_under_limit_ok`（-64B）根本夹不住它 —— 差一个字节的闸门
    只有边界用例能杀掉。
    """

    def test_runtime_exactly_at_limit_is_rejected(self):
        """恰好 INLINE_MAX_BYTES 字节 → 拒（所以上限是排他的）。"""
        assert len(_png_of_size(INLINE_MAX_BYTES)) == INLINE_MAX_BYTES
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(_png_of_size(INLINE_MAX_BYTES)))
        assert "64KB" in str(e.value)

    def test_runtime_one_byte_under_limit_is_accepted(self):
        """恰好 INLINE_MAX_BYTES - 1 字节 → 放行。与上一条合成完整夹逼。"""
        raw = _png_of_size(INLINE_MAX_BYTES - 1)
        assert len(raw) == INLINE_MAX_BYTES - 1
        assert parse_image_body(_b64(raw)).mime == "image/png"

    def test_limit_constant_is_64kib(self):
        assert INLINE_MAX_BYTES == 64 * 1024

    def test_text_threshold_matches_byte_threshold(self):
        """base64 文本阈值必须**由字节阈值算出来**，不是另写一个魔数。

        用「超过阈值的最小合法 base64 文本解码后一定 ≥ INLINE_MAX_BYTES」
        来锁：这条恒真的写法（只断言两者相差某个因子）改坏实现不会红，
        所以断言的是**可解码性 + 字节下界**这两个可观测事实。
        """
        assert INLINE_MAX_TEXT_CHARS == 4 * ((INLINE_MAX_BYTES - 1 + 2) // 3)
        # 阈值之上一个最小步长（+4 才是下一个合法 base64 长度）
        over = _b64(_png_of_size(INLINE_MAX_BYTES + 1))
        assert len(over) > INLINE_MAX_TEXT_CHARS
        assert len(base64.b64decode(over, validate=True)) >= INLINE_MAX_BYTES
        # 阈值之内能放下最大合法载荷
        at = _b64(_png_of_size(INLINE_MAX_BYTES - 1))
        assert len(at) == INLINE_MAX_TEXT_CHARS
        assert len(base64.b64decode(at, validate=True)) < INLINE_MAX_BYTES

    def test_save_time_check_rejects_at_threshold_plus_step(self):
        """保存时按文本长度拒：阈值本身放行，阈值+4 拒（夹逼）。"""
        check_inline_text_len(_b64(_png_of_size(INLINE_MAX_BYTES - 1)))
        with pytest.raises(ValueError) as e:
            check_inline_text_len(_b64(_png_of_size(INLINE_MAX_BYTES + 1)))
        assert "64KB" in str(e.value)

    def test_save_time_check_ignores_data_uri_prefix(self):
        """⚠️ data: 前缀（22 字符）**不得**算进载荷长度。

        计划原文写的是 `len(response_body or "")` —— 那会把
        `data:image/png;base64,` 的 22 字符算进限额，于是恰好 65535 字节的
        **合法**图片（文本 87380 字符 + 前缀）被判超限，用户贴一张合规图就被拒。
        这是「判据比它要防的东西更窄」的反向形态：误拒合法输入。
        """
        body = f"data:image/png;base64,{_b64(_png_of_size(INLINE_MAX_BYTES - 1))}"
        check_inline_text_len(body)  # 不抛 = 合法载荷放行

    def test_save_time_check_ignores_wrapping_whitespace(self):
        """MIME 换行的 base64 也不该被前缀/空白撑出限额。"""
        payload = _b64(_png_of_size(INLINE_MAX_BYTES - 1))
        wrapped = "\r\n".join(payload[i:i + 64] for i in range(0, len(payload), 64))
        check_inline_text_len(wrapped)

    def test_save_time_check_ignores_non_image_formats(self):
        """只对 image 形态有意义；解析层只提供长度闸门，格式判定不在这里。"""
        check_inline_text_len(None)
        check_inline_text_len("")
        check_inline_text_len("asset:12")


class TestRuntimeGate:
    """运行时只设**一道**闸门（解码后的字节数），刻意不设解码前的文本预闸门。

    理由见 `asset_response` 模块 docstring 的最后一段：文本预闸门与字节闸门
    口径等价，加上前者会让后者**永远不可达**，于是「字节闸门」变成一条
    无人看守的死代码 —— 那正是「断言看起来在验某条不变量、实际什么都没验」
    的形态。两条错误文案相同，所以少一道闸门不改变对外行为。

    本类把「不可达」这件事变成**可观测断言**：两条用例合起来说明
    「超限 + 合法」与「超限 + 非法」分别落到哪条文案上。
    """

    def test_huge_valid_payload_reports_limit(self):
        big = _b64(_png_of_size(INLINE_MAX_BYTES * 4))
        with pytest.raises(ValueError) as e:
            parse_image_body(big)
        assert str(e.value) == INLINE_TOO_LARGE_MSG

    def test_huge_invalid_payload_reports_base64_not_limit(self):
        """又长又非法 → base64 文案（不是 64KB 文案）。

        这是「运行时没有文本预闸门」的**可观测推论**：加了预闸门这条会红。
        反过来若把它写成「断 ValueError 即可」，加预闸门与不加都绿，
        判据就比它要防的更窄了。
        """
        junk = "!" * (INLINE_MAX_TEXT_CHARS * 3)
        with pytest.raises(ValueError) as e:
            parse_image_body(junk)
        assert str(e.value) == INVALID_BASE64_MSG
        assert "64KB" not in str(e.value)

    def test_error_messages_never_echo_payload(self):
        """错误文案不得回显载荷（AGENTS.md：不整页倾倒、不泄露内容）。"""
        secret = "SECRETPAYLOAD"
        for body in (secret, f"data:image/png;base64,{secret}",
                     _b64(_png_of_size(INLINE_MAX_BYTES * 2))):
            with pytest.raises(ValueError) as e:
                parse_image_body(body)
            msg = str(e.value)
            assert secret not in msg
            assert "Traceback" not in msg
            assert len(msg) < 200

    def test_all_failures_are_value_error(self):
        """失败一律 ValueError —— 调用方据此转 400/500，不要新造异常类。

        判据：把 `ValueError` 换成自定义异常，这组会红。
        """
        for body in (None, "", "!!!", "asset:1", "data:image/png,AA",
                     _b64(_png_of_size(INLINE_MAX_BYTES * 2))):
            with pytest.raises(ValueError):
                parse_image_body(body)


class TestBase64Tolerance:
    def test_wrapped_base64_accepted(self):
        """MIME 换行的 base64 合法：规格 §6 的典型来源就是前置步骤捕获的值。"""
        payload = _b64(PNG)
        wrapped = "\n".join(payload[i:i + 8] for i in range(0, len(payload), 8))
        assert parse_image_body(wrapped).data == PNG

    def test_non_base64_data_uri_rejected_with_base64_message(self):
        """`data:image/png,AAAA`（RFC 2397 的非 base64 形态）不是我们要的形态。

        断**消息文本**：若把正则的 `;base64` 改成可选，这个输入会一路走到
        嗅探白名单再以「暂不支持 application/octet-stream」被拒 ——
        仍然 raises，所以只断 raises 的测试抓不住那个变异。
        """
        with pytest.raises(ValueError) as e:
            parse_image_body("data:image/png,AAAA")
        assert "base64" in str(e.value)

    def test_data_uri_without_comma_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("data:image/png;base64")
        assert "base64" in str(e.value)

    def test_space_only_body_is_empty_error(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("   \n\t ")
        assert str(e.value) == EMPTY_BODY_MSG

    def test_none_body(self):
        with pytest.raises(ValueError) as e:
            parse_image_body(None)
        assert str(e.value) == EMPTY_BODY_MSG


class TestSniffRejection:
    def test_html_bytes_rejected(self):
        """改名成 .png 的 HTML：magic 嗅探必须识破（否则在自己站点上开 XSS）。"""
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(b"<!doctype html><html><script>alert(1)</script></html>"))
        assert "暂不支持" in str(e.value)

    def test_plain_text_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(b"hello world"))
        assert "暂不支持" in str(e.value)

    def test_error_message_lists_whitelist(self):
        """规格 §9：文案必须带可用类型清单。"""
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(b"hello world"))
        msg = str(e.value)
        assert "暂不支持 text/plain" in msg
        assert "png / jpeg / gif / webp / bmp / ico" in msg

    def test_declared_text_html_but_bytes_png_allowed(self):
        """声明 text/html、字节是 PNG → 放行（响应 CT 由嗅探决定，无 XSS 面）。"""
        r = parse_image_body(f"data:text/html;base64,{B64_PNG}")
        assert r.mime == "image/png"

    def test_xml_with_script_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(b'<?xml version="1.0"?><x:script xmlns:x="u">1</x:script>'))
        assert "暂不支持" in str(e.value)


class TestDimensions:
    def test_png_dimensions(self):
        r = parse_image_body(B64_PNG)
        assert (r.width, r.height) == (3, 2)

    def test_gif_dimensions(self):
        r = parse_image_body(_b64(GIF))
        assert r.mime == "image/gif"
        assert (r.width, r.height) == (5, 7)

    def test_bmp_dimensions_abs(self):
        """BMP 宽高是有符号 int32，自上而下的负高度取绝对值。"""
        r = parse_image_body(_b64(BMP))
        assert r.mime == "image/bmp"
        assert (r.width, r.height) == (9, 11)

    def test_webp_has_no_dimensions(self):
        """⚠️ 规格 §7 与任务 1 交接单都点明：webp/ico 的 size 是 None。

        「mime 有值但宽高为 None」是**正常形态**，下游不得假设宽高必有。
        """
        r = parse_image_body(_b64(WEBP))
        assert r.mime == "image/webp"
        assert r.width is None and r.height is None

    def test_truncated_png_has_no_dimensions(self):
        """截断到不足 24 字节 → 尺寸读不出，但 mime 仍由 magic 判定为 png。"""
        r = parse_image_body(_b64(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4))
        assert r.mime == "image/png"
        assert (r.width, r.height) == (None, None)

    def test_absurd_dimensions_rejected_by_size_parser(self):
        """宽高超 65535 → image_size 返回 None，**不**抛错也不返回错值。

        判据：返回 None 而不是 (70000, 2)。只断「不抛错」的话，把
        `_dims` 的上限删掉也能过 —— 那样脏数据会一路进 Asset.width 列。
        """
        raw = (b"\x89PNG\r\n\x1a\n"
               + bytes.fromhex("0000000D49484452")
               + (70000).to_bytes(4, "big") + (2).to_bytes(4, "big")
               + b"\x08\x06\x00\x00\x00")
        r = parse_image_body(_b64(raw))
        assert r.mime == "image/png"
        assert (r.width, r.height) == (None, None)


class TestDeclaredMime:
    def test_declared_mime_exposed_normalized(self):
        """声明 mime 归一化后回传给调用方做交叉校验（任务 9 据此记 warning）。"""
        r = parse_image_body(f"data:IMAGE/PNG;base64,{B64_PNG}")
        assert r.declared_mime == "image/png"
        assert r.mime == "image/png"

    def test_declared_mime_none_for_bare_base64(self):
        assert parse_image_body(B64_PNG).declared_mime is None

    def test_mismatch_is_visible_to_caller(self):
        """声明与实际不符**不阻断**，但必须可被调用方看到（只记 warning）。"""
        r = parse_image_body(f"data:image/gif;base64,{B64_PNG}")
        assert r.declared_mime == "image/gif"
        assert r.mime == "image/png"
        assert r.declared_mime != r.mime


class TestImageResponseShape:
    def test_frozen(self):
        r = parse_image_body(B64_PNG)
        assert isinstance(r, ImageResponse)
        with pytest.raises(Exception):
            r.mime = "image/gif"  # type: ignore[misc]

    def test_fields(self):
        r = parse_image_body(f"data:image/png;base64,{B64_PNG}")
        assert r.mime == "image/png"
        assert isinstance(r.data, bytes)
        assert r.data == PNG


class TestParseRedirectBody:
    def test_ok(self):
        r = parse_redirect_body("asset:12")
        assert r.asset_id == 12

    def test_bad(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body('{"a":1}')
        assert "asset:<资源ID>" in str(e.value)

    def test_interpolation_rejected(self):
        """v1 不支持插值引用，明确拒绝而不是静默。"""
        with pytest.raises(ValueError):
            parse_redirect_body("asset:${vars.bank.avatar_id}")

    def test_trailing_text_rejected(self):
        """`asset:12 后面还有字` 拒：asset 格式的 body 只能是**整串**一个引用。

        这条守的是「整串」而不是「包含」：若把严格解析换成任务 7 的
        `extract_asset_refs`，本例会抽出 [12] 然后放行。
        """
        with pytest.raises(ValueError) as e:
            parse_redirect_body("asset:12 后面还有字")
        assert "asset:<资源ID>" in str(e.value)

    def test_two_refs_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body("asset:1 asset:2")
        assert "asset:<资源ID>" in str(e.value)

    def test_zero_and_leading_zero_rejected(self):
        """资源 id 自增从 1 开始：`asset:0` / `asset:007` 不是合法引用。"""
        for body in ("asset:0", "asset:007"):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert "asset:<资源ID>" in str(e.value)

    def test_surrounding_whitespace_ok(self):
        assert parse_redirect_body("  asset:7\n").asset_id == 7

    def test_none_and_empty_rejected(self):
        for body in (None, "", "   "):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert "asset:<资源ID>" in str(e.value)

    def test_uppercase_prefix_rejected(self):
        """提取只认小写 `asset:`（与任务 7 的派生列同口径），大写不是引用。"""
        with pytest.raises(ValueError) as e:
            parse_redirect_body("ASSET:12")
        assert "asset:<资源ID>" in str(e.value)


class TestSharedWithAssetRefs:
    """规格 §6 硬性要求：运行时与预览端点**共用同一份**解析。

    这条守的不是「代码重复没发生」（那是 review 的事），而是
    「严格解析与提取用的是同一个正则口径」——把 `parse_redirect_body`
    改成自己写一份 `int(body[6:])`，下面两条会红。
    """

    def test_error_message_constant_is_the_one_from_asset_refs(self):
        from app.services.asset_refs import ASSET_REF_ERROR_MSG

        with pytest.raises(ValueError) as e:
            parse_redirect_body("nope")
        assert str(e.value) == ASSET_REF_ERROR_MSG

    def test_accepts_exactly_what_extractor_extracts(self):
        """`parse` 接受 ⊆ `extract` 抽出的 id：对每个合法 body 都成立。"""
        from app.services.asset_refs import extract_asset_refs

        for body in ("asset:1", "asset:12", " asset:9 ", "asset:100000"):
            assert parse_redirect_body(body).asset_id in extract_asset_refs(body)


# ---------------------------------------------------------------------------
# 保存时闸门：走真实 HTTP 端点（schema 层 = 所有写入点的唯一公共路径）
# ---------------------------------------------------------------------------

async def _seed_api(session):
    from app.models.api import Api
    from app.models.project import Project
    from app.models.user import User
    from app.security import hash_password

    u = User(username="alice", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code="demo", name="demo", owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    a = Api(project_id=p.id, method="GET", path="/x")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return u, p, a


def _client():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _bearer(username: str) -> dict:
    from app.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _create_example(session, payload: dict, username: str = "alice") -> int:
    """建一个 api + example，返回 example id。"""
    _, _, api = await _seed_api(session)
    async with _client() as c:
        r = await c.post(f"/api/v1/apis/{api.id}/examples",
                         headers=_bearer(username), json=payload)
    assert r.status_code == 201, f"expected create to succeed: {r.text}"
    return r.json()["id"]


class TestSaveTimeGate:
    """规格 §6：保存时 body 超 64KB 直接拒（用户立刻看到，不等到线上）。

    ⚠️ **状态码是 422 不是 400**，规格 §6 那一行写的是「直接 400」。
    这里是按简报指定的位置（Pydantic model_validator）实现的结果：本仓库
    schema 层校验一律 422（见 `tests/test_examples.py::test_status_code_validation`
    与 `ExampleBase._check_delay_fields`），把这段搬到路由层去凑 400 就要在 5 条
    写入路径各写一遍，正是 `asset_refs` 模块 docstring 反对的形态。
    这里把 422 钉住是为了让这个决定可见、可被审查推翻 —— 而不是让它当默认值混过去。
    """

    async def test_create_oversized_image_rejected(self, session):
        _, _, api = await _seed_api(session)
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 422, r.text
        assert INLINE_TOO_LARGE_MSG in r.text

    async def test_create_at_text_limit_accepted(self, session):
        """恰好放行（夹逼的下界）。"""
        _, _, api = await _seed_api(session)
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES - 1))},
            )
        assert r.status_code == 201, r.text
        assert r.json()["response_format"] == "image"

    async def test_create_data_uri_prefix_not_counted(self, session):
        """data: 前缀的 22 个字符不得把合法载荷顶出限额。"""
        _, _, api = await _seed_api(session)
        body = f"data:image/png;base64,{_b64(_png_of_size(INLINE_MAX_BYTES - 1))}"
        assert len(body) > INLINE_MAX_TEXT_CHARS  # 整串比阈值长，但载荷没超
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "image", "response_body": body},
            )
        assert r.status_code == 201, r.text

    async def test_create_non_image_format_allows_large_body(self, session):
        """非 image 格式不查这个闸门（老数据 json/xml body 照旧不受限）。"""
        _, _, api = await _seed_api(session)
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "json",
                      "response_body": '{"a":"' + "x" * 90000 + '"}'},
            )
        assert r.status_code == 201, r.text

    async def test_create_asset_format_small_body_accepted(self, session):
        """asset 格式的极短 body 不该被 image 闸门误伤。"""
        _, _, api = await _seed_api(session)
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "asset", "response_body": "asset:1"},
            )
        assert r.status_code == 201, r.text

    async def test_update_oversized_image_rejected(self, session):
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 422, r.text
        assert INLINE_TOO_LARGE_MSG in r.text

    async def test_update_without_delay_fields_still_checked(self, session):
        """⚠️ 不传 delay_strategy 时也必须查（`_check_delay_fields` 会提前 return）。

        判据：把更新侧的检查挪进 `_check_delay_fields` 的 `st is None` 提前
        return **之后**，本例会红（变成 200）。只测「传了 delay 的路径」抓不住它。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        # response_format 本次不传 → schema 层无从得知库里的格式，只能放行
        assert r.status_code == 200, r.text

        async with _client() as c:
            r2 = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r2.status_code == 422, r2.text
        assert INLINE_TOO_LARGE_MSG in r2.text

    async def test_image_format_survives_roundtrip(self, session):
        """image 格式经 ExampleRead 回读仍是 image（契约三处同步的前半段）。"""
        ex_id = await _create_example(
            session, {"response_format": "image",
                      "response_body": f"data:image/png;base64,{B64_PNG}"})
        async with _client() as c:
            r = await c.get(f"/api/v1/examples/{ex_id}", headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        assert r.json()["response_format"] == "image"
        assert r.json()["response_body"] == f"data:image/png;base64,{B64_PNG}"

    async def test_asset_refs_derived_from_asset_body(self, session):
        """存 asset 格式时派生列自动同步（任务 7 的 ORM 事件跟着新格式一起生效）。"""
        ex_id = await _create_example(
            session, {"response_format": "asset", "response_body": "asset:7"})
        from app.models.example import ApiExample

        ex = await session.get(ApiExample, ex_id)
        await session.refresh(ex)
        assert ex.asset_refs == [7]

    async def test_update_to_asset_format_accepted(self, session):
        """更新侧 Literal 也必须含 asset（否则「新建能选、编辑存不进去」）。

        变异 M28（把更新侧的 asset 从 Literal 里去掉）就是被本条杀掉的。
        只测创建侧的话，创建/更新两处分叉无人看守。
        """
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "asset", "response_body": "asset:3"},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_format"] == "asset"

    async def test_update_to_image_format_accepted(self, session):
        """更新侧 Literal 也必须含 image。"""
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": f"data:image/png;base64,{B64_PNG}"},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_format"] == "image"

    async def test_update_unknown_format_still_rejected(self, session):
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "binary"},
            )
        assert r.status_code == 422, r.text

    def test_both_schemas_derive_from_one_constant(self):
        """创建侧与更新侧的合法集合必须**逐项相同**，且都来自那一个常量。

        判据读的是 `model_fields` 的**实际注解**（Pydantic 在定义时就展开了
        `Literal[*RESPONSE_FORMATS]`），所以它对「有人把某一处改回字面量」敏感
        —— 只断言 `RESPONSE_FORMATS` 本身含 image/asset 是恒真的。
        """
        from typing import get_args

        from app.schemas.example import RESPONSE_FORMATS

        for cls in (ExampleCreate, ExampleUpdate):
            allowed = get_args(cls.model_fields["response_format"].annotation.__args__[0])
            assert allowed == RESPONSE_FORMATS, cls.__name__
        assert "image" in RESPONSE_FORMATS and "asset" in RESPONSE_FORMATS
        assert len(set(RESPONSE_FORMATS)) == len(RESPONSE_FORMATS)

    def test_read_schema_does_not_narrow_format(self):
        """`ExampleRead.response_format` 是 `str | None`，回读不得收窄合法值。"""
        from typing import get_args

        from app.schemas.example import ExampleRead

        ann = ExampleRead.model_fields["response_format"].annotation
        assert get_args(ann) == (str, type(None))

    async def test_unknown_format_still_rejected(self, session):
        """加值不等于放行一切：未知 format 仍 422。"""
        _, _, api = await _seed_api(session)
        async with _client() as c:
            r = await c.post(
                f"/api/v1/apis/{api.id}/examples",
                headers=_bearer("alice"),
                json={"response_format": "binary", "response_body": "x"},
            )
        assert r.status_code == 422, r.text