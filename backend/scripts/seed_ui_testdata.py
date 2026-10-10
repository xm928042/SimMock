#!/usr/bin/env python
"""UI 测试数据种子脚本：给「资源库」与「全局变量」两页造覆盖性数据。

## 为什么存在

UI 测试（分页、超长值省略、斑马纹、横向滚动、缩略图预览）需要一定的数据量
与形状多样性，手工在页面上点太慢且不可重复。本脚本一键造、一键清、可反复跑。

## 用法

    # 造数（默认项目 6 与 81）
    backend/.venv/bin/python backend/scripts/seed_ui_testdata.py

    # 只造某个项目（可重复传参）
    backend/.venv/bin/python backend/scripts/seed_ui_testdata.py --project 6

    # 只删不建（清掉本次造的所有数据）
    backend/.venv/bin/python backend/scripts/seed_ui_testdata.py --clean

    # 清某个项目
    backend/.venv/bin/python backend/scripts/seed_ui_testdata.py --clean --project 81

## 幂等口径

所有数据的名字都带 `__uitest__` 前缀。每次造数前先按该前缀删掉上一次的
全部数据再重建，因此重复执行不会翻倍。删除用的是**前缀精确匹配**而不是
LIKE 搜索 —— `_` 是 LIKE 通配符，`keyword=__uitest__` 会把 `XXuitestYY`
这类名字一起匹配上，前缀匹配才精确。

## 数据形状（每项目）

- 资源 11 条：PNG/JPEG/GIF 三种格式 × 1×1 小图 / 640×480 / 800×500 /
  1400×891 大图，另加 2 条外链型（`POST /assets/url`，只存地址不代抓）。
- 变量 14 条：值长四档（短 <10 / 中 50 / 长 300 / 超长 850+），另覆盖
  中文与特殊字符、JSON 形态、空串、NULL、多行、URL 形态。

## 图片为什么是手写编码器

backend venv 没装 Pillow。PNG/GIF/JPEG 的头结构都是固定的，手写最小合法
编码器即可得到浏览器能真实渲染的二进制图，且现场生成、零外部依赖：

- PNG：签名 + IHDR + zlib 压缩的扫描行（CRC 齐全）。
- GIF：GIF89a + 256 级灰阶调色板 + 「clear code + 纯字面量」LZW 码流。
- JPEG：baseline 灰度，每 8×8 块只发 DC 差分 + EOB，Huffman 表用
  Annex K 标准表。⚠️ 编码前必须做 level shift（像素 -128、解码后 +128），
  漏了它整图会发白——第一版就踩了这个坑，sips 实测输出 2q+128 才发现。

## 运行环境

必须能 import `app.main`（脚本会自动把自己所在的 backend/ 目录加入
sys.path 并切过去，让 `app/config.py` 的 `env_file=".env"` 找得到配置）。
用 `backend/.venv/bin/python` 跑，不要用系统 python。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# ---- 环境自举：必须在 import app 之前 ----
# app/config.py 用 env_file=".env" 读配置（相对 cwd），app 包在 backend/ 下。
# 脚本位于 backend/scripts/，所以上两级就是 backend/。切过去之后从任何
# 目录启动都能跑。
_BACKEND_DIR = Path(__file__).resolve().parent.parent
os.chdir(_BACKEND_DIR)
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.main import app  # noqa: E402
from app.security import create_access_token  # noqa: E402

PREFIX = "__uitest__"
DEFAULT_PROJECTS = (6, 81)
API = "/api/v1"


class SeedError(RuntimeError):
    """造数/清理过程中的任何失败都归到这个异常，main 统一转非零退出码。"""


# ---------------------------------------------------------------------------
# 图片编码器（PIL 不可用时的现场生成）
# ---------------------------------------------------------------------------


def _png_bytes(width: int, height: int, tint: tuple[int, int, int]) -> bytes:
    """合法 PNG：8bit RGB、zlib IDAT、CRC 齐全。16px 一条的粗渐变，
    既不是纯色块（缩略图有层次），又足够可压缩（1400x891 也只有几 KB）。"""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    scan = bytearray()
    for y in range(height):
        scan.append(0)  # filter type 0（None）
        for x in range(width):
            band = (x // 16 + y // 16) % 4
            scan += bytes((
                (tint[0] + band * 24) & 0xFF,
                (tint[1] + band * 16) & 0xFF,
                tint[2],
            ))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(scan), 9))
            + chunk(b"IEND", b""))


def _gif_bytes(width: int, height: int) -> bytes:
    """合法 GIF89a：256 级灰阶调色板 + 单图。

    LZW 用「clear code + 纯字面量」流派：每 200 个像素索引补一个 clear
    code，码宽恒为 9bit，不需要真的建字典。这是最小合法 GIF 的通行写法。
    """
    palette = [(i, 255 - i, (i * 3) & 0xFF) for i in range(256)]
    pixels = ((x * 5 + y * 7) & 0xFF for y in range(height) for x in range(width))

    clear_code, eoi_code = 256, 257
    acc = 0
    nbits = 0
    stream = bytearray()

    def emit(code: int) -> None:
        nonlocal acc, nbits
        acc |= code << nbits
        nbits += 9
        while nbits >= 8:
            stream.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8

    emit(clear_code)
    run = 0
    for idx in pixels:
        if run == 200:
            emit(clear_code)
            run = 0
        emit(idx)
        run += 1
    emit(clear_code)
    emit(eoi_code)
    if nbits:
        stream.append(acc & 0xFF)

    body = bytearray([8])  # LZW min code size
    for i in range(0, len(stream), 255):
        block = stream[i:i + 255]
        body.append(len(block))
        body += block
    body.append(0)  # 数据子块结束符

    out = bytearray(b"GIF89a")
    out += struct.pack("<HHBBB", width, height, 0xF7, 0, 0)  # GCT=256 色
    for r, g, b in palette:
        out += bytes((r, g, b))
    out += b"\x2C" + struct.pack("<HHHHB", 0, 0, width, height, 0)
    out += body
    out += b"\x3B"
    return bytes(out)


# Annex K 标准 Huffman 表（baseline 亮度分量，DC/AC 各一份）
_JPEG_DC_COUNTS = (0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0)
_JPEG_DC_VALUES = tuple(range(12))
_JPEG_AC_COUNTS = (0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D)
_JPEG_AC_VALUES = (
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12,
    0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xA1, 0x08,
    0x23, 0x42, 0xB1, 0xC1, 0x15, 0x52, 0xD1, 0xF0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0A, 0x16,
    0x17, 0x18, 0x19, 0x1A, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2A, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39,
    0x3A, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4A, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59,
    0x5A, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6A, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79,
    0x7A, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8A, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98,
    0x99, 0x9A, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7,
    0xA8, 0xA9, 0xAA, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6,
    0xB7, 0xB8, 0xB9, 0xBA, 0xC2, 0xC3, 0xC4, 0xC5,
    0xC6, 0xC7, 0xC8, 0xC9, 0xCA, 0xD2, 0xD3, 0xD4,
    0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA, 0xE1, 0xE2,
    0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0xEA,
    0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8,
    0xF9, 0xFA,
)
assert sum(_JPEG_DC_COUNTS) == len(_JPEG_DC_VALUES)
assert sum(_JPEG_AC_COUNTS) == len(_JPEG_AC_VALUES) == 162


def _huff_codes(counts: tuple[int, ...], values: tuple[int, ...]) -> dict[int, tuple[int, int]]:
    """按 JPEG 规范的码长分配方式生成 {符号: (码字, 码长)}。"""
    codes: dict[int, tuple[int, int]] = {}
    code = 0
    k = 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            codes[values[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


class _BitWriter:
    """JPEG 熵编码：MSB-first 攒位，收尾按 1 填充到字节边界。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, code: int, length: int) -> None:
        self.acc = (self.acc << length) | code
        self.n += length
        while self.n >= 8:
            self.n -= 8
            self.buf.append((self.acc >> self.n) & 0xFF)
        self.acc &= (1 << self.n) - 1

    def flush(self) -> bytes:
        if self.n:
            self.buf.append(((self.acc << (8 - self.n)) | ((1 << (8 - self.n)) - 1)) & 0xFF)
            self.acc = 0
            self.n = 0
        return bytes(self.buf)


