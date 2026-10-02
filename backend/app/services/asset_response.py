"""图片/资源响应的解析（规格 §6）。**运行时与预览端点共用这一份** ——
两处各写一遍解析是规格明令禁止的。

三条口径：

1. **CT 一律以 magic number 嗅探为准**：`data:` URI 声明的 mime 只做交叉
   校验。因为 `X-Content-Type-Options: nosniff` 会禁止浏览器纠正 CT，
   声明与字节不符时浏览器直接不渲染（而不是"猜出来能显示"）。这同时消灭了
   「裸 base64 默认 image/png」这个会静默坏图的错误策略 —— JPEG 被当成 png
   派发时，浏览器在 nosniff 下**什么都不显示**，用户看到的是坏图而不是错图。
2. **64KB 双重校验**：保存时（`check_inline_text_len`，按 body 文本长度）与
   运行时（`parse_image_body`，按**解码后**的字节数）各查一次。
   两处的**口径等价但输入不同** —— 保存时看到的是**库里那一行**，运行时看到的是
   **渲染后**的文本，而 `${…}` 插值可能把它撑大。只查保存时会漏掉膨胀那一份；
   只查运行时则用户要等到线上才发现模板根本存不进去。
3. **资源引用只认静态数字**（规格 §2-D12）。`parse_redirect_body` 直接复用
   `asset_refs.parse_asset_ref`，所以「严格整串解析」与 `asset_refs` 派生列
   的提取**是同一套正则口径**，不会分叉。

## ⚠️ 上限是**排他**的：65536 是**首个被拒**的字节数，不是最后一个被接受的

规格 §10.1-11 写死「内联 65535B 成功 / 65536B 400（保存时与运行时各测一次）」。
所以判据是 `len(raw) >= INLINE_MAX_BYTES`，**不是** `>` —— 写成 `>` 会让
恰好 64KB 的载荷通过，那道闸门就差一个字节。计划原文的写法正是 `>`，
而计划自带的用例（`-64B` 与 `+8B`）**夹不住**这一个字节，只有边界用例能杀掉它。
`TestInlineLimitBoundary` 就是为这件事存在的。

## 为什么保存时按文本长度、运行时按字节数（不是同一个阈值各用一次）

保存时**故意不解码**：解码要 CPU 与内存，用户贴一张巨图不该先把整串展开。
但「明显超限」要在解码前就拒，所以这里存在**两个**阈值，不是同一个：

| 阈值 | 定义 | 谁用 | 形态 |
|---|---|---|---|
| `INLINE_MAX_BYTES` | 65536 | 运行时 `parse_image_body` | **排他**，解码后字节 |
| `INLINE_MAX_TEXT_CHARS` | 由上面**算出** | 保存时 `check_inline_text_len` | 包含，最长可接受文本（**剥空白后**的载荷）|
| `INLINE_MAX_BODY_CHARS` | 上一条 ×2 | **两道闸门都用** | 包含，**原始整串**硬顶 |

`INLINE_MAX_TEXT_CHARS` 与字节上限是**精确等价**的（最大合法载荷的 base64
文本长度），不是「约 1.34 倍」那种粗估 —— `TestInlineLimitBoundary` 用
「能否解码 + 解码后字节下界」两个可观测事实把它锁住，只锁「两者相差某个因子」
的写法是恒真的、变异不红。

所以两道闸门**在同一份输入上会同时命中**（这是等价性的推论，不是巧合），
它们各自被杀掉的是不同的错：把字节判据写成 `>`，只有字节侧用例红；
把文本阈值写成魔数或忘了剥 `data:` 前缀 / 折行，只有文本侧用例红。

## ⚠️ 载荷长度闸门自己有个绕过口，所以另有一条**整串绝对上限**

`INLINE_MAX_TEXT_CHARS` 量的是**剥掉空白后**的载荷，于是
`' '*15_000_000 + <41 字节图>` 的载荷只有 56 字符 —— 两道闸门同时放行，
15MB 原样入库，再被 `example_versions` 复制 50 份 = 750MB。
这恰好打穿该闸门自述的目的（「防的是把巨串复制 50 份撑爆版本表」），
是「判据比它要防的东西更窄」的典型形态。`INLINE_MAX_BODY_CHARS` 就是补这个口的，
它量**原始整串**（含 `data:` 前缀与所有空白），两道闸门都用同一个常量。

⚠️ 「查整串」有个坑：**必须在剥首尾空白之前查**。我第一版在运行时写成
「先 strip 再查 `len(text)`」，实测前导 15MB 空白在保存时被拒、**运行时放行**
 —— 那道闸门在运行时形同虚设，而它自己那行注释恰好预言了这件事。
两处现在查的是同一个表达式（`len(body or "")`），口径一致是被测试守着的不变量：
`TestWhitespacePaddingBypass.test_both_gates_agree_exactly_at_every_boundary`，
且它**覆盖两个上限各自的 ±1** —— 只测「远超上限」的形态时两道闸门必然同时拒，
那个 agreement 是恒真的（复审实测：把运行时上限收紧 1 字符，旧版 104 条全绿）。

⚠️ 这道闸门**只管 `image` 格式**。`json`/`xml`/`html`/`text` 的大 body 是
**既有行为**（全仓对 `response_body` 无长度上限，`test_create_non_image_format_allows_large_body`
把那个既有行为钉着），不在本任务范围内 —— 但「image 有闸门、json 没有」不自洽这件事
应当被看见，所以写在这里而不是留给后人自己发现。

⚠️ 运行时**故意没有**「解码前的文本预闸门」。加上它必然在字节闸门之前命中，
于是字节闸门变成一条永远到不了的死代码 —— 那正是本项目反复出现的
「断言看起来在守某条不变量、实际什么都没验」的形态。`response_body` 是
MEDIUMTEXT（≤16MB），解码成本有界且毫秒级，不值得用一条无人看守的代码去省。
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
#
# ⚠️ 这是**排他**上界：`len(raw) >= INLINE_MAX_BYTES` 即拒（见模块 docstring）。
INLINE_MAX_BYTES = 64 * 1024

# 最大合法载荷的 base64 **文本**长度，由字节上限算出，不另写魔数：
# base64 文本长度恒为 4 的倍数，n 字节 → 4*ceil(n/3) 字符。
INLINE_MAX_TEXT_CHARS = 4 * ((INLINE_MAX_BYTES - 1 + 2) // 3)

# ⚠️ **绝对上限**：整串（含 `data:` 前缀与所有空白）的硬顶。
#
# 为什么需要这一条：`INLINE_MAX_TEXT_CHARS` 量的是**剥掉空白后的载荷**，
# 而剥空白这个动作本身就成了绕过口 —— `' '*15_000_000 + <41 字节图>` 的载荷
# 只有 56 字符，两道闸门**同时放行**，15MB 原样入库，再被 example_versions
# 复制 50 份 = 750MB。那恰好打穿这道闸门自述的目的（`:63-64`「防的是把巨串
# 复制 50 份撑爆版本表」），是「判据比它要防的东西更窄」的典型形态。
#
# 定这个数的依据（**不是**拍脑袋的「给点余量」）：
#   合法形态的最大整串 = 22 字符 `data:image/png;base64,` 前缀
#                      + 87380 载荷 + 76 列折行的 1149 个换行符 = 88551
# 取 2 * INLINE_MAX_TEXT_CHARS = 174760 绰绰有余（近 2 倍余量），
# 所以**不会误拒任何合法图片**；同时 15MB 空白填充被堵死。
#
# ⚠️ 它是**两道闸门共用**的常量：`check_inline_text_len` 与 `parse_image_body`
# 各自独立检查。共用常量不是为了省事，是因为「两道闸门口径一致」本身就是
# 一条要守的不变量 —— 两边各写一个数就会分叉（那正是 asset_refs docstring
# 反对的「同一规则散落多处」形态）。
INLINE_MAX_BODY_CHARS = 2 * INLINE_MAX_TEXT_CHARS

# 规格 §9 逐字文案。三个常量都在这里，测试直接 import —— 文案散在函数体里
# 时，测试只能复制一份字符串，改文案就会静默漂移。
EMPTY_BODY_MSG = "图片格式下模板不能为空"
INVALID_BASE64_MSG = "模板不是合法的 base64 图片数据"
INLINE_TOO_LARGE_MSG = f"内联图片上限 {INLINE_MAX_BYTES // 1024}KB，请改用资源库引用"

# RFC 2397 的 data URI。参数段止于第一个逗号（base64 字母表里没有逗号，
# 所以第一个逗号必然是分隔符），载荷取其余全部。
#
# 用 \A...\Z 而不是 ^...$：配合 re.DOTALL 时 `$` 只匹配串尾**或**其前的换行，
# 「必须整串就是一个 data URI」这件事会依赖 `$` 的换行语义。asset_refs 的
# 严格解析用的是同一个选择。
#
# ⚠️ 但要如实说：调用方在本文件里**先 `.strip()` 再交给它**，所以 `\A...\Z`
# 与 `^...$` 在当前代码里**行为等价**（变异 M17 实测 ESCAPED）。留 \A...\Z
# 是为了与 asset_refs 保持同一口径、并让「整串」这件事不依赖 `$` 的语义，
# **不是**因为有测试在守它 —— 若哪天去掉上游的 `.strip()`，这个选择立刻变承重。
_DATA_URI_RE = re.compile(
    r"\Adata:(?P<params>[^,]*),(?P<payload>.*)\Z",
    re.DOTALL | re.IGNORECASE,
)

# `;base64` 必须是参数段的**最后一项**（RFC 2397 的 media-type 参数顺序）。
# 不满足 → 整个输入不是 base64 形态，直接给 base64 文案，
# 而不是让它掉进嗅探白名单再以「暂不支持 application/octet-stream」被拒
# —— 那条路径同样抛 ValueError，只断 raises 的测试抓不住这个分支。
_BASE64_PARAM_RE = re.compile(r";base64\Z", re.IGNORECASE)

# 只剥 ASCII 空白。base64 字母表不含任何空白，所以剥掉不改变可解码性；
# 用 `str.split()`（无参）会把 NBSP 之类的 Unicode 空白也吃掉，那超出需要 ——
# 非字母表字符是「上游把文本误当 base64」的痕迹，该拒不该猜。
#
# `_ASCII_WS` 与 `_WS_RE` **必须是同一个字符集**（`_strip_body` 与 `_compact`
# 都要用它）：两处口径一旦分叉，就会出现「首尾按 Unicode 口径剥、中间按
# ASCII 口径剥」的夹缝，NBSP 垫在首尾就能绕过长度闸门（实测复现过）。
_ASCII_WS = " \t\r\n\v\f"
_WS_RE = re.compile(f"[{_ASCII_WS}]")


@dataclass(frozen=True)
class ImageResponse:
    """已解码的位图。mime 是**嗅探出的真实类型**，不是声明的。

    `width`/`height` 为 `None` 是**正常形态**，不是错误：webp/ico 本项目不解析
    尺寸（不引图像库），截断文件与超出 65535 的脏宽高也返回 None
    （见 asset_sniff._dims）。下游不得假设宽高必有值。
    """

    mime: str
    data: bytes
    width: int | None
    height: int | None
    declared_mime: str | None = None


@dataclass(frozen=True)
class RedirectResponse:
    """资源引用。运行时按 kind 决定 302 还是吐字节（任务 9）。"""

    asset_id: int


def _split_data_uri(text: str) -> tuple[str | None, str]:
    """拆出 `(声明的 mime, base64 载荷文本)`；非 base64 形态抛 ValueError。

    **只有运行时的 `parse_image_body` 调它**（那里形态错误该报出来）；
    `check_inline_text_len` 与 `inline_payload_len` 都走 `_payload_of`，
    那条路径不校验形态 —— 见那两个函数的 docstring。
    """
    m = _DATA_URI_RE.match(text)
    if not m:
        return None, text
    params = m.group("params")
    if not _BASE64_PARAM_RE.search(params):
        # RFC 2397 的非 base64 形态（`data:image/png,AAAA`）。它不是我们要的
        # 形态，也不该被当成裸 base64 去解码。
        raise ValueError(INVALID_BASE64_MSG)
    declared = params.split(";", 1)[0].strip().lower() or None
    return declared, m.group("payload")


def _compact(payload: str) -> str:
    """去掉载荷里的 ASCII 空白，得到可解码的规范 base64。

    MIME 换行的 base64 是**合法**输入且是规格 §6 的典型来源（前置步骤从上游
    捕获的值常常带折行）。`validate=True` 单独用会拒掉折行，所以先剥空白
    再解码 —— 剥空白不改变任何字节的解码结果（空白不在字母表里）。
    """
    return _WS_RE.sub("", payload)


def _payload_of(text: str) -> str:
    """取出 base64 载荷文本（剥掉 `data:` 前缀），不做形态校验。

    不是 data URI 时返回 `text` 本身，由调用方按裸 base64 处理 ——
    裸 base64 也走嗅探，不猜「默认 png」（见模块 docstring 第 1 条）。
    """
    m = _DATA_URI_RE.match(text)
    return m.group("payload") if m else text


def _strip_body(body: str | None) -> str:
    """去掉 body 首尾的**空白**，口径与 `_compact` 一致（只认 ASCII）。

    ⚠️ **不能用 `str.strip()`**：它按 Unicode 空白定义，会连 NBSP(U+00A0)、
    全角空格一起吃掉，而 `_compact` 只剥 ASCII 空白（见它的 docstring ——
    非字母表字符该留给 `validate=True` 去拒，不该静默吞掉）。
    两处口径不一致的后果是实测出来的：payload 后面跟一个 NBSP 时，
    `strip()` 把它吃掉 → 载荷长度回到阈值内 → **两道闸门同时放行**，
    而运行时那道又会在解码时因非 ASCII 拒掉 —— 同一个输入两处结论不一致。
    """
    return (body or "").strip(_ASCII_WS)


def inline_payload_len(body: str | None) -> int:
    """内联 body 的**载荷文本长度**（剥掉 `data:` 前缀与 ASCII 空白后）。

    **纯查询，绝不抛异常**，也不做任何形态校验 —— 它只回答「有多长」。
    给「只想显示个长度」的调用方用（任务 10 的 base64 折叠摘要条）。

    刻意与 `check_inline_text_len` 分开：后者是**闸门**（会抛），若让编辑器
    调闸门来取长度，一个还没写完的半截 body（`data:image/png,AAAA` 这类形态错误）
    就会在渲染折叠条时抛异常，UI 侧莫名其妙地崩在「显示长度」上。
    **闸门是闸门，查询是查询。**

    注意它不设上限：上限在两道闸门里（`INLINE_MAX_BODY_CHARS`），
    这里如实返回真实长度，调用方自己决定怎么显示。
    """
    return len(_compact(_payload_of(_strip_body(body))))


def check_inline_text_len(body: str | None) -> None:
    """保存时闸门：内联 body **超限**时抛 ValueError，且**只**因超限抛。

    与运行时 `parse_image_body` 的字节闸门口径等价（见模块 docstring 的阈值表），
    但**故意不解码**：保存时要的是「立刻给用户一句能懂的话」，不是精确判定。

    `data:` 前缀与折行空白都**不计入**载荷长度 —— 计入的话，一张恰好
    65535 字节的合法图片（文本 87380 字符 + 22 字符前缀）会被误拒，
    那是「判据比它要防的东西更窄」的反向形态：误拒合法输入。

    ⚠️ **本函数只查长度，不查形态**（上一版内部调 `_split_data_uri`，于是
    `data:image/png,AAAA` 在保存时也被拒 —— docstring 说的是查长度、代码做的是
    又查长度又查形态，两边不一致）。形态错误留给运行时的 `parse_image_body` 报，
    那才是「解析失败」的正确出口；保存时的职责是**挡住撑爆版本表的大 body**。

    ⚠️ **它只管 `image` 格式的模板**。`json`/`xml`/`html`/`text` 的大 body
    是**既有行为**（全仓对 `response_body` 无长度上限），不在本闸门范围内 ——
    `test_create_non_image_format_allows_large_body` 把那个既有行为钉着。
    """
    raw = body or ""
    # 整串绝对上限先查：必须在 `.strip()` **之前**，否则前后空白填充
    # 在这里就被剥掉了（见 INLINE_MAX_BODY_CHARS 的注释）。
    if len(raw) > INLINE_MAX_BODY_CHARS:
        raise ValueError(INLINE_TOO_LARGE_MSG)
    if inline_payload_len(raw) > INLINE_MAX_TEXT_CHARS:
        raise ValueError(INLINE_TOO_LARGE_MSG)


def parse_image_body(body: str | None) -> ImageResponse:
    """解析 image 格式的 body → 已解码位图。

    接受 `data:image/png;base64,…` 与裸 base64 两种形态。两者的 CT 都以
    magic number 嗅探为准；声明的 mime 只回传给调用方做交叉校验
    （不一致**只记 warning**，不阻断也不改结果）。

    失败一律抛 `ValueError` —— 调用方（运行时、预览端点）据此转 400/500，
    不要新造异常类。
    """
    # ⚠️ 整串绝对上限**必须在 `.strip()` 之前**查，而且查的是**原始 body**。
    # 我第一版写成「先 strip 再查 len(text)」，实测 `' '*15_000_000 + <41 字节图>`
    # 在保存时被拒、**运行时却放行** —— 前后空白被 strip 剥掉了，那道闸门
    # 在运行时形同虚设。这正是我自己写在那条注释里的预测，写的时候没照着验。
    # 两道闸门现在查的是同一个表达式（`len(body or "")`），口径一致是被测试
    # 守着的不变量：`TestWhitespacePaddingBypass.test_both_gates_agree_exactly_at_every_boundary` 逐条比对。
    if len(body or "") > INLINE_MAX_BODY_CHARS:
        raise ValueError(INLINE_TOO_LARGE_MSG)

    # 空 body **不在这里**拦，落到下面解码后的 `if not raw` 抛同一条文案。
    # 曾经这里还有一道 `if not text`，补 I-3 的绝对上限时被 `_strip_body`
    # 重构连带删掉了 —— 行为等价（文案相同，asset_sniff 也拒空字节），
    # 但注释还留着描述它，于是变成「注释描述一段不存在的代码」。
    # 留着 `if not raw` 单点即可；若再加回早退，**别忘了同步这段注释**。
    text = _strip_body(body)
    declared, payload = _split_data_uri(text)

    try:
        raw = base64.b64decode(_compact(payload), validate=True)
    except (binascii.Error, ValueError) as e:
        # ⚠️ 元组里的 **`ValueError` 是承重的，不是冗余**：非 ASCII 载荷
        # （`base64.b64decode("中文…", validate=True)`）抛的是**英文**
        # `ValueError: string argument should contain only ASCII characters`，
        # 它**不是** `binascii.Error` 的子类，只写 `except binascii.Error`
        # 那个英文串就会直达用户，违反规格 §9「不出现英文异常类名」。
        # 判据比它要防的更宽：两条分支各自的用例见 TestBase64Tolerance。
        raise ValueError(INVALID_BASE64_MSG) from e
    if not raw:
        raise ValueError(EMPTY_BODY_MSG)

    # ⚠️ 排他上界：`>=` 而不是 `>`（理由见模块 docstring「上限是排他的」）。
    if len(raw) >= INLINE_MAX_BYTES:
        raise ValueError(INLINE_TOO_LARGE_MSG)

    mime = sniff_image_mime(raw)  # 脚本类与非位图在这里被拒（抛 ValueError）
    size = image_size(raw)
    return ImageResponse(
        mime=mime,
        data=raw,
        width=size[0] if size else None,
        height=size[1] if size else None,
        declared_mime=declared,
    )


def parse_redirect_body(body: str | None) -> RedirectResponse:
    """解析 asset 格式的 body → 资源 id。

    必须**整串**就是一个 `asset:<数字>`；`asset:12 后面还有字`、`asset:0`、
    插值引用一律拒（v1 只认静态数字，规格 §2-D12）。

    复用 `asset_refs.parse_asset_ref` 而不是自己写一遍解析 —— `asset_refs`
    派生列（`asset_refs`）与删除保护用的是同一套口径，两处各写一遍必然分叉。
    文案同样取自 `asset_refs.ASSET_REF_ERROR_MSG`（规格 §9 逐字）。

    注：删除保护本身是「一致性由写路径维护」，**不是无条件硬保证**（有绕过
    ORM 的写库、存量脏数据、用户直接改库三类例外，见 asset_refs 模块 docstring）。
    """
    return RedirectResponse(asset_id=parse_asset_ref(body))