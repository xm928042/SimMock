# 资源库 + 响应模板返回图片/文件 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 新增项目级「资源库」菜单（上传一次、多处引用），并让响应模板能返回图片与文件（含 302 跳转到外部 URL）。

**架构：** 资源以 base64 存 `mockplat_assets` 表（自包含、零新增基础设施）。响应模板不新增字段——`response_body` 里写 `asset:<id>`（引用资源）或 `data:image/...;base64,...`（≤64KB 内联），由新增的 `response_format` 值 `image`/`asset` 区分。`api_examples.asset_refs`（派生 JSON 列）让「谁引用了这个资源」变成一次小列查询，而不是在 MEDIUMTEXT 上做 GB 级 LIKE 扫描。

**技术栈：** FastAPI + SQLAlchemy 2.x async + Alembic + MySQL 5.7/8.0；Vue 3 + TypeScript + Element Plus + Monaco

**规格：** `docs/superpowers/specs/2026-09-30-asset-library-design.md`

**任务编号对照**（脚本按数字抽简报，正文按字母指代）：

| 编号 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 段 | A1 | A2 | A3 | A4 | A5 | A6 | B1 | B2 | B3 | B4 | B5 | B6 | B7 |
| 交付 | 嗅探 | 表与迁移 | 系统设置 | 校验配额 | 路由 | 前端 | 引用保护 | 解析 | mock 运行时 | 编辑器 | 试一试日志 | 文档 | 端到端 |

---

## 铁律（每个任务都适用，违反即返工）

1. **测试库只用 MySQL，不用 sqlite**：`MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest <文件> -q`

   > **库名为什么是 `mockapi_test_assets` 而不是 `mockapi_test`**：本计划在
   > `.worktrees/asset-library` 的独立分支上跑，而主工作区有另一会话正在
   > `m1-foundation` 上并行开发并使用 `mockapi_test` —— 同一个 MySQL 库并发跑
   > pytest 会互相截断表。仍然是 MySQL（满足「拒绝 sqlite」的本意：方言覆盖，
   > 历史上 sqlite 下全绿的 `NULLS LAST`、保留字裸写等问题就是这么漏掉的）。
   > 本仓库已有同款先例：`mockapi_test_r4/r5/r6`、`mockapi_f1` 等均为按会话隔离的库。
2. **迁移必须临时库试跑 upgrade→downgrade→upgrade 三轮**，绝不碰开发/生产库
3. **不建外键**：`mockapi_schema.sql` 第 3-4 行明文「本脚本不创建外键约束」，级联由 `app/services/cascade.py` 保证。迁移与 DDL 脚本必须长得一样
4. **前端改动必跑** `cd frontend && ./node_modules/.bin/vue-tsc --noEmit`，必须干净
5. **只提交本次任务的文件**：工作区常有其它会话的进行中改动
6. **错误文案 vendor-neutral**：不出现内部字段名、不出现英文异常类名、不出现 500、不整页倾倒堆栈

## 文件结构

| 文件 | 职责 |
|---|---|
| `backend/app/services/asset_sniff.py` | 纯函数：magic number 嗅探真实 mime + 图片宽高解析。**无 IO、无 DB** |
| `backend/app/services/asset_store.py` | 上传校验（大小/类型/文件名净化）+ 配额统计 + base64 编解码 |
| `backend/app/services/asset_refs.py` | 纯函数：body 文本 → 静态 `asset:<id>` 列表；`asset_refs` 列的读写同步 |
| `backend/app/services/asset_response.py` | 纯函数：body 文本 → `(mime, bytes)` 或 302 指令。运行时与预览端点共用 |
| `backend/app/models/asset.py` | `Asset` ORM |
| `backend/app/schemas/asset.py` | `AssetRead` / `AssetCreate` / `AssetUpdate` |
| `backend/app/routers/assets.py` | 资源 CRUD + 上传 + 预览端点 |
| `frontend/src/api/assets.ts` | 请求封装 |
| `frontend/src/views/AssetLibraryView.vue` | 资源库页面 |
| `frontend/src/components/workbench/AssetPicker.vue` | 资源选择器（弹窗，插值到 body） |

**为什么把解析拆成 3 个纯函数模块**：`asset_sniff` / `asset_refs` / `asset_response` 都是无 IO 的纯逻辑，可以在没有 DB、没有 HTTP 的情况下单测，且**运行时与预览端点共用同一份**（规格 §6 硬性要求：不允许两处各写一遍解析）。

---

# 第一段：资源库（A 段）

独立可交付：上传完就能当素材管起来，响应模板还不引用它。

### 任务 1（A1）：magic number 嗅探与图片宽高（纯函数，无 IO）

**文件：**
- 创建：`backend/app/services/asset_sniff.py`
- 测试：`backend/tests/test_asset_sniff.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_asset_sniff.py`：

```python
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

    def test_bom_ws_interleaved_sweep(self):
        """BOM 与空白可交替出现，必须剥到不动点而不是固定次数。

        固定两次 lstrip 只能吃掉 `空白→BOM→空白` 一种次序；交错出现
        （`BOM+空白+BOM+空白+…`）时剩下的 BOM 留在 stripped 里，所有前缀
        匹配失配 → 落 text/plain → 不 denylist → 静默存库。

        注意：所有构造都必须让**完整载荷留在 256 字节窗口内**。标记被
        挤出窗口是另一类边界（见 test_markers_beyond_window_are_text），
        两种成因混在一起测，失败时定位不到真正的原因。
        """
        payloads = [
            b"<script>alert(1)</script>",
            b"<!DOCTYPE html><script>x</script>",
            b'<?xml version="1.0"?><html><body><script>x</script>',
            b'<?xml-stylesheet type="text/xsl" href="a.xsl"?><r><script>x</script></r>',
            b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
            b"<html><body><iframe src=evil></iframe>",
        ]
        for ws in (b" ", b"\r\n", b"\t\n ", b"\x0b\x0c"):
            for depth in (1, 2, 3, 5):
                unit = b"\xef\xbb\xbf" + ws * 10      # 每层 3 + len(ws)*10 字节
                for payload in payloads:
                    prefix = unit * depth
                    data = prefix + payload
                    assert len(data) <= 256, (ws, depth, len(payload))
                    got = sniff_mime(data)
                    assert got in SCRIPT_MIME_DENYLIST, (depth, ws, payload, got)

    def test_bom_then_long_whitespace_still_rejected(self):
        """BOM 后长空白：剥到不动点后剩余空白仍要继续剥。

        ws_len 上限 228 = 256 - len(BOM) - len(载荷)，保证标记完整
        落在窗口内；超过这个值是窗口截断问题，不是剥的次数问题。
        """
        payload = b"<script>alert(1)</script>"
        for ws_len in (100, 128, 200, 228):
            data = b"\xef\xbb\xbf" + b" " * ws_len + payload
            assert len(data) <= 256, ws_len
            assert sniff_mime(data) in SCRIPT_MIME_DENYLIST, ws_len

    def test_markers_beyond_window_are_text(self):
        """**已知边界，不是 bug**：标记整体落在 256 字节窗口之外就认不出。

        与 BOM 无关 —— 无 BOM 的 `250 字节空白 + <script>` 同样落 text/plain，
        因为 head=data[:256] 把 `<script>` 截成 `<scrip`，`<script\\b` 的
        词边界失配。所有「只读前 N 字节」的嗅探器都有这条边界；
        要覆盖得开更大窗口或全量扫描，属另一次取舍。

        这条测试把边界钉在文档里：若将来窗口调大或改成全量扫描，
        它会红，提示同步更新 _TEXT_WINDOW 的注释与本条断言。
        """
        for ws_len in (250, 255):
            data = b" " * ws_len + b"<script>alert(1)</script>"
            assert sniff_mime(data) == "text/plain", ws_len

    def test_bom_only_at_very_start_is_insufficient(self):
        """剥 BOM 必须发生在「剥完空白之后」，而不是只在输入最开头做一次。

        `BOM + 空白 + BOM + 标记`：第二次出现的 BOM 在剥掉前导空白之后才
        暴露出来。只在开头 removeprefix 一次的写法会把它漏掉 → 前缀失配。
        这条钉住的是「剥的时机」，与 test_bom_ws_interleaved_sweep 的
        「剥的次数」是两条不同的判据。
        """
        data = b"\xef\xbb\xbf" + b"  " + b"\xef\xbb\xbf" + b"<script>alert(1)</script>"
        assert len(data) <= 256
        assert sniff_mime(data) in SCRIPT_MIME_DENYLIST

    def test_leading_html_comment_stripped(self):
        """合法 HTML 允许 doctype 前有注释，不跳就落 text/plain。"""
        assert sniff_mime(b"<!-- generated --><html><script>x</script>") == "text/html"
        assert sniff_mime(b"<!--a--><!--b-->  <!doctype html>") == "text/html"

    def test_unclosed_comment_does_not_crash(self):
        """未闭合的 <!-- 不是注释：停手，剩余字节照常判。"""
        assert sniff_mime(b"<!-- never closed <html>") == "text/plain"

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

    def test_plain_text_not_binary(self):
        """纯文本闸门（无 magic + 合法 UTF-8 → text/plain）。

        **载荷里刻意不含任何 `<`**：这样这条断言不可能被 HTML 通路
        （_HTML_LEAD_RE / XML 家族分支）救，只能由 _looks_like_text 产出。
        之前 CJK 那两条断言的值 `text/plain` 在部分落点上也可由 HTML
        通路产生，导致 m8 的修复实际无人看守 —— 强断言必须集中在
        这里，纯 CJK 那些只断言「不是二进制」这个较弱性质。
        """
        assert sniff_mime(b"id,name\n" + "张三".encode() * 100) == "text/plain"
        # 中文 CSV：真实日常载荷，同样不含 <
        assert sniff_mime("编号,名称\n1,接口一\n".encode()) == "text/plain"

    def test_cjk_text_not_binary(self):
        """中文是日常上传物：窗口末尾切在汉字中间不能判成二进制。

        必须构造得**超过 256 字节窗口**才有意义 —— 数据不足窗口时
        head 就是整份数据、末尾没有截断点，退回严格 decode() 也照样绿。
        这里只断言「不是二进制」：载荷全是 ASCII + 中文、不含 <，
        没有 HTML 通路可走，断言值不会被别的分支伪造。
        """
        data = b"a" * 250 + "中文内容".encode()
        assert len(data) > 256
        assert sniff_mime(data) != "application/octet-stream"

    def test_cjk_boundary_sweep(self):
        """把 ASCII 前缀长度扫一遍，确保任一落点都不误判。

        单点用例只能覆盖一个落点；扫 60 个落点才能证明这不是巧合。

        注意 pad ≥ 251 时数据越过 256 窗口，`a` 之后的中文可能被截断，
        但断言只要求「不是二进制」—— 强断言在 test_plain_text_not_binary。
        """
        for pad in range(200, 260):
            assert sniff_mime(b"a" * pad + "中文内容".encode()) != "application/octet-stream", pad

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
```





- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_sniff.py -q
```
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.asset_sniff'`

- [ ] **步骤 3：实现 sniff_mime / image_size / sniff_image_mime**

创建 `backend/app/services/asset_sniff.py`：

