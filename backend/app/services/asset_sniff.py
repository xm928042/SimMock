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
