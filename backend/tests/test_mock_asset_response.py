"""mock 端点返回图片/资源（规格 §6，B3）。

**mock 端点是免认证公开的**，所以本文件的安全断言比别处更硬：
非位图一律强制下载、nosniff 必带、URL 型只 302 绝不代抓、脏库值不许 500 逃逸。

## 承重的几条（删掉任何一条都不会让别处变红，故必须单独钉住）

- **`test_non_image_asset_forces_attachment_even_when_inline`**：`or not
  is_bitmap_mime(mime)` 那一半承载 XSS 防线（嗅探只读前 256 字节，
  空白填充的 `<script>` 会被判成 text/plain 而不进脚本类 denylist）。
  用例先 `assert cd is not None` 把「没发头」判成失败，否则短路恒真。
  **判据是白名单不是前缀**（复审 I-1）：`startswith("image/")` 会把
  `image/svg+xml` 划进可内联渲染那一侧，而 nosniff 不阻止浏览器执行 SVG 里的
  `<script>` —— 与 `test_svg_mime_is_not_treated_as_bitmap` 成对。
- **`test_url_asset_is_never_fetched`**：起**真** HTTP server 计数请求，
  302 之后必须 0 命中。有 fetch 就是 SSRF 原语（校验了 URL 也一样）。
- **`test_dirty_mime_degrades_instead_of_escaping_500`** / **`test_dirty_url_*`**：
  脏 `mime`/`url` 直接进响应头 = h11 报错 = 未捕获异常 = 500 逃逸
  （`tests/test_assets_api.py::test_asgitransport_cannot_observe_h11_encoding`
  已实测：ASGITransport 下连 CRLF 头都安静 200，所以这里断的是**净化后的值**）。
- **`test_asset_ref_interpolation_rejected_not_render_failed`**：`asset:${…}`
  是 D12 禁止的插值引用，必须报 `资源格式下模板应为 asset:<资源ID>`。
  它同时钉住「asset 格式的 body 不参与模板渲染」——若参与渲染，
  未定义变量会先炸成 `template_render_failed`，消息就不对了。

## 判据独立性（本项目的核心风险面）

规格 §9 的文案在本文件里写成**独立字面量**，不从 `asset_response` /
`asset_refs` import 常量 —— 常量从被测模块 import 就是「自己和自己比」，
改文案两侧一起变、全绿（任务 8 的变异 R17/R18/R19 ESCAPED）。
sha256 前缀同理：用测试自己算的值比，不 import 实现里的常量。
「受控 500」与「未捕获异常被中间件兜成的 500」也必须能分开 —— 见
`_assert_handled_asset_500` 的 docstring（这条是变异 M5 逼出来的）。

断言清单（`pytest --collect-only` 实测见文件末尾注释；改动时一起改）。

## 变异测试：见任务 9 报告 §5 对照表（备份 → finally 无条件还原 → 还原后 md5 自检）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.bank_operation import BankOperation
from app.models.data_source import DataSource
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password
from app.services.secret_box import encrypt_secret

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
# 与 tests/test_asset_response.py 的同名常量逐字节相同（同一组嗅探样本）。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9 + \
       b"\xff\xc0\x00\x11\x08\x00\x06\x00\x07\x03" + b"\x00" * 9 + b"\xff\xd9"
B64_PNG = base64.b64encode(PNG).decode()
# 空白填充 + <script>：嗅探只读前 256 字节 → 判成 text/plain（脚本类 denylist
# 收不到）。这是「非位图必须强制下载」那条安全分支存在的**原因**。
WS_PADDED_HTML = b"   \n" * 60 + b"<script>alert(1)</script>"

# ---- 规格 §9 / 任务 8 交接的文案：**独立字面量**，故意不从被测模块 import ----
SPEC_ASSET_REF_MSG = "资源格式下模板应为 asset:<资源ID>"
SPEC_INLINE_TOO_LARGE = "内联图片上限 64KB，请改用资源库引用"
SPEC_INVALID_BASE64 = "模板不是合法的 base64 图片数据"
# 资源不存在 / 跨项目：两者**同一句**，不区分（避免存在性探测口）
ASSET_GONE_RE = re.compile(r"^引用的资源 #(\d+) 不存在或已被删除$")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _png_of_size(n: int) -> bytes:
    """恰好 n 字节、以 PNG magic 开头、头里带合法 IHDR 的载荷。"""
    head = (b"\x89PNG\r\n\x1a\n"
            + bytes.fromhex("0000000D4948445200000003000000020806000000"))
    assert len(head) == 29
    return head[:n] if n <= len(head) else head + b"\x00" * (n - len(head))


def _sha8(data: bytes) -> str:
    """摘要里那 8 位：测试自己算，不 import 实现里的常量。"""
    return hashlib.sha256(data).hexdigest()[:8]


async def _assert_handled_asset_500(r, log_reader, project_id: int, *,
                                    message: str | None = None) -> None:
    """断「**受控** 500」，而不是「返回了 500」。

    ⚠️ 只断 `status_code == 500` 差得很远：全仓有一个 catch-all 中间件把
    **任何**未捕获异常都变成 500 `{"error":"internal_error","message":"服务器内部错误…"}`
    （`app/errors.py:74-89`）。于是「我们接住了 ValueError 并写了一条可排障的
    日志」与「异常逃出去、被中间件兜成通用 500」在响应上**完全一样** ——
    那正是规格 §9 的 500 禁令要禁的东西。（实测：删掉 Location 的字符集校验后，
    非 ASCII URL 触发的 UnicodeEncodeError 就走的是中间件那条路，而只断
    状态码的用例照样绿。）

    区分点两条，缺一不可：
    1. `error == "invalid_asset_body"`（中间件那条是 `internal_error`）；
    2. **调用日志里存在这一条**（中间件那条路上 `write_log` 根本不执行）。
    """
    assert r.status_code == 500, r.text
    body = r.json()
    assert body["error"] == "invalid_asset_body", (
        f"这不是受控的 500（像是未捕获异常被全局中间件兜住了）：{body}")
    if message is not None:
        assert message in body["message"], body
    row = await log_reader.latest(project_id=project_id)
    assert row["response_status"] == 500
    assert row["matched_rule"] == "invalid_asset_body"


# ---------------------------------------------------------------------------
# 夹具与工厂（简报要求本文件自建：conftest.py 里没有同类 helper）
#
# `mock_example_factory` 既可 await 调用（建 example，返回 mock_url），也有
# `.make_asset()`（直接写 Asset 行，可写脏数据）。**直接写 ORM 行**是刻意的：
# 走上传 API 会被净化/嗅探拦掉，而本文件有一批用例就是要验脏库值的下场。
# ---------------------------------------------------------------------------


async def _seed_project(session, code: str) -> Project:
    u = User(username=f"u-{code}", password_hash=hash_password("p"))
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


class _ExampleFactory:
    def __init__(self, session, project: Project) -> None:
        self.session = session
        self.project = project

    async def make_asset(
        self, *, name: str, data: bytes | None = None, mime: str | None = None,
        kind: str | None = None, url: str | None = None,
        delivery: str | None = None, project_id: int | None = None,
        filename: str | None = None, content_b64: str | None = None,
    ) -> dict:
        """写一行 Asset。**不做任何净化/嗅探** —— 脏数据用例要的就是这个。

        `kind` 缺省按 `url` 是否给了来推（给了 url 就是 url 型），免得每条
        用例都写两遍同一个参数、写漏了就静默变成 upload 型。**传入的 `kind`
        原样落库**（含 `weird` 这类第三种值）—— 否则「第三种 kind 要 fail-closed」
        那条用例会造出一行 kind=upload 的数据，断言的东西与标题不符。
        """
        kind = kind or ("url" if url else "upload")
        if kind == "url":
            row = Asset(
                project_id=project_id if project_id is not None else self.project.id,
                kind="url", name=name,
                mime=mime if mime is not None else "application/octet-stream",
                filename=filename if filename is not None else (url or "")[:255],
                size_bytes=0, url=url,
                delivery=delivery if delivery is not None else "inline",
            )
        else:
            b64 = content_b64 if content_b64 is not None else _b64(data or b"")
            row = Asset(
                project_id=project_id if project_id is not None else self.project.id,
                kind=kind, name=name,
                mime=mime if mime is not None else "application/octet-stream",
                filename=filename if filename is not None else f"{name}.png",
                size_bytes=len(data) if data is not None else 0,
                content_b64=b64,
                # delivery 缺省 inline（要 attachment 的用例显式传）。
                # 刻意**不**在这里 import 任何「是不是位图」的判据：夹具造数据
                # 不该与被测判据共享同一个来源，否则那条判据被改窄时夹具跟着
                # 变宽，用例照样绿。
                delivery=delivery if delivery is not None else "inline",
            )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return {"id": row.id, "name": row.name}

    async def __call__(self, *, response_format, response_body, path: str = "/r",
                       method: str = "GET", api_kw: dict | None = None,
                       **example_kw) -> dict:
        api = Api(project_id=self.project.id, method=method, path=path,
                  match_type="exact", **(api_kw or {}))
        self.session.add(api)
        await self.session.commit()
        await self.session.refresh(api)
        ex_kw = {"api_id": api.id, "name": "默认", "is_default": True,
                 "status_code": 200, "response_format": response_format,
                 "response_body": response_body}
        ex_kw.update(example_kw)  # 允许用例覆盖 status_code 等默认值
        ex = ApiExample(**ex_kw)
        self.session.add(ex)
        await self.session.commit()
        await self.session.refresh(ex)
        return {
            "mock_url": f"/mock/{self.project.code}{path}",
            "project_id": self.project.id,
            "api_id": api.id,
            "example_id": ex.id,
        }


class _LogReader:
    def __init__(self, session) -> None:
        self.session = session

    async def latest(self, project_id: int | None = None) -> dict:
        stmt = select(RequestLog).order_by(RequestLog.id.desc())
        if project_id is not None:
            stmt = stmt.where(RequestLog.project_id == project_id)
        rows = (await self.session.execute(stmt.limit(1))).scalars().all()
        assert rows, "应有一条调用日志（B3 的每条出口都必须写日志）"
        r = rows[0]
        return {
            "response_status": r.response_status,
            "response_body": r.response_body or "",
            "response_headers": r.response_headers or {},
            "matched_rule": r.matched_rule,
        }


@pytest_asyncio.fixture
async def project(session):
    return await _seed_project(session, "imgdemo")


@pytest_asyncio.fixture
async def other_project(session):
    return await _seed_project(session, "imgother")


@pytest_asyncio.fixture
async def client():
    """**免认证**调 mock 端点 —— 不要加 auth 头，那个端点本来就不认。"""
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://t") as c:
        yield c


@pytest.fixture
def mock_example_factory(session, project):
    return _ExampleFactory(session, project)


@pytest.fixture
def log_reader(session):
    return _LogReader(session)


# ---------------------------------------------------------------------------
# 内联图片（image 格式）
# ---------------------------------------------------------------------------


class TestInlineImage:
    async def test_image_inline_returns_bytes(self, client, mock_example_factory):
        ex = await mock_example_factory(
            response_format="image", response_body=f"data:image/png;base64,{B64_PNG}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.content == PNG

    async def test_ct_from_sniff_not_declaration(self, client, mock_example_factory):
        """⚠️ 核心：声明 png 实为 JPEG → CT 必须是 image/jpeg。

        nosniff 禁止浏览器纠正 CT，声明与字节不符时浏览器**什么都不显示**，
        用户看到的是坏图而不是错图 —— 所以 CT 一律以 magic number 为准。
        """
        ex = await mock_example_factory(
            response_format="image",
            response_body=f"data:image/png;base64,{_b64(JPEG)}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/jpeg"
        assert r.content == JPEG

    async def test_explicit_user_ct_is_overridden_by_sniff(self, client, mock_example_factory):
        """**CT 优先级只对 image/asset 反转**：解码出的字节与头必须一致。

        存量 M18 是「显式 CT 最高权威」，这里刻意反过来：body 是图片字节，
        尊重用户填的 `text/plain` 只会让浏览器下载而不是显示。
        连带效果：`final_headers` 里那个 application/json 兜底也不会漏出去。
        """
        ex = await mock_example_factory(
            response_format="image", response_body=f"data:image/png;base64,{B64_PNG}",
            response_headers={"Content-Type": "text/plain", "X-Keep": "1"})
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-keep"] == "1", "非 CT 的自定义头必须照旧透传"

    async def test_lowercase_user_ct_does_not_duplicate_header(self, client,
                                                              mock_example_factory):
        """**回归**：用户用小写 `content-type` 时，CT 反转不得产出两个 CT 头。

        字典合并按 key 精确匹配，所以 `{**final_headers, **asset_headers}` 在
        final_headers 的键是 `content-type`（小写）时**两个键都在** ——
        响应就会带两个 Content-Type。浏览器/代理取哪个是未定义行为，
        而 nosniff 下取错就是坏图。仓里明确支持大小写不敏感的显式 CT
        （见 tests/test_mock_response_format.py::test_response_format_header_key_case_insensitive），
        所以这条形态是真实可达的，不是构造出来的。
        """
        ex = await mock_example_factory(
            response_format="image", response_body=B64_PNG,
            response_headers={"content-type": "text/plain",
                              "x-content-type-options": "off"})
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        cts = [v for k, v in r.headers.multi_items() if k.lower() == "content-type"]
        assert cts == ["image/png"], f"响应里出现了 {len(cts)} 个 Content-Type: {cts}"
        nosniff = [v for k, v in r.headers.multi_items()
                   if k.lower() == "x-content-type-options"]
        assert nosniff == ["nosniff"], f"nosniff 头重复或被覆盖: {nosniff}"

    async def test_bare_base64_without_data_uri(self, client, mock_example_factory):
        """裸 base64 也是合法形态（不猜「默认 png」，照样嗅探）。"""
        ex = await mock_example_factory(response_format="image",
                                        response_body=B64_PNG)
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.content == PNG
        assert r.headers["content-type"] == "image/png"

    async def test_template_body_is_rendered_before_decode(self, client,
                                                           mock_example_factory):
        """image 格式的 body **仍然参与模板渲染** —— 动态选图走的就是这条路。

        与 asset 格式（只认静态引用、不渲染）相反，所以两条都要有用例：
        少任何一条，另一条的实现就可能被误推广。
        """
        ex = await mock_example_factory(
            response_format="image",
            response_body="data:image/png;base64,${request.query.b64}")
        r = await client.get(ex["mock_url"], params={"b64": B64_PNG})
        assert r.status_code == 200
        assert r.content == PNG

    async def test_empty_body_falls_back_to_text(self, client, mock_example_factory):
        """空 body 是**正常形态**（用户还没填），不 500，按文本路径下发。

        钉成显式事实而不是让它当意外：解析层的「空模板」文案只对
        `parse_image_body("")` 这条直接调用成立，运行时对空 body 短路。
        """
        ex = await mock_example_factory(response_format="image", response_body="")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.content == b""
        assert r.headers["content-type"] == "application/json"

    async def test_over_64kb_500_desensitized(self, client, mock_example_factory,
                                              log_reader):
        """超限：对外 500 且**不回显载荷**，细节进调用日志。"""
        big = _b64(b"\x89PNG\r\n\x1a\n" + b"\x00" * (70 * 1024))
        ex = await mock_example_factory(response_format="image", response_body=big)
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message=SPEC_INLINE_TOO_LARGE)
        assert b"\x89PNG" not in r.content
        assert r.headers["content-type"].startswith("application/json")

    async def test_whitespace_padding_bypass_blocked_at_runtime(
            self, client, mock_example_factory, log_reader):
        """整串绝对上限在**运行时**也要生效（载荷只有 41 字节，全靠空白撑爆）。

        保存时那道闸门量的是剥掉空白后的载荷，200KB 空白 + 41 字节图两道都放行；
        运行时这道查的是原始整串。不测这条就等于运行时没有这道闸门。
        """
        ex = await mock_example_factory(
            response_format="image",
            response_body=" " * 200_000 + f"data:image/png;base64,{B64_PNG}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message=SPEC_INLINE_TOO_LARGE)

    async def test_invalid_base64_500(self, client, mock_example_factory,
                                      log_reader):
        ex = await mock_example_factory(response_format="image",
                                        response_body="data:image/png;base64,中文")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message=SPEC_INVALID_BASE64)
        # 不许出现英文异常类名（规格 §9）
        assert "ValueError" not in r.text and "Traceback" not in r.text

    async def test_script_bytes_rejected(self, client, mock_example_factory,
                                         log_reader):
        """脚本类载荷在嗅探处被拒 —— 对外是脱敏 500，不是 200。"""
        ex = await mock_example_factory(
            response_format="image", response_body=_b64(b"<script>alert(1)</script>"))
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"])
        assert "<script>" not in r.text

    async def test_example_status_code_is_respected(self, client, mock_example_factory):
        ex = await mock_example_factory(response_format="image",
                                        response_body=B64_PNG, status_code=201)
        r = await client.get(ex["mock_url"])
        assert r.status_code == 201
        assert r.content == PNG

    async def test_mock_debug_headers_present(self, client, mock_example_factory):
        ex = await mock_example_factory(response_format="image",
                                        response_body=B64_PNG)
        r = await client.get(ex["mock_url"])
        assert r.headers["x-mock-api-id"] == str(ex["api_id"])
        assert r.headers["x-mock-example-id"] == str(ex["example_id"])
        assert "x-mock-matched-rule" in r.headers


# ---------------------------------------------------------------------------
# 资源引用（asset 格式 · upload 型）
# ---------------------------------------------------------------------------


class TestAssetUpload:
    async def test_asset_upload_returns_bytes(self, client, mock_example_factory):
        a = await mock_example_factory.make_asset(name="up", data=PNG,
                                                  mime="image/png")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.content == PNG
        assert r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        # 位图 + inline 不发 Content-Disposition（否则浏览器下载而不是显示）
        assert "content-disposition" not in r.headers

    async def test_attachment_sets_disposition(self, client, mock_example_factory):
        a = await mock_example_factory.make_asset(name="att", data=PNG,
                                                  mime="image/png",
                                                  delivery="attachment")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        cd = r.headers.get("content-disposition", "")
        assert "attachment" in cd and "filename=" in cd
        assert "att.png" in cd

    async def test_non_image_asset_forces_attachment_even_when_inline(
            self, client, mock_example_factory):
        """**承重安全分支**：`delivery=inline` 但 mime 非位图 → 仍强制下载。

        为什么必须：嗅探只读前 256 字节，`WS_PADDED_HTML` 会被判成
        text/plain 而不进脚本类 denylist，所以「非位图一律 attachment」是
        XSS 防线的最后一层。先 `assert cd is not None` 把「没发头」判成失败 ——
        写成 `cd is None or cd.startswith("attachment")` 就是短路恒真。
        """
        a = await mock_example_factory.make_asset(
            name="dirty", data=WS_PADDED_HTML, mime="text/plain", delivery="inline")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        cd = r.headers.get("content-disposition")
        assert cd is not None, "非位图必须带 Content-Disposition，本例却没发"
        assert cd.startswith("attachment; ")

    @pytest.mark.parametrize("filename", ["头像.png", "Ünïcode.png", "🙂.png",
                                          "报告 2024.pdf"])
    async def test_non_ascii_filename_disposition_is_pure_ascii(
            self, client, mock_example_factory, filename):
        """头值必须**恒为纯 ASCII**：Starlette 用 latin-1、h11 用 ascii。

        CJK(>U+00FF) 在 Starlette 就 UnicodeEncodeError → 公开端点 500；
        拉丁 1 区间字符静默通过、到 h11 仍是裸高位字节（连报错都没有）。
        所以不能只断言「不抛异常」。
        """
        a = await mock_example_factory.make_asset(
            name=f"n{abs(hash(filename)) % 9999}", data=PNG, mime="image/png",
            filename=filename, delivery="attachment")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200, r.text
        cd = r.headers["content-disposition"]
        assert cd.isascii(), f"non-ascii header value: {cd!r}"
        import h11

        h11._headers.bytesify(cd)

    async def test_dirty_mime_degrades_instead_of_escaping_500(
            self, client, mock_example_factory):
        """脏 `mime`（含 CRLF）必须**降级成 octet-stream**，不许进响应头。

        两个理由，缺一个都不够：
        - CRLF 落在 Content-Type 里 = 响应头注入面；
        - h11 的 `field_value` 会 LocalProtocolError，而**全仓只注册 AppError**
          → 未捕获异常 = 500 逃逸（而且 httpx 的 ASGITransport 不经过 h11，
          实测会安静 200，所以只能断「净化后的值」）。
        降级后 mime 不是位图 → 顺带强制 attachment。
        """
        a = await mock_example_factory.make_asset(
            name="crlf", data=PNG, mime="image/png\r\nX-Evil: 1",
            delivery="inline")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "application/octet-stream"
        assert "x-evil" not in r.headers
        assert r.headers["content-disposition"].startswith("attachment; ")

    async def test_svg_mime_is_not_treated_as_bitmap(self, client,
                                                     mock_example_factory):
        """**I-1 回归**：`image/svg+xml` 前缀像位图，但它**不是**位图。

        `startswith("image/")` 是前缀判定，会把 svg 划进「可内联渲染」那一侧；
        而 nosniff 只禁止「纠正 CT」、**不禁止**浏览器按 CT 去执行 SVG 里的
        `<script>` —— 内联下发在免认证公开端点上就是存储型 XSS。
        判据必须是白名单（`asset_sniff.IMAGE_MIME_WHITELIST`，六个位图 mime）。

        可达性：两条写路径的 mime 都来自 `sniff_mime`，svg 在 denylist 里被拒
        → **API 不可达**；这里造的是直改库 / 将来的导入功能才能有的脏行。
        所以这条断言的是「脏行的下场」，不是「用户能点到的一个洞」。
        """
        svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">'
               b"<script>alert(1)</script></svg>")
        a = await mock_example_factory.make_asset(
            name="svgdirty", data=svg, mime="image/svg+xml", delivery="inline",
            filename="x.svg")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200, r.text
        cd = r.headers.get("content-disposition")
        assert cd is not None, "svg 不是位图，必须强制下载，本例却内联下发了"
        assert cd.startswith("attachment; ")
        assert r.headers["x-content-type-options"] == "nosniff"

    @pytest.mark.parametrize("mime", [
        "image/png", "image/jpeg", "image/gif", "image/webp",
        "image/bmp", "image/x-icon",
    ])
    async def test_whitelisted_bitmaps_stay_inline(self, client, mock_example_factory,
                                                   mime):
        """**反向闸门**：白名单里的六个位图 + inline 时**不许**被误伤成下载。

        与上一条成对：只断「svg 必须下载」的话，把判据写成「一律 attachment」
        也全绿 —— 那是把功能关掉，不是把漏洞补上。
        """
        a = await mock_example_factory.make_asset(
            name=f"ok{mime.replace('/', '-')}", data=PNG, mime=mime,
            delivery="inline")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == mime
        assert "content-disposition" not in r.headers

    async def test_unknown_kind_is_handled_500(self, client, mock_example_factory,
                                               log_reader):
        """**M-5 回归**：第三种 `kind` 要 fail-closed，不能猜一个语义发出去。

        黑名单式分派（`!= "url"` 就当 upload）实测会给出
        `200 + Content-Type: image/png + **空体**`（content_b64 是 None，
        `decode_asset("")` 给 `b""`）—— 一个既不是跳转也不是有效字节的响应。
        """
        a = await mock_example_factory.make_asset(
            name="weirdkind", data=PNG, mime="image/png", kind="weird")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message="资源数据已损坏")

    async def test_corrupt_base64_row_is_handled_500(self, client,
                                                     mock_example_factory,
                                                     log_reader):
        """库里 content_b64 是脏值 → **受控** 500，不是未捕获异常。"""
        a = await mock_example_factory.make_asset(
            name="corrupt", mime="image/png", content_b64="!!!不是 base64!!!")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message="资源内容不是合法的 base64")
        assert "binascii" not in r.text and "Traceback" not in r.text

    async def test_dirty_filename_control_char_is_handled_500(
            self, client, mock_example_factory, log_reader):
        """filename 含控制字符 → `content_disposition` 抛 ValueError，必须接住。"""
        a = await mock_example_factory.make_asset(
            name="badfn", data=PNG, mime="image/png", delivery="attachment",
            filename="a\r\nX-Evil: 1.png")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message="文件名含非法控制字符")
        assert "x-evil" not in {k.lower() for k in r.headers}


# ---------------------------------------------------------------------------
# 资源引用（asset 格式 · url 型 → 302）
# ---------------------------------------------------------------------------


class _HitCountingHandler(BaseHTTPRequestHandler):
    """真 HTTP server：任何一次代抓都会在这里留下一条记录。"""

    hits: list[str] = []

    def do_GET(self):  # noqa: N802 —— BaseHTTPRequestHandler 的命名
        type(self).hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"hi")

    def log_message(self, *args):  # 静音：pytest 输出里不该有访问日志
        pass


@pytest.fixture
def counting_http_server():
    _HitCountingHandler.hits = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _HitCountingHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/pic.png"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=5)


class TestAssetUrlRedirect:
    async def test_url_302_location_verbatim(self, client, mock_example_factory):
        """⚠️ Location 必须**原样**：脱敏了就跳不动。密钥只在日志侧脱敏。"""
        a = await mock_example_factory.make_asset(
            name="u", url="https://cdn.example.com/a.png?access_token=SECRET")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == \
            "https://cdn.example.com/a.png?access_token=SECRET"

    async def test_url_302_has_no_body(self, client, mock_example_factory):
        """302 不得带 body。

        `content-length: 0` 是 **Starlette 自己补的**（302 不在它的 204/304
        免列里，空 body 照样补 0）—— 所以这条断的是**响应契约**（跳转无正文），
        不是某一行的实现。别因为「反正有这行」就去 mock.py 里手写它。
        """
        a = await mock_example_factory.make_asset(name="ub",
                                                  url="https://cdn.example.com/a")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        assert r.content == b""
        assert r.headers.get("content-length") == "0"

    async def test_302_carries_mock_debug_headers(self, client, mock_example_factory):
        """302 也要带诊断头 —— 「试一试」与排障在跳转场景同样要能定位到是哪条响应。"""
        a = await mock_example_factory.make_asset(name="udbg",
                                                  url="https://cdn.example.com/a")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["x-mock-api-id"] == str(ex["api_id"])
        assert r.headers["x-mock-example-id"] == str(ex["example_id"])
        assert "x-mock-matched-rule" in r.headers

    async def test_url_is_never_fetched(self, client, mock_example_factory,
                                        counting_http_server):
        """**只 302，绝不代抓** —— 有 fetch 就是 SSRF 原语。

        用真 HTTP server 计数而不是桩 httpx：判据必须独立于被测对象，
        任何 HTTP 客户端（httpx / urllib / aiohttp）都逃不掉这条记录。
        """
        a = await mock_example_factory.make_asset(name="nofetch",
                                                  url=counting_http_server)
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == counting_http_server
        # 给可能的「先抓后跳」留出落地时间再断言 0 命中
        await asyncio.sleep(0.05)
        assert _HitCountingHandler.hits == [], \
            f"服务端代抓了 URL：{_HitCountingHandler.hits}"

    async def test_url_log_is_redacted(self, client, mock_example_factory,
                                       log_reader):
        """同一 URL 落日志必须是脱敏形态（`access_token` 命中词表）。"""
        a = await mock_example_factory.make_asset(
            name="u2", url="https://cdn.example.com/a.png?access_token=SECRET")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        await client.get(ex["mock_url"], follow_redirects=False)
        row = await log_reader.latest(project_id=ex["project_id"])
        assert "SECRET" not in row["response_body"]
        assert "***" in row["response_body"]
        # 正向断言：host 与参数名仍在，否则「整个 url 字段消失」也让 not in 恒真
        assert "cdn.example.com" in row["response_body"]
        assert "access_token" in row["response_body"]
        # 响应头里记的 Location 同样脱敏（否则密钥从另一个字段绕回来）
        assert "SECRET" not in json.dumps(row["response_headers"], ensure_ascii=False)

    async def test_url_log_status_is_302(self, client, mock_example_factory,
                                         log_reader):
        """日志里的状态码必须是**真正发出去的** 302，不是 example.status_code。"""
        a = await mock_example_factory.make_asset(name="u3",
                                                  url="https://cdn.example.com/a")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        row = await log_reader.latest(project_id=ex["project_id"])
        assert row["response_status"] == 302

    async def test_url_log_headers_match_what_was_sent(self, client,
                                                       mock_example_factory,
                                                       log_reader):
        """**M-4 回归**：302 的日志头必须与**实际发出的**头一致。

        记 `{**final_headers, "Location": …}` 会多出一个 302 **根本没发**的
        `Content-Type: application/json`（那只是 M18 的占位兜底），并漏掉
        `X-Mock-*` 诊断头 —— 于是日志详情页显示的头与调用方看到的对不上。
        这里反向断「没有 content-type」+ 正向断「三个诊断头都在」。
        """
        a = await mock_example_factory.make_asset(
            name="u4", url="https://cdn.example.com/a")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        assert r.status_code == 302
        row = await log_reader.latest(project_id=ex["project_id"])
        headers = {k.lower(): v for k, v in row["response_headers"].items()}
        assert "content-type" not in headers, (
            f"302 没发 Content-Type，日志里却有：{headers}")
        assert headers["x-mock-api-id"] == str(ex["api_id"])
        assert headers["x-mock-example-id"] == str(ex["example_id"])
        assert "x-mock-matched-rule" in headers
        # 日志里的 Location 仍是可定位的形态（脱敏但不抹掉 host）
        assert "cdn.example.com" in headers["location"]

    async def test_dirty_url_control_char_is_handled_500(
            self, client, mock_example_factory, log_reader):
        """脏 URL（含 CR/LF）不许进 Location：h11 会 LocalProtocolError → 500 逃逸。"""
        a = await mock_example_factory.make_asset(
            name="badurl", url="https://cdn.example.com/a.png\r\nX-Evil: 1")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        await _assert_handled_asset_500(r, log_reader, ex["project_id"])
        assert "x-evil" not in {k.lower() for k in r.headers}

    @pytest.mark.parametrize("cp", [0x01, 0x1B, 0x7F])
    async def test_dirty_url_silent_header_chars_rejected(
            self, client, mock_example_factory, log_reader, cp):
        """**没有任何一层会拦**的那批控制字符，必须由我们自己拦。

        逐层实测（复审做的，我复核过）：Starlette `latin-1` 编码放行、h11 的
        `field_value` 只排 `\\x00` 与 `\\s` 所以放行、**httptools 根本不校验**
        （而 uvicorn `--http auto` 在 httptools 可 import 时选的就是它 ——
        生产路径上**没有 h11**）。所以这些值是**原样上响应线、不报错、不变红**。

        这条用例是必需的，因为**空白补判抓不到它们**（`\\x01`/`\\x7f` 不是
        `isspace()`）。删掉 `url_header_problem` 的 C0+DEL 那一层时，本文件里
        **只有**这条会红 —— 变异 M31 实测 ESCAPED 逼出来的，其余脏 URL 用例
        全靠空白或非 ASCII 那一半撑住。

        ⚠️ 参数里**没有** `\\x0b`/`\\x0c`：它们是 `\\s`，属空白那一族，
        由 `isspace()` 补判与 h11 一起拒 —— 放进这条会让测试名对不上它测的东西
        （上一版放过 `0x0B`，复审点名命名不准）。
        """
        a = await mock_example_factory.make_asset(
            name=f"ctl{cp}", url=f"https://cdn.example.com/a{chr(cp)}b.png")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message="资源地址已损坏")
        assert "location" not in r.headers

    @pytest.mark.parametrize("bad,label", [
        # ⚠️ 必须同时覆盖 >U+00FF 与 **拉丁 1 区间（U+0080-U+00FF）**。
        # 两者的下场完全不同：`é`(U+00E9) 在 Starlette 的 latin-1 编码下
        # **不抛异常**，直接变成裸高位字节上响应线（复审逐码位实测 0x80-0xFF：
        # Starlette 放行 / h11 放行 / httptools 不管 ⇒ 全链路无一层报错）。
        # 只测 `头像.png` 的话，那条恰好是**会报错**的一支，覆盖率是假的 ——
        # 复审的 R8 变异（`isascii()` 改窄成 `> 0xFF`）在只跑本文件时 ESCAPED。
        ("https://cdn.example.com/café.png?access_token=LEAK", "latin1"),
        ("https://cdn.example.com/naïve/Ünicode.png?access_token=LEAK", "latin1b"),
        ("https://cdn.example.com/头像.png", "cjk"),
    ])
    async def test_dirty_url_non_ascii_is_handled_500(
            self, client, mock_example_factory, log_reader, bad, label):
        """非 ASCII URL 必须**受控**（latin 1 区间与 CJK 都要，各自的理由不同）。

        - CJK（>U+00FF）：Starlette 的 latin-1 编码抛 UnicodeEncodeError →
          没有校验时它会被全局 catch-all 中间件兜成 500 `internal_error`，
          **状态码与「受控 500」一模一样** → 必须断 error 码与日志行。
        - 拉丁 1（0x80-0xFF）：**不抛**，裸高位字节原样上响应线。没有任何一层
          会报错，所以这条只能靠我们自己拦 + 靠用例钉住。
        """
        a = await mock_example_factory.make_asset(name=f"na{label}", url=bad)
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message="资源地址已损坏")
        assert "Traceback" not in r.text
        assert "location" not in r.headers
        if "LEAK" in bad:
            row = await log_reader.latest(project_id=ex["project_id"])
            assert "LEAK" not in row["response_body"], (
                f"密钥明文进了调用日志：{row['response_body']!r}")
            assert "LEAK" not in json.dumps(row["response_headers"],
                                            ensure_ascii=False)

    @pytest.mark.parametrize("bad", [
        "https://cdn.example.com/a b.png",   # 内部空格
        "https://cdn.example.com/a\tb.png",  # 内部 TAB
        "https://cdn.example.com/a\x0bb.png",  # 内部 VT（\s 族）
        # ⚠️ I-2 第一处：`urlsplit` 抛 `Invalid IPv6 URL` 的形态（方括号主机名
        # 没替换占位符）。纯 ASCII、无空白，**过得了入库的两道闸门**。
        "https://[cdn.example.com]/img.png?access_token=LEAK",
        "https://[not-an-ipv6]/img.png?access_token=LEAK",
        # ⚠️ I-2 **第二处**：`redact_url` 的 `not parts.scheme or not parts.netloc
        # → return raw` 那一支。这五个形态 urlsplit **解析成功**，所以只查
        # 「解析不了」的判据抓不到它们（= I-2 只关一半）。而它们的 query 会
        # **明文**进 request_logs。
        "notaurl?access_token=LEAK",
        "mailto:a@b?access_token=LEAK",
        "https:cdn.example.com/a?access_token=LEAK",
        "javascript:alert(1)//x?access_token=LEAK",
        "//evil.com/a?access_token=LEAK",
    ])
    async def test_dirty_url_whitespace_is_rejected(self, client, mock_example_factory,
                                                    log_reader, bad):
        """脏 URL 里的**空白**与**形态本身就坏掉的**都必须拒。

        空白：入库路径上由 `_URL_RE` 那一层拦（任务 5 的分层契约，
        `url_header_problem` 刻意不含空白），运行时没有那一层，所以必须自己补；
        而空白在**任何一层都不会报错**（Starlette latin-1 放行、httptools 零校验）
        → 原样上响应线。

        形态坏掉：`url_unparseable` 覆盖 `redact_url` 的**两处**无条件
        `return raw` —— ① `urlsplit` 抛异常（`https://[cdn.example.com]/…`）；
        ② parse 出来没有 scheme / 没有 netloc（`notaurl?…`、`mailto:…`、
        `javascript:…`、`//evil.com/…`、`https:host/…`）。漏掉②就等于
        `?access_token=LEAK` 明文进 request_logs —— I-2 只关一半。

        所以除了断响应，还要断**日志里没有密钥** —— 后者才是这条用例的价值：
        只断 500 的话，「把 URL 原样写进日志」的改法照样全绿。
        """
        a = await mock_example_factory.make_asset(name="wsurl", url=bad)
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r = await client.get(ex["mock_url"], follow_redirects=False)
        await _assert_handled_asset_500(r, log_reader, ex["project_id"])
        assert "location" not in r.headers
        row = await log_reader.latest(project_id=ex["project_id"])
        assert "LEAK" not in row["response_body"], (
            f"密钥明文进了调用日志：{row['response_body']!r}")
        assert "LEAK" not in json.dumps(row["response_headers"],
                                        ensure_ascii=False)


# ---------------------------------------------------------------------------
# 保存时放过的三种形态：运行时要给对消息，且**都不许 500 逃逸**
# ---------------------------------------------------------------------------


class TestAssetRefEdgeCases:
    async def test_missing_asset_reports_gone(self, client, mock_example_factory,
                                              log_reader):
        a_id = 999999
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a_id}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"])
        assert ASSET_GONE_RE.match(r.json()["message"]), r.text

    async def test_cross_project_ref_indistinguishable_from_missing(
            self, client, mock_example_factory, other_project, log_reader):
        """跨项目引用与「不存在」**同一句、同一状态码** —— 不开存在性探测口。

        跨项目若是 404 而不存在是 500（或文案不同），就能用一个二分法把
        别的项目的资源 id 全试出来。这里两条用同一个 id 做对照：
        文案模板必须逐字相同，只有数字不同。
        """
        a = await mock_example_factory.make_asset(
            name="b", data=PNG, mime="image/png", project_id=other_project.id)
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        r_cross = await client.get(ex["mock_url"])
        ex2 = await mock_example_factory(response_format="asset",
                                         response_body=f"asset:{a['id']}")
        r_missing = await client.get(ex2["mock_url"])
        assert r_cross.status_code == r_missing.status_code == 500
        assert r_cross.json() == r_missing.json()
        await _assert_handled_asset_500(r_cross, log_reader, ex["project_id"])
        # 别的项目的任何信息都不许出现（名字/路径 = 探测口）
        assert "b" not in r_cross.json()["message"]
        assert other_project.code not in r_cross.text
        # 且日志里也有一条可排障的记录（细节进日志，不进响应）
        row = await log_reader.latest(project_id=ex["project_id"])
        assert row["matched_rule"] == "invalid_asset_body"
        # 断 message 字段本身，不要拿锚定正则去 search 整个 JSON 串
        assert ASSET_GONE_RE.match(json.loads(row["response_body"])["message"])

    async def test_asset_ref_interpolation_rejected_not_render_failed(
            self, client, mock_example_factory, log_reader):
        """D12：`asset:${…}` 是**禁止的插值引用**，必须报资源格式文案。

        这条同时钉住「asset 格式的 body 不参与模板渲染」：若参与渲染，
        `${vars.bank.avatar_id}` 未定义会先炸成 template_render_failed，
        消息就不是这条了。所以它是一条**能区分两种实现**的用例。
        """
        ex = await mock_example_factory(
            response_format="asset", response_body="asset:${vars.bank.avatar_id}")
        r = await client.get(ex["mock_url"])
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message=SPEC_ASSET_REF_MSG)
        assert r.json()["message"] == SPEC_ASSET_REF_MSG
        assert "template_render_failed" not in r.text

    @pytest.mark.parametrize("body", [
        "asset:12 后面还有字",
        "  asset:12 extra",
        "asset:0",
        "asset:-1",
        "asset:",
        "见 asset:12",
        "",
        "asset:12asset:13",
    ])
    async def test_malformed_asset_body_rejected(self, client, mock_example_factory,
                                                 log_reader, body):
        """asset 格式的 body 必须**整串**就是一个 `asset:<数字>`。

        最后一条 `asset:12asset:13` 是承重的：严格整串解析下它非法，
        而「从中间截一个引用出来」的写法会放行 —— 那等于允许 body 里
        夹带任意文本，删除保护（同一个正则的提取口径）却看不见它们。
        """
        ex = await mock_example_factory(response_format="asset", response_body=body)
        r = await client.get(ex["mock_url"])
        if body == "":
            # 空 body 走文本路径短路（同 image 格式），不 500
            assert r.status_code == 200
            return
        await _assert_handled_asset_500(r, log_reader, ex["project_id"],
                                        message=SPEC_ASSET_REF_MSG)
        assert r.json()["message"] == SPEC_ASSET_REF_MSG

    async def test_asset_ref_surrounding_whitespace_ok(self, client, mock_example_factory):
        a = await mock_example_factory.make_asset(name="ws", data=PNG,
                                                  mime="image/png")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"\n  asset:{a['id']}  \n")
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.content == PNG


# ---------------------------------------------------------------------------
# 调用日志：只存「它是什么」，不存 base64 正文
# ---------------------------------------------------------------------------


class TestLogSummary:
    async def test_image_log_stores_summary_not_base64(self, client,
                                                       mock_example_factory,
                                                       log_reader):
        ex = await mock_example_factory(response_format="image",
                                        response_body=f"data:image/png;base64,{B64_PNG}")
        await client.get(ex["mock_url"])
        row = await log_reader.latest(project_id=ex["project_id"])
        body = row["response_body"]
        assert "image/png" in body
        assert "sha256:" in body
        assert B64_PNG not in body
        # 摘要里的三个数必须**真的**是对应字节的（测试自己算，不 import 常量）
        assert f"{len(PNG)}B" in body
        assert f"sha256:{_sha8(PNG)}" in body
        # ⚠️ 上一行的 `in` 断不掉「摘要写长了」：多写几位 hex 时前 8 位仍在，
        # 断言照样通过。所以补一条**边界**断言：8 位之后不许再跟 hex。
        assert re.search(r"sha256:[0-9a-f]{8}(?![0-9a-f])", body), \
            f"sha256 前缀必须是恰好 8 位，实际 {body!r}"
        # 状态码与头也照实记
        assert row["response_status"] == 200
        assert row["response_headers"].get("Content-Type") == "image/png"

    async def test_asset_log_stores_summary_of_real_bytes(self, client,
                                                          mock_example_factory,
                                                          log_reader):
        a = await mock_example_factory.make_asset(name="logged", data=PNG,
                                                  mime="image/png")
        ex = await mock_example_factory(response_format="asset",
                                        response_body=f"asset:{a['id']}")
        await client.get(ex["mock_url"])
        row = await log_reader.latest(project_id=ex["project_id"])
        assert f"sha256:{_sha8(PNG)}" in row["response_body"]
        assert f"{len(PNG)}B" in row["response_body"]
        assert base64.b64encode(PNG).decode() not in row["response_body"]

    async def test_error_log_keeps_detail_for_troubleshooting(
            self, client, mock_example_factory, log_reader):
        """失败出口也必须写日志（否则这次请求在调用日志里凭空消失）。"""
        ex = await mock_example_factory(response_format="asset",
                                        response_body="asset:999999")
        await client.get(ex["mock_url"])
        row = await log_reader.latest(project_id=ex["project_id"])
        assert row["response_status"] == 500
        assert row["matched_rule"] == "invalid_asset_body"
        assert "999999" in row["response_body"]
        assert f'"example_id": {ex["example_id"]}' in row["response_body"]


# ---------------------------------------------------------------------------
# 顺序保证：后置步骤看到的必须是**文本形态**
# ---------------------------------------------------------------------------


class TestOrdering:
    async def test_post_steps_see_text_not_bytes(self, client, mock_example_factory,
                                                 monkeypatch):
        """后置步骤看到的必须是**文本形态**（`asset:12`），不是图片字节。

        理由是结构性的：「后置不能改 body」这条保证依赖 `body_out` 在后置之后
        只读，所以后置拿到的 `:response.body` 只能是文本。本条钉的是**可观察
        契约**（不管实现怎么写）。

        ⚠️ **照实说清它抓不到什么**（复审 M-2 纠正过这里）：当前实现里解码块
        **从不给 `body_out` 赋值**，所以把整个解码块**纯搬移**到后置之前，
        后置看到的东西一模一样，这条用例照样绿 —— 抓纯搬移的是下面那条结构
        tripwire。本条的价值是：任何「把解码结果写回 `body_out`」的实现
        （那其实是很自然的写法，也是我上一版 docstring 描述的形态）都会红。
        """
        import app.services.step_runner as _sr

        seen: dict = {}

        async def _fake_exec(op, ds, binds=None, *, timeout_ms=None):
            seen["response"] = json.loads(json.dumps(
                (binds or {}).get("response"), default=str))
            return {"ok": True}

        monkeypatch.setattr(_sr, "execute_operation", _fake_exec)

        a = await mock_example_factory.make_asset(name="ord", data=PNG,
                                                  mime="image/png")
        ex = await mock_example_factory(
            response_format="asset", response_body=f"asset:{a['id']}",
            api_kw={"post_steps": [{"op_id": await _seed_step_op(mock_example_factory)}]})
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.content == PNG, "对外仍是图片字节"
        assert seen["response"] == {"status": 200, "body": f"asset:{a['id']}"}, \
            f"后置看到的应是文本形态引用，实际 {seen['response']}"

    def test_decode_call_sites_come_after_post_step_bind(self):
        """**结构 tripwire**：抓的是「把解码块纯搬移到后置之前」。

        这是**唯一**抓纯搬移的守卫（上面那条 docstring 说清了它抓不到什么）。
        读 mock.py 的源码，断三个解码调用点在源码里位于「后置步骤把
        response.body 绑进去」之后 —— 纯搬移会让源码偏移倒过来，红。

        它**不是**行为证明：把解码挪进一个定义在文件前部的辅助函数就能骗过它
        （源码位置与执行顺序脱钩）。留着是因为它便宜，而本项目反复出现的
        「顺序被改坏但没人守」值得与行为用例成对；不要把它当唯一依据。
        """
        import inspect

        from app.routers import mock as mock_mod

        src = inspect.getsource(mock_mod)
        bind_at = src.index('post_binds["response"]')
        for needle in ("parse_image_body(", "decode_asset(", "parse_redirect_body("):
            at = src.index(needle)
            assert at > bind_at, (
                f"{needle} 出现在后置步骤绑定之前（源码偏移 {at} < {bind_at}）——"
                "解码必须留在后置之后"
            )


async def _seed_step_op(factory: _ExampleFactory) -> int:
    """建一条自建 sqlite 数据源 + db_query 操作（后置步骤要过访问闸门）。"""
    session, project = factory.session, factory.project
    ds = DataSource(project_id=project.id, name="ds-order", db_type="sqlite",
                    host="localhost", port=None, database_name=":memory:",
                    username="", password_enc=encrypt_secret("pwd"))
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    op = BankOperation(project_id=project.id, name="读响应", op_type="db_query",
                       datasource_id=ds.id, sql_text="SELECT 1 AS a",
                       capture_rules=[])
    session.add(op)
    await session.commit()
    await session.refresh(op)
    return op.id


# ---------------------------------------------------------------------------
# 存量回归闸门：非 image/asset 格式逐字不变
# ---------------------------------------------------------------------------


class TestLegacyFormatsUnchanged:
    @pytest.mark.parametrize("fmt,body,ct", [
        ("json", '{"a": 1}', "application/json"),
        ("xml", "<root><ok/></root>", "application/xml"),
        ("html", "<p>hi</p>", "text/html"),
        ("text", "plain", "text/plain"),
        (None, '{"a": 1}', "application/json"),
    ])
    async def test_legacy_body_byte_identical(self, client, mock_example_factory,
                                              log_reader, fmt, body, ct):
        """存量响应**逐字**不变，日志里也仍是原文（没有被摘要逻辑误伤）。"""
        ex = await mock_example_factory(response_format=fmt, response_body=body)
        r = await client.get(ex["mock_url"])
        assert r.status_code == 200
        assert r.headers["content-type"].startswith(ct)
        assert r.content == body.encode()
        row = await log_reader.latest(project_id=ex["project_id"])
        assert row["response_body"] == body

    async def test_legacy_custom_headers_unchanged(self, client, mock_example_factory):
        ex = await mock_example_factory(
            response_format="json", response_body='{"ok": true}',
            response_headers={"X-Both": "stub", "Content-Type": "application/json"})
        r = await client.get(ex["mock_url"])
        assert r.headers["x-both"] == "stub"
        assert r.headers["content-type"].startswith("application/json")
        assert r.headers["x-mock-api-id"] == str(ex["api_id"])


# 断言清单（`pytest --collect-only -q` 实测 **78** 条；改动时一起改，别让清单漂移 ——
# 本项目已登记过的教训是清单漂了六次，其中五次是「总数对、分类不对」）：
# `TestInlineImage` 13 · `TestAssetUpload` 18（其中 4 非 ASCII 文件名 + 6 白名单位图）
# · `TestAssetUrlRedirect` 20（其中 11 脏 URL 形态 + 3 静默上线的控制字符）
# · `TestAssetRefEdgeCases` 12（其中 8 畸形 body 展开）· `TestLogSummary` 3
# · `TestOrdering` 2 · `TestLegacyFormatsUnchanged` 6（其中 5 存量格式展开）
# 另有 `tests/test_assets_api.py` +3（第二轮复审加的 `/raw` fail-closed、`/raw` svg、
# 第三种 kind 不豁免）。
#
# **变异测试 37 条，KILLED 37**（脚本 `/private/.../opencode/mutate_b3.py`，协议见其
# docstring：三个目标文件（mock.py / asset_store.py / assets.py）都在变异前落一份
# 跨进程备份并写 state.json → finally 无条件全部还原 → 还原后 md5 + git diff 自检 →
# 两个测试面各自的基线先证明是绿的；收集期失败单列为 INVALID 而不是 KILLED；
# 启动时若 state.json 存在 = 上一次被 SIGKILL，立刻还原并报出来）。
#
# 其中四条用例是**被变异逼出来的**，不是先写测试再补实现：
# - M5/M6 曾 ESCAPED → 暴露「只断 status_code == 500」分辨不出「我们接住了」
#   与「catch-all 中间件接住了」→ `_assert_handled_asset_500`。
# - M31 曾 ESCAPED → 暴露**没有任何一层会拦**的 `\x01`/`\x1b`/`\x7f` 无人守
#   （空白补判抓不到它们）→ `test_dirty_url_silent_header_chars_rejected`。
# - M34（R8）曾 ESCAPED → 拉丁 1 区间（Starlette 不抛、谁都不拦）无人守
#   → `test_dirty_url_non_ascii_is_handled_500[latin1*]`。
# - M37 曾 ESCAPED（在 test_assets_api.py 里）→ PUT 守卫对第三种 kind 的
#   fail-closedness 无人守 → `test_update_asset_unknown_kind_is_not_exempt_from_inline_guard`。
# - M27（复审 I-1 点名要跑的）KILLED 于
#   `test_svg_mime_is_not_treated_as_bitmap`。