```python
"""资源类型嗅探与图片宽高解析（纯函数，无 IO、无 DB）。

三条硬性口径（规格 §5-2、§6）：
- **不信扩展名、不信客户端 Content-Type**：一律 magic number 说了算。
- **CT 一律以嗅探为准**：`data:` URI 里声明的 mime 只做交叉校验。
  理由是 `X-Content-Type-Options: nosniff` 会禁止浏览器纠正 CT ——
  一张 JPEG 被声明成 image/png 再加 nosniff，Chrome 直接不渲染。
- **脚本类（html/svg/xml/xsl）一律拒**：这些字节将来在 mock 站点上
  原样发给客户端就是给自己开 XSS。

不引 Pillow：PNG/GIF/JPEG 的宽高都在文件头固定位置，手写解析足够，
为一张缩略图引入二进制依赖不划算。
"""

from __future__ import annotations

import codecs
import re

# 允许的位图 mime（image 格式的白名单，规格 §9）
IMAGE_MIME_WHITELIST = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp",
    "image/bmp", "image/x-icon",
})

# 存储期一律拒的脚本类（浏览器会执行其中的脚本）
#
# 六项必须都有 sniff_mime 的产出路径，否则就是死条目 —— 死条目意味着
# denylist 判断形同虚设，改名成 .png 的 .html/.xml 会被静默存库。
# 见 sniff_mime 里 SVG / XML 家族 / HTML 三个分支的分工。
SCRIPT_MIME_DENYLIST = frozenset({
    "text/html", "image/svg+xml", "application/xhtml+xml",
    "application/xml", "text/xml", "application/xslt+xml",
})

# 展示给用户的白名单文案（与规格 §9 逐字一致）
_WHITELIST_HINT = "png / jpeg / gif / webp / bmp / ico"

# 宽高上限。0 < 宽高 <= 65535 是唯一的合法性口径，四个分支共用。
#
# 为什么必须卡：下游 Asset.width/height 是 Column(Integer)（MySQL 有符号
# INT，上限 2147483647），而路由只 except IntegrityError —— MySQL 越界抛的是
# DataError，接不住 → 500 逃逸（AGENTS.md 明令禁止）。
# 上限取 65535：GIF 宽高本就是 uint16，PNG/JPEG 虽是 uint32 但不存在超过
# 65535 的现实图片，统一到同一口径既堵住越界又不误伤任何真实文件。
_MAX_DIMENSION = 65535

# (magic 前缀, mime) —— 按特异性从高到低排，先匹配到的胜出。
# ZIP 放最后：PK\x03\x04 也是 xlsx/docx 的头，放前面会误判。
_MAGIC_TABLE: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "application/octet-stream"),  # 下面按 WEBP 精修
    (b"%PDF-", "application/pdf"),
    (b"{\\rtf", "application/rtf"),
    (b"\x00\x00\x01\x00", "image/x-icon"),
    (b"PK\x03\x04", "application/zip"),
)

# HTML 识别：magic 表里没有 HTML 条目的话，_looks_like_text 会把它判成
# text/plain，SCRIPT_MIME_DENYLIST 里的 "text/html" 就成了死条目 ——
# 改名成 .png 的 .html 会被静默存库，用户承诺的「脚本类一律拒」落空。
# 只认确定的前导标记，避免误伤正常的文本/配置文件。
_HTML_LEAD_RE = re.compile(
    rb"^\s*(?:<!doctype\s+html|<html\b|<head\b|<body\b|<script\b|<iframe\b"
    rb"|<svg\b|<style\b)",
    re.IGNORECASE,
)

# XML 家族的细分标记。`<?xml` 只是入口，落在 denylist 的哪一项要看内容：
# 带 <html> 是 XHTML、带 xml-stylesheet 是 XSLT，两者都能在浏览器里执行脚本，
# 光判成 application/xml 也不够 —— 必须让 denylist 精确命中。
_XHTML_MARK_RE = re.compile(rb"<\s*html\b|<\s*!doctype", re.IGNORECASE)
_XSLT_MARK_RE = re.compile(rb"<\s*\?xml-stylesheet", re.IGNORECASE)

# BMP：magic 只有 2 字节，弱前缀。用 DIB 头长度（偏移 14 的 uint32）做二次确认，
# 标准取值集合见 BITMAPINFOHEADER 及其后继结构。
#
# 不含 12/16（BITMAPCOREHEADER / OS/2 v2）：那两种的 biSize 是 **uint16**，
# 偏移 14 读 uint32 必然混入 biWidth 的高 16 位，这两个值在 _is_bmp 里根本不可达。
# 与其留两个骗人的死值，不如只收 int32 biSize 的布局 —— 认不出就老实退回
# octet-stream 走 400，而不是给前端一个错位读出来的假尺寸。
_BMP_DIB_SIZES = frozenset({40, 52, 56, 64, 108, 124})

# 前导 BOM + ASCII 空白。BOM 必须显式剥：bytes.lstrip() 无参时只剥 ASCII
# 空白，剥不掉 \xef\xbb\xbf —— Windows 编辑器存的 HTML/SVG 就带 BOM，
# 不剥就会让带 BOM 的脚本类逃过拒绝。
_BOM = b"\xef\xbb\xbf"
_ASCII_WS = b" \t\r\n\v\f"

# _strip_bom_and_ws 的迭代轮数上限。输入长度有界且每轮至少剥 1 字节，
# 理论上必然收敛；这个上限是防御性的，防止将来改动引入不终止的循环。
_STRIP_MAX_ROUNDS = 256

# 文本嗅探窗口。256 而非 64：带 XML 声明 + 长注释的 SVG/HTML，前导标记
# 可能落在 64 字节之后。代价是窗口内能藏更多「前导噪声」，所以
# _strip_bom_and_ws 必须剥到不动点而不是固定次数。
#
# 已知固有限制：标记本身在 256 字节之外（如 250 字节注释后的 <html>）
# 一律认不出 —— 这是所有「只读前 N 字节」的嗅探器的共同边界，
# 修它要开更大的窗口或全量扫描，是另一次取舍，不在本任务范围。
_TEXT_WINDOW = 256


def _is_bmp(data: bytes) -> bool:
    if len(data) < 18 or data[:2] != b"BM":
        return False
    return int.from_bytes(data[14:18], "little") in _BMP_DIB_SIZES

_OCTET = "application/octet-stream"


def _dims(w: int, h: int) -> tuple[int, int] | None:
    """宽高唯一合法性闸门：0 < 宽 <= 65535 且 0 < 高 <= 65535，否则 None。

    四个分支共用，避免「某个分支忘了判上限」这种漏法。负数语义（BMP 自上而下）
    由各分支先 abs 再送进来，这里只判幅度。
    """
    if not (0 < w <= _MAX_DIMENSION and 0 < h <= _MAX_DIMENSION):
        return None
    return (w, h)


def _strip_bom_and_ws(head: bytes) -> bytes:
    """剥掉前导 BOM、ASCII 空白与 HTML 注释，返回小写形式。

    **迭代到不动点，不能固定剥几次**：BOM 与空白可以交替出现
    （`BOM + 空白 + BOM + 空白 + 标记`），固定次数会漏掉剩下的那个 BOM ——
    漏掉就意味着所有前缀匹配失配，脚本类落 text/plain 被静默存库。
    实测固定两次 lstrip 时，`BOM + 247 字节空白 + <script>` 就能逃逸
    （3 + 247 + 2 ≥ 256，标记被挤出窗口），13 种带 <script> 的载荷全部漏过。

    终止性与开销：每轮至少剥 1 字节且输入有界 → 必定终止。正常输入
    （无 BOM 无注释）第一轮就收敛并 return，不存在性能退化。

    HTML 注释一并跳：合法 HTML 允许 doctype 前有注释
    （`<!-- generated --><html>`），不跳的话它同样落 text/plain。
    未闭合的 `<!--` 直接停手（后面没有 `-->`，不是注释，跳了会误伤）。
    """
    cur = head
    for _ in range(_STRIP_MAX_ROUNDS):
        nxt = cur.lstrip(_ASCII_WS).removeprefix(_BOM).lstrip(_ASCII_WS)
        if nxt.startswith(b"<!--"):
            end = nxt.find(b"-->", 4)
            if end == -1:
                break
            nxt = nxt[end + 3:].lstrip(_ASCII_WS)
        if nxt == cur:
            return cur.lower()
        cur = nxt
    return cur.lstrip(_ASCII_WS).lower()


def sniff_mime(data: bytes | None) -> str:
    """magic number 嗅探真实 mime；认不出返回 application/octet-stream。

    永不抛异常：未知类型是合法情况（用户可能传任意文件），由调用方
    按策略决定放不放。
    """
    if not data:
        return _OCTET
    head = data[:_TEXT_WINDOW]
    # WebP：RIFF....WEBP，magic 必须看到偏移 8..12
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    stripped = _strip_bom_and_ws(head)
    # SVG 是文本，magic 是前导标签。必须排在 XML 家族分支之前：
    # 带 <?xml?> 声明的 SVG 两边都匹配，判成 svg+xml 才是对的。
    if stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in stripped
    ):
        return "image/svg+xml"
    # XML 家族：按内容细分到 denylist 的具体条目。
    # 顺序要紧：XHTML（带 <html>）先判，否则 XHTML 会掉进 application/xml，
    # 虽同样被拒但给用户报的 mime 是错的。
    if stripped.startswith(b"<?xml"):
        if _XHTML_MARK_RE.search(stripped):
            return "application/xhtml+xml"
        if _XSLT_MARK_RE.search(stripped):
            return "application/xslt+xml"
        return "application/xml"
    for prefix, mime in _MAGIC_TABLE:
        if head.startswith(prefix):
            return mime
    if _is_bmp(data):
        return "image/bmp"
    # 没有魔数：先认 HTML（否则脚本类 denylist 形同虚设），再当普通文本
    if _HTML_LEAD_RE.match(stripped):
        return "text/html"
    if _looks_like_text(head):
        return "text/plain"
    return _OCTET


def _looks_like_text(head: bytes) -> bool:
    """无 NUL 且 UTF-8 可解 → 文本。判不准就当二进制（更安全的一侧）。

    用 final=False 的增量解码器而不是 head.decode()：定长窗口的末尾必然
    可能落在多字节字符中间（256 字节窗口切在汉字/emoji 里就会解码失败），
    而中文 CSV/JSON/日志是本产品用户的日常上传物，整份误判成二进制等于
    把文本资源全拒掉。final=False 允许末尾挂着一个不完整序列，只在真正
    的非法字节上抛错。

    不用「砍掉尾部 N 字节再解」的写法：UTF-8 最长序列 4 字节，砍 2 或 3
    都不够 —— 实测 2 万份混合文本，砍 2 误判 13158 次、砍 3 仍误判 11799 次。
    """
    if not head or b"\x00" in head:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)
    except UnicodeDecodeError:
        return False
    return True


def image_size(data: bytes | None) -> tuple[int, int] | None:
    """从文件头解析 (width, height)；非图片、截断或宽高不合理返回 None。"""
    if not data:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        # IHDR 固定在 8..16，宽高是 16..24 两个大端 uint32
        if len(data) < 24:
            return None
        w = int.from_bytes(data[16:20], "big")
        h = int.from_bytes(data[20:24], "big")
        return _dims(w, h)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        # 逻辑屏描述符在 6..10，小端 uint16
        if len(data) < 10:
            return None
        w = int.from_bytes(data[6:8], "little")
        h = int.from_bytes(data[8:10], "little")
        return _dims(w, h)
    if data[:3] == b"\xff\xd8\xff":
        return _jpeg_size(data)
    if _is_bmp(data):
        # BITMAPINFOHEADER：宽高是**有符号 int32**（负值表示图像自上而下）。
        # 必须先卡长度：18 字节 header 之后宽高才完整。不卡的话 23 字节的截断文件
        # 会被读成 (800, 88) 这种假尺寸，前端拿它排版就歪了 —— 与 PNG 分支
        # 的 len<24 闸门同理。
        if len(data) < 26:
            return None
        w = int.from_bytes(data[18:22], "little", signed=True)
        h = int.from_bytes(data[22:26], "little", signed=True)
        # 先 abs 再判上限：abs(INT32_MIN) 仍是 2147483648，照样越 INT。
        return _dims(abs(w), abs(h))
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """逐段扫 JPEG 找 SOFn 标记（n 在 C0..CF，排除 C4/C8/CC）。"""
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0xFF:
            i += 1
            continue
        if marker == 0xD9:  # EOI
            break
        if i + 4 > n:
            break
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 > n:
                break
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return _dims(w, h)
        i += 2 + max(seg_len, 2)
    return None


def sniff_image_mime(data: bytes | None) -> str:
    """嗅探并要求是**位图白名单内**的 mime，否则抛 ValueError。

    错误文案与规格 §9 逐字一致，调用方（路由层）转 400。
    """
    if not data or not data.strip():
        raise ValueError("图片格式下模板不能为空")
    mime = sniff_mime(data)
    if mime in SCRIPT_MIME_DENYLIST:
        raise ValueError(
            f"暂不支持 {mime}，可用：{_WHITELIST_HINT}"
        )
    if mime not in IMAGE_MIME_WHITELIST:
        raise ValueError(
            f"暂不支持 {mime}，可用：{_WHITELIST_HINT}"
        )
    return mime
```





- [ ] **步骤 4：运行测试验证通过**

运行：
```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_sniff.py -q
```
预期：PASS，55 passed

- [ ] **步骤 5：Commit**

```bash
git add backend/app/services/asset_sniff.py backend/tests/test_asset_sniff.py
git commit -m "feat(assets): magic number 嗅探与图片宽高解析（纯函数）

不信扩展名也不信客户端 Content-Type；CT 一律以嗅探为准，因为 nosniff 下
声明 mime 不一致会让浏览器直接不渲染。位图白名单 + 脚本类拒绝，不引 Pillow。"
```

---

### 任务 2（A2）：`mockplat_assets` 表与迁移 0042

**文件：**
- 创建：`backend/app/models/asset.py`
- 创建：`backend/alembic/versions/0042_assets.py`
- 修改：`backend/app/models/__init__.py`
- 修改：`backend/app/models/example.py`（加 `asset_refs` 列）
- 修改：`mockapi_schema.sql`
- 修改：`backend/app/services/cascade.py`
- 测试：`backend/tests/test_migrations.py`（追加用例）

- [ ] **步骤 1：编写失败的测试**

在 `backend/tests/test_migrations.py` 末尾追加。

> ⚠️ **该文件没有 `mysql_engine` 之类的 fixture**（全文 1086 行，测试都是同步函数 +
> 模块级 helper）。**不要新造 async fixture**，照既有形态写：
>
> | 用途 | 现成的 helper |
> |---|---|
> | 造干净的临时 MySQL 库 | `_recreate_mysql_db(db)` —— root 重建库 + `GRANT` 给 mockuser |
> | 拿 async / sync 两种 URL | `_mysql_urls(db)` → `(async_url, sync_url)` |
> | 构造 alembic Config | `_make_alembic_cfg(db_url)` |
> | 驱动协程 | `_run(coro)` |
> | 临时改 app 的 DB URL | `_set_async_db_url(u)` / `_restore_db_url(old)` |
> | 断言表存在 | `_mysql_tables(conn)`（返回表名 set） |
> | 断言列可空性 | `_mysql_nullable(conn, table, column)` |
>
> 常量 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_ROOT_PASSWORD` 在该文件顶部，直接用。
> 命名照既有 `test_<rev>_<什么>` 形态；**该文件已有 `..._downgrade_gate` 与
> `..._clean_structural_cycle` 两类用例，后者就是 upgrade→downgrade→upgrade 三轮** ——
> 0042 照抄 `_clean_structural_cycle` 的骨架，这是本仓库迁移测试的既有惯例。

骨架（细节按上述 helper 调整）：

```python
def test_0042_assets_table_and_asset_refs_column():
    """0042：建 mockplat_assets 表 + api_examples.asset_refs 列，三轮可逆。"""
    db = "mockapi_t0042"
    asyncio.run(_recreate_mysql_db(db))
    async_url, sync_url = _mysql_urls(db)
    # upgrade → 断言表与列都在
    # downgrade → 断言表与列都没了
    # upgrade → 再断言一次（这轮才是「可逆」的真正证据）
```


- [ ] **步骤 2：运行测试验证失败**

运行：
```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_migrations.py -q -k 0042
```
预期：FAIL，断言 `mockplat_assets 未建`（表不存在）

- [ ] **步骤 3：创建 `Asset` ORM**

创建 `backend/app/models/asset.py`：

```python
"""资源库：上传一次、多处引用的图片/文件素材（规格 §3.1）。

- base64 存 MEDIUMTEXT：自包含、零新增基础设施（不引磁盘/对象存储），
  代价是 DB 占用 = 原件 ×1.33，单行上限 16,777,215 B 反推出原文件 ≤11MB
  （规格 §4 算过：12MB 恰好超 1 字节）。
- **不建外键**：mockapi_schema.sql 第 3-4 行明文「本脚本不创建外键约束」，
  级联由 app/services/cascade.py 保证。迁移与 DDL 脚本必须长得一样。
- url 型不存字节（size_bytes=0）：服务端不代抓，大小未知且不该猜。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, Text
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.types import JSON

from app.models.base import _utcnow


class Asset(Base):
    """项目级资源（图片/文件/外部 URL）。"""

    __tablename__ = "mockplat_assets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, nullable=False, index=True)
    # upload = 存字节；url = 只存地址，运行时 302 跳转（不代抓）
    kind = Column(String(8), nullable=False, default="upload")
    name = Column(String(100), nullable=False)
    # 由 magic number 嗅探得出，不采信扩展名与客户端 Content-Type
    mime = Column(String(100), nullable=False)
    # 进 Content-Disposition，保存前必须净化（引号/CRLF 即响应头注入）
    filename = Column(String(255), nullable=False)
    size_bytes = Column(BigInteger, nullable=False, default=0)
    content_b64 = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=True)
    url = Column(String(2048), nullable=True)
    # inline = 浏览器直接渲染；attachment = 强制下载（安全默认）
    delivery = Column(String(10), nullable=False, default="attachment")
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    created_by = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Asset(id={self.id}, name={self.name!r}, kind={self.kind!r})>"
```

先读 `backend/app/models/base.py` 确认 `_utcnow` 与基类导出的真实名字，照抄同目录其它模型的写法。

- [ ] **步骤 4：给 example 加 `asset_refs` 列**

修改 `backend/app/models/example.py`，在 `response_format` 定义之后插入：

```python
    # 资源引用（2026-09-30）：body 里静态 `asset:<id>` 的 id 列表，**服务端维护的
    # 派生列**。存在的唯一理由是「谁引用了这个资源」要能一次查出来 —— 用
    # LIKE '%asset:12%' 反查会在 MEDIUMTEXT 上做 GB 级扫描（每行可达 16MB）。
    # 不进 example_versions.SNAPSHOT_FIELDS：派生列，回滚时随 body 重新推导。
    asset_refs = Column(JSON, nullable=True)
```

并在文件顶部 import 段补 `JSON`（若尚未 import）。

- [ ] **步骤 5：写迁移 0042**

创建 `backend/alembic/versions/0042_assets.py`：

```python
"""资源库表 + example.asset_refs 列

Revision ID: 0042
Revises: 0041
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

_TBL = "mockplat_assets"


