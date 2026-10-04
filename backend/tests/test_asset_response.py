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

断言清单（`pytest --collect-only` 实测 **124** 条；改动时一起改，别让清单漂移 ——
曾写过 67（实际 69）、98（实际 104）、106（实际 106 + D1 新增 16）、106
（实际 124，D1 共新增 18），漂了三次，是本项目已登记过的教训）：
`TestParseImageBody` 14 · `TestInlineLimitBoundary` 8 · `TestRuntimeGate` 5 ·
`TestBase64Tolerance` 5 · `TestSniffRejection` 5 · `TestDimensions` 6 ·
`TestDeclaredMime` 3 · `TestImageResponseShape` 2 · `TestParseRedirectBody` 9 ·
`TestSharedWithAssetRefs` 2 · **`TestNoDuplicatedRefParsing` 3** ·
**`TestNonAsciiPayload` 3** · **`TestWhitespacePaddingBypass` 9** ·
**`TestInlinePayloadLen` 3** · **`TestWhitespaceStripping` 7** ·
**`TestDataUriParamTolerance` 7** · `TestSaveTimeGate` 15 ·
**`TestUpdateEffectiveFormatGate` 18**（D1：2026-10-04 新增）

（粗体七类是复审轮及 D1 轮新增。）

⚠️ **D1 修复改了一条旧断言**（`TestSaveTimeGate.test_update_without_delay_fields_still_checked`
的第一段 `200` → `400`）：那个 `200` **就是缺陷本身**，断言方向由「必须放行
一个超限 body」翻成「必须拒掉它」，属收紧不属放宽。它原本的变异判据（检查不许
被 `_check_delay_fields` 的提前 return 带走）在端点上已失效（路由层那道闸门
会把同样的请求也拒成 400，两道都拒时分不清是谁拒的），已搬到
`TestUpdateEffectiveFormatGate.test_schema_validator_survives_delay_early_return`
直调 schema 守住。