def _jpeg_bytes(width: int, height: int, gray: int = 200) -> bytes:
    """合法 baseline JPEG（灰度，全 DC 无 AC）。

    每个 8×8 块只发 DC 差分 + EOB：第一块 DC=q，其余差分 0。量化表全 16，
    整图灰度 = 2q + 128。

    ⚠️ **+128 是 JPEG 规范的 level shift**：编码前像素要减 128、解码后加回
    128。第一版漏了它，sips 实测输出 2q+128（期望 2q），纯色图整体发白。
    所以 q 由目标灰度反推：q = (gray - 128) // 2，q 为负时走负数幅度编码
    （幅值位 = 差分 - 1 的 s 位补码，见 _put_dc）。

    解码器不校验系数是否对应某个真实 DCT，任何 baseline 解码器
    （浏览器/sips）都会把它渲成纯色图。
    """
    dc_codes = _huff_codes(_JPEG_DC_COUNTS, _JPEG_DC_VALUES)
    ac_codes = _huff_codes(_JPEG_AC_COUNTS, _JPEG_AC_VALUES)
    eob_code, eob_len = ac_codes[0x00]

    def put_dc(diff: int) -> None:
        if diff == 0:
            code, length = dc_codes[0]
            bw.put(code, length)
            return
        size = abs(diff).bit_length()
        code, length = dc_codes[size]
        bw.put(code, length)
        if diff > 0:
            bw.put(diff, size)
        else:
            # 负值的幅值位 = (diff - 1) 的低 s 位（规范 Annex F 表）
            bw.put((diff - 1) & ((1 << size) - 1), size)

    bw = _BitWriter()
    q = (gray - 128) // 2
    blocks = ((width + 7) // 8) * ((height + 7) // 8)
    for i in range(blocks):
        put_dc(q if i == 0 else 0)
        bw.put(eob_code, eob_len)
    entropy = bw.flush()

    stuffed = bytearray()
    for byte in entropy:
        stuffed.append(byte)
        if byte == 0xFF:
            stuffed.append(0x00)  # 字节填充，避免与标记混淆

    out = bytearray(b"\xFF\xD8")
    out += b"\xFF\xDB" + struct.pack(">H", 2 + 1 + 64) + bytes([0x00]) + bytes([16] * 64)
    out += (b"\xFF\xC0" + struct.pack(">H", 8 + 3)
            + bytes([8]) + struct.pack(">HH", height, width) + bytes([1, 1, 0x11, 0]))
    out += _dht_segment(0x00, _JPEG_DC_COUNTS, _JPEG_DC_VALUES)
    out += _dht_segment(0x10, _JPEG_AC_COUNTS, _JPEG_AC_VALUES)
    out += (b"\xFF\xDA" + struct.pack(">H", 6 + 2)
            + bytes([1, 1, 0x00, 0, 63, 0]))
    out += stuffed
    out += b"\xFF\xD9"
    return bytes(out)


def _dht_segment(class_id: int, counts: tuple[int, ...], values: tuple[int, ...]) -> bytes:
    """DHT 段：Tc(4bit) | Th(4bit) + 16 个码长计数 + 符号表。"""
    return (b"\xFF\xC4" + struct.pack(">H", 2 + 1 + 16 + len(values))
            + bytes([class_id]) + bytes(counts) + bytes(values))


# ---------------------------------------------------------------------------
# 数据规格
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UploadAsset:
    name: str
    filename: str
    mime: str
    data: bytes
    note: str


@dataclass(frozen=True)
class UrlAsset:
    name: str
    url: str
    note: str


@dataclass(frozen=True)
class Variable:
    name: str
    value: str | None
    # 同时充当 API 的 description 与报告里的形状标签（每条都带描述，
    # 顺带覆盖列表 tooltip 的展示）
    note: str


def _pad(tag: str, total: int) -> str:
    """造一个恰好 total 字符的 ASCII 值（tag 做内容标记）。"""
    return tag + "x" * max(0, total - len(tag))


def upload_assets() -> list[UploadAsset]:
    return [
        UploadAsset(f"{PREFIX}png_1x1", f"{PREFIX}png_1x1.png", "image/png",
                    _png_bytes(1, 1, (70, 130, 200)), "1×1 极小图（测缩略图兜底）"),
        UploadAsset(f"{PREFIX}png_640x480", f"{PREFIX}png_640x480.png", "image/png",
                    _png_bytes(640, 480, (60, 160, 90)), "640×480 中图"),
        UploadAsset(f"{PREFIX}png_800x500", f"{PREFIX}png_800x500.png", "image/png",
                    _png_bytes(800, 500, (220, 140, 50)), "800×500 中图"),
        UploadAsset(f"{PREFIX}png_1400x891", f"{PREFIX}png_1400x891.png", "image/png",
                    _png_bytes(1400, 891, (130, 80, 190)), "1400×891 大图（测横向滚动/预览）"),
        UploadAsset(f"{PREFIX}jpeg_1x1", f"{PREFIX}jpeg_1x1.jpg", "image/jpeg",
                    _jpeg_bytes(1, 1, gray=200), "1×1 极小图"),
        UploadAsset(f"{PREFIX}jpeg_800x500", f"{PREFIX}jpeg_800x500.jpg", "image/jpeg",
                    _jpeg_bytes(800, 500, gray=128), "800×500 中图"),
        UploadAsset(f"{PREFIX}jpeg_1400x891", f"{PREFIX}jpeg_1400x891.jpg", "image/jpeg",
                    _jpeg_bytes(1400, 891, gray=80), "1400×891 大图"),
        UploadAsset(f"{PREFIX}gif_1x1", f"{PREFIX}gif_1x1.gif", "image/gif",
                    _gif_bytes(1, 1), "1×1 极小图"),
        UploadAsset(f"{PREFIX}gif_800x500", f"{PREFIX}gif_800x500.gif", "image/gif",
                    _gif_bytes(800, 500), "800×500 中图"),
    ]


def url_assets() -> list[UrlAsset]:
    return [
        UrlAsset(f"{PREFIX}url_public",
                 "https://example.com/uitest/banner-800x500.png",
                 "公网外链（不代抓，运行时 302）"),
        UrlAsset(f"{PREFIX}url_private",
                 "http://127.0.0.1:9000/uitest/private-image.png",
                 "内网外链（允许存：无 SSRF 面）"),
    ]


def variables() -> list[Variable]:
    json_value = json.dumps(
        {"env": "uitest", "retry": 3, "nested": {"list": [1, 2, 3], "flag": True},
         "note": "值像 JSON，测单元格省略与放大弹窗"},
        ensure_ascii=False,
    )
    xlong_json = json.dumps(
        {"blob": _pad("json_", 900), "tags": ["uitest", "long-value"], "depth": 2},
        ensure_ascii=False,
    )
    return [
        Variable(f"{PREFIX}short", "abc", "短值（<10 字符）"),
        Variable(f"{PREFIX}medium", _pad("medium_value_", 50), "中值（50 字符）"),
        Variable(f"{PREFIX}long", _pad("long_value_", 300), "长值（300 字符）"),
        Variable(f"{PREFIX}xlong", _pad("xlong_value_", 850), "超长值（850 字符，测省略与放大）"),
        Variable(f"{PREFIX}chinese", "你好，世界！欢迎使用 MockPlatform：<>&\"'~！",
                 "中文与特殊字符"),
        Variable(f"{PREFIX}json", json_value, "JSON 形态值"),
        Variable(f"{PREFIX}number_like", "1234567890", "纯数字串（10 字符）"),
        Variable(f"{PREFIX}url_value",
                 "https://example.com/uitest/callback?token=abc123&next=/dashboard",
                 "URL 形态值"),
        Variable(f"{PREFIX}multiline", "第一行\n第二行\n\t第三行（制表符缩进）",
                 "多行值（测换行渲染）"),
        Variable(f"{PREFIX}special", "!@#$%^&*()_+-=[]{}|;:'\",.<>/?`~\\",
                 "ASCII 特殊字符全集"),
        Variable(f"{PREFIX}empty", "", "空串（测占位符）"),
        Variable(f"{PREFIX}null", None, "NULL（测占位符）"),
        Variable(f"{PREFIX}xlong_json", xlong_json,
                 f"超长 JSON 形态（{len(xlong_json)} 字符）"),
        Variable(f"{PREFIX}with_desc", "有描述的值",
                 "带描述的普通值；描述也会出现在列表 tooltip 里"),
    ]


# ---------------------------------------------------------------------------
# API 客户端
# ---------------------------------------------------------------------------


def _fail(action: str, resp) -> None:
    raise SeedError(
        f"{action} 失败：HTTP {resp.status_code} {resp.text[:300]}"
    )


async def _list_all(client: AsyncClient, path: str) -> list[dict]:
    """翻页拉全量（两个列表端点都是 {items, total} 信封）。"""
    items: list[dict] = []
    page = 1
    while True:
        resp = await client.get(path, params={"page": page, "page_size": 200})
        if resp.status_code != 200:
            _fail(f"GET {path}", resp)
        body = resp.json()
        items.extend(body["items"])
        if not body["items"] or len(items) >= body["total"]:
            return items
        page += 1


async def clean_project(client: AsyncClient, pid: int) -> tuple[int, int]:
    """按 `__uitest__` 前缀删掉本项目上一次造的所有数据，返回 (资源数, 变量数)。"""
    assets = [a for a in await _list_all(client, f"{API}/projects/{pid}/assets")
              if str(a.get("name") or "").startswith(PREFIX)]
    for a in assets:
        resp = await client.delete(f"{API}/projects/{pid}/assets/{a['id']}")
        if resp.status_code not in (200, 204):
            _fail(f"删除资源 {a['name']} (#{a['id']})", resp)
    variables_rows = [v for v in await _list_all(client, f"{API}/projects/{pid}/bank-variables")
                      if str(v.get("name") or "").startswith(PREFIX)]
    for v in variables_rows:
        resp = await client.delete(f"{API}/projects/{pid}/bank-variables/{v['id']}")
        if resp.status_code not in (200, 204):
            _fail(f"删除变量 {v['name']} (#{v['id']})", resp)
    return len(assets), len(variables_rows)


# ---------------------------------------------------------------------------
# 造数
# ---------------------------------------------------------------------------


@dataclass
class AssetRow:
    name: str
    detail: str


@dataclass
class VarRow:
    name: str
    detail: str


@dataclass
class ProjectResult:
    pid: int
    deleted_assets: int = 0
    deleted_vars: int = 0
    assets: list[AssetRow] = field(default_factory=list)
    variables: list[VarRow] = field(default_factory=list)
    verify_assets: int = 0
    verify_vars: int = 0
    total_assets: int = 0
    total_vars: int = 0


def _describe_value(value: str | None) -> str:
    if value is None:
        return "NULL"
    if value == "":
        return "空串"
    return f"{len(value)} 字符"


async def seed_project(client: AsyncClient, pid: int, clean_only: bool) -> ProjectResult:
    result = ProjectResult(pid)
    result.deleted_assets, result.deleted_vars = await clean_project(client, pid)
    if clean_only:
        # 只删不建也要回查一遍：报告里的「现存」必须是清理后的真实余量，
        # 否则会印出 0，让人以为整个项目被清空了
        all_assets = await _list_all(client, f"{API}/projects/{pid}/assets")
        all_vars = await _list_all(client, f"{API}/projects/{pid}/bank-variables")
        result.total_assets = len(all_assets)
        result.total_vars = len(all_vars)
        result.verify_assets = sum(1 for a in all_assets
                                   if str(a.get("name") or "").startswith(PREFIX))
        result.verify_vars = sum(1 for v in all_vars
                                 if str(v.get("name") or "").startswith(PREFIX))
        if result.verify_assets or result.verify_vars:
            raise SeedError(
                f"项目 {pid} 清理不彻底：仍有 {result.verify_assets} 条资源 / "
                f"{result.verify_vars} 条变量带 {PREFIX} 前缀"
            )
        return result

    for spec in upload_assets():
        resp = await client.post(
            f"{API}/projects/{pid}/assets",
            files={"files": (spec.filename, spec.data, spec.mime)},
            data={"name": spec.name},
        )
        if resp.status_code != 201:
            _fail(f"上传资源 {spec.name}", resp)
        created = resp.json()[0]
        result.assets.append(AssetRow(
            created["name"],
            f"upload {created['mime']} {created.get('width')}×{created.get('height')} "
            f"{created['size_bytes']} B（{spec.note}）",
        ))

    for spec in url_assets():
        resp = await client.post(
            f"{API}/projects/{pid}/assets/url",
            json={"name": spec.name, "url": spec.url},
        )
        if resp.status_code != 201:
            _fail(f"创建外链资源 {spec.name}", resp)
        created = resp.json()
        result.assets.append(AssetRow(
            created["name"], f"url {created['url']}（{spec.note}）",
        ))

    for spec in variables():
        resp = await client.post(
            f"{API}/projects/{pid}/bank-variables",
            json={"name": spec.name, "value": spec.value,
                  "description": spec.note},
        )
        if resp.status_code != 201:
            _fail(f"创建变量 {spec.name}", resp)
        created = resp.json()
        result.variables.append(VarRow(
            created["name"],
            f"值={_describe_value(created.get('value'))}（{spec.note}）",
        ))

    # 回查确认：以列表接口的实时数据为准，防止「POST 201 但库里没有」
    all_assets = await _list_all(client, f"{API}/projects/{pid}/assets")
    all_vars = await _list_all(client, f"{API}/projects/{pid}/bank-variables")
    result.total_assets = len(all_assets)
    result.total_vars = len(all_vars)
    result.verify_assets = sum(1 for a in all_assets
                               if str(a.get("name") or "").startswith(PREFIX))
    result.verify_vars = sum(1 for v in all_vars
                             if str(v.get("name") or "").startswith(PREFIX))
    expected_assets = len(upload_assets()) + len(url_assets())
    if result.verify_assets != expected_assets:
        raise SeedError(
            f"项目 {pid} 回查不符：预期 __uitest__ 资源 {expected_assets} 条，"
            f"实际 {result.verify_assets} 条"
        )
    if result.verify_vars != len(variables()):
        raise SeedError(
            f"项目 {pid} 回查不符：预期 __uitest__ 变量 {len(variables())} 条，"
            f"实际 {result.verify_vars} 条"
        )
    return result


def _print_report(results: list[ProjectResult], clean_only: bool) -> None:
    print("=" * 64)
    print("UI 测试数据报告" + ("（--clean 只删不建）" if clean_only else ""))
    print("=" * 64)
    for r in results:
        print(f"\n项目 {r.pid}：")
        print(f"  资源：清理旧 {PREFIX} 数据 {r.deleted_assets} 条"
              f" → 现存 {r.total_assets} 条（其中 {PREFIX} {r.verify_assets} 条）")
        for a in r.assets:
            print(f"    - {a.name}  {a.detail}")
        print(f"  变量：清理旧 {PREFIX} 数据 {r.deleted_vars} 条"
              f" → 现存 {r.total_vars} 条（其中 {PREFIX} {r.verify_vars} 条）")
        for v in r.variables:
            print(f"    - {v.name}  {v.detail}")
    if not clean_only:
        print("\n" + "-" * 64)
        for r in results:
            print(f"项目 {r.pid} 最终数据量：资源 {r.total_assets} 条"
                  f"（{PREFIX} {r.verify_assets}）/ 变量 {r.total_vars} 条"
                  f"（{PREFIX} {r.verify_vars}）")


async def run(projects: list[int], clean_only: bool) -> int:
    token = create_access_token("admin")
    results: list[ProjectResult] = []
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        for pid in projects:
            results.append(await seed_project(client, pid, clean_only))
    _print_report(results, clean_only)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="给资源库/全局变量两页造 UI 测试数据（幂等，__uitest__ 前缀）",
    )
    parser.add_argument(
        "--project", action="append", type=int, default=None,
        help=f"项目 ID，可重复传；默认 {list(DEFAULT_PROJECTS)}",
    )
    parser.add_argument(
        "--clean", action="store_true",
        help="只删不建：清掉所有带 __uitest__ 前缀的数据",
    )
    args = parser.parse_args(argv)

    seen: set[int] = set()
    projects = [p for p in (args.project or list(DEFAULT_PROJECTS))
                if not (p in seen or seen.add(p))]
    try:
        return asyncio.run(run(projects, args.clean))
    except SeedError as e:
        print(f"\n[失败] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