def upgrade() -> None:
    # 全新表，行数与项目数同量级，CREATE TABLE 代价可忽略。
    #
    # **不建外键**：mockapi_schema.sql 第 3-4 行明文「本脚本不创建外键约束；
    # 级联清理由应用层保证（见 app/services/cascade.py）」，两侧必须一致。
    op.create_table(
        _TBL,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        # base64 存 MEDIUMTEXT：原文件 ≤11MB 时 base64 ≤15,379,116 字节，
        # 留 1.4MB 余量（规格 §4 算过 12MB 恰好超限 1 字节）
        sa.Column("content_b64", mysql.MEDIUMTEXT(), nullable=True),
        sa.Column("url", sa.String(length=2048), nullable=True),
        sa.Column("delivery", sa.String(length=10), nullable=False,
                  server_default="attachment"),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # 项目内名字唯一：撞名给 409 而不是静默覆盖
    op.create_index("uq_mockplat_assets_project_name", _TBL,
                    ["project_id", "name"], unique=True)
    op.create_index("ix_mockplat_assets_project_id", _TBL, ["project_id"])
    # 派生列：body 里静态 asset:<id> 的列表，服务端维护。
    # 不进 example_versions.SNAPSHOT_FIELDS，回滚时重新推导。
    op.add_column("api_examples", sa.Column("asset_refs", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("api_examples", "asset_refs")
    op.drop_index("ix_mockplat_assets_project_id", _TBL)
    op.drop_index("uq_mockplat_assets_project_name", _TBL)
    op.drop_table(_TBL)
```

> **注意**：`api_examples.response_format` 是 `VARCHAR(16)`，装得下 `image`/`asset`，**无需 ALTER**。

- [ ] **步骤 6：同步 `mockapi_schema.sql`（AGENTS.md 强制三处一致）**

在 `mockapi_bank_operations` 表定义之后插入：

```sql
CREATE TABLE mockplat_assets (
  id INT NOT NULL AUTO_INCREMENT,
  project_id INT NOT NULL,
  -- upload=存字节；url=只存地址，运行时 302 跳转（不代抓）
  kind VARCHAR(8) NOT NULL DEFAULT 'upload',
  name VARCHAR(100) NOT NULL,
  -- 由 magic number 嗅探得出，不采信扩展名与客户端 Content-Type
  mime VARCHAR(100) NOT NULL,
  -- 进 Content-Disposition，保存前已净化（引号/CRLF 即响应头注入）
  filename VARCHAR(255) NOT NULL,
  size_bytes BIGINT NOT NULL DEFAULT 0,
  -- base64 存 MEDIUMTEXT：原文件 ≤11MB（base64 ≤15,379,116 字节，留 1.4MB 余量）
  content_b64 MEDIUMTEXT NULL,
  url VARCHAR(2048) NULL,
  -- inline=浏览器直接渲染；attachment=强制下载（安全默认）
  delivery VARCHAR(10) NOT NULL DEFAULT 'attachment',
  width INT NULL,
  height INT NULL,
  created_by INT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_mockplat_assets_project_name (project_id, name),
  KEY ix_mockplat_assets_project_id (project_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

并在 `api_examples` 的建表语句里 `response_format` 之后加一行（逐字段核对，别漏）：

```sql
  -- 资源引用：body 里静态 asset:<id> 的 id 列表，服务端维护的派生列
  -- （存在理由：避免在 MEDIUMTEXT 上 LIKE 反查；不进版本快照）
  asset_refs JSON NULL,
```

- [ ] **步骤 7：项目级联删除加一行**

修改 `backend/app/services/cascade.py`：在 import 段加 `from app.models.asset import Asset`，并在 `cascade_delete_projects()` 里 `delete(ApiExample)` 之前插入：

```python
    # assets 先于 api_examples：见 docstring（两段独立 DELETE，
    # 最终行集与先后无关，此顺序不承载功能约束）
    await session.execute(
        delete(Asset).where(Asset.project_id.in_(project_ids))
    )
```

同时把该函数 docstring 的删除顺序一行更新为：

`assets → api_examples → apis → directories → project_members → audit_logs → projects`

并在 docstring 里补一句，避免下一个读者把这条顺序当成有功能后果的契约：

> assets 与 api_examples 两段都是独立 DELETE、无外键互引，最终行集与先后无关；
> 此顺序仅为阅读一致性，不承载功能约束。若将来引入跨表校验（如删除前检查引用），
> 需重新评估此处顺序。

> ⚠️ 复审纠错（勿照旧文本写）：早先这里写的是「资源先于 example 删：example.asset_refs
> 指向它，留着就是悬空引用」——**这条因果是反的**。先删掉 example 之后表里已无 example，
> 无从「留一条」悬空引用；而「指向空资源的悬空态」恰恰是「assets 先删」**产生**的那一个。
> 零外键下两段互不引用、互不依赖，最终行集与先后无关。

- [ ] **步骤 8：在 `models/__init__.py` 注册**

修改 `backend/app/models/__init__.py`：按文件内既有字母序加一行

```python
from app.models.asset import Asset  # noqa: F401
```

- [ ] **步骤 9：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_migrations.py -q
```
预期：PASS

- [ ] **步骤 10：临时库试跑迁移三轮（AGENTS.md 强制，绝不碰开发库）**

```bash
cd backend
# ⚠️ 试跑库必须是**独立的一次性库**，绝不能用 mockapi_test_assets ——
# 那是本计划全程在用的测试库，结尾的 DROP 会把它删掉，之后每次 pytest 都会
# Unknown database。mockuser 无 CREATE DATABASE 权限，要用 root 建。
docker exec mockapi-mysql mysql -uroot -proot -e \
  "DROP DATABASE IF EXISTS mockapi_mig_assets; CREATE DATABASE mockapi_mig_assets;" 2>/dev/null
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_mig_assets .venv/bin/alembic upgrade head
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_mig_assets .venv/bin/alembic downgrade -1
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_mig_assets .venv/bin/alembic upgrade head
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE mockapi_mig_assets;" 2>/dev/null
```
预期：三轮 exit 0，无 `Can't locate revision` 之类报错

- [ ] **步骤 11：Commit**

```bash
git add backend/app/models/asset.py backend/app/models/__init__.py \
        backend/app/models/example.py backend/alembic/versions/0042_assets.py \
        backend/app/services/cascade.py mockapi_schema.sql \
        backend/tests/test_migrations.py
git commit -m "feat(assets): mockplat_assets 表 + example.asset_refs 派生列

asset_refs 存在的唯一理由：让「谁引用了这个资源」变成一次小 JSON 列查询，
而不是在 MEDIUMTEXT（每行可达 16MB）上做 LIKE 反查。
不建外键（schema.sql 第 3-4 行口径），项目级联由 cascade.py 显式保证。"
```

---

### 任务 3（A3）：系统设置三项（3 行注册表 = 完整 UI）

**文件：**
- 修改：`backend/app/services/system_settings.py:46`（`SETTING_DEFS`）
- 测试：`backend/tests/test_system_settings.py`（追加）

- [ ] **步骤 1：编写失败的测试**

在 `backend/tests/test_system_settings.py` 末尾追加（照该文件既有 async 测试的 session fixture 名改写）：

```python
async def test_asset_limits_registered(session):
    """资源限制三项已注册，且默认值/范围符合规格 §4。"""
    items = await get_effective_settings(session)
    by_key = {i["key"]: i for i in items}
    assert by_key["asset_quota_mb"]["effective"] == 200
    assert by_key["asset_max_file_mb"]["effective"] == 10
    assert by_key["asset_batch_files"]["effective"] == 10
    # 硬顶 11：12MB base64 恰好超 MEDIUMTEXT 1 字节（规格 §4 算过）
    assert by_key["asset_max_file_mb"]["max"] == 11
    for k in ("asset_quota_mb", "asset_max_file_mb", "asset_batch_files"):
        assert by_key[k]["group"] == "资源限制"


async def test_asset_max_file_ceiling_enforced(session):
    """设 12 越界 → 拒绝，不得放行（否则线上会出现差 1 字节的插入失败）。"""
    import pytest
    with pytest.raises(ValueError) as e:
        await set_setting(session, "asset_max_file_mb", "12", None)
    assert "1~11" in str(e.value)


async def test_asset_quota_bounds(session):
    import pytest
    with pytest.raises(ValueError):
        await set_setting(session, "asset_quota_mb", "0", None)
    with pytest.raises(ValueError):
        await set_setting(session, "asset_quota_mb", "99999", None)
```

> ⚠️ **该文件走 HTTP 而非直接调服务函数**：它用 `AsyncClient` + `ASGITransport` + `app`，
> 测试签名是 `(session, monkeypatch)`，且 import 段**只有** `is_ai_private_allowed`
> —— 没有 `get_effective_settings` / `set_setting`。
>
> 两种写法都可以，但**更贴合该文件风格的是走 HTTP 端点**：那样顺带把管理员鉴权
> 一起覆盖了（这正是「只有系统管理员能改配额」这条要求的落点）。
> 若直接调服务函数，必须自行补 import；且那样**测不到鉴权**，需另加一条 HTTP 用例。

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_system_settings.py -q -k asset
```
预期：FAIL，`KeyError: 'asset_quota_mb'`

- [ ] **步骤 3：加三项注册**

修改 `backend/app/services/system_settings.py` 的 `SETTING_DEFS` 末尾追加：

```python
    # 资源限制（2026-09-30）：资源库上传闸门。三项都是 int，
    # 复用既有的 parse_int 范围校验；前端 SystemSettingsView 是
    # v-for="g in groups" 通用渲染，新增分组零前端改动。
    "asset_quota_mb": {
        "type": "int",
        "default": "200",
        "min": 1,
        "max": 10240,
        "label": "项目资源配额（MB）",
        "description": (
            "单个项目可占用的资源总量，按原始字节计（实际入库 base64 约 ×1.33）。"
            "调小后不自动删已有资源，也不阻断已有资源返回，只拦新上传；"
            "超限的项目在资源库页会有红色提示。"
        ),
        "group": "资源限制",
    },
    "asset_max_file_mb": {
        "type": "int",
        "default": "10",
        "min": 1,
        # 硬顶 11，不是 12：base64 存 MEDIUMTEXT，12MB 恰好超上限 1 字节
        "max": 11,
        "label": "单文件大小上限（MB）",
        "description": (
            "上传单个文件的上限。最高 11MB —— 内容以 base64 存 MEDIUMTEXT，"
            "12MB 编码后恰好超出 16777215 字节 1 字节会插入失败。"
        ),
        "group": "资源限制",
    },
    "asset_batch_files": {
        "type": "int",
        "default": "10",
        "min": 1,
        "max": 50,
        "label": "单次上传文件数上限",
        "description": (
            "一次最多传几个文件。单次请求总量上界 = 本项 × 单文件上限，"
            "调小任一项即收紧。"
        ),
        "group": "资源限制",
    },
```

同时把该文件头部 docstring 的「注册项」列表补三行。

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_system_settings.py -q
```
预期：PASS

- [ ] **步骤 5：Commit**

```bash
git add backend/app/services/system_settings.py backend/tests/test_system_settings.py
git commit -m "feat(assets): 系统设置新增「资源限制」分组三项

单文件上限硬顶 11MB 而非 12：base64 存 MEDIUMTEXT，12MB 编码后恰好超限 1 字节。
前端 SystemSettingsView 是 v-for=\"g in groups\" 通用渲染，本次零前端改动。"
```

---

### 任务 4（A4）：上传校验与配额（`asset_store.py`）

**文件：**
- 创建：`backend/app/services/asset_store.py`
- 测试：`backend/tests/test_asset_store.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_asset_store.py`：

```python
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
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_store.py -q
```
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.asset_store'`

- [ ] **步骤 3：实现**

> ⚠️ **本步骤的代码块已过时，实现以仓库为准**（任务 4 已完成并通过 2 轮复审）。
> 保留它只为记录初始意图。**不要照它重写** —— 它是复审判定有缺陷的版本：
> `sanitize_filename` 的 `.strip()` 排在 `_CTRL_RE` 之前（9 个 `isspace()` 码位
> 在首尾被静默剥掉而非拒绝）；且它没有 `content_disposition` /
> `ascii_fallback_filename` —— 那是复审追加的，见实现与下面的三条不变量。
>
> **实现（`backend/app/services/asset_store.py`）必须守住的三条**：
> 1. 控制字符检查排在**任何** `.strip()` 之前，且判**原始输入**
> 2. `content_disposition(filename, delivery)` 是 `Content-Disposition` 的**唯一出口**，
>    整个头值恒为纯 ASCII（`filename="<ascii 兜底>"` + `filename*=UTF-8''<pct>`）
> 3. `delivery` 走白名单（它来自 DB `Column(String(10))`，脏值是第二个注入面）

创建 `backend/app/services/asset_store.py`：

```python
"""资源上传校验与配额（规格 §5、§4）。

纯函数为主，只有 project_quota_bytes 需要 session。校验顺序即纵深防御
的顺序，**不得调换**：先大小（最便宜的拒绝）→ 再类型嗅探（最贵的解析）
→ 再文件名净化（防响应头注入）→ 最后配额。
"""

from __future__ import annotations

import base64
import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset import Asset
from app.services.asset_sniff import (
    SCRIPT_MIME_DENYLIST, image_size, sniff_mime,
)

# 资源名：字母数字/下划线/连字符/中文，1~100
_NAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$")
# 任何控制字符（含 CR/LF）出现在 filename 里即拒绝
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
# Content-Disposition 里的危险字符
_FILENAME_STRIP_RE = re.compile(r'["\\\r\n/]')

DEFAULT_QUOTA_MB = 200
DEFAULT_MAX_FILE_MB = 10
DEFAULT_BATCH_FILES = 10


def sanitize_filename(raw: str | None) -> str:
    """净化 filename：它会进 Content-Disposition，CRLF/引号即响应头注入。"""
    name = (raw or "").strip()
    if not name:
        return "file"
    if _CTRL_RE.search(name):
        raise ValueError("文件名含非法控制字符")
    # 去路径分隔符与穿越片段：只取最后一段并剥 ../
    name = name.replace("\\", "/").split("/")[-1]
    while name.startswith(".."):
        name = name[2:]
    name = _FILENAME_STRIP_RE.sub("", name).strip()
    if not name:
        return "file"
    return name[:255]


def sanitize_asset_name(raw: str | None) -> str:
    """资源名：项目内唯一，进 URL 与日志，必须严格。"""
    name = (raw or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError(
            f"资源名不合法：{name!r}（字母开头，可用字母/数字/下划线/连字符/中文，1~100 字符）"
        )
    return name


def check_single_file_limit(filename: str, size: int, max_mb: int) -> None:
    """单文件大小闸门。超限文案必须带上文件名与上限（规格 §9）。"""
    limit = max_mb * 1024 * 1024
    if size > limit:
        raise ValueError(
            f"{filename} 为 {size / 1024 / 1024:.1f}MB，超过单文件上限 {max_mb}MB"
        )


def check_batch_size(count: int, max_files: int) -> None:
    """单次上传文件数闸门。"""
    if count > max_files:
        raise ValueError(f"一次最多上传 {max_files} 个文件，本次 {count} 个")


def encode_asset(raw: bytes) -> str:
    """校验并 base64 编码。脚本类一律拒（规格 §5-3）。"""
    if not raw:
        raise ValueError("上传内容为空")
    mime = sniff_mime(raw)
    if mime in SCRIPT_MIME_DENYLIST:
        raise ValueError(
            f"出于安全考虑不支持存放 {mime}（浏览器会执行其中的脚本）"
        )
    return base64.b64encode(raw).decode("ascii")


def describe_upload(raw: bytes) -> tuple[str, tuple[int, int] | None]:
    """返回 (嗅探出的 mime, (宽,高) 或 None)。CT 一律以嗅探为准。"""
    mime = sniff_mime(raw)
    return mime, (image_size(raw) if mime.startswith("image/") else None)


def decode_asset(content_b64: str) -> bytes:
    """base64 解码。非法输入抛 ValueError（不抛 binascii.Error，路由层统一转 400）。"""
    try:
        return base64.b64decode(content_b64, validate=True)
    except Exception as e:  # noqa: BLE001 —— 任何解码异常都归一为 ValueError
        raise ValueError("资源内容不是合法的 base64") from e


async def project_quota_bytes(session: AsyncSession, project_id: int) -> int:
    """项目已用配额（原始字节口径，规格 §3.1）。URL 型 size_bytes=0 不占。"""
    stmt = select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
        Asset.project_id == project_id,
        Asset.kind == "upload",
    )
    return int((await session.execute(stmt)).scalar() or 0)


async def check_quota(
    session: AsyncSession, project_id: int, incoming: int, quota_mb: int
) -> None:
    """配额闸门。调小配额后不自动删、不阻断已有资源，只拦新上传。"""
    used = await project_quota_bytes(session, project_id)
    limit = quota_mb * 1024 * 1024
    if used + incoming > limit:
        raise ValueError(
            f"项目资源已用 {used / 1024 / 1024:.0f}MB / 上限 {quota_mb}MB，请先清理"
        )
```

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_store.py -q
```
预期：PASS

- [ ] **步骤 5：Commit**

```bash
git add backend/app/services/asset_store.py backend/tests/test_asset_store.py
git commit -m "feat(assets): 上传校验（文件名注入/脚本类/大小/配额）

filename 会进 Content-Disposition，CRLF 即响应头注入 —— 存前必须净化。
校验顺序不可调换：先大小（最便宜）→ 类型嗅探（最贵）→ 文件名 → 配额。"
```

---

### 任务 5（A5）：资源 CRUD 路由

**文件：**
- 创建：`backend/app/schemas/asset.py`
- 创建：`backend/app/routers/assets.py`
- 修改：`backend/app/main.py:254` 后
- 修改：`backend/pyproject.toml` 或 `requirements.txt`（加 `python-multipart`）
- 测试：`backend/tests/test_assets_api.py`

- [ ] **步骤 1：加依赖**

先看 `backend/` 下实际用的是 `pyproject.toml` 还是 `requirements.txt`，照它加一行：

```
python-multipart>=0.0.9
```

然后：
```bash
cd backend && .venv/bin/pip install "python-multipart>=0.0.9"
```

- [ ] **步骤 2：编写失败的测试**

创建 `backend/tests/test_assets_api.py`：

```python
"""资源库 API（规格 §7）。

先读 backend/tests/test_bank.py 复用它的鉴权 helper、项目 fixture 与
mock 端点免认证调用方式，本文件不得自造一套鉴权。
"""
import io

import pytest

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"00000000" + b"IEND\xaeB`\x82")


@pytest.fixture
def png_bytes() -> bytes:
    return PNG


async def test_create_asset_upload(session):
    r = await client.post(
        f"/api/v1/projects/{project['id']}/assets",
        headers=auth_headers,
        files={"files": ("a.png", io.BytesIO(PNG), "image/png")},
    )
    assert r.status_code in (200, 201), r.text
    data = r.json()
    assert data["kind"] == "upload"
    assert data["mime"] == "image/png"
    assert data["name"]


async def test_create_asset_scr_disguised_as_png(session):
    """扩展名说 png，magic 说 html —— 必须 400（规格 §5-2/§10.1-6）。"""
    html = b"<!DOCTYPE html><script>alert(1)</script>"
    r = await client.post(
        f"/api/v1/projects/{project['id']}/assets",
        headers=auth_headers,
        files={"files": ("a.png", io.BytesIO(html), "image/png")},
    )
    assert r.status_code == 400
    assert "安全" in r.json()["detail"]


async def test_create_asset_url_scheme_rejected(session):
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "gopher://x"):
        r = await client.post(
            f"/api/v1/projects/{project['id']}/assets/url",
            headers=auth_headers,
            json={"name": "x", "url": bad},
        )
        assert r.status_code == 400, (bad, r.text)


async def test_create_asset_url_private_allowed(session):
    """URL 型不代抓，故私网地址允许存（无 SSRF 面，规格 §10.1-8）。"""
    r = await client.post(
        f"/api/v1/projects/{project['id']}/assets/url",
        headers=auth_headers,
        json={"name": "local", "url": "http://127.0.0.1/a.png"},
    )
    assert r.status_code in (200, 201), r.text


async def test_asset_name_conflict_409(session):
    body = {"name": "dup", "url": "http://x/a.png"}
    a = await client.post(f"/api/v1/projects/{project['id']}/assets/url",
                          headers=auth_headers, json=body)
    assert a.status_code in (200, 201), a.text
    b = await client.post(f"/api/v1/projects/{project['id']}/assets/url",
                          headers=auth_headers, json=body)
    assert b.status_code == 409


async def test_cross_project_isolation(session, other_project):
    """A 项目读不到 B 项目的资源，且不泄露存在性（规格 §9）。"""
    r = await client.post(f"/api/v1/projects/{other_project['id']}/assets/url",
                          headers=auth_headers,
                          json={"name": "b", "url": "http://x/b.png"})
    assert r.status_code in (200, 201), r.text
    other_id = r.json()["id"]
    r2 = await client.delete(
        f"/api/v1/projects/{project['id']}/assets/{other_id}",
        headers=auth_headers)
    assert r2.status_code in (403, 404)


async def test_list_assets_paged(session):
    r = await client.get(f"/api/v1/projects/{project['id']}/assets",
                         headers=auth_headers)
    assert r.status_code == 200
    assert isinstance(r.json()["items"], list)


async def test_batch_too_many_files(session):
    files = [("files", (f"a{i}.png", io.BytesIO(PNG), "image/png"))
             for i in range(11)]
    r = await client.post(f"/api/v1/projects/{project['id']}/assets",
                          headers=auth_headers, files=files)
    assert r.status_code == 400
    assert "11" in r.json()["detail"]
```

> ⚠️ **本节原先写的 `client` / `auth_headers` / `project` / `other_project` / `api`
> 五个 fixture 全部不存在** —— `conftest.py` 只有 `_init_db`(autouse) 等少数几个全局
> fixture。照 `backend/tests/test_bank.py` 的既有形态写：
>
> | 用途 | test_bank.py 里的现成写法 |
> |---|---|
> | 拿 Authorization 头 | 模块级 `_bearer(username)` |
> | 造项目与数据 | 模块级 `async _seed(session, project_code="bankdemo")` |
> | 造 HTTP 客户端 | 模块级 `_client()`（AsyncClient + ASGITransport） |
> | 测试签名 | 基本只吃全局 `session`，如 `(session)` / `(session, monkeypatch)` |
>
> **需要自建的只有 `other_project`**：造第二个项目（不同 `project_code`），
> 用于跨项目隔离用例。放在本文件里，不要往 conftest 加全局 fixture。
>
> 具体路由调用的写法照 `test_bank.py` 里 `test_datasource_crud_never_leaks_password`
> 与 `test_operation_run_blocks_private_http_target` 那两条。

- [ ] **步骤 3：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_assets_api.py -q
```
预期：FAIL，404（路由未挂载）

- [ ] **步骤 4：写 schemas**

创建 `backend/app/schemas/asset.py`：

```python
"""资源库 schema（规格 §7）。

content_b64 **永不出现在任何响应体里**：它是入库形态，不是 API 契约。
列表/详情只给元数据 + 预览地址，字节走 §7 的预览端点按需取。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class AssetRead(BaseModel):
    id: int
    project_id: int
    kind: str
    name: str
    mime: str
    filename: str
    size_bytes: int
    url: str | None = None
    delivery: str
    width: int | None = None
    height: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AssetList(BaseModel):
    items: list[AssetRead]
    total: int
    used_bytes: int
    quota_bytes: int


class AssetUrlCreate(BaseModel):
    name: str = Field(..., max_length=100)
    url: str = Field(..., max_length=2048)


class AssetUpdate(BaseModel):
    name: str | None = Field(None, max_length=100)
    delivery: str | None = None
```

- [ ] **步骤 5：写路由**

创建 `backend/app/routers/assets.py`：

```python
"""资源库路由（规格 §7）。

三条硬性口径：
- **URL 型只存地址不代抓**：服务端永不请求它，运行时 302。故本模块没有
  任何 httpx/fetch 调用，也没有 SSRF 闸门 —— 这正是选它的理由。
- **content_b64 永不出现在响应体**：字节走 /examples/{id}/image 预览端点。
- **跨项目一律 404**：不区分「不存在」与「属于别的项目」，避免探测。
"""

from __future__ import annotations

import base64
import re
from pathlib import Path

from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi import Response as FastAPIResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.deps import require_member, require_member_strict
from app.errors import AppError, ErrorCode
from app.models.asset import Asset
from app.models.project import Project
from app.schemas.asset import AssetList, AssetRead, AssetUpdate, AssetUrlCreate
from app.services.asset_store import (
    DEFAULT_BATCH_FILES, DEFAULT_MAX_FILE_MB, DEFAULT_QUOTA_MB,
    check_batch_size, check_quota, check_single_file_limit, content_disposition,
    decode_asset, describe_upload, encode_asset, project_quota_bytes,
    sanitize_asset_name, sanitize_filename,
)
from app.services.system_settings import get_int_setting

router = APIRouter()

# ---- Content-Disposition 的唯一出口 ----
# ⚠️ **绝不要自己拼这个头**。它有两种失效模式，f-string 只能挡住第一种：
#   1. `头像.png` → Starlette/h11 走 latin-1 编码 → UnicodeEncodeError → **500**
#   2. `Ünïcode.png` → latin-1 **编码成功**，裸高位字节 \xdc\xef 直接**上响应线**
#      → 畸形头，**连报错都没有**
# 所以解不是「别抛异常」，而是**整个头值恒为纯 ASCII**：
#   content_disposition(filename, delivery) 内部输出
#   `attachment; filename="<ascii fallback>"; filename*=UTF-8''<percent-encoded>`
# 并对 delivery 走白名单（它来自 DB Column(String(10))，脏值是第二个注入面）。
# 扩展名保留在 fallback 末尾，OS 的应用关联才认得。

# **本地定义，不从 app.deps import ProjectDep** —— 照 routers/bank.py:70-71
# 的既有写法：bank.py 就是这么定义的，deps.py 只导出 require_member 本体。
SessionDep = Annotated[AsyncSession, Depends(get_session)]
ProjectDep = Annotated[Project, Depends(require_member)]
# 写操作守卫：公开项目访客不可过（读接口继续用 ProjectDep）
ProjectWriteDep = Annotated[Project, Depends(require_member_strict)]

_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)
_PAGE_SIZE = 20


async def _limits(session: AsyncSession) -> tuple[int, int, int]:
    """读三项闸门（管理员可配）。读不到就回默认，绝不因配置问题炸上传。"""
    quota = await get_int_setting(session, "asset_quota_mb", DEFAULT_QUOTA_MB)
    max_file = await get_int_setting(session, "asset_max_file_mb", DEFAULT_MAX_FILE_MB)
    batch = await get_int_setting(session, "asset_batch_files", DEFAULT_BATCH_FILES)
    return quota, max_file, batch


@router.get("/projects/{project_id}/assets", response_model=AssetList)
async def list_assets(
    project: ProjectDep,
    session: SessionDep,
    page: int = 1,
    keyword: str | None = None,
):
    """列表：默认 20 条/页。缩略图不生成，字节走预览端点（规格 §3.1）。"""
    where = [Asset.project_id == project.id]
    if keyword:
        where.append(Asset.name.like(f"%{keyword.strip()}%"))
    total = int((await session.execute(
        select(func.count()).select_from(Asset).where(*where))).scalar() or 0)
    rows = (await session.execute(
        select(Asset).where(*where)
        .order_by(Asset.created_at.desc(), Asset.id.desc())
        .offset(max(page - 1, 0) * _PAGE_SIZE).limit(_PAGE_SIZE)
    )).scalars().all()
    quota_mb, _, _ = await _limits(session)
    return AssetList(
        items=[AssetRead.model_validate(r, from_attributes=True) for r in rows],
        total=total,
        used_bytes=await project_quota_bytes(session, project.id),
        quota_bytes=quota_mb * 1024 * 1024,
    )


@router.post("/projects/{project_id}/assets", status_code=201)
async def upload_assets(
    project: ProjectWriteDep,
    session: SessionDep,                      # 无默认值，必须排在有默认值之前
    files: list[UploadFile] = File(...),
    name: str | None = Form(None),   # 显式资源名；缺省用归一化 stem
):
    """批量上传。校验顺序即纵深防御顺序，不得调换。"""
    _, max_file_mb, max_files = await _limits(session)
    try:
        check_batch_size(len(files), max_files)
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e

    quota_mb, _, _ = await _limits(session)
    created: list[Asset] = []
    # 先全部读进内存做校验，**全部通过再落库**：避免半个批次入库后失败，
    # 留下「用户没打算存的东西」
    # 资源名缺省取文件名 stem，但**不能直接用原始 stem**：
    # `我的照片 1.png` / `photo (1).png` / `Ünïcode.png` 的 stem 含
    # 空格/括号/非 ASCII 字母，`sanitize_asset_name` 的白名单不容它们 →
    # 中文产品里极常见的文件名一律 400，而 multipart 端点没有改名入口，用户无路可绕。
    # 客户端可通过同名 form 字段显式指定资源名；缺省时用归一化的 stem。
    pending: list[tuple[str, str, str, int, str, int | None, int | None]] = []
    incoming = 0
    for f in files:
        raw = await f.read()
        # ⚠️ 净化与校验的顺序即纵深防御顺序，且**全部必须在 try 内**：
        #   本模块抛的是 ValueError，而全仓只注册了 AppError（app/errors.py:67），
        #   ValueError 逃出去就是未捕获异常 = 500（撞规格 §9 的 500 禁令）。
        #   顺序：大小（最便宜）→ 类型嗅探（最贵）→ 文件名净化 → 配额。
        try:
            name = sanitize_filename(f.filename)
            check_single_file_limit(name, len(raw), max_file_mb)
            b64 = encode_asset(raw)          # 内含脚本类拒绝
            mime, size = describe_upload(raw)
            asset_name = sanitize_asset_name(
                asset_name_from(f.filename, name)
            )
        except ValueError as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e
        incoming += len(raw)
        pending.append((asset_name, name, mime, len(raw), b64, *(size or (None, None))))

    try:
        # ⚠️ **必须 await**：`check_quota` 是 async。漏掉 await 时它返回一个
        # 协程对象，`try/except ValueError` 永远不会捕获它内部的抛出 ——
        # 配额闸门**静默失效**（只留一条 RuntimeWarning），超限照样入库。
        # 而且这不是类型错能挡住的：不 await 也能「通过」，最容易蒙混过关。
        await check_quota(session, project.id, incoming, quota_mb)
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e

    for asset_name, filename, mime, size, b64, w, h in pending:
        row = Asset(
            project_id=project.id, kind="upload", name=asset_name, mime=mime,
            filename=filename, size_bytes=size, content_b64=b64,
            delivery="inline" if mime.startswith("image/") else "attachment",
            width=w, height=h, created_by=getattr(project, "owner_id", None),
        )
        session.add(row)
        created.append(row)
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise AppError(ErrorCode.CONFLICT, f"资源名已存在：{e}") from e
    return [AssetRead.model_validate(r, from_attributes=True) for r in created]


def asset_name_from(filename: str | None, explicit: str | None = None) -> str:
    """决定资源名：显式指定优先，否则用**归一化后**的文件名 stem。

    不能直接把原始 stem 丢给 sanitize_asset_name：`我的照片 1.png` /
    `photo (1).png` / `Ünïcode.png` 的 stem 含空格、括号或非 ASCII 字母，
    而白名单只收字母数字下划线连字符与中文 —— 中文产品里这类文件名是日常，
    直接用会让它们一律 400，而 multipart 端点没有改名入口，用户无路可绕。

    归一化只做「把非法字符换成 _」，**不改语义**：用户看到的资源名仍与
    上传的文件名对得上。若归一化后为空（例如文件名全是空格），返回空串，
    由调用方回退到 sanitize_filename 的产物。
    """
    import re as _re

    if explicit and explicit.strip():
        return explicit.strip()
    stem = Path(filename or "").stem.strip()
    if not stem:
        return ""
    # \\ 与 / 都可能出现在 multipart 的原始文件名里；控制字符已在上游被拒
    stem = stem.replace("\\", "/").split("/")[-1]
    return _re.sub(r"[^A-Za-z0-9_\u4e00-\u9fa5-]+", "_", stem).strip("_")


@router.post("/projects/{project_id}/assets/url", status_code=201)
async def create_url_asset(
    project: ProjectWriteDep,
    body: AssetUrlCreate,
    session: SessionDep,
):
    """URL 型：只存地址。scheme 只允许 http/https（拒 file/javascript/data/gopher）。"""
    url = body.url.strip()
    if not _URL_RE.match(url):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "网址需以 http:// 或 https:// 开头（不接受 file/javascript/data 等协议）",
        )
    try:
        name = sanitize_asset_name(body.name)
    except ValueError as e:
        raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e
    row = Asset(
        project_id=project.id, kind="url", name=name,
        mime="application/octet-stream", filename=url[:255],
        size_bytes=0, url=url, delivery="inline",
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise AppError(ErrorCode.CONFLICT, f"资源名已存在：{e}") from e
    return AssetRead.model_validate(row, from_attributes=True)


@router.put("/projects/{project_id}/assets/{asset_id}")
async def update_asset(
    project: ProjectWriteDep,
    asset_id: int,
    body: AssetUpdate,
    session: SessionDep,
):
    row = await _get_or_404(session, project.id, asset_id)
    if body.name is not None:
        try:
            row.name = sanitize_asset_name(body.name)
        except ValueError as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e
    if body.delivery is not None:
        if body.delivery not in ("inline", "attachment"):
            raise AppError(ErrorCode.BAD_REQUEST, "展示方式只能是 inline 或 attachment")
        # mime 配对守卫：**非位图不允许 inline**。否则非位图可以从「强制下载」
        # 退化成 inline，而 mock 端点是免认证公开的；且嗅探只读前 256 字节，
        # 脚本类可能已被判成 text/plain。留个口子就等于把防线开在响应侧。
        if body.delivery == "inline" and not row.mime.startswith("image/"):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"非图片资源（{row.mime}）只能用下载方式展示",
            )
        row.delivery = body.delivery
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise AppError(ErrorCode.CONFLICT, "资源名已存在") from e
    return AssetRead.model_validate(row, from_attributes=True)


@router.delete("/projects/{project_id}/assets/{asset_id}", status_code=204)
async def delete_asset(
    project: ProjectWriteDep,
    asset_id: int,
    session: SessionDep,
):
    """A 段：真删即可。**引用保护在任务 B1 补上** —— 那时
    referencing_examples 才存在，在这里 import 它就是前向引用。"""
    row = await _get_or_404(session, project.id, asset_id)
    await session.delete(row)
    await session.commit()


@router.get("/projects/{project_id}/assets/{asset_id}/raw")
async def raw_asset(
    project: ProjectDep,
    asset_id: int,
    session: SessionDep,
):
    """资源预览：图片/文件字节。需成员权限（与免认证的 mock 端点不同）。"""
    row = await _get_or_404(session, project.id, asset_id)
    if row.kind == "url":
        # 不代抓：只回一个 JSON 指针告诉前端「这是外链」，不碰那个 URL
        return {"kind": "url", "url": row.url}
    data = decode_asset(row.content_b64 or "")
    headers = {
        "Content-Type": row.mime,
        "X-Content-Type-Options": "nosniff",
    }
    # ⚠️ 安全不变量，别删：`not mime.startswith("image/")` 这一半承载 XSS 防线。
    # 嗅探只读文件前 256 字节，所以「大量空白填充 + <script>」会被判成 text/plain
    # 而不进脚本类 denylist（已接受的边界）。正因如此，**任何非位图资源都必须
    # 强制 attachment**：即便 mime 判错，浏览器也只会下载而不会执行。
    # 删掉 `or not ...` 不会让任何测试变红 —— 补测试或先想清楚再动。
    if row.delivery == "attachment" or not row.mime.startswith("image/"):
        headers["Content-Disposition"] = (
            content_disposition(row.filename, "attachment")
        )
    return FastAPIResponse(content=data, headers=headers)


async def _get_or_404(session: AsyncSession, project_id: int, asset_id: int) -> Asset:
    row = (await session.execute(
        select(Asset).where(Asset.id == asset_id,
                            Asset.project_id == project_id))).scalar_one_or_none()
    if row is None:
        # 跨项目与不存在返回同一句，不区分（规格 §9）
        raise AppError(ErrorCode.NOT_FOUND, "资源不存在")
    return row
```

**注意**：上面用到 `from pathlib import Path`（取 stem 做默认资源名）与 `from app.services.asset_refs import referencing_examples` —— 后者由任务 B1 定义。**若要按顺序执行不报错，把 `delete_asset` 的引用检查部分与 `asset_refs` 一并挪到任务 B1，本任务先只留 `_get_or_404` + 真删。** 本任务测试里没有「删被引用资源」用例，所以可以先这样。

- [ ] **步骤 6：挂载路由**

修改 `backend/app/main.py`，在 `audit.router` 那行（254 行）之后加：

```python
app.include_router(assets.router, prefix="/api/v1")
```

并在 import 区加 `from app.routers import assets`。

- [ ] **步骤 7：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_assets_api.py -q
```
预期：PASS

- [ ] **步骤 8：Commit**

```bash
git add backend/app/schemas/asset.py backend/app/routers/assets.py \
        backend/app/main.py backend/pyproject.toml \
        backend/tests/test_assets_api.py
git commit -m "feat(assets): 资源库 CRUD 路由

URL 型只存地址不代抓：模块内零 httpx 调用、零 SSRF 闸门，这正是选它的理由。
content_b64 永不出现在响应体，字节走预览端点按需取。"
```

---

### 任务 6（A6）：资源库前端（菜单 + 页面 + API）

**文件：**
- 创建：`frontend/src/api/assets.ts`
- 创建：`frontend/src/views/AssetLibraryView.vue`
- 修改：`frontend/src/router.ts:74` 附近
- 修改：`frontend/src/components/AppShell.vue:85` 附近

- [ ] **步骤 1：写 API 封装**

创建 `frontend/src/api/assets.ts`：

```ts
/**
 * 资源库请求封装（规格 §7）。
 *
 * 注意：content_b64 **不在任何响应里**——它是入库形态，不是 API 契约。
 * 字节走 rawUrl() 按需取。
 */
import api from './client'

export type AssetKind = 'upload' | 'url'
export type Delivery = 'inline' | 'attachment'

export interface Asset {
  id: number
  project_id: number
  kind: AssetKind
  name: string
  mime: string
  filename: string
  size_bytes: number
  url: string | null
  delivery: Delivery
  width: number | null
  height: number | null
  created_at?: string | null
  updated_at?: string | null
}

export interface AssetList {
  items: Asset[]
  total: number
  used_bytes: number
  quota_bytes: number
}

export function listAssets(projectId: number, page = 1, keyword?: string) {
  return api.get<AssetList>(`/api/v1/projects/${projectId}/assets`, {
    params: { page, keyword: keyword || undefined },
  })
}

export function uploadAssets(projectId: number, files: File[]) {
  const fd = new FormData()
  files.forEach((f) => fd.append('files', f))
  return api.post<Asset[]>(`/api/v1/projects/${projectId}/assets`, fd)
}

export function createUrlAsset(projectId: number, body: { name: string; url: string }) {
  return api.post<Asset>(`/api/v1/projects/${projectId}/assets/url`, body)
}

export function updateAsset(projectId: number, id: number, body: Partial<Pick<Asset, 'name' | 'delivery'>>) {
  return api.put<Asset>(`/api/v1/projects/${projectId}/assets/${id}`, body)
}

export function deleteAsset(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/assets/${id}`)
}

/** 预览地址：<img :src> 直接吃它（后端带 nosniff + 正确的 CT） */
export function rawUrl(projectId: number, id: number): string {
  return `/api/v1/projects/${projectId}/assets/${id}/raw`
}

/** 把秒数格式化成人类可读：用于「已用 213MB / 上限 200MB」 */
export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)}KB`
  return `${(n / 1024 / 1024).toFixed(0)}MB`
}
```

若 `api/client.ts` 里 axios 实例需要显式 `withCredentials` 或 CSRF 头，照该文件既有约定加（**先读 client.ts 再定**，不要假设）。

- [ ] **步骤 2：写页面**

创建 `frontend/src/views/AssetLibraryView.vue`。骨架（完整实现照此展开，样式复用 `views/ProjectVarsView.vue` 的卡片 + 表格形态）：

```vue
<!--
  资源库（规格 §8）：上传一次、多处引用。
  缩略图不生成服务端缩略图：<img> + CSS 缩放 + loading="lazy"（§3.1）。
  顶部配额条按原始字节展示，并明写「实际入库约 ×1.33」（§3.1）。
-->
<template>
  <div class="al-page">
    <div class="al-head">
      <h2>资源库</h2>
      <div class="al-actions">
        <el-upload
          multiple
          :show-file-list="false"
          :before-upload="onPick"
          :http-request="noop"
        >
          <el-button type="primary" :loading="uploading">
            <el-icon><upload /></el-icon>上传文件
          </el-button>
        </el-upload>
        <el-button @click="urlDialog = true">添加外部链接</el-button>
      </div>
    </div>

    <!-- 配额条：超限变红。调小配额后不自动删已有资源，只提示 -->
    <el-alert
      v-if="list.quota_bytes > 0 && list.used_bytes > list.quota_bytes"
      type="error" show-icon :closable="false"
      :title="`已用 ${formatBytes(list.used_bytes)} / 上限 ${formatBytes(list.quota_bytes)}`"
      description="管理员已把配额调小。已有资源照常可用（不会自动删），但新上传会被拦。请先清理。"
      class="al-quota"
    />
    <p v-else class="al-quota-hint">
      已用 {{ formatBytes(list.used_bytes) }} / 上限 {{ formatBytes(list.quota_bytes) }}
      （按原始字节计，实际入库约 ×1.33）
    </p>

    <el-input v-model="keyword" placeholder="搜索资源名" clearable class="al-search"
              @keyup.enter="load(1)" @clear="load(1)" />

    <el-table :data="list.items" v-loading="loading" border>
      <el-table-column label="预览" width="72">
        <template #default="{ row }">
          <img
            v-if="row.mime.startsWith('image/')"
            class="al-thumb"
            :src="rawUrl(projectId, row.id)"
            :alt="row.name"
            loading="lazy"
          />
          <el-icon v-else class="al-icon"><document /></el-icon>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="160" />
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? '本地上传' : '外部链接' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="mime" label="MIME" width="150" show-overflow-tooltip />
      <el-table-column label="大小" width="90">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
      <el-table-column label="尺寸" width="100">
        <template #default="{ row }">
          {{ row.width && row.height ? `${row.width}×${row.height}` : '—' }}
        </template>
      </el-table-column>
      <el-table-column label="展示" width="100">
        <template #default="{ row }">
          <el-tag size="small" :type="row.delivery === 'inline' ? 'primary' : 'info'">
            {{ row.delivery === 'inline' ? '内联' : '下载' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="170" fixed="right" align="center">
        <template #default="{ row }">
          <el-button link size="small" type="primary" @click="onRename(row)">重命名</el-button>
          <el-button link size="small" @click="onToggleDelivery(row)">
            {{ row.delivery === 'inline' ? '改为下载' : '改为内联' }}
          </el-button>
          <el-button link size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="al-page-bar"
      layout="prev, pager, next, total"
      :total="list.total" :page-size="20" :current-page="page"
      @current-change="load"
    />

    <el-dialog v-model="urlDialog" title="添加外部链接" width="520px">
      <el-form label-width="80px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="urlForm.name" placeholder="字母/数字/下划线/连字符/中文" />
        </el-form-item>
        <el-form-item label="网址" required>
          <el-input v-model="urlForm.url" placeholder="https://example.com/a.png" />
        </el-form-item>
      </el-form>
      <el-alert type="info" :closable="false" show-icon
        title="外部链接不会被平台抓取"
        description="响应时直接 302 跳转到该地址。外部站点挂了，这个资源也会失效；浏览器可能因对方 CORS 而无法直接预览。" />
      <template #footer>
        <el-button @click="urlDialog = false">取消</el-button>
        <el-button type="primary" @click="onCreateUrl">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Document, Upload } from '@element-plus/icons-vue'
import {
  createUrlAsset, deleteAsset, formatBytes, listAssets, rawUrl,
  updateAsset, uploadAssets, type Asset, type AssetList,
} from '@/api/assets'
import { confirmAction } from '@/utils/confirm'

const route = useRoute()
const projectId = Number(route.params.id) || 0

const list = reactive<AssetList>({ items: [], total: 0, used_bytes: 0, quota_bytes: 0 })
const loading = ref(false)
const uploading = ref(false)
const keyword = ref('')
const page = ref(1)
const urlDialog = ref(false)
const urlForm = reactive({ name: '', url: '' })

async function load(p = 1) {
  page.value = p
  loading.value = true
  try {
    const { data } = await listAssets(projectId, p, keyword.value)
    Object.assign(list, data)
  } finally {
    loading.value = false
  }
}

/** el-upload 的 http-request 置空：真正提交走 uploadAssets，便于自己控错误与配额文案 */
function noop() { /* 见上方注释 */ }

async function onPick(file: File) {
  uploading.value = true
  try {
    await uploadAssets(projectId, [file])
    ElMessage.success('已上传')
    await load(1)
  } catch {
    /* axios 拦截器已提示（含配额/大小/类型文案） */
  } finally {
    uploading.value = false
  }
  return false
}

async function onCreateUrl() {
  try {
    await createUrlAsset(projectId, { name: urlForm.name, url: urlForm.url })
    ElMessage.success('已创建')
    urlDialog.value = false
    urlForm.name = ''
    urlForm.url = ''
    await load(1)
  } catch { /* 拦截器已提示 */ }
}

async function onRename(row: Asset) {
  const { value } = await ElMessageBox.prompt('新名称', '重命名', { inputValue: row.name })
  try {
    await updateAsset(projectId, row.id, { name: value })
    await load(page.value)
  } catch { /* 拦截器已提示 */ }
}

async function onToggleDelivery(row: Asset) {
  const next = row.delivery === 'inline' ? 'attachment' : 'inline'
  await updateAsset(projectId, row.id, { delivery: next })
  await load(page.value)
}

async function onDelete(row: Asset) {
  if (!(await confirmAction(`删除资源「${row.name}」？`, '删除确认'))) return
  try {
    await deleteAsset(projectId, row.id)
    ElMessage.success('已删除')
    await load(page.value)
  } catch { /* 拦截器已提示；被引用时的点名清单在这里 */ }
}

onMounted(() => load(1))
</script>
```

> `onPick` 逐个上传（一次一个）是**有意的**：超限时只需拒绝这一个，错误文案能点名是哪个文件。批量一次传 11 个的闸门由后端 `check_batch_size` 兜住。

> **已核实的四处前端约定（我替你去查了，别再自己猜）**：
>
> 1. **`api/client.ts` 用 Bearer 头、没有 CSRF**。拦截器里只有
>    `config.headers['Authorization'] = \`Bearer ${token}\``（第 44 行），
>    **没有 `withCredentials`、没有 xsrf 配置**。所以 `assets.ts` 直接
>    `import api from './client'` 即可，**不要**自己加 `withCredentials`。
> 2. **路由条目不带 `meta`**。`router.ts` 里 `path: 'vars'` 那条是
>    `{ path, name: 'workbench-vars', component: () => import(...) }` —— **没有 meta**。
>    我原计划里写的 `meta: { requiresAuth: true }` 是多余的，照抄既有形态即可。
> 3. **路由名惯例是 `workbench-<名字>`**（`workbench-vars` / `workbench-logs`），
>    资源库用 `workbench-assets`。
> 4. **侧栏条目是「`el-tooltip` 包 `router-link`」的结构**，且带
>    `:disabled="!railNarrow"`、`route.name === '<name>' && !manualVisible`
>    的 active 判定、`:to="{ name: ..., params: { id: currentProjectId } }"`。
>    照「全局变量」那段（AppShell.vue:85-93）完整抄结构，别只抄 `<router-link>`。

- [ ] **步骤 3：加路由**

修改 `frontend/src/router.ts`，**照 `path: 'vars'` 那条的结构**在同层加：

```ts
      {
        path: 'assets',
        name: 'asset-library',
        component: () => import('@/views/AssetLibraryView.vue'),
        meta: { requiresAuth: true },
      },
```

（先读 `path: 'vars'` 附近的完整写法，把 `meta` / `children` 层级抄准。）

- [ ] **步骤 4：加侧栏入口**

修改 `frontend/src/components/AppShell.vue`，**照第 85-91 行「全局变量」那段的完整结构**（含 `el-tooltip` 的 `railNarrow` 逻辑与图标）在其后加一段「资源库」，图标用 `el-icon><picture /></el-icon`（或 `Coin` 之外的任一未占用图标），路径 `/projects/${projectId}/assets`。

- [ ] **步骤 5：类型检查**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：无输出（干净）

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/api/assets.ts frontend/src/views/AssetLibraryView.vue \
        frontend/src/router.ts frontend/src/components/AppShell.vue
git commit -m "feat(assets): 资源库菜单与页面

缩略图不生成服务端缩略图（<img> + CSS 缩放 + loading=lazy），列表 20 条/页，
不引图像库。配额条按原始字节展示并明写实际入库约 ×1.33。"
```

---

**A 段到此完成。** 此时资源能上传、管起来、预览、删除，响应模板还引用不了它。下一段 B 让响应模板用起来。

---

# 第二段：响应模板引用（B 段）

### 任务 7（B1）：引用追踪与删除保护

**文件：**
- 创建：`backend/app/services/asset_refs.py`
- 修改：`backend/app/routers/examples.py:155,227`（创建/更新同步）
- 修改：`backend/app/routers/examples.py`（版本回滚重推）
- 修改：`backend/app/routers/port.py`（导入同步）
- 修改：`backend/app/routers/assets.py`（`delete_asset` 加引用检查）
- 测试：`backend/tests/test_asset_refs.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_asset_refs.py`：

```python
"""静态资源引用提取与删除保护（规格 §2-D12、§3.2）。

**最关键的一条是 test_no_prefix_bleed**：`asset:1` 绝不能被 `asset:12` 命中。
写错这个正则（用 `asset:1` 裸子串）会让删 #1 时误报 #12 在用它，
更糟的写法 `asset:1[^0-9]` 之外的贪婪匹配会漏报。
"""
import pytest

from app.services.asset_refs import extract_asset_refs, parse_asset_ref


class TestExtractAssetRefs:
    def test_plain(self):
        assert extract_asset_refs("asset:12") == [12]

    def test_multiple(self):
        assert extract_asset_refs("asset:12") == [12]
        assert extract_asset_refs("asset:12\nasset:345") == [12, 345]
        assert extract_asset_refs("asset:1\nasset:2\nasset:1") == [1, 2]

    def test_surrounding_whitespace(self):
        assert extract_asset_refs("  asset:12  \n") == [12]

    def test_no_prefix_bleed(self):
        """asset:1 不得被 asset:12 命中（反之亦然）。"""
        assert extract_asset_refs("asset:12") == [12]
        assert extract_asset_refs("asset:1") == [1]

    def test_json_body_ignored(self):
        """普通 json 模板不该抽出任何 id。"""
        assert extract_asset_refs('{"a": 1, "b": "x"}') == []

    def test_text_mentioning_asset_ignored(self):
        assert extract_asset_refs("这是一段说明：asset:不是数字") == []

    def test_empty(self):
        assert extract_asset_refs("") == []
        assert extract_asset_refs(None) == []

    def test_interpolation_is_not_static(self):
        """v1 不支持插值引用（§2-D12）：带 ${} 的不计入 asset_refs。"""
        assert extract_asset_refs("asset:${vars.bank.avatar_id}") == []

    def test_asset_zero_not_accepted(self):
        """id 必须 ≥1：0 是无效资源 id。"""
        assert extract_asset_refs("asset:0") == []


class TestParseAssetRef:
    def test_ok(self):
        assert parse_asset_ref("asset:12") == 12

    def test_whitespace(self):
        assert parse_asset_ref("  asset:12  ") == 12

    @pytest.mark.parametrize("bad", [
        "asset:", "asset:abc", "asset:0", "asset:-1", "asset:1.5",
        "data:image/png;base64,AAA", "asset:12  asset:13", "", "  ",
    ])
    def test_rejected(self, bad):
        with pytest.raises(ValueError):
            parse_asset_ref(bad)
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_refs.py -q
```
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.asset_refs'`

- [ ] **步骤 3：实现**

创建 `backend/app/services/asset_refs.py`：

```python
"""静态资源引用提取与同步（规格 §3.2、§2-D12）。

v1 **只支持静态 `asset:<数字>`**：`asset:${vars.bank.avatar_id}` 这类插值
不计入 asset_refs，因此引用保护对它无效。取静态是为了让删除保护在
**写路径上**成为不漏报的保证，代价是按请求动态选图暂不支持——那条路走
「内联 ≤64KB base64」。

⚠️ **口径（重要，任务 7 复审订正过，别照抄旧说法）**：
1. **它不是无条件硬保证。** 一致性由**写路径**维护。三类已知例外：
   绕过 ORM 的写库写法（源码断言只抓得住一部分，docstring 有逐条表）、
   **存量脏数据**（靠迁移 0042 的 backfill 修，且需注意 `sa.JSON` 必须
   `none_as_null=True`，否则 `IS NULL` 条件静默失效）、以及用户直接改库。
   任何地方都**不要**再写「删除保护是硬保证」。
2. **收尾不用 `\b` 也不用 `(?!\d)`**：`\d*` 贪婪已经把数字吃干净，
   加任何一个都是恒真断言。真正承重的是 `[1-9]\d*` 里的 `[1-9]` 与
   `\d*` 的组合（写成 `(\d)` 会让 `asset:12 → [1]`）。
   `asset:1` 不得被 `asset:12` 命中这条**铁律**仍然成立，但它是
   `\d*` 贪婪保证的，不是靠收尾守卫。
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# 行首/空白/引号开头 + asset: + 数字 + 非数字收尾。
# `(?!\d)` 而非 `\b`：\b 在 "asset:12" 与 "asset:12abc" 之间的行为依赖
# 前一字符是否为词字符，不够显式。
_REF_RE = re.compile(r"(?:^|[\s\"'])asset:([1-9]\d*)(?!\d)")

# 整串严格解析（parse_asset_ref 用）：只允许前后空白
_STRICT_RE = re.compile(r"^\s*asset:([1-9]\d*)\s*$")


def extract_asset_refs(body: str | None) -> list[int]:
    """从 body 文本抽出去重后的静态资源 id，保持出现顺序。"""
    if not body:
        return []
    out: list[int] = []
    seen: set[int] = set()
    for m in _REF_RE.finditer(body):
        # 命中带 ${} 的插值形态时，这个数字其实是插值结果的余数，跳过
        if "${" in body[max(0, m.start() - 1):m.start()]:
            continue
        i = int(m.group(1))
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def parse_asset_ref(body: str | None) -> int:
    """严格解析整个 body 为单个资源引用；不合法抛 ValueError（文案见规格 §9）。"""
    m = _STRICT_RE.match(body or "")
    if not m:
        raise ValueError("资源格式下模板应为 asset:<资源ID>")
    return int(m.group(1))


async def referencing_examples(
    session: AsyncSession, project_id: int, asset_id: int
) -> list[dict]:
    """哪些响应引用了这个资源。读 asset_refs 小 JSON 列，**不碰 response_body**。

    走 JSON_CONTAINS 而不是 LIKE '%asset:12%'：response_body 是 MEDIUMTEXT，
    每行可达 16MB，几百行就是 GB 级扫描。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    rows = (await session.execute(
        select(ApiExample.id, ApiExample.name, Api.path)
        .join(Api, Api.id == ApiExample.api_id)
        .where(
            Api.project_id == project_id,
            ApiExample.asset_refs.contains([asset_id]),
        )
    )).all()
    return [{"id": r[0], "name": r[1] or "默认响应", "api_path": r[2]} for r in rows]
```

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_refs.py -q
```
预期：PASS，23 passed

- [ ] **步骤 5：example 写入时同步 asset_refs**

修改 `backend/app/routers/examples.py`：在 import 区加
`from app.services.asset_refs import extract_asset_refs`

在 `create_example`（155 行）与 `update_example`（227 行）里，`ApiExample(...)` 构造之后、`session.add` 之前插入同一行：

```python
    # 资源引用是派生列：每次写 body 都重推。漏一次就会让删除保护失准，
    # 而失准的后果是「删掉正在被引用的资源，用户接口直接坏」
    example.asset_refs = extract_asset_refs(body.response_body) or None
```

> 先读这两个函数的真实变量名（`body` / `example` 之类）并按实际改；
> 若 `update_example` 有多处赋值路径，**每一处**都要设，漏一处即失准。

- [ ] **步骤 6：版本回滚时重推**

修改 `backend/app/routers/examples.py` 的回滚处理函数：恢复 `response_body` 之后加同一行逻辑（用恢复后的 body 重推 `asset_refs`）。同时确认 `app/services/example_versions.py` 的 `SNAPSHOT_FIELDS` **不含** `asset_refs`（这是有意的，规格 §3.2）—— 若发现它被误加，删掉。

- [ ] **步骤 7：端口导入时同步**

修改 `backend/app/routers/port.py`：构造 `ex = ApiExample(...)` 之后加：

```python
            ex.asset_refs = extract_asset_refs(ex_validated.response_body) or None
```

并在 import 区加 `from app.services.asset_refs import extract_asset_refs`。

- [ ] **步骤 8：删除保护接上**

修改 `backend/app/routers/assets.py` 的 `delete_asset`：

```python
@router.delete("/projects/{project_id}/assets/{asset_id}", status_code=204)
async def delete_asset(
    project: ProjectWriteDep,
    asset_id: int,
    session: SessionDep,
):
    """有引用 → 400 且逐个点名（规格 §2-D10/D12）。"""
    from app.services.asset_refs import referencing_examples

    row = await _get_or_404(session, project.id, asset_id)
    hits = await referencing_examples(session, project.id, asset_id)
    if hits:
        listed = "、".join(f"{h['api_path']} · {h['name']}" for h in hits[:10])
        more = f" 等 {len(hits)} 处" if len(hits) > 10 else ""
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"该资源正被响应引用：{listed}{more}。先解除引用再删。",
        )
    await session.delete(row)
    await session.commit()
```

- [ ] **步骤 9：写删除保护的集成测试**

在 `backend/tests/test_assets_api.py` 末尾追加：

```python
async def test_delete_referenced_asset_409(client, auth_headers, project, api):
    """被引用的资源删不掉，且文案逐个点名（规格 §9）。"""
    from app.models.asset import Asset
    a = await client.post(f"/api/v1/projects/{project['id']}/assets/url",
                          headers=auth_headers,
                          json={"name": "u", "url": "http://x/a.png"})
    aid = a.json()["id"]
    ex = await client.post(f"/api/v1/apis/{api['id']}/examples",
                           headers=auth_headers,
                           json={"name": "引用图", "response_format": "asset",
                                 "response_body": f"asset:{aid}"})
    assert ex.status_code in (200, 201), ex.text

    d = await client.delete(f"/api/v1/projects/{project['id']}/assets/{aid}",
                            headers=auth_headers)
    assert d.status_code == 400
    detail = d.json()["detail"]
    assert "引用图" in detail


async def test_delete_after_unreference_ok(client, auth_headers, project, api):
    """解除引用后可删。"""
    a = await client.post(f"/api/v1/projects/{project['id']}/assets/url",
                          headers=auth_headers,
                          json={"name": "u2", "url": "http://x/a.png"})
    aid = a.json()["id"]
    ex = await client.post(f"/api/v1/apis/{api['id']}/examples",
                           headers=auth_headers,
                           json={"name": "r", "response_format": "asset",
                                 "response_body": f"asset:{aid}"})
    eid = ex.json()["id"]
    u = await client.put(f"/api/v1/examples/{eid}", headers=auth_headers,
                         json={"response_body": "asset:999999"})
    assert u.status_code == 200, u.text
    d = await client.delete(f"/api/v1/projects/{project['id']}/assets/{aid}",
                            headers=auth_headers)
    assert d.status_code == 204, d.text
```

> 这两个用例依赖 `api` fixture。**若 `conftest.py` 无此 fixture，就地加一个**（返回当前用户 owner 名下该项目的一个 Api 记录），并在文件头注释写明是本文件新增。

- [ ] **步骤 10：运行测试**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_refs.py tests/test_assets_api.py -q
```
预期：PASS

- [ ] **步骤 11：Commit**

```bash
git add backend/app/services/asset_refs.py backend/app/routers/assets.py \
        backend/app/routers/examples.py backend/app/routers/port.py \
        backend/tests/test_asset_refs.py backend/tests/test_assets_api.py
git commit -m "feat(assets): 静态引用提取与删除保护

正则的 (?!\d) 是重点：asset:1 绝不能被 asset:12 命中，否则删 #1 时会
误报 #12 在用它。asset_refs 每次写 body 都重推（含回滚与端口导入），
漏一次删除保护就失准，失准的后果是删掉正在被引用的资源。"
```

---

### 任务 8（B2）：`response_format` 加值 + 响应解析（运行时与预览共用）

**文件：**
- 创建：`backend/app/services/asset_response.py`
- 修改：`backend/app/schemas/example.py:30,87`
- 测试：`backend/tests/test_asset_response.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_asset_response.py`：

```python
"""图片/资源响应的解析（规格 §6）。运行时与预览端点共用这一份。

**test_jpeg_declared_as_png 是本文件最重要的一条**：
nosniff 下声明 mime 与真实字节不符 → 浏览器直接不渲染（而不是"猜出来能显示"）。
所以 CT 一律以 magic number 为准，data: URI 声明的 mime 只做交叉校验。
"""
import base64

import pytest

from app.services.asset_response import (
    INLINE_MAX_BYTES, ImageResponse, parse_image_body, parse_redirect_body,
)

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9 + \
       b"\xff\xc0\x00\x11\x08\x00\x06\x00\x07\x03" + b"\x00" * 9 + b"\xff\xd9"
B64_PNG = base64.b64encode(PNG).decode()
B64_JPEG = base64.b64encode(JPEG).decode()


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
```

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_response.py -q
```
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.asset_response'`

- [ ] **步骤 3：实现**

创建 `backend/app/services/asset_response.py`：

```python
"""图片/资源响应的解析（规格 §6）。**运行时与预览端点共用这一份** ——
两处各写一遍解析是规格明令禁止的。

三条口径：
1. **CT 一律以 magic number 嗅探为准**：`data:` URI 声明的 mime 只做交叉
   校验。因为 `X-Content-Type-Options: nosniff` 会禁止浏览器纠正 CT，
   声明与字节不符时浏览器直接不渲染。这同时消灭了「裸 base64 默认
   image/png」这个会静默坏图的错误策略。
2. **64KB 双重校验**：保存时（body 文本）与运行时（渲染后）各查一次。
   只查保存时会漏 —— `${…}` 插值可能膨胀。
3. **资源引用只认静态数字**（规格 §2-D12）。
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass

from app.services.asset_refs import parse_asset_ref
from app.services.asset_sniff import image_size, sniff_image_mime

# 内联 base64 上限。防的是 example_versions 把巨串复制 50 份撑爆版本表，
# 与「单文件 10MB」（撞 MEDIUMTEXT 天花板）是两件不同的事。
INLINE_MAX_BYTES = 64 * 1024

_DATA_URI_RE = re.compile(r"^data:(?P<mime>[^;,]+)(?P<b64>;base64)?,(?P<payload>.*)$",
                          re.DOTALL)


@dataclass(frozen=True)
class ImageResponse:
    """已解码的位图。mime 是**嗅探出的真实类型**，不是声明的。"""
    mime: str
    data: bytes
    width: int | None
    height: int | None
    declared_mime: str | None = None


@dataclass(frozen=True)
class RedirectResponse:
    """资源引用。运行时按 kind 决定 302 还是吐字节。"""
    asset_id: int


def parse_image_body(body: str | None) -> ImageResponse:
    """解析 image 格式的 body → 已解码位图。

    接受 `data:image/png;base64,…` 与裸 base64 两种形态。裸 base64 走嗅探，
    不猜「默认 png」—— 那会让 JPEG 在 nosniff 下根本不显示。
    """
    text = (body or "").strip()
    if not text:
        raise ValueError("图片格式下模板不能为空")

    declared: str | None = None
    payload = text
    m = _DATA_URI_RE.match(text)
    if m:
        declared = m.group("mime").strip().lower()
        payload = m.group("payload").strip()

    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError("模板不是合法的 base64 图片数据") from e
    if not raw:
        raise ValueError("图片格式下模板不能为空")
    if len(raw) > INLINE_MAX_BYTES:
        raise ValueError(
            f"内联图片上限 {INLINE_MAX_BYTES // 1024}KB，请改用资源库引用"
        )

    # 嗅探为准；声明不符只记 warning 由调用方处理，不阻断也不改结果
    mime = sniff_image_mime(raw)
    size = image_size(raw)
    return ImageResponse(
        mime=mime, data=raw,
        width=size[0] if size else None,
        height=size[1] if size else None,
        declared_mime=declared,
    )


def parse_redirect_body(body: str | None) -> RedirectResponse:
    """解析 asset 格式的 body → 资源 id。"""
    return RedirectResponse(asset_id=parse_asset_ref(body))
```

- [ ] **步骤 4：给 `response_format` 加两个值**

修改 `backend/app/schemas/example.py` 的**两处** `Literal`（30 行与 87 行附近）：

```python
    # 2026-09-30 新增 image / asset：
    # - image：body 渲染后是 data URI 或裸 base64（≤64KB），运行时解码成字节
    # - asset：body 渲染后是 asset:<id>，引用资源库（url 型则 302 跳转）
    # DB 列是 VARCHAR(16)，装得下这两个值，**无需 ALTER**。
    response_format: Literal["json", "xml", "html", "text", "image", "asset"] | None = None
```

同步加一条**保存时**的 64KB 校验：在该 schema 的 validator 里，当 `response_format == "image"` 且 `len(response_body or "")` 超过 `INLINE_MAX_BYTES` 的**约 1.34 倍**（base64 文本长度）时抛错。

> 用文本长度阈值而非解码后长度：解码要 CPU 与内存，保存时先按文本长度
> 快速拒掉明显超限的，剩下的交给运行时精确查。

- [ ] **步骤 5：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_asset_response.py tests/test_examples.py -q
```
预期：PASS

- [ ] **步骤 6：Commit**

```bash
git add backend/app/services/asset_response.py backend/app/schemas/example.py \
        backend/tests/test_asset_response.py
git commit -m "feat(assets): 响应解析（CT 以嗅探为准）

nosniff 下声明 mime 与字节不符会让浏览器直接不渲染，所以 data: URI 声明的
mime 只做交叉校验，CT 一律取 magic number 嗅探结果。顺带消灭「裸 base64
默认 image/png」这个会静默坏图的策略。"
```

---

### 任务 9（B3）：mock 端点运行时（解码 + CT 反转 + 302 + 日志摘要）

**文件：**
- 修改：`backend/app/routers/mock.py:948-980`（写日志与 Response 之间）
- 测试：`backend/tests/test_mock_asset_response.py`

- [ ] **步骤 1：编写失败的测试**

创建 `backend/tests/test_mock_asset_response.py`：

```python
"""mock 端点返回图片/资源（规格 §6）。

先读 backend/tests/test_mock_response_format.py 复用它的免认证调用 helper
与 example 构造方式 —— mock 端点免认证，不要用 auth_headers。
"""
import base64

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 9 + \
       b"\xff\xc0\x00\x11\x08\x00\x06\x00\x07\x03" + b"\x00" * 9 + b"\xff\xd9"
B64_PNG = base64.b64encode(PNG).decode()


async def test_image_inline_returns_bytes(client, mock_example_factory):
    ex = await mock_example_factory(response_format="image",
                                    response_body=f"data:image/png;base64,{B64_PNG}")
    r = await client.get(ex["mock_url"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.content == PNG


async def test_image_ct_from_sniff_not_declaration(client, mock_example_factory):
    """⚠️ 核心：声明 png 实为 JPEG → CT 必须是 image/jpeg，否则 nosniff 下不显示。"""
    b64 = base64.b64encode(JPEG).decode()
    ex = await mock_example_factory(response_format="image",
                                    response_body=f"data:image/png;base64,{b64}")
    r = await client.get(ex["mock_url"])
    assert r.headers["content-type"] == "image/jpeg"


async def test_image_over_64kb_500_desensitized(client, mock_example_factory):
    """超限：对外 500 且不泄露内容，细节只进服务端日志。"""
    big = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * (70 * 1024)).decode()
    ex = await mock_example_factory(response_format="image", response_body=big)
    r = await client.get(ex["mock_url"])
    assert r.status_code == 500
    assert b"\x89PNG" not in r.content


async def test_asset_upload_returns_bytes(client, mock_example_factory, project):
    a = await mock_example_factory.make_asset(name="up", data=PNG, mime="image/png")
    ex = await mock_example_factory(response_format="asset",
                                    response_body=f"asset:{a['id']}")
    r = await client.get(ex["mock_url"])
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["x-content-type-options"] == "nosniff"


async def test_asset_attachment_sets_disposition(client, mock_example_factory):
    a = await mock_example_factory.make_asset(name="att", data=PNG, mime="image/png",
                                              delivery="attachment")
    ex = await mock_example_factory(response_format="asset",
                                    response_body=f"asset:{a['id']}")
    r = await client.get(ex["mock_url"])
    cd = r.headers.get("content-disposition", "")
    assert "attachment" in cd and "filename=" in cd


async def test_asset_url_302_location_verbatim(client, mock_example_factory):
    """⚠️ Location 必须原样：脱敏了就跳不动。密钥只在日志侧脱敏。"""
    a = await mock_example_factory.make_asset(
        name="u", url="https://cdn.example.com/a.png?access_token=SECRET")
    ex = await mock_example_factory(response_format="asset",
                                    response_body=f"asset:{a['id']}")
    r = await client.get(ex["mock_url"], follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "https://cdn.example.com/a.png?access_token=SECRET"


async def test_asset_url_log_redacted(client, mock_example_factory, log_reader):
    """同一 URL 落日志必须是脱敏形态。"""
    a = await mock_example_factory.make_asset(
        name="u2", url="https://cdn.example.com/a.png?access_token=SECRET")
    ex = await mock_example_factory(response_format="asset",
                                    response_body=f"asset:{a['id']}")
    await client.get(ex["mock_url"], follow_redirects=False)
    row = await log_reader.latest(project_id=ex["project_id"])
    assert "SECRET" not in (row["response_body"] or "")
    assert "***" in (row["response_body"] or "")


async def test_asset_log_stores_summary_not_base64(client, mock_example_factory, log_reader):
    """日志不存 base64 全文，只存 mime · 大小 · sha256 前缀。"""
    ex = await mock_example_factory(response_format="image",
                                    response_body=f"data:image/png;base64,{B64_PNG}")
    await client.get(ex["mock_url"])
    row = await log_reader.latest(project_id=ex["project_id"])
    body = row["response_body"] or ""
    assert "image/png" in body
    assert "sha256:" in body
    assert B64_PNG not in body


async def test_cross_project_asset_ref_500(client, mock_example_factory, other_project):
    a = await mock_example_factory.make_asset(project_id=other_project["id"],
                                              name="b", data=PNG, mime="image/png")
    ex = await mock_example_factory(response_format="asset",
                                    response_body=f"asset:{a['id']}")
    r = await client.get(ex["mock_url"])
    assert r.status_code == 500
    assert "不存在" in r.text or "被删除" in r.text


async def test_legacy_format_unchanged(client, mock_example_factory):
    """存量 json 响应逐字不变（回归闸门）。"""
    ex = await mock_example_factory(response_format="json",
                                    response_body='{"a": 1}')
    r = await client.get(ex["mock_url"])
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.content == b'{"a": 1}'
```

> `mock_example_factory` / `log_reader` 两个 helper **本文件自建**（放在 `backend/tests/conftest.py` 里更合适，若 conftest 已有类似 helper 就复用）。建好后在这两个测试文件头部注释里写明来源。

- [ ] **步骤 2：运行测试验证失败**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_mock_asset_response.py -q
```
预期：FAIL（当前 mock.py 不认 image/asset 格式，返回 json 兜底）

- [ ] **步骤 3：在 mock.py 插入解码段**

修改 `backend/app/routers/mock.py`。在 `await write_log(`（948 行）**之前**插入：

```python
    # ---- M18-b：图片 / 资源响应（2026-09-30）----
    # 插入点在后置步骤之后：后置看到的仍是文本形态（asset:12 或 ≤64KB
    # base64），因为「后置不能改 body」是结构保证（见 §post_steps 注释）。
    #
    # CT 优先级在此**反转**：仅对 image/asset 两个新格式。理由是解码出的
    # 字节与头必须一致，否则浏览器只显示坏图；显式 Content-Type 若指向
    # 非 image/* 就会错位。正文解析见 services/asset_response。
    # ⚠️ 三个变量必须**先无条件初始化**：Python 的条件定义在 302 分支里
    # 不会给 upload 分支赋值，后面统一引用时会 NameError。
    asset_early: Response | None = None
    asset_bytes: bytes | None = None
    asset_headers: dict[str, str] = {}
    asset_row: Asset | None = None
    fmt = (getattr(example, "response_format", None) or "").lower()
    if fmt in ("image", "asset") and raw_body:
        try:
            if fmt == "image":
                ir = parse_image_body(body_out)
                if ir.declared_mime and ir.declared_mime != ir.mime:
                    # 只记 warning：声明与字节不符是常见笔误，不该让用户 500
                    logger.info(
                        "图片声明 mime 与实际不符：example=%s declared=%s actual=%s",
                        example.id, ir.declared_mime, ir.mime,
                    )
                asset_headers = {
                    "Content-Type": ir.mime,
                    # 强制 nosniff：不加时浏览器可能纠正 CT，而纠正意味着
                    # 声明与字节不一致 —— 那正是我们要消灭的情况
                    "X-Content-Type-Options": "nosniff",
                }
                asset_bytes = ir.data
            else:
                ref = parse_redirect_body(body_out)
                asset_row = (await session.execute(
                    select(Asset).where(
                        Asset.id == ref.asset_id,
                        Asset.project_id == project.id,  # 跨项目 = 查不到 = 404 语义
                    ))).scalar_one_or_none()
                if asset_row is None:
                    raise ValueError(
                        f"引用的资源 #{ref.asset_id} 不存在或已被删除")
                if asset_row.kind == "url":
                    # 只 302，**不代抓**。Location 原样：脱敏了就跳不动。
                    asset_early = Response(
                        status_code=302,
                        headers={"Location": asset_row.url, "Content-Length": "0"},
                    )
                else:
                    asset_bytes = decode_asset(asset_row.content_b64 or "")
                    asset_headers = {
                        "Content-Type": asset_row.mime,
                        "X-Content-Type-Options": "nosniff",
                    }
                    if (asset_row.delivery == "attachment"
                            or not asset_row.mime.startswith("image/")):
                        # ⚠️ 两个必须：
                        #   1) 调 asset_store 的唯一出口，不要拼 f-string ——
                        #      「保存时已净化过」只挡住了注入，挡不住非 ASCII：
                        #      中文名会 500，重音符名会静默上裸高位字节。且这里是
                        #      **免认证**端点，畸形头影响面更大。
                        #   2) 传字面量 "attachment"，**不透传 asset_row.delivery** ——
                        #      否则非位图可从「强制下载」退化成 inline。
                        asset_headers["Content-Disposition"] = content_disposition(
                            asset_row.filename, "attachment")
        except ValueError as e:   # 解析层的全部失败都是 ValueError
            # 对外脱敏：只说"响应配置有问题"，不回显 base64/资源内容
            err_body = json.dumps(
                {"detail": "响应内容不是有效的图片或资源", "code": "invalid_asset_body"},
                ensure_ascii=False,
            )
            err_headers = {"Content-Type": "application/json"}
            await write_log(
                session,
                project_id=project.id, api_id=result.api.id,
                api_name=result.api.name or result.api.path,
                example_id=example.id, example_name=example.name,
                request_method=request.method, request_path=str(request.url.path),
                request_headers=headers, request_query=query, request_body=body_text,
                response_status=500, response_headers=err_headers,
                response_body=err_body, latency_ms=elapsed, client_ip=_client_ip(request),
                matched_rule="invalid_asset_body", delay_ms=delay_ms,
                steps_detail=steps_detail,
            )
            return Response(status_code=500, content=err_body, headers=err_headers)
```

在该分支之外（即正常路径）把写日志与 Response 之前补上摘要逻辑，并把 `asset_early` 提前返回。**具体插入位置**：

```python
    # 图片/资源：日志不存 base64 全文（免认证端点会把日志表灌爆），
    # 存摘要；302 存脱敏后的目标 URL
    log_body = body_out
    log_rule = result.matched_rule
    if fmt in ("image", "asset") and raw_body and asset_early is None:
        log_body = f"{asset_headers['Content-Type']} · " \
                   f"{len(asset_bytes)}B · sha256:{hashlib.sha256(asset_bytes).hexdigest()[:8]}"
    elif asset_early is not None:
        log_body = f"302 → {redact_url(asset_row.url)}"
        log_rule = result.matched_rule

    await write_log(
        session,
        ...,
        response_body=log_body,
        matched_rule=log_rule,
        ...
    )

    if asset_early is not None:
        return asset_early

    if fmt in ("image", "asset") and raw_body and asset_bytes is not None:
        return Response(
            status_code=example.status_code,
            content=asset_bytes,
            headers={**final_headers, **asset_headers,
                     "X-Mock-Api-Id": str(result.api.id),
                     "X-Mock-Example-Id": str(example.id),
                     "X-Mock-Matched-Rule": result.matched_rule or ""},
        )

    return Response(  # 原有文本路径，逐字不动
        status_code=example.status_code,
        content=body_out,
        headers={...},
    )
```

并在文件顶部 import 区补：

```python
import hashlib

from app.models.asset import Asset
from app.services.asset_response import (
    ImageResponse, parse_image_body, parse_redirect_body,
)
from app.services.asset_store import content_disposition, decode_asset
from app.services.step_runner import redact_url
```

> `redact_url` 从 `app.services.step_runner` import（该函数已在 step_runner.py:2207 用于日志脱敏）。解析层的失败一律是 `ValueError`，**不要新造异常类** —— `app/errors.py` 里没有 `AssetResponseError`，凭空造一个只会让路由层多一层无意义的翻译。

- [ ] **步骤 4：运行测试验证通过**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_mock_asset_response.py -q
```
预期：PASS

- [ ] **步骤 5：跑全量后端回归**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest -q
```
预期：全绿。**任何存量 example 响应的逐字变化都是阻塞级回归**，重点看
`test_mock_response_format.py`、`test_mock_template.py`、`test_post_steps.py`

- [ ] **步骤 6：Commit**

```bash
git add backend/app/routers/mock.py backend/tests/test_mock_asset_response.py \
        backend/tests/conftest.py
git commit -m "feat(assets): mock 端点返回图片与资源

CT 优先级只对 image/asset 反转：解码出的字节与头必须一致，否则浏览器只显示
坏图。302 的 Location 原样（脱敏了就跳不动），密钥只在日志侧用 redact_url。
日志不存 base64 全文，只存 mime · 大小 · sha256 前缀。"
```

---

### 任务 10（B4）：编辑器接入（格式 tab + 折叠 + 预览卡 + 资源选择器）

**文件：**
- 修改：`frontend/src/api/examples.ts:30`
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:299-310,1433,1497`
- 创建：`frontend/src/components/workbench/AssetPicker.vue`
- 创建：`frontend/src/components/common/ImagePreviewCard.vue`
- 创建：`frontend/src/api/assetImage.ts`（预览端点调用）

- [ ] **步骤 1：扩类型**

修改 `frontend/src/api/examples.ts:30`：

```ts
  // 2026-09-30 新增 image / asset：
  // - image：body 是 data URI 或裸 base64（≤64KB），运行时解码成字节
  // - asset：body 是 asset:<资源id>，引用资源库
  response_format?: 'json' | 'xml' | 'html' | 'text' | 'image' | 'asset' | null
```

- [ ] **步骤 2：预览端点封装**

创建 `frontend/src/api/assetImage.ts`：

```ts
/**
 * 响应预览（规格 §7）：从 example 当前的 response_body 现取现解码。
 *
 * 复用同一个端点给两处用：编辑器的预览卡、调用日志的「查看图片」。
 * 未保存的草稿拿不到（端点读的是库里那份）——UI 需据此置灰。
 */
import api from './client'

export function exampleImageUrl(projectId: number, exampleId: number): string {
  return `/api/v1/projects/${projectId}/examples/${exampleId}/image`
}

export async function fetchExampleImage(projectId: number, exampleId: number): Promise<Blob> {
  const { data } = await api.get<Blob>(exampleImageUrl(projectId, exampleId), {
    responseType: 'blob',
  })
  return data
}
```

- [ ] **步骤 3：写预览卡**

创建 `frontend/src/components/common/ImagePreviewCard.vue`：

```vue
<!--
  图片/资源响应预览卡（规格 §8）。

  字节来自 /examples/{id}/image（读库里那份），所以**未保存的草稿看不到预览**，
  调用方需据此置灰。附件类资源不渲染成图，给下载按钮。
-->
<template>
  <div class="ipc">
    <div v-if="!exampleId" class="ipc-tip">保存后可预览</div>
    <template v-else-if="kind === 'url'">
      <div class="ipc-tip">该响应跳转到外部地址（平台不抓取）</div>
      <el-link v-if="url" :href="url" target="_blank" type="primary">{{ url }}</el-link>
    </template>
    <template v-else-if="loading">
      <el-skeleton :rows="2" animated />
    </template>
    <template v-else-if="error">
      <div class="ipc-tip ipc-tip--err">{{ error }}</div>
    </template>
    <template v-else>
      <img v-if="objectUrl && isImage" :src="objectUrl" class="ipc-img" :alt="alt" />
      <div v-else-if="objectUrl" class="ipc-tip">
        附件类响应
        <el-link :href="objectUrl" type="primary" download>下载</el-link>
      </div>
      <p v-if="meta" class="ipc-meta">{{ meta }}</p>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { fetchExampleImage } from '@/api/assetImage'

const props = defineProps<{
  projectId: number
  exampleId: number | null | undefined
  /** 有未保存改动时置灰：端点读的是库里那份，预览会是旧的 */
  dirty?: boolean
  /** url 型资源由后端在预览端点返回，这里只用来显示链接 */
  kind?: 'upload' | 'url'
  url?: string | null
  alt?: string
}>()

const objectUrl = ref('')
const loading = ref(false)
const error = ref('')
const mime = ref('')
const size = ref(0)
const isImage = computed(() => mime.value.startsWith('image/'))
const meta = computed(() =>
  isImage.value && size.value ? `${mime.value} · ${(size.value / 1024).toFixed(1)}KB` : '',
)

function revoke() {
  if (objectUrl.value) {
    URL.revokeObjectURL(objectUrl.value)
    objectUrl.value = ''
  }
}

async function load() {
  revoke()
  error.value = ''
  if (!props.exampleId || props.dirty) return
  loading.value = true
  try {
    const blob = await fetchExampleImage(props.projectId, props.exampleId)
    mime.value = blob.type
    size.value = blob.size
    objectUrl.value = URL.createObjectURL(blob)
  } catch (e: any) {
    // 后端已给 vendor-neutral 文案，这里不加工
    error.value = e?.response?.data?.detail || '预览不可用'
  } finally {
    loading.value = false
  }
}

watch(() => [props.exampleId, props.dirty], load, { immediate: true })
onBeforeUnmount(revoke)
</script>

<style scoped>
.ipc { padding: 8px 0; }
.ipc-img {
  max-width: 100%;
  max-height: 320px;
  object-fit: contain;
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  border-radius: 4px;
  background: #fff;
}
.ipc-tip { font-size: 12px; color: #909399; }
.ipc-tip--err { color: #f56c6c; }
.ipc-meta { font-size: 12px; color: #909399; margin: 6px 0 0; }
</style>
```

- [ ] **步骤 4：写资源选择器**

创建 `frontend/src/components/workbench/AssetPicker.vue`：

```vue
<!--
  资源选择器（规格 §8）：选中后往响应模板 body 插入 asset:<id>。
  body 仍可见可改 —— 专家可以直接写，纯 UI 只是省得手打。
-->
<template>
  <el-dialog v-model="visible" title="选择资源" width="720px" append-to-body
             @open="load">
    <el-input v-model="keyword" placeholder="搜索资源名" clearable class="ap-search"
              @keyup.enter="load(1)" @clear="load(1)" />
    <el-table :data="list.items" v-loading="loading" border height="380"
              @row-click="onPick" highlight-current-row>
      <el-table-column label="" width="56">
        <template #default="{ row }">
          <img v-if="row.mime.startsWith('image/')" class="ap-thumb"
               :src="rawUrl(projectId, row.id)" :alt="row.name" loading="lazy" />
          <el-icon v-else><document /></el-icon>
        </template>
      </el-table-column>
      <el-table-column prop="name" label="名称" min-width="160" />
      <el-table-column label="类型" width="110">
        <template #default="{ row }">
          <el-tag size="small" :type="row.kind === 'upload' ? 'success' : 'warning'">
            {{ row.kind === 'upload' ? '本地上传' : '外部链接' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="大小" width="90">
        <template #default="{ row }">
          {{ row.kind === 'url' ? '—' : formatBytes(row.size_bytes) }}
        </template>
      </el-table-column>
    </el-table>
    <p class="ap-hint">选中后插入 <code>asset:&lt;资源ID&gt;</code> 到响应模板</p>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { listAssets, rawUrl, formatBytes, type Asset, type AssetList } from '@/api/assets'

const visible = defineModel<boolean>({ default: false })
const props = defineProps<{ projectId: number }>()
const emit = defineEmits<{ (e: 'pick', asset: Asset): void }>()

const list = ref<AssetList>({ items: [], total: 0, used_bytes: 0, quota_bytes: 0 })
const loading = ref(false)
const keyword = ref('')
const projectId = props.projectId

async function load(page = 1) {
  loading.value = true
  try {
    const { data } = await listAssets(projectId, page, keyword.value)
    list.value = data
  } finally {
    loading.value = false
  }
}
function onPick(row: Asset) {
  emit('pick', row)
  visible.value = false
}
</script>

<style scoped>
.ap-search { margin-bottom: 8px; }
.ap-thumb { width: 32px; height: 32px; object-fit: cover; border-radius: 4px; }
.ap-hint { font-size: 12px; color: #909399; margin: 8px 0 0; }
</style>
```

- [ ] **步骤 5：加后端预览端点**

在 `backend/app/routers/assets.py` 末尾追加（编辑器和日志共用）：

```python
@router.get("/projects/{project_id}/examples/{example_id}/image")
async def example_image(
    project: ProjectDep,
    example_id: int,
    session: SessionDep,
):
    """从 example **当前**的 response_body 现取现解码。

    日志「查看图片」也走这里：日志不存 base64 全文，所以看到的是
    **当前**内容而非历史快照（UI 需明写这一点并比对 sha256）。
    """
    from app.models.example import ApiExample
    from app.services.asset_response import parse_image_body, parse_redirect_body

    ex = (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id)
    )).scalar_one_or_none()
    if ex is None:
        raise AppError(ErrorCode.NOT_FOUND, "响应不存在")
    api_row = (await session.execute(
        select(Api).where(Api.id == ex.api_id))).scalar_one_or_none()
    if api_row is None or api_row.project_id != project.id:
        raise AppError(ErrorCode.NOT_FOUND, "响应不存在")

    fmt = (ex.response_format or "").lower()
    if fmt == "image":
        ir = parse_image_body(ex.response_body or "")
        headers = {
            "Content-Type": ir.mime, "X-Content-Type-Options": "nosniff",
        }
        if ir.mime in ("image/svg+xml", "text/html"):
            headers["Content-Disposition"] = "attachment"
        return FastAPIResponse(content=ir.data, headers=headers)
    if fmt == "asset":
        ref = parse_redirect_body(ex.response_body or "")
        row = (await session.execute(
            select(Asset).where(Asset.id == ref.asset_id,
                                Asset.project_id == project.id))).scalar_one_or_none()
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND, "引用的资源不存在或已被删除")
        if row.kind == "url":
            return {"kind": "url", "url": row.url}
        data = decode_asset(row.content_b64 or "")
        headers = {"Content-Type": row.mime, "X-Content-Type-Options": "nosniff"}
        # ⚠️ 安全不变量，别删：`not mime.startswith("image/")` 这一半承载 XSS 防线。
        # 嗅探只读文件前 256 字节，所以「大量空白填充 + <script>」会被判成
        # text/plain 而不进脚本类 denylist（已接受的边界）。正因如此，
        # **任何非位图资源都必须强制 attachment**：即便 mime 判错，浏览器也只会
        # 下载而不会执行。删掉 `or not ...` 不会有任何测试变红 —— 先想清楚再动。
        #
        # ⚠️⚠️ 这里必须传**字面量** "attachment"，**不要透传 row.delivery**：
        # PUT /assets/{id} 允许把 delivery 翻成 inline 且**没有 mime 配对守卫**，
        # 透传会让任意非位图资源从「强制下载」退化成 inline —— 而 mock 端点是
        # **免认证公开**的。下面的 update_asset 已补 mime 守卫，两处都要。
        if row.delivery == "attachment" or not row.mime.startswith("image/"):
            headers["Content-Disposition"] = content_disposition(row.filename, "attachment")
        return FastAPIResponse(content=data, headers=headers)
    raise AppError(ErrorCode.BAD_REQUEST, "该响应不是图片格式")
```

import 区补 `from app.models.api import Api`。

- [ ] **步骤 6：改 ExampleEditor**

修改 `frontend/src/components/workbench/ExampleEditor.vue`，**六处**改动：

**(a) 格式 tab 加两个按钮**（299-310 行的 `el-radio-group` 内）：

```html
              <el-radio-button value="image">图片</el-radio-button>
              <el-radio-button value="asset">资源</el-radio-button>
```

**(b) 折叠条**：在 `code-template-card` 内、正文编辑器**之上**加

```html
        <!-- 图片格式的 base64 折叠条：2MB base64 灌进 Monaco 会卡，
             折叠态只渲染摘要，展开才 mount 编辑器（规格 §8） -->
        <div v-if="isBinaryFormat && !base64Expanded" class="tpl-b64-fold">
          <el-icon><document /></el-icon>
          <span class="tpl-b64-sum">{{ base64Summary }}</span>
          <el-button link size="small" type="primary" @click="base64Expanded = true">
            展开原文
          </el-button>
        </div>
```

```html
        <template-editor
          v-show="!isBinaryFormat || base64Expanded"
          ...（保持原有全部属性，只加 v-show）
        />
```

**(c) 预览卡**：在预览区加

```html
          <image-preview-card
            v-if="isBinaryFormat"
            :project-id="props.projectId || 0"
            :example-id="form.id ?? null"
            :dirty="hasUnsavedChanges()"
            :kind="assetKind"
            :url="assetUrl"
          />
```

**(d) script 状态**（1433 行附近新增）：

```ts
/** image / asset 两个格式：正文是 base64 或 asset:<id>，不是普通文本 */
const isBinaryFormat = computed(() => responseFormat.value === 'image' || responseFormat.value === 'asset')
/** 折叠态不把全文灌进 Monaco（2MB base64 会卡），只渲染摘要 */
const base64Expanded = ref(false)
const base64Summary = computed(() => {
  const b = form.response_body || ''
  const head = b.slice(0, 48).replace(/\s+/g, ' ')
  return b.length > 200 ? `${head}…（共 ${Math.round(b.length / 1024)}KB）` : head
})
/** 预览卡用：url 型资源给链接，upload 型给字节 */
const assetKind = ref<'upload' | 'url'>('upload')
const assetUrl = ref<string | null>(null)
// ⚠️ 不要新造 dirty ref：本组件已有 hasUnsavedChanges()（ExampleEditor:1179，
// 拿 toRaw(form) 与 savedSnapshot 做 JSON 对比），直接复用，否则两个 dirty
// 判断会各说各话。
const assetPickerVisible = ref(false)
```

**(e) 切换格式时重置折叠**（`onFormatChange` 内加一行）：

```ts
  base64Expanded.value = false
```

**(f) 资源选择按钮 + 事件**：格式 tab 右侧 actions 区加一个按钮

```html
            <el-tooltip v-if="!readonly && responseFormat === 'asset'" content="选择资源库里的素材" placement="top">
              <el-button size="small" link class="ee-code-action" @click="assetPickerVisible = true">
                <el-icon><picture /></el-icon>
              </el-button>
            </el-tooltip>
```

```html
    <asset-picker
      v-model="assetPickerVisible"
      :project-id="props.projectId || 0"
      @pick="onAssetPicked"
    />
```

```ts
/** 选中资源 → 往 body 写 asset:<id>。body 仍可见可改（专家可直接写） */
function onAssetPicked(a: { id: number; kind: 'upload' | 'url' }) {
  form.response_body = `asset:${a.id}`
  assetKind.value = a.kind
  assetUrl.value = null
  ElMessage.success(`已引用资源 #${a.id}`)
}
```

**(g) 禁用项**：`isBinaryFormat` 为真时，把「格式化」按钮与 AI 助手入口置灰并给 tooltip「图片/资源内容是 base64，不做格式化」。

**(h) `syncFormatFromHeaders` 不加 asset**（规格 §9 已定）：`RESP_FORMAT_TO_CT` 只加 `image: 'image/png'`，`asset` **不加** —— 它的 CT 由具体资源决定，无法反推。

- [ ] **步骤 7：类型检查 + 构建**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && ./node_modules/.bin/vite build
```
预期：两者都成功

- [ ] **步骤 8：Commit**

```bash
git add frontend/src/api/examples.ts frontend/src/api/assetImage.ts \
        frontend/src/components/common/ImagePreviewCard.vue \
        frontend/src/components/workbench/AssetPicker.vue \
        frontend/src/components/workbench/ExampleEditor.vue \
        backend/app/routers/assets.py
git commit -m "feat(assets): 编辑器接入图片/资源格式

折叠态不把 base64 灌进 Monaco（2MB 会卡），只渲染摘要条。预览走
/examples/{id}/image，未保存的草稿置灰 —— 端点读的是库里那份。
CT 反推只加 image 不加 asset：asset 的 CT 由具体资源决定，无法反推。"
```

---

### 任务 11（B5）：试一试与调用日志

**文件：**
- 修改：`frontend/src/components/workbench/TryRunner.vue:530` 附近
- 修改：`frontend/src/components/workbench/LogDetailDrawer.vue:120` 附近
- 测试：`backend/tests/test_mock_asset_response.py`（追加日志用例）

- [ ] **步骤 1：试一试走 blob 通道**

修改 `frontend/src/components/workbench/TryRunner.vue`。在读取响应的分支（约 530 行，那里已经在读 `respHeaders['content-type']`）加：若 CT 以 `image/` 开头或存在 `content-disposition: attachment`，**改用 `blob()` 而不是 `text()`**，然后：

```ts
// 图片/附件：二进制不能走文本通道（会变乱码）。
// 302 资源：fetch 跟随跳转会撞外部站点 CORS，blob 读不回来，
// 所以不试图渲染，直接显示「已跳转到 …」+ 可点链接（规格 §8）。
if (ct.startsWith('image/') || (respHeaders['content-disposition'] || '').includes('attachment')) {
  const blob = await resp.blob()
  if (blob.type.startsWith('image/') && !(respHeaders['content-disposition'] || '').includes('attachment')) {
    respState.value = 'blob-image'
    respBlobUrl.value = URL.createObjectURL(blob)
  } else {
    respState.value = 'blob-download'
    respBlobUrl.value = URL.createObjectURL(blob)
  }
  return
}
```

并在 `onBeforeUnmount` 里 `URL.revokeObjectURL(respBlobUrl.value)`（**别泄漏 blob**，一个页面开几十次试一试会攒几十 MB）。

模板里两个态各渲染一段：`blob-image` 显示 `<img :src="respBlobUrl">`，`blob-download` 显示下载链接。

- [ ] **步骤 2：日志详情加「查看图片」**

修改 `frontend/src/components/workbench/LogDetailDrawer.vue`。在响应体 `BodyPreviewBox`（120 行）之前加：

```html
          <!-- 图片/资源：正文不入库，这里是摘要行 + 直达预览。
               ⚠️ 显示的是该响应当前的内容（正文不入库），sha256 不符时提示 -->
          <div v-if="isAssetLog" class="log-asset">
            <span class="log-asset-sum">{{ detail.response_body }}</span>
            <el-button size="small" link type="primary" :loading="imgLoading"
                       @click="onViewImage">查看图片</el-button>
            <span v-if="assetChanged" class="log-asset-changed">图已变更（这是当前版本）</span>
          </div>
```

```ts
const isAssetLog = computed(() => {
  const b = String(detail.value?.response_body || '')
  return b.includes('sha256:') || b.startsWith('302 →')
})
const imgLoading = ref(false)
const assetChanged = ref(false)
const imgUrl = ref('')

async function onViewImage() {
  const exId = detail.value?.example_id
  if (!exId) return
  imgLoading.value = true
  try {
    const blob = await fetchExampleImage(projectId, exId)
    const logSha = /sha256:([0-9a-f]+)/.exec(String(detail.value?.response_body || ''))?.[1]
    // 摘要里的 sha256 是当时的；与当前不符说明响应已改过，明说而不是假装是历史快照
    if (logSha) {
      const cur = await blob.arrayBuffer()
      const h = await crypto.subtle.digest('SHA-256', cur)
      const hex = [...new Uint8Array(h)].map(b => b.toString(16).padStart(2, '0')).join('')
      assetChanged.value = !hex.startsWith(logSha)
    }
    if (imgUrl.value) URL.revokeObjectURL(imgUrl.value)
    imgUrl.value = URL.createObjectURL(blob)
  } finally {
    imgLoading.value = false
  }
}
```

`onBeforeUnmount` 里 revoke。样式加：

```css
.log-asset { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.log-asset-sum { font-size: 12px; color: #909399; }
.log-asset-changed { font-size: 12px; color: #e6a23c; }
```

- [ ] **步骤 3：跑测试**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_mock_asset_response.py -q
cd ../frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：两者都通过

- [ ] **步骤 4：Commit**

```bash
git add frontend/src/components/workbench/TryRunner.vue \
        frontend/src/components/workbench/LogDetailDrawer.vue \
        backend/tests/test_mock_asset_response.py
git commit -m "feat(assets): 试一试走 blob 通道 + 日志直达预览

二进制走 resp.text() 会变乱码，故按 content-type 分流。302 资源不试图渲染：
fetch 跟随跳转会撞外部 CORS，blob 读不回来，改为显示链接（与「不代抓」语义一致）。
日志预览比对 sha256，与当时不符时明写「图已变更」而不是假装是历史快照。"
```

---

### 任务 12（B6）：手册与部署文档同步（AGENTS.md 硬性）

**文件：**
- 修改：`docs/user-manual.md`（§7.9 数据银行旁新增资源库章节 + 响应模板格式）
- 修改：`DEPLOY.md`（§11 四项）
- 修改：`frontend/README.md`（组件清单）

- [ ] **步骤 1：写手册**

在 `docs/user-manual.md` 的数据银行章节之后新增一节 `### 7.11 资源库（assets）`，写明：

- 入口：侧栏「当前项目 → 资源库」（与「全局变量」并列）
- 两种资源：**本地上传**（存字节）与**外部链接**（只存地址）
- **外部链接不会被平台抓取**：响应时直接 302 跳转，外部站点挂了这里也失效
- 单文件上限默认 10MB（管理员可在「系统设置 → 资源限制」调，硬顶 11MB）
- 项目配额默认 200MB（按原始字节计，实际入库约 ×1.33）；**调小配额不会自动删已有资源，也不阻断已有资源返回**，只拦新上传
- **删除保护**：资源被响应引用时删不掉，会逐个列出「接口路径 · 响应名」
- 不接受 html / svg / xml 这类浏览器会执行脚本的类型
- 展示方式：内联（浏览器直接渲染）/ 下载（`Content-Disposition: attachment`，安全默认）
- 引用方式：响应模板格式选「资源」→ 点图片按钮选素材 → 模板里写入 `asset:<资源ID>`
- 动态出图（≤64KB）走格式「图片」，直接贴 base64 或 data URI
- **v1 不支持 `asset:${…}` 插值**（只认静态数字），因为插值引用无法静态判定，删除保护会失准

同时在响应模板格式那一节补「图片」「资源」两个格式的说明。

- [ ] **步骤 2：跑手册一致性测试**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest tests/test_manual_consistency.py tests/test_manual_deslop.py -q
```
预期：PASS。**失败就改手册措辞，不要改测试**（测试是门禁）

- [ ] **步骤 3：写部署项**

在 `DEPLOY.md` 追加一节，四项逐条写（规格 §11）：

```markdown
### 资源库（图片/文件响应）部署项

| 项 | 要求 | 不配的后果 |
|---|---|---|
| MySQL `max_allowed_packet` | ≥ **16M** | 默认 4MB 时，约 13.3MB 的 base64 INSERT 直接失败（`MySQL server has gone away`） |
| nginx `client_max_body_size` | **12m** | 默认 1m 时上传请求到不了 FastAPI，浏览器只看到 413 |
| Python 依赖 | `python-multipart` | FastAPI 收 multipart 必需，已在 `pyproject.toml` |
| 备份体积 | 资源以 base64 入库，备份约 = 原件 ×1.33 | 容量规划 |

单文件硬顶 11MB 而非 12MB：内容以 base64 存 `MEDIUMTEXT`（16,777,215 字节），
12MB 文件编码后是 16,777,216 字节，**恰好超限 1 字节**。
```

- [ ] **步骤 4：更新 frontend/README.md 组件清单**

在 `components/workbench/` 那段加：

```
                   AssetPicker（响应模板的资源选择器）
                   ImagePreviewCard（图片/资源响应预览卡）
```

在 views 那行加 `AssetLibraryView`。

- [ ] **步骤 5：Commit**

```bash
git add docs/user-manual.md DEPLOY.md frontend/README.md
git commit -m "docs(assets): 资源库手册章节与四项部署项

部署项（DEPLOY.md 此前一字未提）：max_allowed_packet ≥16M、
nginx client_max_body_size 12m、python-multipart、备份体积 ×1.33。
单文件硬顶 11MB 的算术写进手册，避免以后有人\"改成 12 更整齐\"。"
```

---

### 任务 13（B7）：端到端验收（DoD 第三关）

**文件：** 无代码改动；只在发现缺陷时回到对应任务修

- [ ] **步骤 1：起环境并确认端口唯一**

```bash
docker start mockapi-mysql
lsof -nP -iTCP -sTCP:LISTEN | grep 517
```
预期：MySQL 13306 在听；**5173 只有一个 vite**（AGENTS.md 铁律：禁止在 worktree 起 dev server、禁止换端口）

- [ ] **步骤 2：后端全量回归（MySQL 测试库）**

```bash
cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test_assets .venv/bin/pytest -q
```
预期：全绿。**任何存量 example 响应逐字变化都是阻塞级回归**

- [ ] **步骤 3：前端类型与构建**

```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit && ./node_modules/.bin/vite build
```
预期：两者成功。构建后 `rm -rf dist`

- [ ] **步骤 4：浏览器逐点验收（5173）**

按顺序验证，每步记录实际输出：

| # | 动作 | 期望 |
|---|---|---|
| 1 | 侧栏出现「资源库」，进去看到空列表与配额条「已用 0B / 上限 200MB」 | ✅ |
| 2 | 拖一张 PNG 进去 | 列表出现该行，缩略图显示（`<img>` + CSS 缩放），MIME 为 `image/png`，尺寸列有值 |
| 3 | 上传一个改名成 `.png` 的 `.html` | 400，文案「出于安全考虑不支持存放 text/html…」 |
| 4 | 拖 11 个文件 | 400，文案含「一次最多上传 10 个文件，本次 11 个」 |
| 5 | 新建「外部链接」资源填 `file:///etc/passwd` | 400 |
| 6 | 填 `https://cdn.example.com/a.png` | 创建成功，类型标「外部链接」 |
| 7 | 响应模板格式切到「资源」，点图片按钮选第 2 项 | body 变成 `asset:2` |
| 8 | 点「预览」 | 显示 `cdn.example.com` 链接（不是渲染图，因为不代抓） |
| 9 | 删掉第 2 项资源 | 400，文案逐个点名「/test · 默认响应」 |
| 10 | 把 body 改成别的值再保存，删第 2 项 | 204，列表少一行 |
| 11 | 格式切「图片」，贴 data URI 的 PNG，保存 | 「操作已保存」；点预览显示图 |
| 12 | **把 JPEG 字节声明成 `data:image/png` 存进去** | 预览显示图（证明 CT 以嗅探为准 + nosniff 下能显示）—— **这一步是整份设计的关键验证** |
| 13 | 贴一个 70KB 的 base64 保存 | 400，文案「内联图片上限 64KB，请改用资源库引用」 |
| 14 | 打开「试一试」发一次 | 图片作为图显示，不是乱码 |
| 15 | 打开调用日志 → 最新一条 | 响应体是 `image/png · NNNB · sha256:xxxxxxxx`，**不是** base64 巨串 |
| 16 | 日志里点「查看图片」 | 显示图；body 已改过则显示「图已变更」 |
| 17 | 系统设置 → 资源限制，把配额改成 1 | 资源库页出现红色超限提示；已有资源预览**照常**；新上传被拦 |
| 18 | 把配额改回 200 | 提示消失 |

- [ ] **步骤 5：写测试报告**

在 `docs/superpowers/reports/2026-09-30-asset-library-test-report.md` 落一份报告，含：命令、退出码、PASS/FAIL 证据、缺陷分级（阻塞/严重/一般）。

- [ ] **步骤 6：Commit**

```bash
git add docs/superpowers/reports/2026-09-30-asset-library-test-report.md
git commit -m "test(assets): 资源库端到端验收报告（5173 端口逐点 18 步）"
```

---

## 计划自检

**1. 规格覆盖度** —— 逐节对照 `docs/superpowers/specs/2026-09-30-asset-library-design.md`：

| 规格节 | 落在哪 |
|---|---|
| §3.1 `mockplat_assets` 表 + 宽高/缩略图/配额口径 | A2、A4 |
| §3.2 `asset_refs` 派生列 | A2（列）、B1（同步与保护） |
| §4 系统设置三项 + 11MB 硬顶 + 调小配额的行为 | A3、A4 |
| §5 上传校验 6 条纵深防御 | A4（纯校验）、A5（路由串联） |
| §6 引用与运行时、CT 反转、CT 嗅探、64KB 双重校验、302 Location 原样 | B2、B3 |
| §7 接口 6 个 | A5（5 个）、B4（预览端点） |
| §8 前端（菜单/格式 tab/折叠/预览卡/选择器/试一试/日志） | A6、B4、B5 |
| §9 错误文案 13 条 | 分散在 A3/A4/A5/B1/B2/B3 的测试断言里，逐条对齐 |
| §10.1 后端 14 条用例 | A1/A2/A3/A4/A5/B1/B2/B3 各自覆盖 |
| §10.2 前端 | B4 步骤 7、B5 步骤 3、B7 步骤 3 |
| §10.3 质疑者审计清单 | B7 步骤 2/3/4 + 各任务 commit 前的自查 |
| §11 部署项 4 条 | B6 步骤 3 |
| §12 两段拆分 | 本计划的 A 段 / B 段 |

**2. 占位符扫描** —— 无「待定 / TODO / 后续实现」；每个代码步骤都带可运行的代码块。唯一两处「先读 X 再定」是**刻意的**（`client.ts` 的 CSRF 约定、`conftest.py` 已有 fixture 名），并写明了判断依据与不可假设的原因。

**3. 类型一致性** —— 跨任务核对：
- `sniff_mime` / `image_size` / `sniff_image_mime` 在 A1 定义，A4 / B2 复用，签名一致
- `encode_asset` / `decode_asset` / `check_single_file_limit` / `check_batch_size` / `check_quota` / `project_quota_bytes` / `sanitize_filename` / `sanitize_asset_name` 在 A4 定义，A5 复用
- `extract_asset_refs` / `parse_asset_ref` / `referencing_examples` 在 B1 定义，B2 的 `parse_redirect_body` 复用 `parse_asset_ref`，B3 / B4 复用 `referencing_examples` 与解析器
- `INLINE_MAX_BYTES` 在 B2 定义，B2 测试与 schema 校验共用
- `ImageResponse` / `RedirectResponse` 字段（`mime`/`data`/`width`/`height`/`declared_mime`、`asset_id`）在 B2 定义，B3 / B4 按同名字段消费
- 前端 `Asset` / `AssetList` / `rawUrl` / `formatBytes` 在 A6 定义，B4 的 `AssetPicker` 复用

**已修的两个自身缺陷**：
1. A5 的 `delete_asset` 原本 import 了 B1 才定义的 `referencing_examples`（前向引用）→ 改为 A5 只真删，B1 接上保护
2. A5 的 `assets.py` 用了 `Path(...).stem` 却没 import → 已在 import 段补 `from pathlib import Path`