**变异测试**：首轮 31 → 复审轮 45 → 收尾轮 **48 条**
（**KILLED 47 / 等价变异 1**：M12 —— 「空 body 被拒」是两层冗余，
删 `if not raw` 后 asset_sniff 那层照样抛同一条文案；
M32 两层同删已 KILLED 5 条，证明这条不变量确实有人守）。
逐条对照见任务 8 报告 §5 与 §10。
"""

from __future__ import annotations

import base64

import pytest

from app.schemas.example import ExampleCreate, ExampleUpdate
from app.services.asset_response import (
    EMPTY_BODY_MSG, INLINE_MAX_BODY_CHARS, INLINE_MAX_BYTES, INLINE_MAX_TEXT_CHARS,
    INLINE_TOO_LARGE_MSG, INVALID_BASE64_MSG, ImageResponse, check_inline_text_len,
    inline_payload_len, parse_image_body, parse_redirect_body,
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


def _agree(body: str | None) -> bool:
    """两道闸门对同一输入的结论是否一致（`True` = 都放行，`False` = 都拒）。

    单独抽成 helper 是因为 agreement 要在**多处、多种形态**上重复断言，
    而每次都写一遍 try/except 的话，某处抄漏就会变成「那条形态没人守」。
    """
    try:
        check_inline_text_len(body)
        save_ok = True
    except ValueError:
        save_ok = False
    try:
        parse_image_body(body)
        run_ok = True
    except ValueError:
        run_ok = False
    if save_ok != run_ok:
        return False
    return True


# ---- 规格 §9 文案的**独立字面量** ----
#
# ⚠️ 这些**故意不从 asset_response import**。上一版全部断言
# `str(e.value) == INVALID_BASE64_MSG`（常量从被测模块 import），
# 那是「自己和自己比」：改常量两侧一起变，全绿（变异 R17/R18/R19 ESCAPED）。
# 与复审 I-2 抓到的 TestSharedWithAssetRefs 是同一种自欺。
# 期望值必须独立于被测对象，否则断言恒成立。
_SPEC_EMPTY_BODY = "图片格式下模板不能为空"
_SPEC_INVALID_BASE64 = "模板不是合法的 base64 图片数据"
_SPEC_TOO_LARGE = "内联图片上限 64KB，请改用资源库引用"
_SPEC_ASSET_REF_MSG = "资源格式下模板应为 asset:<资源ID>"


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


# 满载载荷：正好 INLINE_MAX_TEXT_CHARS 个字符（= 最大合法图片的 base64 长度）。
# 「+1 个不被剥掉的空白就越界」是几条用例的前提，所以它的长度必须真的顶到阈值
# —— 我第一版在用例里用小载荷写这条，实测恒绿（小载荷 +1 根本不越界）。
payload_of_max = _b64(_png_of_size(INLINE_MAX_BYTES - 1))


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
        assert str(e.value) == _SPEC_EMPTY_BODY
        assert str(e.value) == _SPEC_EMPTY_BODY

    def test_invalid_base64(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("!!!not base64!!!")
        assert str(e.value) == _SPEC_INVALID_BASE64

    def test_error_messages_match_spec_9_verbatim(self):
        """⚠️ 规格 §9 文案**逐字**锁在这里，**不能**用从本模块 import 的常量。

        我上一版全改成 `assert str(e.value) == _SPEC_INVALID_BASE64`（常量从
        `asset_response` import）—— 那是**自己和自己比**：把常量改成
        `"base64 解不开"`，两侧一起变，98 条全绿（变异 R17/R18/R19 实测 ESCAPED）。
        这与复审 I-2 抓到的 `TestSharedWithAssetRefs` 是**同一种**自欺：
        「拿被测对象自己的输出当期望值」。所以期望值必须是**独立字面量**。

        这是本文件里最容易复发的一条 —— 每加一条新用例，若图省事写
        `== SOME_MSG`（msg 从被测模块 import）就等于没断言。
        """
        cases = [
            (_SPEC_EMPTY_BODY, lambda: parse_image_body("")),
            (_SPEC_INVALID_BASE64, lambda: parse_image_body("!!!nope!!!")),
            (_SPEC_INVALID_BASE64, lambda: parse_image_body("中文" + B64_PNG)),
            (_SPEC_TOO_LARGE, lambda: parse_image_body(
                _b64(_png_of_size(INLINE_MAX_BYTES)))),
        ]
        for want, fn in cases:
            with pytest.raises(ValueError) as e:
                fn()
            assert str(e.value) == want, f"文案漂移：{str(e.value)!r} != {want!r}"

    def test_spec_constants_and_module_constants_agree(self):
        """独立字面量与模块常量**必须一致** —— 这才是 import 常量那条路的守卫。

        有了上一条，这条是冗余的；但它把「为什么不能直接用常量」钉成事实：
        改常量而不改这里的字面量时，本条会红（提醒两处一起改）。
        """
        assert EMPTY_BODY_MSG == _SPEC_EMPTY_BODY
        assert INVALID_BASE64_MSG == _SPEC_INVALID_BASE64
        assert INLINE_TOO_LARGE_MSG == _SPEC_TOO_LARGE

    def test_asset_ref_error_message_verbatim(self):
        """规格 §9 的 `资源格式下模板应为 asset:<资源ID>` 同样逐字锁。"""
        with pytest.raises(ValueError) as e:
            parse_redirect_body("nope")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_whitelist_hint_verbatim(self):
        """规格 §9 的 mime 白名单文案（来自 asset_sniff）逐字锁。"""
        with pytest.raises(ValueError) as e:
            parse_image_body(_b64(b"hello world"))
        assert str(e.value) == "暂不支持 text/plain，可用：png / jpeg / gif / webp / bmp / ico"

    def test_over_inline_limit(self):
        """超过 64KB 上限（保存时与运行时各查一次，规格 §6）。"""
        big = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * (INLINE_MAX_BYTES)).decode()
        with pytest.raises(ValueError) as e:
            parse_image_body(big)
        assert str(e.value) == _SPEC_TOO_LARGE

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
        assert str(e.value) == _SPEC_TOO_LARGE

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
        assert str(e.value) == _SPEC_TOO_LARGE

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


class TestNonAsciiPayload:
    """⚠️ `except` 元组里的 **`ValueError` 是承重的**，不是冗余。

    `base64.b64decode("中文…", validate=True)` 抛的是**英文**
    `ValueError: string argument should contain only ASCII characters`，
    而 `binascii.Error` 是 `ValueError` 的**子类**（反之不成立）——
    所以只写 `except binascii.Error` 时这个英文串会直达用户，
    违反规格 §9「不出现英文异常类名 / 不泄露实现细节」。

    判据要**比它要防的更宽**：这里断的是**逐字文案**而不是 `pytest.raises`。
    把 except 元组里的 `ValueError` 去掉，本模块对这条输入不再翻译，
    英文原文会冒出来 —— 而英文原文里**不含**「base64」三个字，
    所以 `test_invalid_base64` 那种 `"base64" in msg` 的断法抓不住它。
    """

    def test_non_ascii_payload_message_is_verbatim(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("中文" + B64_PNG)
        msg = str(e.value)
        assert msg == _SPEC_INVALID_BASE64
        # 逐条点名：英文异常原文的**特征串**一个都不许出现
        for leak in ("ASCII", "binascii", "Error", "Traceback", "base64."):
            assert leak not in msg, f"错误文案泄露了实现细节：{leak!r} in {msg!r}"

    def test_non_ascii_inside_payload_not_only_prefix(self):
        """非 ASCII 出现在载荷**中间**也走同一条路（不是只有前缀位置）。"""
        payload = B64_PNG[:6] + "中" + B64_PNG[6:]
        with pytest.raises(ValueError) as e:
            parse_image_body(payload)
        assert str(e.value) == _SPEC_INVALID_BASE64

    def test_non_ascii_mediatype_does_not_reach_the_payload(self):
        """⚠️ mediatype 里的非 ASCII **不影响**载荷判定（实测：仍正常放行）。

        这条是**如实记录当前行为**，不是断言「应该拒」。原因：mediatype 只做
        交叉校验、**永不参与 CT 派发**（CT 一律取嗅探），所以
        `data:中文image;base64,<PNG>` 放行且 CT 是 image/png 是**安全的** ——
        没有注入面，因为声明的 mime 压根不进响应头。
        **载荷里**的非 ASCII 才必须拒（那会真的进 base64 解码 → 英文异常）。
        """
        r = parse_image_body(f"data:中文image;base64,{B64_PNG}")
        assert r.mime == "image/png"
        assert r.declared_mime == "中文image"


class TestWhitespacePaddingBypass:
    """⚠️ 载荷长度闸门**只量剥空白后的载荷**，所以要另有一条整串绝对上限。

    `' '*15_000_000 + <41 字节图>` 的载荷只有 56 字符，两道闸门都会放行，
    15MB 原样入库再被 example_versions 复制 50 份 —— 恰好打穿这道闸门
    自述的目的（`asset_response.py` 的 INLINE_MAX_TEXT_CHARS 注释）。

    **判据要比它要防的更宽**：三条用例分别覆盖前导 / 中间 / 尾随，且每条都
    **逐条比对两道闸门的判定一致**（我第一版在运行时写成「先 strip 再查」，
    前导填充就只被保存时拦住、运行时放行 —— 逐条比对才抓得住那个不对称）。
    """

    PAD = " " * 2_000_000  # 2MB 就够复现；用 15MB 会让测试慢到不值得

    def test_leading_padding_blocked_by_both_gates(self):
        body = self.PAD + B64_PNG
        for name, fn in (("保存时", lambda: check_inline_text_len(body)),
                         ("运行时", lambda: parse_image_body(body))):
            with pytest.raises(ValueError) as e:
                fn()
            assert str(e.value) == _SPEC_TOO_LARGE, name

    def test_trailing_padding_blocked_by_both_gates(self):
        """⚠️ 尾随填充：`.strip()` 会剥掉它 —— 所以闸门必须查**原始整串**。"""
        body = B64_PNG + self.PAD
        for name, fn in (("保存时", lambda: check_inline_text_len(body)),
                         ("运行时", lambda: parse_image_body(body))):
            with pytest.raises(ValueError) as e:
                fn()
            assert str(e.value) == _SPEC_TOO_LARGE, name

    def test_middle_padding_blocked_by_both_gates(self):
        """中间填充 `.strip()` 剥不掉，由载荷长度那道闸门兜住。"""
        body = B64_PNG[:8] + self.PAD + B64_PNG[8:]
        for name, fn in (("保存时", lambda: check_inline_text_len(body)),
                         ("运行时", lambda: parse_image_body(body))):
            with pytest.raises(ValueError) as e:
                fn()
            assert str(e.value) == _SPEC_TOO_LARGE, name

    def test_both_gates_agree_on_every_padding_shape(self):
        """逐条比对两道闸门：任何输入上都不能一个拒一个放行。"""
        shapes = {
            "none": B64_PNG,
            "lead": self.PAD + B64_PNG,
            "trail": B64_PNG + self.PAD,
            "middle": B64_PNG[:8] + self.PAD + B64_PNG[8:],
            "datauri-lead": "data:image/png;base64," + self.PAD + B64_PNG,
        }
        for name, body in shapes.items():
            assert _agree(body), f"{name}: 两道闸门结论不一致"

    def test_both_gates_agree_exactly_at_every_boundary(self):
        """⚠️ agreement 必须**探边界**：把两个上限的正负 1 全部纳入。

        上一版只用 2MB 垫（远超两个上限），于是**每个形状都同时越两个界**，
        结论当然一致 —— 那种 agreement 守不住「两道闸门口径一致」：
        把运行时上限收紧**恰好 1 个字符**（174759），两条一起变 ACCEPT，
        而**没有一条测试变红**（复审实测 104 条全绿）。

        关键在于**不误拒的临界点本身就是攻击形态**：满载载荷（正好
        `INLINE_MAX_TEXT_CHARS`）+ 恰好凑到整串上限的前导空白 ——
        它必须被**放行**（合法内容），但只要两个上限差 1 个字符，
        它就会变成「一边放行一边拒」的裂缝。所以 ±1 必须显式覆盖。

        载荷侧用「加减一个 ASCII 空白」来探 ±1 —— **不改动 base64 字符本身**，
        那样解码结果会变（截掉一个字符是非法 base64、触发的是另一条拒绝路径，
        就不是「长度闸门」这条不变量了）。
        """
        payload = payload_of_max
        assert inline_payload_len(payload) == INLINE_MAX_TEXT_CHARS

        # (载荷 ±N 个 ASCII 空白, 整串 ±M 个字符)
        for pad_load in (-1, 0, 1):
            for body_off in (-1, 0, 1):
                inner = " " * max(0, pad_load) + payload
                want_len = INLINE_MAX_BODY_CHARS + body_off
                lead = want_len - len(inner)
                if lead < 0:
                    continue  # 该组合下整串必然超上限，由另一条用例覆盖
                body = " " * lead + inner
                assert len(body) == want_len
                if body_off <= 0:
                    assert _agree(body), (
                        f"载荷+{pad_load} 整串{body_off}（len={len(body)}）：两道闸门不一致"
                    )
                else:
                    # 整串 +1：两道都必须拒，且理由相同
                    for fn in (check_inline_text_len, parse_image_body):
                        with pytest.raises(ValueError) as e:
                            fn(body)
                        assert str(e.value) == _SPEC_TOO_LARGE

    def test_boundary_body_is_accepted_by_both_gates(self):
        """上面那条的正面确认：整串**恰好等于**上限的满载 body 两道都放行。

        这是「不误拒」与「口径一致」的**同一条**断言 —— 若某个上限被收紧 1 字符，
        它会以「两道闸门不一致」或「误拒合法 body」的形式变红。
        """
        pad = INLINE_MAX_BODY_CHARS - len(payload_of_max)
        body = " " * pad + payload_of_max
        assert len(body) == INLINE_MAX_BODY_CHARS
        check_inline_text_len(body)                       # 不抛
        assert parse_image_body(body).mime == "image/png"  # 不抛
        assert _agree(body)

    def test_one_char_over_boundary_is_rejected_by_both(self):
        """整串上限**正 1 字符**：两道都必须拒。"""
        pad = INLINE_MAX_BODY_CHARS - len(payload_of_max) + 1
        body = " " * pad + payload_of_max
        assert len(body) == INLINE_MAX_BODY_CHARS + 1
        for fn in (check_inline_text_len, parse_image_body):
            with pytest.raises(ValueError) as e:
                fn(body)
            assert str(e.value) == _SPEC_TOO_LARGE
        assert _agree(body)

    def test_body_cap_defined_from_payload_cap(self):
        """绝对上限必须**由**载荷上限算出，不是另写一个魔数。"""
        assert INLINE_MAX_BODY_CHARS == 2 * INLINE_MAX_TEXT_CHARS

    def test_no_false_rejection_on_maximal_legal_body(self):
        """⚠️ 反向：最大合法形态**不许**被绝对上限误拒。

        这是「判据不能太紧」的守卫。只测「填充被拒」的话，把阈值定成
        `INLINE_MAX_TEXT_CHARS`（87380，恰好等于裸载荷长度）也能全绿 ——
        而那样 76 列折行的 data URI（89700 字符）就会被误拒，用户贴一张
        合规图却被挡。
        """
        payload = _b64(_png_of_size(INLINE_MAX_BYTES - 1))
        for label, body in (
            ("裸 base64", payload),
            ("data URI", f"data:image/png;base64,{payload}"),
            ("76 列折行 data URI",
             "data:image/png;base64,"
             + "\r\n".join(payload[i:i + 76] for i in range(0, len(payload), 76))),
        ):
            assert len(body) <= INLINE_MAX_BODY_CHARS, label
            check_inline_text_len(body)
            assert parse_image_body(body).mime == "image/png", label


class TestInlinePayloadLen:
    """`inline_payload_len` 是给任务 10 的**纯查询**，不是闸门。

    分开的理由（见 `check_inline_text_len` 的 docstring）：编辑器折叠条只想
    显示「共 1.2MB」，若调闸门来取长度，一个半截 body（`data:image/png,AAAA`）
    就会在渲染长度时抛异常 —— UI 莫名其妙崩在「显示长度」上。
    """

    def test_never_raises_on_any_form(self):
        """⚠️ 判据比它要防的更宽：把各种畸形形态都喂一遍，一条都不能抛。"""
        for body in (None, "", "   ", "data:image/png,AAAA", "data:;base64,",
                     "data:image/png;base64,", "!!!", "中文",
                     f"data:image/png;base64,{B64_PNG}", B64_PNG,
                     "asset:12", "a" * 1000):
            assert inline_payload_len(body) >= 0, body

    def test_agrees_with_the_gate_on_length(self):
        """它量的就是闸门量的那个数（去掉 `data:` 前缀与空白）。"""
        payload = _b64(_png_of_size(INLINE_MAX_BYTES - 1))
        assert inline_payload_len(payload) == INLINE_MAX_TEXT_CHARS
        assert inline_payload_len(f"data:image/png;base64,{payload}") == INLINE_MAX_TEXT_CHARS
        wrapped = "\r\n".join(payload[i:i + 64] for i in range(0, len(payload), 64))
        assert inline_payload_len(wrapped) == INLINE_MAX_TEXT_CHARS

    def test_does_not_apply_caps(self):
        """它**如实返回真实长度**，不设上限 —— 上限在两道闸门里。

        ⚠️ 载荷要用**非空白**字符：用空白的话 `_compact` 会剥成 0，
        那条断言就恒假了（我第一版就写成了空白，实测得 0）。
        """
        huge = "A" * (INLINE_MAX_BODY_CHARS + 1)
        assert inline_payload_len(huge) == INLINE_MAX_BODY_CHARS + 1
        # 反向：空白是另一回事 —— 它被剥掉，所以长度就是 0（这条也钉住）
        assert inline_payload_len(" " * (INLINE_MAX_BODY_CHARS + 1)) == 0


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
        assert str(e.value) == _SPEC_TOO_LARGE

    def test_junk_within_body_cap_reports_base64_not_limit(self):
        """非法载荷但在**整串上限之内** → base64 文案（不是 64KB 文案）。

        这是「运行时没有**载荷**预闸门」的可观测推论：若在解码前加一道
        「载荷长度超限」的预闸门，这条会红。写「断 ValueError 即可」的话，
        加预闸门与不加都绿，判据就比它要防的更窄了。

        ⚠️ 长度取在两道阈值**之间**（> 载荷阈值、< 整串阈值）是必须的：
        上一版用 `INLINE_MAX_TEXT_CHARS * 3` = 262140，那已经越过整串上限
        174760，所以新增绝对上限后它（正确地）报了 64KB 文案。
        那不是回归 —— 15MB 的垃圾串报「超限」本来就比报「不是 base64」更准。
        但它确实**让这条用例换了含义**，所以按新语义重写，而不是删掉。
        """
        junk = "!" * (INLINE_MAX_TEXT_CHARS + 4)
        assert len(junk) < INLINE_MAX_BODY_CHARS, "本用例前提：必须在整串上限之内"
        with pytest.raises(ValueError) as e:
            parse_image_body(junk)
        assert str(e.value) == _SPEC_INVALID_BASE64
        assert "64KB" not in str(e.value)

    def test_junk_over_body_cap_reports_limit(self):
        """越过**整串**上限的垃圾串 → 报 64KB 文案（超限比「不是 base64」更准）。"""
        junk = "!" * (INLINE_MAX_BODY_CHARS + 1)
        with pytest.raises(ValueError) as e:
            parse_image_body(junk)
        assert str(e.value) == _SPEC_TOO_LARGE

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
        assert str(e.value) == _SPEC_INVALID_BASE64

    def test_data_uri_without_comma_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("data:image/png;base64")
        assert str(e.value) == _SPEC_INVALID_BASE64

    def test_space_only_body_is_empty_error(self):
        with pytest.raises(ValueError) as e:
            parse_image_body("   \n\t ")
        assert str(e.value) == _SPEC_EMPTY_BODY

    def test_none_body(self):
        with pytest.raises(ValueError) as e:
            parse_image_body(None)
        assert str(e.value) == _SPEC_EMPTY_BODY


class TestWhitespaceStripping:
    """⚠️ `_compact` **只**剥 ASCII 空白 —— 这条判据本身要有人守。

    上一版 `_WS_RE = re.compile(r"[ \\t\\r\\n\\v\\f]")` 配一句注释解释「不用
    `str.split()` 是因为它会吃掉 NBSP 之类的 Unicode 空白」，但**零测试**：
    把它改成 `"".join(payload.split())`（连 Unicode 空白一起吃）→ 69 条全绿
    （变异 R4 ESCAPED）。注释里那条理由当时是**无人看守**的宣称。

    现在的行为（实测）：
    - `\\v`(0x0b) / `\\f`(0x0c) 折行 → **剥掉**（在 `_WS_RE` 字符集里）
    - NBSP(0xa0) / 全角空格 → **不剥**，留给 `validate=True` 去拒

    为什么 NBSP 该拒：它**不在** base64 字母表里，是上游把 UTF-8 文本误当
    base64 传进来的典型痕迹；静默剥掉等于替用户「猜」了一下。
    判据要比它要防的更宽：断的是**逐条**输入的行为，不是「剥了几个字符」。
    """

    def test_vtab_and_formfeed_are_stripped(self):
        """`\\v` / `\\f` 是 MIME 折行的合法组成，必须放行。"""
        for ws in ("\v", "\f", "\r", "\n", "\r\n", " ", "\t"):
            body = B64_PNG[:8] + ws + B64_PNG[8:]
            assert parse_image_body(body).data == PNG, repr(ws)

    def test_unicode_whitespace_is_not_stripped(self):
        """⚠️ NBSP / 全角空格**不剥** → 载荷含非字母表字符 → base64 文案。

        若把 `_compact` 换成 `"".join(payload.split())`，本条会红。
        """
        for ws, label in (("\u00a0", "NBSP"), ("\u3000", "表意空格"),
                          ("\u2009", "THIN SPACE"), ("\u202f", "NARROW NBSP")):
            body = B64_PNG[:8] + ws + B64_PNG[8:]
            with pytest.raises(ValueError) as e:
                parse_image_body(body)
            assert str(e.value) == _SPEC_INVALID_BASE64, label

    def test_stripping_does_not_change_decoded_bytes(self):
        """剥空白**不改变**任何字节的解码结果（空白不在字母表里）。"""
        import base64 as _b64

        payload = _b64.b64encode(PNG).decode()
        noisy = "\r\n\t ".join(payload[i:i + 4] for i in range(0, len(payload), 4))
        assert parse_image_body(noisy).data == _b64.b64decode(payload, validate=True)

    def test_strip_body_does_not_eat_unicode_whitespace(self):
        """⚠️ 回归：首尾用 `str.strip()` 会吃 NBSP，于是 NBSP 垫在首尾就能
        把满载 payload 的长度顶回阈值内 → **两道闸门同时放行**。

        这是本轮实测抓到的真 bug（不是假想）：`strip()` 按 Unicode 空白定义，
        与 `_compact` 的「只剥 ASCII」口径分叉，中间那道 ASCII 口径的闸门
        就成了摆设。修法是 `_strip_body` 用 `strip(_ASCII_WS)`，与 `_WS_RE`
        共用同一个字符集常量。

        判据：断 `_strip_body` 的**行为**（返回里必须还留着那个 NBSP），
        而不是断「它调了某个函数」—— 后者换个实现就绿。
        """
        from app.services.asset_response import _strip_body

        # 四个**互不相同**的码位（上一版「全角空格」与「IDEOGRAPHIC」
        # 是同一个 U+3000，等于只测了三个）。用 \uXXXX 转义而不是
        # 字面量：这个文件里若混进全角括号/冒号，ruff 与肉眼都会漏。
        for ws, label in (("\u00a0", "NBSP U+00A0"),
                          ("\u3000", "表意空格 U+3000"),
                          ("\u2009", "THIN SPACE U+2009"),
                          ("\u202f", "NARROW NBSP U+202F")):
            assert _strip_body(ws + payload_of_max + ws).count(ws) == 2, label
        # ASCII 空白确实被剥掉（对照组：否则这条恒真）
        assert _strip_body("  " + payload_of_max + "\r\n") == payload_of_max

    def test_unicode_padding_cannot_bypass_either_gate(self):
        """⚠️ NBSP / 全角空格垫在首尾：**两道闸门都不得放行**。

        载荷已满载（正好 INLINE_MAX_TEXT_CHARS），任何一个不被剥掉的空白都
        让它越界。逐条比对「两道闸门都拒」——只断 ValueError 的话，
        某道闸门放行、另一道拒掉，这用例照样绿。
        """
        payload = payload_of_max
        for ws, label in (("\u00a0", "NBSP"), ("\u3000", "表意空格"),
                          ("\u202f", "NARROW NBSP")):
            for pos, body in (("尾", payload + ws), ("首", ws + payload),
                              ("两端", ws + payload + ws)):
                with pytest.raises(ValueError):
                    check_inline_text_len(body)
                with pytest.raises(ValueError):
                    parse_image_body(body)
                assert len(ws) == 1, label

    def test_save_time_len_also_ignores_ascii_wrapping_only(self):
        """保存时那条同样只认 ASCII 空白。

        ⚠️ 注意**预期**：NBSP 折行的满载 payload，保存时**仍被拒**，
        但文案是 `INLINE_TOO_LARGE_MSG` 而不是 `INVALID_BASE64_MSG` ——
        因为 NBSP 不被剥掉，它**占着长度**（87380 + 1 > 阈值）。
        保存时闸门只查长度、不查形态（见 `check_inline_text_len` 的 docstring），
        形态错误由运行时报。这是两条路径的分工，不是某一条的缺陷。
        """
        # ⚠️ 必须用**满载** payload（正好 INLINE_MAX_TEXT_CHARS 字符）：
        # 用小载荷的话「+1 个空白」根本不会越过阈值，本条就恒绿了
        # （我第一版就这么写错，实测载荷只有 40 字符）。
        payload = payload_of_max
        assert len(payload) == INLINE_MAX_TEXT_CHARS
        wrapped = "\r\n".join(payload[i:i + 64] for i in range(0, len(payload), 64))
        check_inline_text_len(wrapped)   # ASCII 折行：不计入长度 → 放行
        check_inline_text_len("  " + payload + "\r\n\t")  # 首尾 ASCII 空白同理
        # 满载 + 1 个 ASCII 空白仍放行（空白被剥掉，长度不变）——对照组
        check_inline_text_len(payload + " ")
        # NBSP 垫首尾则**越界**：Unicode 空白不被剥，占着长度。
        # 逐条比对两道闸门的**理由不同但都拒**（见下面两段断言）。
        with pytest.raises(ValueError) as e:
            check_inline_text_len(payload + "\u00a0")
        assert str(e.value) == _SPEC_TOO_LARGE
        with pytest.raises(ValueError) as e:
            parse_image_body(payload + "\u00a0")
        assert str(e.value) == _SPEC_INVALID_BASE64  # 形态错（base64 解码那步）

    def test_save_time_gate_does_not_validate_form(self):
        """⚠️ 保存时闸门**只查长度**：`data:image/png,AAAA` 保存时不报形态错。

        这条钉住的是「闸门的职责边界」。上一版 `check_inline_text_len` 内部调
        `_split_data_uri`，于是它又查长度又查形态，与 docstring 说的
        「文本长度超限即抛」不一致 —— 职责不清晰的闸门迟早被误用
        （任务 10 想取个长度却拿到一个会抛的函数）。
        """
        check_inline_text_len("data:image/png,AAAA")  # 不抛 = 只管长度
        with pytest.raises(ValueError) as e:
            parse_image_body("data:image/png,AAAA")
        assert str(e.value) == _SPEC_INVALID_BASE64  # 形态错在运行时才报


class TestDataUriParamTolerance:
    """data URI 参数段的**宽松决定**要有人锁住，否则将来收紧会静默拒合法输入。

    当前接受三种 mediatype 写法（都实测放行）：
    - `data:image/png;base64,…`（标准）
    - `data:image/png;charset=utf-8;base64,…`（带额外参数，`;base64` 在末尾）
    - `DATA:IMAGE/PNG;BASE64,…`（scheme 与标记大小写不敏感，RFC 2397 的 URI
      scheme 本身是大小写不敏感的）

    唯一被拒的是 RFC 2397 的**百分号编码非 base64** 形态（`data:image/png,AAAA`），
    而规格 §6 只承认「data URI 或裸 base64」两种形态 —— 拒得对。
    """

    def test_standard_form(self):
        assert parse_image_body(f"data:image/png;base64,{B64_PNG}").mime == "image/png"

    def test_extra_params_before_base64(self):
        """⚠️ `;charset=utf-8;base64,` —— 收紧参数段就会静默拒掉它。"""
        r = parse_image_body(f"data:image/png;charset=utf-8;base64,{B64_PNG}")
        assert r.mime == "image/png"
        assert r.data == PNG
        assert r.declared_mime == "image/png"

    def test_scheme_and_marker_are_case_insensitive(self):
        """URI scheme 大小写不敏感（RFC 3986 §3.1）；`;BASE64` 同理。"""
        r = parse_image_body(f"DATA:IMAGE/PNG;BASE64,{B64_PNG}")
        assert r.mime == "image/png"
        assert r.declared_mime == "image/png"

    def test_bare_base64_never_enters_the_data_uri_branch(self):
        """裸 base64 不含 `data:` 前缀 → 走裸串路径（不进 URI 分支）。"""
        import ast
        import inspect

        import app.services.asset_response as mod

        # 正则以 `\Adata:` 起锚 ⇒ 只有字面以 data: 开头的串才进 URI 分支
        assert mod._DATA_URI_RE.pattern.startswith(r"\Adata:")
        tree = ast.parse(inspect.getsource(mod._split_data_uri))
        assert tree is not None
        # 裸 base64 里绝不可能出现 ':'，所以两条路径互不重叠
        assert ":" not in B64_PNG

    def test_percent_encoded_form_rejected(self):
        """百分号编码的非 base64 形态被拒（规格只承认那两种形态）。"""
        with pytest.raises(ValueError) as e:
            parse_image_body("data:image/png,%89PNG%0D%0A")
        assert str(e.value) == _SPEC_INVALID_BASE64

    def test_base64_marker_must_be_the_last_param(self):
        """⚠️ `;base64` 必须是参数段的**最后一项**（RFC 2397 的语法）。

        判据要**比它要防的更宽**：只测「标准形态放行」的话，把正则的
        `\\Z` 锚点去掉（`;base64` 变成「参数段里含 base64 就算」）这两条
        都不会红 —— 变异 R16 实测 ESCAPED。

        下面两条正是那两种被放开的形态：
        - `;base64;charset=utf-8` —— `;base64` 不在末尾（RFC 2397 的语法是
          `data:[<mediatype>][;base64],<data>`，base64 是**最后**一个分隔项）
        - `;base64x` —— 前缀匹配，`;base64x` 会被 `;base64` 的 search 命中
        """
        for params, label in (("image/png;base64;charset=utf-8", "base64 不在末尾"),
                              ("image/png;base64x", "前缀匹配到 base64x"),
                              ("image/png;xbase64", "参数名以 base64 结尾")):
            body = f"data:{params},{B64_PNG}"
            with pytest.raises(ValueError) as e:
                parse_image_body(body)
            assert str(e.value) == _SPEC_INVALID_BASE64, label

    def test_params_after_base64_are_not_silently_ignored(self):
        """反向确认：末项是 `;base64` 时，即使前面还有别的参数也放行。"""
        r = parse_image_body(f"data:image/png;charset=utf-8;base64,{B64_PNG}")
        assert r.mime == "image/png"
        assert r.declared_mime == "image/png"  # 声明只取 mediatype，不含参数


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
        assert str(e.value) == _SPEC_ASSET_REF_MSG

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
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_two_refs_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body("asset:1 asset:2")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_zero_and_leading_zero_rejected(self):
        """资源 id 自增从 1 开始：`asset:0` / `asset:007` 不是合法引用。"""
        for body in ("asset:0", "asset:007"):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_surrounding_whitespace_ok(self):
        assert parse_redirect_body("  asset:7\n").asset_id == 7

    def test_none_and_empty_rejected(self):
        for body in (None, "", "   "):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_uppercase_prefix_rejected(self):
        """提取只认小写 `asset:`（与任务 7 的派生列同口径），大写不是引用。"""
        with pytest.raises(ValueError) as e:
            parse_redirect_body("ASSET:12")
        assert str(e.value) == _SPEC_ASSET_REF_MSG


class TestSharedWithAssetRefs:
    """规格 §6 硬性要求：运行时与预览端点**共用同一份**解析。

    这条守的不是「代码重复没发生」（那是 review 的事），而是
    「严格解析与提取用的是同一个正则口径」——把 `parse_redirect_body`
    改成自己写一份 `int(body[6:])`，下面两条会红。
    """

    def test_error_message_constant_is_the_one_from_asset_refs(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body("nope")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_accepts_exactly_what_extractor_extracts(self):
        """`parse` 接受 ⊆ `extract` 抽出的 id：对每个合法 body 都成立。"""
        from app.services.asset_refs import extract_asset_refs

        for body in ("asset:1", "asset:12", " asset:9 ", "asset:100000"):
            assert parse_redirect_body(body).asset_id in extract_asset_refs(body)


class TestNoDuplicatedRefParsing:
    """规格 §6「不允许两处各写一遍解析」—— 这条**结构守卫**才真的守得住。

    ⚠️ 上一版这里只有两条**行为**测试，声称守「共用同一份解析」，其实守不住：
    把 `parse_redirect_body` 换成**行为完全等价**的本地实现（同一句正则 +
    从 `asset_refs` 取同一个消息常量），69 条全绿（变异 P3 实测）。
    原因是 `test_error_message_constant_is_the_one_from_asset_refs` 拿
    `ASSET_REF_ERROR_MSG` 去比一个**同文字符串** —— 那在恒真意义上是
    「自己和自己比」，它只能挡**不同**文案，挡不住复制粘贴的**相同**文案。

    「能守住行为的测试守不住代码分叉」，所以这里换成扫源码形状。
    **判据要比它要防的东西更宽**，所以扫**两条互补**的判据而不是一条：
    单扫「有没有本地正则」会被「换个不叫正则的写法」绕过，
    单扫「有没有 import」会被「import 了但没真用」绕过。两条同时成立才算守住。

    ⚠️ 这是**结构**断言，天然有它的天花板：它守的是「不要出现第二份正则 /
    不要放弃复用」，守不住「复用的对象是不是对的」。后者由上面的行为测试负责。
    两层缺一不可 —— 这也是本文件里「结构断言」与「行为断言」分工的样板。

    ### 曾有一条 `test_both_ref_modules_still_agree_on_the_regex_source`，已删

    它想用「本模块代码里不出现 `asset:` 字面量」当**最宽**的判据，实现方式是
    `tokenize` 过滤掉 `COMMENT` 与 `STRING` token 再扫剩下的。
    **它恒真，而且 docstring 里的核心声称是假的**：复审实测四种变体 ——
    私抄一份 `re.compile(r"\\A\\s*asset:…")` → **pass**（声称「复制粘贴也会被抓住」
    不成立）；只有 `f"asset:{1}"` 那一种形态会 FAIL。

    根因值得记住：**正则字面量本身就是 STRING token**，
    「过滤 STRING 以剔除注释与 docstring」会把它一起剔掉 ——
    **想剔除注释，结果把目标也剔了。** 这与「过滤 COMMENT 却漏掉 docstring」
    是同一种「净化手段本身把判据削没了」的错。
    真正抓住私抄正则的是上面第 1 条（`ast` 扫 `re.compile` 的实参）：
    它看 AST 节点、不过滤 token，所以正则字面量对它可见。
    名字也不诚实 —— 它叫 `both_ref_modules_still_agree` 却从头到尾没跟
    `asset_refs` 比对过任何东西。**删掉比修更诚实。**
    """

    @staticmethod
    def _mod_source() -> str:
        import inspect

        import app.services.asset_response as mod

        return inspect.getsource(mod)

    def test_module_does_not_define_its_own_asset_ref_regex(self):
        """本模块**不得**自己定义匹配 `asset:` 的正则（唯一真源是 asset_refs）。"""
        import ast
        import re as _re

        tree = ast.parse(self._mod_source())
        local_re_names: set[str] = set()
        offenders: list[str] = []
        for node in ast.walk(tree):
            # 1) re.compile(...) 的结果赋给了模块级/局部变量
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if fname == "compile":
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            local_re_names.add(t.id)
            # 2) 直接内联的正则字面量（没有中间变量的 re.match(r"…") 之类）
            if isinstance(node, ast.Call):
                for arg in list(node.args) + [k.value for k in node.keywords]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if "asset:" in arg.value and _re.search(r"asset:", arg.value):
                            offenders.append(arg.value)
        # 只在**真的匹配 asset:** 且是本模块自定义的编译结果上报
        for name in local_re_names:
            for node in ast.walk(tree):
                if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                        and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)):
                    fn = node.value.func
                    fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                    if fname == "compile":
                        for arg in list(node.value.args) + [k.value for k in node.value.keywords]:
                            if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                                    and "asset:" in arg.value):
                                offenders.append(arg.value)
        assert not offenders, (
            "asset_response.py 里出现了自己写的 asset: 正则 —— 应复用 "
            f"asset_refs.parse_asset_ref：{offenders}"
        )

    def test_module_imports_parse_asset_ref_from_asset_refs(self):
        """必须**真的 import** `parse_asset_ref`（而不是自己写）。"""
        import app.services.asset_response as mod

        assert mod.parse_asset_ref is not None
        from app.services.asset_refs import parse_asset_ref

        assert mod.parse_asset_ref is parse_asset_ref, (
            "asset_response.parse_asset_ref 不是 asset_refs.parse_asset_ref 本身"
        )

    def test_parse_redirect_body_calls_the_imported_symbol(self):
        """判据二：`parse_redirect_body` 的函数体里**真的调用**了那个符号。

        「import 了但没真用」是 import 断言守不住的形态，所以再扫一次调用。
        """
        import ast
        import inspect

        import app.services.asset_response as mod

        tree = ast.parse(inspect.getsource(mod.parse_redirect_body))
        called = {
            (n.func.id if isinstance(n.func, ast.Name)
             else n.func.attr if isinstance(n.func, ast.Attribute) else "")
            for n in ast.walk(tree) if isinstance(n, ast.Call)
        }
        assert "parse_asset_ref" in called, (
            f"parse_redirect_body 的函数体里没有调用 parse_asset_ref()，实际调用：{called}"
        )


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

        ⚠️ **2026-10-04（D1 修复）本用例第一段的期望从 200 改成 400**，且这不是
        「放宽断言凑绿」：原来的 `200` 断言**就是缺陷本身** —— 它把「只改 body、
        沿用库里的 image 格式」这条绕过闸门的路钉成了期望行为（实测 16MB body
        入库 + 一条 16,003,345 字节的版本快照）。断言方向从「必须放行一个超限
        body」翻成「必须拒掉它」，是收紧。

        判据也随之搬家：原判据是「把更新侧的检查挪进 `_check_delay_fields` 的
        `st is None` 提前 return 之后，本例会红（变成 200）」。**修复后这条判据
        在端点上已经失效** —— 路由层那道闸门会把同样的请求也拒成 400，两道都
        拒时端点**分不清是哪一道在查**，那条变异会 ESCAPE。判据已搬到
        `TestUpdateEffectiveFormatGate.test_schema_validator_survives_delay_early_return`
        （直接构造 `ExampleUpdate`，绕开路由层），那里它仍然是承重的。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        # response_format 本次不传 → 生效格式取自库里那一行（image）→ 拒
        assert r.status_code == 400, r.text
        assert r.json()["message"] == _SPEC_TOO_LARGE

        async with _client() as c:
            r2 = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        # 本次显式带 image → schema 层那条 validator 独立守着，仍是 422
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


# ---------------------------------------------------------------------------
# D1（2026-10-04）：`PUT` 不带 `response_format` 时按**生效格式**判闸门
# ---------------------------------------------------------------------------

class TestUpdateEffectiveFormatGate:
    """`PUT /examples/{id}` 的 64KB 闸门按**本次生效的格式**判，而不是只看
    请求里显式带的那一个。

    ## 缺陷本体（D1，已实测复现）

    `response_format=None` 在更新语义里是「本次不改格式」，**生效格式在库里**，
    而 schema 层看不到库。于是 `ExampleUpdate._check_inline_image_size` 那条
    validator 判 `self.response_format == "image"` 时，「只改 body、沿用库里的
    image 格式」这条路**整条绕过闸门**：

    ```
    PUT /api/v1/examples/289  {"response_body": "A"×16_000_000}   # 不带 format
    → 200；库里一条 16MB 的 example 行 + 一条 16,003,345 字节的版本快照
    ```

    50 个版本 ≈ 800MB —— 而这道闸门**自述的用途**就是「防 example_versions 把
    巨串复制 50 份撑爆历史版本表」。闸门被绕过恰好打穿它自己的目的：
    **判据比它要防的东西更窄**。这不是「运行时有兜底所以没关系」——兜底是
    另一层（按解码后字节数），不负责在**保存时**挡住撑爆版本表的大 body。

    ## 本类的判据设计（哪些能杀掉哪些变异）

    实测结果见 `d1-report.md` 的变异对照表（13 个变异，其中 M11/M12 是闸门阈值
    的既有代码）。下表是**预期**，与实测一致：

    | 变异 | 被谁杀掉 |
    |---|---|
    | 闸门整段删掉 / 不再调 `check_inline_with_format`（M1/M2） | T1、T10、T11 等 7 条 |
    | 用 `example.response_format`（**忽略**请求里显式带的）（M3） | T7、T8 |
    | 判据写成「任何格式都查」（收紧到误伤正常更新）（M4） | T4、T5、T13 等 5 条 |
    | 不 catch `ValueError`（→ 500）（M5） | T1、T2 等 7 条 |
    | 把检查搬到 setattr **之后**（M6） | T15（**仅此一条**，理由见那条的 docstring） |
    | 把检查挪到 `ensure_initial_version` 之后（M8） | T17（源码顺序；实测**逃逸过**） |
    | 挪到 404 / 鉴权之前（M7） | T14（404）、T-new（403） |
    | 把 validator 塞进 `_check_delay_fields` 的提前 return 之后（M9） | T12 |
    | 阈值比较写成 `>=`（差一个字符）（M11/M12） | T10、T11 |
    | 改用 `exclude_unset` 语义而非「非 None 才覆盖」（M13） | T17 |

    ## 状态码：为什么这里 400 而不是 422

    两条入口，两个状态码，是**故意**的：

    - **本次显式带 `response_format=image`** → schema 层 validator 抛 → **422**
      （本仓库 schema 层一律 422，见 `TestSaveTimeGate` 类 docstring）
    - **本次不带 format、生效格式取自库里** → 只能在路由层判 → `AppError(
      BAD_REQUEST)` → **400**

    ⚠️ 这与规格 §6「保存时用 422 而非 400」**不一致**，已作为遗留项记进
    `d1-report.md`：规格给 422 的理由是「凑 400 要把检查复制到 5 条写入路径」，
    而本路径**不复制**（格式只从库里那一行解析一次），所以 400 在这里是站得住的；
    但同一个概念错误现在有两个状态码，前端需同时处理。要不要统一由规格裁定。

    两段状态码都被显式钉住，免得有人把任一条「统一」掉时以为无行为变化。
    """

    # ---- D1 本体：只改 body、库里是 image ----

    async def test_body_only_update_on_image_example_rejected(self, session):
        """⚠️ 本类的核心用例，就是 D1 现在漏的那一条。

        判据用**规格 §9 的独立字面量** `_SPEC_TOO_LARGE`（不从
        `asset_response` import 常量 —— 改了常量两侧一起变，是恒真断言）。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 400, r.text
        assert r.json()["message"] == _SPEC_TOO_LARGE

    async def test_rejection_is_controlled_400_not_500(self, session):
        """⚠️ 失败必须是**受控**的 400，不能 500。

        判据里有三个独立哨兵：错误码字符串（字面量，不 import `ErrorCode`，
        否则「把 BAD_REQUEST 换成别的码」两侧一起变）、规格文案、以及全局兜底
        middleware 的 500 文案「服务器内部错误」——`check_inline_text_len` 抛的
        是 `ValueError`，不接住就直接冒到那里去了，用户看到的是「服务器内部错误」
        而不是「你贴的图太大了」。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": "A" * (INLINE_MAX_BYTES * 2)},
            )
        assert r.status_code == 400, r.text
        assert r.json()["error"] == "bad_request"
        assert r.json()["message"] == _SPEC_TOO_LARGE
        assert "服务器内部错误" not in r.text

    async def test_rejected_update_leaves_db_and_versions_untouched(self, session):
        """被拒的保存不许把巨 body 写进库、不许留下版本记录。

        判据是**可观测事实**（库里那一行 + 版本表行数），不是源码形状。

        版本数判据：创建时记 v1（source=create）→ 正常保存应变 2 →
        **被拒必须还是 1**。

        ⚠️ **本条不要当成「校验在 setattr 之前」的守卫** —— 那一半是黑盒测不出来的
        （事务回滚会把痕迹抹掉，详见
        `test_gate_is_called_before_setattr_and_version_snapshot`
        里 M6/M8 的实测）。本条真正守的是「超限 body 不会被**提交**进库」，
        这件事无论闸门放在哪都得成立。
        """
        from sqlalchemy import func as sa_func
        from sqlalchemy import select

        from app.models.example import ApiExample
        from app.models.example_version import ExampleVersion

        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})

        async def _versions() -> int:
            return (
                await session.execute(
                    select(sa_func.count(ExampleVersion.id)).where(
                        ExampleVersion.example_id == ex_id)
                )
            ).scalar_one()

        assert await _versions() == 1, "前置：创建只应记 v1"

        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 400, r.text

        ex = await session.get(ApiExample, ex_id)
        await session.refresh(ex)
        assert ex.response_body == B64_PNG, "被拒的请求不许把巨 body 写进去"
        assert ex.response_format == "image"
        assert await _versions() == 1, "被拒的保存不许留下版本记录"

    # ---- 反向：闸门不许收紧到误伤正常更新 ----

    async def test_body_only_update_on_json_example_allowed(self, session):
        """库里是 json → 只改 body 放行（json 本来就没有长度上限）。

        同时断言**body 真的写进去了**：只断 200 的话，「200 但什么都没保存」
        也会绿，那种绿灯守不住任何东西。
        """
        big = '{"a":"' + "x" * 90000 + '"}'
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": big},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_body"] == big
        assert r.json()["response_format"] == "json"

    async def test_body_only_update_on_asset_example_allowed(self, session):
        """库里是 asset → 只改 body 放行（image 闸门不许外溢到 asset）。

        body 形态是「合法引用 + 巨量首尾空白」：`_strip_body` 剥完只剩
        `asset:1`（载荷 7 字符），而整串远超绝对上限 —— 所以**只要闸门误触发
        一定是 400**，判据不会因「body 其实不大」而恒绿。

        ⚠️ 这里**故意不用** `asset:` + 一长串数字的形态：实测那条会踩到
        `asset_refs.extract_asset_refs` 里 `int(m.group(1))` 的 Python 3.11+
        4300 位整数转换上限，`ValueError` 从 ORM 属性 `set` 监听器里冒出去变成
        500 —— 那是**另一个**缺陷（与本次 D1 无关、与 response_format 无关，
        任何写入路径都踩得到），已记进 d1-report 疑虑一节，不在本次三文件
        改动范围内。别把这里的 fixture 顺手「简化」成那个形态。
        """
        big = " " * 200000 + "asset:1"
        assert len(big) > INLINE_MAX_BODY_CHARS  # 前置：真的超限
        ex_id = await _create_example(
            session, {"response_format": "asset", "response_body": "asset:3"})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": big},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_body"] == big
        assert r.json()["response_format"] == "asset"

    async def test_explicit_json_format_allows_oversized_body(self, session):
        """显式带 `response_format=json` + 超大 body → 放行。

        守住旧路上「本次显式带格式」的那一半：`check_inline_text_len` 的
        docstring 明写「只管 image 格式」，json 没有长度上限（这是全仓既有行为，
        `test_create_non_image_format_allows_large_body` 把创建侧钉着）。
        """
        big = '{"a":"' + "x" * 90000 + '"}'
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "json", "response_body": big},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_body"] == big

    async def test_switch_image_to_json_allows_oversized_body(self, session):
        """⚠️ **生效值**优先于库里那一行：image → json 换格式时放行。

        这条杀「永远用 `example.response_format`」那个变异。只测「库里是 image
        就该拒」的话，那个变异与正确实现在该用例上结论相同 —— 恒绿。
        """
        big = '{"a":"' + "x" * 90000 + '"}'
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "json", "response_body": big},
            )
        assert r.status_code == 200, r.text
        assert r.json()["response_format"] == "json"
        assert r.json()["response_body"] == big

    async def test_rename_only_update_on_image_example_allowed(self, session):
        """只改名字（**不带 body**）不许被闸门挡住。

        生效格式仍是 image，但本次没带 `response_body` → 闸门判的是
        `check_inline_text_len(None)`，放行。这是刻意的：闸门查的是**本次要
        写入的** body，不是库里那一行的存量 body。让它去查存量，就会出现
        「一行闸门拦不住写入的脏数据、却挡住了后续所有改名」这种倒挂。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"name": "改名后的响应"},
            )
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "改名后的响应"
        assert r.json()["response_body"] == B64_PNG

    # ---- 显式带格式的那条老路：schema 层 validator 独立守着 ----

    async def test_explicit_image_format_still_rejected_at_schema_layer(self, session):
        """本次显式带 image → **422**（schema 层），不是 400。

        这条守的是**被保留**的那条 `_check_inline_image_size`。两段状态码都被
        钉住：有人把路由侧闸门挪进 schema、或反过来统一状态码时，会在这里露出来。
        """
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 422, r.text
        assert _SPEC_TOO_LARGE in r.text

    async def test_switch_json_to_image_with_oversized_body_rejected(self, session):
        """json → image 换格式 + 超限 body → 拒（换上去的那个格式也要查）。"""
        ex_id = await _create_example(
            session, {"response_format": "json", "response_body": '{"a":1}'})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": "image",
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 422, r.text
        assert _SPEC_TOO_LARGE in r.text

    def test_schema_validator_survives_delay_early_return(self):
        """⚠️ schema 层那条 validator 不许被 `_check_delay_fields` 的提前 return 带走。

        **直调 schema、绕开路由层**是这条存在的全部理由：修复后路由层也查，
        两道都拒时端点观测**分不清是哪一道在查**，那个变异会 ESCAPE。

        判据：构造一个**不带任何 delay 字段**的 `ExampleUpdate`
        （`delay_strategy is None` → `_check_delay_fields` 立刻 return），
        它**仍必须**抛。把检查挪到那个 return 之后，本条立刻红。
        """
        from pydantic import ValidationError

        with pytest.raises(ValidationError) as e:
            ExampleUpdate(
                response_format="image",
                response_body=_b64(_png_of_size(INLINE_MAX_BYTES * 2)),
            )
        assert _SPEC_TOO_LARGE in str(e.value)

    # ---- 边界：判据必须是「恰好等于放行、+1 拒」 ----

    async def test_payload_cap_boundary_through_update(self, session):
        """载荷长度上限的夹逼，且必须**逐字符**对齐。

        载荷用 `"A" * INLINE_MAX_TEXT_CHARS` **独立构造**，不经 base64 长度
        公式 —— 那样夹逼的判据会变成「常量 vs 常量算出来的同一个数」。
        长度用 `inline_payload_len`（**纯查询、绝不抛**的那一套，与闸门分开）
        核对，保证送进端点的确实是边界值而不是碰巧短一点的字符串。

        杀 `>` 写成 `>=`：那样「恰好等于」会变成拒，本条前半段就红。
        """
        at_cap = "A" * INLINE_MAX_TEXT_CHARS
        # 前置：确认载荷真的顶在阈值上（否则「放行」恒真）
        assert inline_payload_len(at_cap) == INLINE_MAX_TEXT_CHARS
        # 整串也要在绝对上限之内，否则测到的是另一道闸门（下面那条单独测）
        assert len(at_cap) <= INLINE_MAX_BODY_CHARS

        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": at_cap},
            )
        assert r.status_code == 200, r.text

        over = "A" * (INLINE_MAX_TEXT_CHARS + 1)
        assert inline_payload_len(over) == INLINE_MAX_TEXT_CHARS + 1
        async with _client() as c:
            r2 = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": over},
            )
        assert r2.status_code == 400, r2.text
        assert r2.json()["message"] == _SPEC_TOO_LARGE

    async def test_whole_string_cap_boundary_through_update(self, session):
        """整串绝对上限的夹逼，形态就是**空白填充绕过**本身。

        前导空白让载荷合法（剥空白后正好 `INLINE_MAX_TEXT_CHARS`）而整串顶到
        `INLINE_MAX_BODY_CHARS`。这正是 `asset_response` 模块 docstring 里那个
        「15MB 空白 + 41 字节图 → 两道闸门同时放行 → 复制 50 份 = 750MB」的
        绕过口，在**路由层的生效格式**这一路上再走一遍。

        「恰好等于」必须放行：这是「不误拒合法内容」，与前一行的「必须拒」是
        同一条断言的两面，只测其一会漏掉「把阈值收紧 1 字符」这种改坏方式。
        """
        pad = INLINE_MAX_BODY_CHARS - len(payload_of_max)
        at_cap = " " * pad + payload_of_max
        assert len(at_cap) == INLINE_MAX_BODY_CHARS
        assert inline_payload_len(at_cap) == INLINE_MAX_TEXT_CHARS

        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": at_cap},
            )
        assert r.status_code == 200, r.text

        over = " " + at_cap
        assert len(over) == INLINE_MAX_BODY_CHARS + 1
        async with _client() as c:
            r2 = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_body": over},
            )
        assert r2.status_code == 400, r2.text
        assert r2.json()["message"] == _SPEC_TOO_LARGE

    # ---- 入口语义与顺序 ----

    def test_entry_point_judges_by_effective_format_not_request_format(self):
        """`check_inline_with_format` 的判定只看**传进来的生效格式**。

        这是「两个入口共用一个判定」的守卫：改成「自己也去看 `self.response_format`」
        的话，路由侧那一路（请求不带 format、生效格式在库里）会**静默放行**，
        而 D1 正是从这个洞里漏出去的。
        """
        u = ExampleUpdate(response_body=_b64(_png_of_size(INLINE_MAX_BYTES * 2)))
        assert u.response_format is None
        with pytest.raises(ValueError) as e:
            u.check_inline_with_format("image")
        assert str(e.value) == _SPEC_TOO_LARGE
        # 非 image 的生效格式一律放行（json/xml/html/text/asset/None）
        for fmt in ("json", "xml", "html", "text", "asset", None):
            u.check_inline_with_format(fmt)

    async def test_unknown_example_still_404_before_gate(self, session):
        """⚠️ 闸门不许被提到 404 / 鉴权之前。

        顺序错了的话，一个对**不存在**的 example 的 PUT 只要带超限 body 就会
        拿到 400 而不是 404 —— 那是把「资源不存在」和「你贴的图太大」混成一条
        信息，也是个信息泄露面。
        """
        await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                "/api/v1/examples/99999999",
                headers=_bearer("alice"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 404, r.text

    async def test_forbidden_user_gets_403_not_400(self, session):
        """⚠️ 闸门不许抢在**成员校验**前面。

        复审实测（变异 M7 首版）：把闸门整块挪到 `_get_example_or_404` 之后、
        `assert_member_strict` 之前，**31 条用例全绿** —— 当时没有任何一条
        覆盖「越权 + 超限 body」这个组合。那样非成员拿到的是 400「你贴的图太大」
        而不是 403：既泄露了资源存在性，也把两种完全不同的处置混成一条。

        这条是**独立**于 `test_unknown_example_still_404_before_gate` 的：
        一个守「资源不存在」，一个守「不是你」。

        ⚠️ 别在这里自己调 `_seed_api` —— `_create_example` 内部已经调过一次，
        再调一次会插第二个 `alice` 撞唯一键（实测 IntegrityError）。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        from app.models.user import User
        from app.security import hash_password

        # bob 不在 demo 项目里 -> 严格写操作守卫会 403
        session.add(User(username="bob", password_hash=hash_password("p")))
        await session.commit()

        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("bob"),
                json={"response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 403, f"实际 {r.status_code}：{r.text}"
        assert r.json()["error"] == "forbidden"

    def test_gate_is_called_before_setattr_and_version_snapshot(self):
        """⚠️ 「校验发生在写库之前」这条约束，黑盒层**测不出来**，
        所以这里用源码顺序钉（项目已有同形先例：`TestSyncBypassTripwires`）。

        ## 为什么必须承认黑盒不可观测（实测，不是推理）

        被拒的请求抛 `AppError` → FastAPI handler 返回 400 →
        `get_session` 的 `async with` 关闭 session 时**回滚**未提交事务。
        于是「先写后判」在库里留下的全部痕迹（巨 body、被 set 过的
        `response_format` 列、多出来的版本记录）**都被回滚抹掉**，响应也仍是
        400 —— 黑盒上与正确实现**完全一致**。

        变异实测（首轮，跑的是**旧**的 122 条）：

        - **M8**（闸门挪到 `ensure_initial_version` 之后）：**杀 0 条**，全绿。
        - **M6**（闸门挪到 `setattr` 之后）：只杀 1 条，且是靠它顺带弄坏了
          显式 null 那条路，**与本不变量无关**。

        两条都是「变异全绿」。M8 之所以一条都不杀，正是因为库里那两条
        可观测断言（body 未变 / 版本数仍为 1）都被回滚掩盖了 —— 这就是本条
        存在的理由。

        ## 判据

        用 `ast` 读 `update_example` 的函数体，比对三个**可定位节点**的行号：
        `body.check_inline_with_format(...)` 调用 vs
        写回循环里的 `setattr` 调用、`ensure_initial_version` 调用。
        两个下界都要：闸门晚于 `ensure_initial_version` 就是 M8（实测逃逸）。
        判据不依赖源码文本排版，也不依赖「注释里写了什么」。
        """
        import ast
        import inspect

        from app.routers import examples as mod

        tree = ast.parse(inspect.getsource(mod.update_example))

        def _lines_where(pred) -> list[int]:
            return sorted(
                n.lineno for n in ast.walk(tree)
                if isinstance(n, ast.Call) and pred(n)
            )

        gate = _lines_where(
            lambda n: isinstance(n.func, ast.Attribute)
            and n.func.attr == "check_inline_with_format"
        )
        writes = _lines_where(lambda n: isinstance(n.func, ast.Name) and n.func.id == "setattr")
        ensure_ver = _lines_where(
            # `from ... import ensure_initial_version` 之后调用点是 **Name**，
            # 不是 Attribute —— 判据写错会让本条恒红（实测踩过：
            # 上面那条 assert "判据本身失效了" 就是它兜住的）。
            lambda n: isinstance(n.func, ast.Name)
            and n.func.id == "ensure_initial_version"
        )
        assert len(gate) == 1, (
            f"update_example 里应恰好调一次 check_inline_with_format，实际 {gate}"
        )
        assert writes, "update_example 里没找到 setattr —— 判据本身失效了"
        assert ensure_ver, "update_example 里没找到 ensure_initial_version —— 判据本身失效了"
        assert max(gate) < min(writes), (
            f"闸门行 {gate} 必须早于 setattr 行 {writes}；"
            "「先写后判」在黑盒上测不出来（事务回滚会抹掉痕迹），只能在这里钉"
        )
        assert max(gate) < min(ensure_ver), (
            f"闸门行 {gate} 必须早于 ensure_initial_version 行 {ensure_ver}；"
            "否则被拒的保存会先留下一条「修改前」版本记录（变异 M8 实测逃逸过）"
        )

    async def test_explicit_null_format_falls_back_to_stored_format(self, session):
        """显式 `{"response_format": null}` 与「不传」同义，回落到库里那一行。

        如实记录一处**刻意的不对称**（不是 bug，但也不该被当成没看见）：

        - 闸门按**回落**后的口径判（生效格式 = image）→ 拒
        - 而下面的 `setattr` 循环用 `exclude_unset=True`，**显式 null 是被 set
          的** → 库里那一行的格式会真的被清成 `None`

        所以这一次请求里，闸门判的格式与最终落库的格式不同，且闸门**更严**。
        本用例把这个选择钉成可见的：口径统一成「非 None 才覆盖」，还是保持
        「显式 null 也回落」，是有取舍的，改这里时应当是有意为之。
        """
        ex_id = await _create_example(
            session, {"response_format": "image", "response_body": B64_PNG})
        async with _client() as c:
            r = await c.put(
                f"/api/v1/examples/{ex_id}",
                headers=_bearer("alice"),
                json={"response_format": None,
                      "response_body": _b64(_png_of_size(INLINE_MAX_BYTES * 2))},
            )
        assert r.status_code == 400, r.text
        assert r.json()["message"] == _SPEC_TOO_LARGE