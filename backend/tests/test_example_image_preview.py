"""响应模板预览端点 `GET /projects/{pid}/examples/{eid}/image`（规格 §7，B4）。

三个消费方：编辑器预览卡、资源选择器插入后的即时核对、调用日志的「查看图片」。

## 承重的几条（删掉任何一条都不会让别处变红，故必须单独钉住）

- **`test_preview_endpoint_never_fetches_url_asset`**：URL 型只回 JSON 指针。
  起**真** HTTP server 计数，请求回来必须是 0 命中 —— 有 fetch 就是 SSRF 原语
  （哪怕出网前校验过 scheme 也一样）。比源码级 grep 强：源码形状可以被换一种写法
  绕过，而「服务端真的没去访问那个地址」是行为事实。
- **`TestFailClosedParity.test_raw_and_image_agree_on_every_dirty_row`**：
  **不变式**式的用例 —— 把同一批脏行分别喂给 `/assets/{id}/raw` 与本端点，
  断「两者给出的**判定类别**逐条相同」。规则式写法要把每条规则各写一遍断言，
  而规则会新增；这条一网打尽（新增任何一类脏数据都会自动进这张矩阵）。
- **`TestSharedParser.test_verdict_matches_shared_parser_for_every_body`**：
  规格 §6 要求「运行时与预览端点共用同一份解析」。这里把一整张 body 矩阵的
  端点判定与 `asset_response.parse_image_body` / `parse_redirect_body`
  的判定逐条比对 —— 端点若自己写了第三份解析，这张矩阵里总有一条会分叉。
- **跨项目与「不存在」返回**逐字相同**的 404**：单条 join 查询把两种情况在
  SQL 层就合成一种；用例断的是两个响应的 body 全等，不是「都 404」。

## 判据独立性（本项目的核心风险面）

规格 §9 的文案在本文件里写成**独立字面量**，不从 `asset_response` /
`asset_refs` import 常量 —— 常量从被测模块 import 就是「自己和自己比」，
改文案两侧一起变、全绿（任务 8 的变异 R17/R18/R19 ESCAPED）。
64KB 边界同理：用**字面量** 65535 / 65536，不 import `INLINE_MAX_BYTES`。
唯一允许 import 被测模块的地方是 `TestSharedParser`（那里 import 的就是
「本端点必须与之一致」这条不变式的另一端，不是判据本身）。
"""

from __future__ import annotations

import base64
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password

# ---- 嗅探样本（与 tests/test_mock_asset_response.py 同组，逐字节相同）----
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 9 + \
       b"\xff\xc0\x00\x11\x08\x00\x06\x00\x07\x03" + b"\x00" * 9 + b"\xff\xd9"
# 非位图（PDF）：验「非位图一律强制下载」
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
# 空白填充 + <script>：嗅探只读前 256 字节 → 判成 text/plain（进不了脚本类
# denylist）。这是「非位图必须强制下载」那条安全分支存在的**原因**。
WS_PADDED_HTML = b"   \n" * 60 + b"<script>alert(1)</script>"

# ---- 规格 §9 / 交接文案：**独立字面量**，故意不从被测模块 import ----
SPEC_ASSET_REF_MSG = "资源格式下模板应为 asset:<资源ID>"
SPEC_EMPTY_BODY_MSG = "图片格式下模板不能为空"
SPEC_INVALID_BASE64 = "模板不是合法的 base64 图片数据"
SPEC_INLINE_TOO_LARGE = "内联图片上限 64KB，请改用资源库引用"
SPEC_NOT_IMAGE_FMT = "该响应不是图片格式"
SPEC_BODY_CORRUPT = "资源内容已损坏，无法预览，请重新上传"
SPEC_META_CORRUPT = "资源元数据已损坏，无法预览，请重新上传"
SPEC_KIND_CORRUPT = "资源数据已损坏，无法预览，请重新上传"
SPEC_URL_CORRUPT = "资源地址已损坏，无法预览，请重新创建该资源"
EXAMPLE_GONE_RE = re.compile(r"^响应不存在$")
ASSET_GONE_RE = re.compile(r"^引用的资源 #(\d+) 不存在或已被删除$")

# 字节闸门是**排他**的：65535 成功、65536 拒（规格 §10.1-11）。
MAX_OK = 65535
MAX_REJECT = 65536


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _png_of_size(n: int) -> bytes:
    """恰好 n 字节、以 PNG magic 开头、头里带合法 IHDR 的载荷。"""
    head = (b"\x89PNG\r\n\x1a\n"
            + bytes.fromhex("0000000D4948445200000003000000020806000000"))
    assert len(head) == 29
    return head[:n] if n <= len(head) else head + b"\x00" * (n - len(head))


def _hdrs(r) -> dict:
    """小写的响应头字典（键大小写不敏感，取值方便）。"""
    return {k.lower(): v for k, v in r.headers.items()}


# ---------------------------------------------------------------------------
# 夹具（与 tests/test_assets_api.py / test_mock_asset_response.py 同形态）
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


class _Factory:
    """直接写 ORM 行，**不做任何净化/嗅探** —— 脏数据用例要的就是这个。

    `kind` 原样落库（含 `weird` 这类第三种值），否则「第三种 kind 要
    fail-closed」那条用例会造出一行 kind=upload 的数据。
    """

    def __init__(self, session, project: Project) -> None:
        self.session = session
        self.project = project

    async def asset(self, *, name: str, data: bytes | None = None,
                    mime: str | None = None, kind: str | None = None,
                    url: str | None = None, delivery: str | None = None,
                    filename: str | None = None, content_b64: str | None = None,
                    project_id: int | None = None) -> int:
        kind = kind or ("url" if url else "upload")
        pid = project_id if project_id is not None else self.project.id
        kw = {
            "project_id": pid, "kind": kind, "name": name,
            "mime": mime if mime is not None else "application/octet-stream",
            "filename": filename if filename is not None else f"{name}.png",
            "size_bytes": len(data) if data is not None else 0,
            "delivery": delivery if delivery is not None else "inline",
        }
        if kind == "url":
            kw["url"] = url
        else:
            kw["content_b64"] = content_b64 if content_b64 is not None \
                else _b64(data or b"")
        row = Asset(**kw)
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row.id

    async def example(self, *, response_format=None, response_body=None,
                      path: str = "/p", project_id: int | None = None,
                      **ex_kw) -> int:
        pid = project_id if project_id is not None else self.project.id
        api = Api(project_id=pid, method="GET", path=path, match_type="exact")
        self.session.add(api)
        await self.session.commit()
        await self.session.refresh(api)
        ex = ApiExample(
            api_id=api.id, name=ex_kw.pop("name", "默认"), is_default=True,
            status_code=200, response_format=response_format,
            response_body=response_body, **ex_kw)
        self.session.add(ex)
        await self.session.commit()
        await self.session.refresh(ex)
        return ex.id


@pytest_asyncio.fixture
async def project(session):
    return await _seed_project(session, "prevdemo")


@pytest_asyncio.fixture
async def other_project(session):
    return await _seed_project(session, "prevother")


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://t") as c:
        yield c


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {create_access_token('u-prevdemo')}"}


@pytest.fixture
def factory(session, project):
    return _Factory(session, project)


def _url(pid: int, eid: int) -> str:
    return f"/api/v1/projects/{pid}/examples/{eid}/image"


async def _get(client, pid: int, eid: int, auth: dict):
    return await client.get(_url(pid, eid), headers=auth)


# ---------------------------------------------------------------------------
# 鉴权与作用域
# ---------------------------------------------------------------------------


class TestAuthAndScope:
    async def test_requires_auth(self, client, factory, project):
        eid = await factory.example(response_format="image",
                                    response_body=_b64(PNG))
        r = await _get(client, project.id, eid, {})
        assert r.status_code == 401, r.text

    async def test_not_found_body_is_exact(self, client, factory, project, auth):
        eid = await factory.example(response_format="image",
                                    response_body=_b64(PNG))
        ok = await _get(client, project.id, eid, auth)
        assert ok.status_code == 200
        r = await _get(client, project.id, 999999, auth)
        assert r.status_code == 404
        assert EXAMPLE_GONE_RE.match(r.json()["message"]), r.text

    async def test_cross_project_is_indistinguishable_from_missing(
        self, client, factory, project, other_project, session, auth
    ):
        """跨项目引用必须是**逐字相同**的 404：区分开就是存在性探测接口。"""
        f2 = _Factory(session, other_project)
        eid = await f2.example(response_format="image",
                               response_body=_b64(PNG))
        cross = await _get(client, project.id, eid, auth)
        missing = await _get(client, project.id, eid + 100000, auth)
        assert cross.status_code == missing.status_code == 404
        assert cross.content == missing.content, (
            f"跨项目({cross.text}) 与不存在({missing.text}) 必须逐字相同")

    async def test_example_of_other_project_api_not_leaked(
        self, client, factory, project, session, auth
    ):
        """example 在本项目、但它所属的 Api 属于别的项目 —— 同样 404。"""
        other = await _seed_project(session, "prevthird")
        eid = await factory.example(
            response_format="image", response_body=_b64(PNG),
            project_id=other.id)
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# image 格式
# ---------------------------------------------------------------------------


class TestImageFormat:
    async def test_data_uri_returns_sniffed_bytes(self, client, factory,
                                                  project, auth):
        eid = await factory.example(
            response_format="image",
            response_body=f"data:image/png;base64,{_b64(PNG)}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG
        h = _hdrs(r)
        assert h["content-type"] == "image/png"
        # nosniff 必带：没有它浏览器可能「纠正」CT，而纠正 = 声明与字节不符
        assert h["x-content-type-options"] == "nosniff"
        # 位图不必带 Content-Disposition（见端点内注释：那一支不可达）
        assert "content-disposition" not in h

    async def test_bare_base64_same_result(self, client, factory, project,
                                           auth):
        """裸 base64 与 data URI 必须走同一份解析（不是两条路径各自实现）。"""
        e1 = await factory.example(response_format="image",
                                   response_body=_b64(PNG))
        e2 = await factory.example(
            response_format="image",
            response_body=f"data:image/png;base64,{_b64(PNG)}")
        r1 = await _get(client, project.id, e1, auth)
        r2 = await _get(client, project.id, e2, auth)
        assert r1.status_code == r2.status_code == 200
        assert r1.content == r2.content == PNG

    async def test_ct_follows_sniff_not_declared(self, client, factory,
                                                 project, auth):
        """声明 png、字节是 JPEG —— CT 必须以嗅探为准（nosniff 下否则是坏图）。"""
        eid = await factory.example(
            response_format="image",
            response_body=f"data:image/png;base64,{_b64(JPEG)}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert _hdrs(r)["content-type"] == "image/jpeg"
        assert r.content == JPEG

    async def test_folded_base64_accepted(self, client, factory, project, auth):
        """MIME 折行的 base64 是合法输入（规格 §6 的典型来源）。"""
        text = _b64(PNG)
        folded = "\r\n".join(text[i:i + 20] for i in range(0, len(text), 20))
        eid = await factory.example(
            response_format="image",
            response_body=f"data:image/png;base64,{folded}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG

    async def test_empty_body_400(self, client, factory, project, auth):
        for body in (None, "", "   \n\t "):
            eid = await factory.example(response_format="image",
                                        response_body=body)
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 400, (body, r.text)
            assert r.json()["message"] == SPEC_EMPTY_BODY_MSG, r.text

    async def test_invalid_base64_400(self, client, factory, project, auth):
        for body in ("data:image/png;base64,%%%", "中文", "data:image/png,AAAA"):
            eid = await factory.example(response_format="image",
                                        response_body=body)
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 400, (body, r.text)
            assert r.json()["message"] == SPEC_INVALID_BASE64, r.text

    async def test_script_class_rejected_not_served(self, client, factory,
                                                    project, auth):
        """svg / html 字节不能作为 image 格式下发（会执行其中的脚本）。

        拒绝文案里**点名被拒的 mime**（规格 §9 的「暂不支持 X，可用：…」）是
        有意为之 —— 用户贴错格式时要能一眼看出差在哪。所以这里断的是
        「状态码 + 没有字节被发出去」，不是「响应里不出现那个 mime」。
        """
        for raw, expect in ((b"<svg xmlns='x'><script>alert(1)</script></svg>",
                             "image/svg+xml"),
                            (b"<!DOCTYPE html><script>alert(1)</script>",
                             "text/html")):
            eid = await factory.example(
                response_format="image",
                response_body=f"data:image/png;base64,{_b64(raw)}")
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 400, (raw[:16], r.text)
            assert raw not in r.content, "脚本字节不得出现在响应体里"
            msg = r.json()["message"]
            assert msg.startswith("暂不支持 ") and expect in msg, r.text

    async def test_inline_limit_is_exclusive(self, client, factory, project,
                                             auth):
        """⚠️ 判据用**字面量** 65535/65536，不 import `INLINE_MAX_BYTES`：

        从被测模块 import 常量再与被测模块比 = 自己和自己比（任务 8 的 R17-R19）。
        65536 是**首个被拒**的字节数，写成 `>` 会让恰好 64KB 的载荷通过。
        """
        ok = await factory.example(
            response_format="image", response_body=_b64(_png_of_size(MAX_OK)))
        r = await _get(client, project.id, ok, auth)
        assert r.status_code == 200, r.text
        assert len(r.content) == MAX_OK

        bad = await factory.example(
            response_format="image",
            response_body=_b64(_png_of_size(MAX_REJECT)))
        r2 = await _get(client, project.id, bad, auth)
        assert r2.status_code == 400, r2.text
        assert r2.json()["message"] == SPEC_INLINE_TOO_LARGE

    async def test_whitespace_padded_body_still_bounded(self, client, factory,
                                                        project, auth):
        """空白填充不能绕过闸门（载荷很短、整串很大）。"""
        # 载荷 41 字节（合法），前后各垫 9 万空白 —— 载荷闸门看不见，整串闸门要拦
        padded = " " * 90000 + _b64(PNG) + "\n" * 90000
        eid = await factory.example(response_format="image",
                                    response_body=padded)
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, r.text
        assert r.json()["message"] == SPEC_INLINE_TOO_LARGE

    async def test_modest_padding_accepted(self, client, factory, project,
                                           auth):
        """反过来也钉住：合法的少量折行/空白不得被整串闸门误拒。"""
        eid = await factory.example(
            response_format="image",
            response_body="  \n" + f"data:image/png;base64,{_b64(PNG)}" + "\n ")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG


# ---------------------------------------------------------------------------
# asset 格式
# ---------------------------------------------------------------------------


class TestAssetFormat:
    async def test_upload_bitmap_inline(self, client, factory, project, auth):
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG
        h = _hdrs(r)
        assert h["content-type"] == "image/png"
        assert h["x-content-type-options"] == "nosniff"
        assert "content-disposition" not in h

    async def test_delivery_attachment_forces_download(self, client, factory,
                                                        project, auth):
        aid = await factory.asset(name="logo", data=PNG, mime="image/png",
                                  delivery="attachment")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        cd = _hdrs(r)["content-disposition"]
        assert cd.startswith("attachment; "), cd
        assert "logo.png" in cd

    async def test_non_bitmap_forces_attachment_even_when_inline(
        self, client, factory, project, auth
    ):
        """⚠️ 承重：`or not is_bitmap_mime(mime)` 那一半承载 XSS 防线。

        嗅探只读前 256 字节，所以「空白填充 + `<script>`」被判成 text/plain
        而进不了脚本类 denylist。改成 `startswith('image/')` 同样过（text/plain
        本来就不是 image/），但**改回前缀判定**会让 svg 那一支失守（见下条）。
        先 assert 头存在，否则「没发头」会被判成通过（短路恒真）。
        """
        aid = await factory.asset(name="doc", data=PDF, mime="application/pdf",
                                  delivery="inline")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        h = _hdrs(r)
        cd = h.get("content-disposition")
        assert cd is not None, f"非位图必须强制下载，实际头：{h}"
        assert cd.startswith("attachment; "), cd

    async def test_whitespace_padded_html_asset_forces_attachment(
        self, client, factory, project, auth
    ):
        """mime 判成 text/plain 的脚本载荷同样强制下载（ sniff 只读 256 字节）。"""
        aid = await factory.asset(name="pad", data=WS_PADDED_HTML,
                                  mime="text/plain", delivery="inline")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        h = _hdrs(r)
        assert h["content-type"] == "text/plain"
        cd = h.get("content-disposition")
        assert cd is not None, f"脚本类载荷必须强制下载，实际头：{h}"
        assert cd.startswith("attachment; "), cd

    async def test_svg_mime_is_not_treated_as_bitmap(self, client, factory,
                                                     project, auth):
        """判据是**白名单**不是前缀：`image/svg+xml` 不得内联下发。

        nosniff 只禁止「纠正 CT」，不禁止「按 CT 执行 SVG 里的 script」。
        这行数据 API 造不出来（svg 在 denylist 里），只有直改库能造 ——
        但预览端点与免认证的 mock 端点读的是同一批字段，判据必须只有一份。
        """
        aid = await factory.asset(name="evil", data=b"<svg/>",
                                  mime="image/svg+xml", delivery="inline")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        h = _hdrs(r)
        assert h["content-type"] == "image/svg+xml"
        cd = h.get("content-disposition")
        assert cd is not None, f"svg 不得内联下发，实际头：{h}"
        assert cd.startswith("attachment; "), cd

    async def test_dirty_mime_degrades_not_500(self, client, factory, project,
                                               auth):
        """脏 mime（含 CRLF）出库再净化：CT 降级成 octet-stream，绝不 500。"""
        aid = await factory.asset(name="crlf", data=PNG,
                                  mime="image/png\r\nX-Injected: 1")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        h = _hdrs(r)
        assert h["content-type"] == "application/octet-stream"
        # 注入的那一行不能作为独立响应头出现
        assert "x-injected" not in h
        cd = h.get("content-disposition")
        assert cd is not None, "降级后的 mime 不是位图 → 必须强制下载"

    async def test_dirty_filename_400_not_500(self, client, factory, project,
                                              auth):
        aid = await factory.asset(name="ctl", data=PNG, mime="image/png",
                                  filename="a\r\nb.png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, r.text
        assert r.json()["message"] == SPEC_META_CORRUPT

    async def test_cjk_filename_yields_ascii_only_header(self, client, factory,
                                                          project, auth):
        """中文名：头值必须**纯 ASCII**。CJK 在 h11 是 500、拉丁1 是畸形头。"""
        aid = await factory.asset(name="cjk", data=PNG, mime="image/png",
                                  delivery="attachment",
                                  filename="头像.png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        cd = _hdrs(r)["content-disposition"]
        cd.encode("ascii")  # 抛异常即失败（ASCII 化是本条的判据）
        assert cd.startswith("attachment; "), cd
        assert "filename*=UTF-8''" in cd, cd

    async def test_dirty_delivery_cannot_escape_or_reach_the_header(
        self, client, factory, project, auth
    ):
        """⚠️ 「不透传 row.delivery」有**两个**独立后果，这里断第二个。

        `content_disposition(filename, delivery)` 对 delivery 走白名单，脏值
        抛 ValueError —— 而全仓只注册 AppError，抛出去就是 500 逃逸。所以只要
        有一处把 `row.delivery` 传进去，**一行脏数据就能把预览端点打成 500**。
        （第一个后果是安全侧的：非位图可从「强制下载」退化成 inline。）
        本条的判据因此是「200 + attachment」两件事，缺一即红。
        """
        aid = await factory.asset(name="dirty-delivery", data=PDF,
                                  mime="application/pdf",
                                  delivery="inline\nX")  # 列宽 String(10)，脏值要放得下
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        h = _hdrs(r)
        assert "x-injected" not in h, h
        cd = h.get("content-disposition")
        assert cd is not None and cd.startswith("attachment; "), h

    async def test_corrupt_base64_400(self, client, factory, project, auth):
        aid = await factory.asset(name="badb64", data=PNG,
                                  content_b64="!!!not-base64!!!")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, r.text
        assert r.json()["message"] == SPEC_BODY_CORRUPT

    async def test_unknown_kind_is_400_not_empty_200(self, client, factory,
                                                     project, auth):
        """⚠️ 不变式：不允许「看不懂的 kind 参与语义决策」。

        content_b64 为 NULL 时 `decode_asset("")` 给 **200 + 0 字节**，
        前端预览卡拿到一张坏图、没有任何信号让用户重传。
        """
        aid = await factory.asset(name="weird", data=PNG, kind="weird",
                                  mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, r.text
        assert r.json()["message"] == SPEC_KIND_CORRUPT

    async def test_url_asset_returns_pointer(self, client, factory, project,
                                            auth):
        url = "https://cdn.example.com/a.png?access_token=SECRET"
        aid = await factory.asset(name="ext", kind="url", url=url)
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.json() == {"kind": "url", "url": url}

    async def test_preview_endpoint_never_fetches_url_asset(
        self, client, factory, project, auth
    ):
        """起**真** HTTP server 计数：URL 型只回指针，服务端一次都不去访问。"""
        hits: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 的约定名
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(PNG)

            def log_message(self, *a):  # 静音
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            url = f"http://127.0.0.1:{port}/logo.png"
            aid = await factory.asset(name="live", kind="url", url=url)
            eid = await factory.example(response_format="asset",
                                        response_body=f"asset:{aid}")
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 200, r.text
            assert r.json() == {"kind": "url", "url": url}
            # 给在途的连接一点时间：判据是「一次都没发生」，不是「还没发生」
            th.join(0.1)
            assert hits == [], f"服务端代抓了 URL 型资源：{hits}"
        finally:
            srv.shutdown()
            srv.server_close()

    async def test_missing_asset_404(self, client, factory, project, auth):
        eid = await factory.example(response_format="asset",
                                    response_body="asset:987654")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 404, r.text
        m = ASSET_GONE_RE.match(r.json()["message"])
        assert m and m.group(1) == "987654", r.text

    async def test_cross_project_asset_404_same_message(self, client, factory,
                                                        project, session,
                                                        auth):
        """跨项目引用与「引用一个不存在的 id」必须给**同形**的 404。

        ⚠️ 上一版这条把同一个请求发了两遍（`cross` 与 `gone` 是同一个 URL），
        于是「两者 message 相同」这个判据恒真 —— 断言看起来在守「不区分」这条
        不变式，实际什么都没验。这里改成两个**真正不同**的情形，
        并比对「除 id 外逐字相同」。
        """
        f2 = _Factory(session, await _seed_project(session, "prevassets"))
        aid = await f2.asset(name="theirs", data=PNG, mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        cross = await _get(client, project.id, eid, auth)
        missing_eid = await factory.example(response_format="asset",
                                            response_body="asset:987654")
        gone = await _get(client, project.id, missing_eid, auth)
        assert cross.status_code == gone.status_code == 404, (cross.text, gone.text)
        m = ASSET_GONE_RE.match(cross.json()["message"])
        assert m and m.group(1) == str(aid), cross.text
        # 逐字相等（id 不同也要相等）—— 差异必须**只**在那个点名的 id 上
        assert cross.json()["message"].replace(
            f"#{aid} ", "#<ID> ") == gone.json()["message"].replace(
            "#987654 ", "#<ID> "), (cross.json(), gone.json())

    @pytest.mark.parametrize("body", [
        "asset:abc", "asset:0", "asset:007", "asset:12 后面还有字",
        "asset:${vars.bank.avatar_id}", "asset:12\nasset:13", "asset:",
        "xasset:12", "ASSET:12",
    ])
    async def test_malformed_ref_400(self, client, factory, project, auth, body):
        """v1 只认**静态数字**且必须整串（D12）；插值引用一律拒。"""
        eid = await factory.example(response_format="asset",
                                    response_body=body)
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, (body, r.text)
        assert r.json()["message"] == SPEC_ASSET_REF_MSG, (body, r.text)

    async def test_ref_with_surrounding_whitespace_accepted(self, client,
                                                            factory, project,
                                                            auth):
        """前后空白允许（`\\s*`），它与 `${…}` 插值不是一回事。"""
        aid = await factory.asset(name="pad", data=PNG, mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"  asset:{aid}\n")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG


# ---------------------------------------------------------------------------
# 非图片格式
# ---------------------------------------------------------------------------


class TestNonBinaryFormat:
    @pytest.mark.parametrize("fmt", ["json", "xml", "html", "text", None, ""])
    async def test_not_an_image_response(self, client, factory, project, auth,
                                         fmt):
        eid = await factory.example(response_format=fmt,
                                    response_body='{"a":1}')
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 400, r.text
        assert r.json()["message"] == SPEC_NOT_IMAGE_FMT

    async def test_format_case_insensitive(self, client, factory, project,
                                           auth):
        """库里存大写 `IMAGE`（手改库/导入）也要能解，不该 400。"""
        eid = await factory.example(response_format="IMAGE",
                                    response_body=_b64(PNG))
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert r.content == PNG


# ---------------------------------------------------------------------------
# 白盒：handler 自己发的那几个头
# ---------------------------------------------------------------------------


class TestHandlerOwnSecurityHeaders:
    """⚠️ **为什么这几条必须绕过 HTTP 直调 handler**（变异实测发现的坑）

    `SecurityHeadersMiddleware`（`app/main.py:55`）给**每一条非 `/mock/` 响应**
    注入 `x-content-type-options: nosniff`，而且它在 handler 已经发过同名头时
    是**删掉 handler 的再补自己的**（`main.py:91-94`）。于是在 HTTP 层断言
    「响应里有 nosniff」，**删掉 handler 里那一行照样全绿** ——
    变异 M01/M14 实测 ESCAPED。这正是本项目登记过的形态：断言看起来在守某条
    不变量、实际什么都没验（守它的是另一个文件）。

    `/mock/*` 那一侧 middleware **明确跳过**（`main.py:78`），所以 mock 端点
    里的 nosniff 是唯一一份、必须自己发 —— 同一个头在两个地方的重要性完全不同，
    这就是为什么「handler 自己发」这件事要单独钉住，而不是靠 HTTP 层断言蒙混。

    直调 handler 也顺带把「中间件改配置」与「handler 忘了发」这两类退化分开：
    前者 HTTP 层断得到，后者只有这里断得到。
    """

    @staticmethod
    async def _resp(session, project, example_id):
        from app.routers.assets import example_image as handler

        return await handler(project=project, example_id=example_id,
                             session=session)

    @staticmethod
    def _low(resp) -> dict:
        return {k.lower(): v for k, v in resp.headers.items()}

    async def test_image_branch_sets_nosniff_itself(self, session, factory,
                                                     project):
        eid = await factory.example(response_format="image",
                                    response_body=_b64(PNG))
        h = self._low(await self._resp(session, project, eid))
        assert h.get("x-content-type-options") == "nosniff", h
        assert h["content-type"] == "image/png"

    async def test_asset_branch_sets_nosniff_itself(self, session, factory,
                                                    project):
        aid = await factory.asset(name="nd", data=PNG, mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        h = self._low(await self._resp(session, project, eid))
        assert h.get("x-content-type-options") == "nosniff", h


# ---------------------------------------------------------------------------
# 不变式：同一份损坏数据，两个端点必须给同一类判定
# ---------------------------------------------------------------------------


class TestFailClosedParity:
    """规则逐条写会漏；这条**一网打尽**：新增任何一类脏数据都会自动进矩阵。

    口径：`/raw` 与本端点对同一行 Asset 必须给出**同一类判定**
    （400 或 200）。不一致意味着用户在一个界面看到「能预览」、在另一个看到
    「重传」，而两处真相只有一个。
    """

    DIRTY = [
        ("unknown-kind", dict(kind="weird", data=PNG, mime="image/png")),
        ("corrupt-b64", dict(data=PNG, content_b64="!!!")),
        ("null-b64", dict(data=None, content_b64=None)),
        ("dirty-mime", dict(data=PNG, mime="image/png\r\nX: 1")),
        ("dirty-filename", dict(data=PNG, mime="image/png",
                                filename="a\r\nb.png")),
        # ⚠️ 这一类是本任务补上的第五类：url 型但地址为空。原实现下
        # 两个预览端点都回 `{"kind":"url","url":null}`（200），
        # 而 mock 端点对同一行是受控 500 —— 「两处真相只有一个」被破坏。
        # 放进矩阵而不是单写一条，就是为了让这**一类**永远进得来。
        ("null-url", dict(kind="url", url=None)),
        ("blank-url", dict(kind="url", url="   \t ")),
        ("clean-bitmap", dict(data=PNG, mime="image/png")),
        ("clean-pdf-inline", dict(data=PDF, mime="application/pdf",
                                  delivery="inline")),
        ("svg-inline", dict(data=b"<svg/>", mime="image/svg+xml",
                            delivery="inline")),
    ]

    @pytest.mark.parametrize("label,kwargs", DIRTY, ids=[d[0] for d in DIRTY])
    async def test_raw_and_image_agree_on_every_dirty_row(
        self, client, factory, project, auth, label, kwargs
    ):
        aid = await factory.asset(name=f"p{label}", **kwargs)
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        image = await _get(client, project.id, eid, auth)
        raw = await client.get(
            f"/api/v1/projects/{project.id}/assets/{aid}/raw", headers=auth)
        assert image.status_code == raw.status_code, (
            f"[{label}] 预览端点 {image.status_code} vs /raw {raw.status_code}"
            f"（{image.text} / {raw.text}）")
        if image.status_code == 200:
            assert image.content == raw.content, f"[{label}] 字节不一致"


# ---------------------------------------------------------------------------
# 不变式：与运行时共用同一份解析（规格 §6）
# ---------------------------------------------------------------------------


class TestSharedParser:
    """端点判定必须**逐条等于**共享解析层的判定。

    这里 import `asset_response` 不是「拿判据和被测模块比」：判据是
    **「两者必须一致」这条不变式**，共享解析是这条不变式的另一端。
    端点若自己写了第四份解析，矩阵里总有一条会分叉。
    """

    BODIES = [
        _b64(PNG),
        f"data:image/png;base64,{_b64(PNG)}",
        f"data:image/png;base64,{_b64(JPEG)}",
        f"data:image/jpeg;base64,{_b64(PNG)}",   # 声明与字节不符
        "",
        "   ",
        None,
        "%%%",
        "中文",
        "data:image/png,AAAA",
        f"data:image/png;base64,{_b64(WS_PADDED_HTML)}",
        f"data:image/svg+xml;base64,{_b64(b'<svg onload=1/>')}",
        _b64(_png_of_size(MAX_OK)),
        _b64(_png_of_size(MAX_REJECT)),
        " " * 90000 + _b64(PNG),
        _b64(PNG)[:20],                        # 截断的 base64
    ]

    @pytest.mark.parametrize("body", BODIES, ids=[repr(b)[:24] for b in BODIES])
    async def test_verdict_matches_shared_parser_for_every_body(
        self, client, factory, project, auth, body
    ):
        from app.services.asset_response import parse_image_body

        eid = await factory.example(response_format="image",
                                    response_body=body)
        r = await _get(client, project.id, eid, auth)
        try:
            ir = parse_image_body(body)
            expect_status, expect_ct = 200, ir.mime
        except ValueError as e:
            expect_status, expect_ct, expect_msg = 400, None, str(e)
        if expect_status == 200:
            assert r.status_code == 200, (repr(body)[:40], r.text)
            assert _hdrs(r)["content-type"] == expect_ct
            assert r.content == parse_image_body(body).data
        else:
            assert r.status_code == 400, (repr(body)[:40], r.text)
            assert r.json()["message"] == expect_msg, r.text

    REFS = ["asset:1", "asset:12", " asset:12\n", "asset:0", "asset:abc",
            "asset:12 后", "asset:${x}", "ASSET:12", "", None,
            "asset:999999999999999999999"]

    @pytest.mark.parametrize("body", REFS, ids=[repr(b) for b in REFS])
    async def test_ref_verdict_matches_shared_parser(self, client, factory,
                                                     project, auth, body):
        from app.services.asset_response import parse_redirect_body

        eid = await factory.example(response_format="asset",
                                    response_body=body)
        r = await _get(client, project.id, eid, auth)
        try:
            ref = parse_redirect_body(body)
        except ValueError as e:
            assert r.status_code == 400, (body, r.text)
            assert r.json()["message"] == str(e), r.text
            return
        # 解析成功：资源不存在（本项目没有 id=1/12 之外的资产）→ 404 同一句
        assert r.status_code in (200, 404), (body, r.text)
        if r.status_code == 404:
            m = ASSET_GONE_RE.match(r.json()["message"])
            assert m and int(m.group(1)) == ref.asset_id, r.text


# ---------------------------------------------------------------------------
# 第三关（测试工程师）：等价类 / 边界值，覆盖规格 §10.1 矩阵之外
# ---------------------------------------------------------------------------


class TestBoundaryEquivalence:
    """这些形态**不在**规格 §10.1 的用例表里，是按等价类 / 边界值自己补的。

    挑它们的标准：每一类都对应一种**用户真的会写出来**的 body，且不同的类
    必须落到**不同的判定**上。把它们放进一个参数化用例里，是因为
    「N 个形态 → 各自的判定」这件事写 N 条断言就要人工对照 N 次，
    而对照漏一次就是一条假保证。
    """

    async def test_cross_format_body_is_not_silently_accepted(
        self, client, factory, project, auth
    ):
        """**跨格式串扰**：格式与 body 对不上时必须 400，不能按另一套解析放行。

        四个方向各来一个。这是最容易出「同一个 body 在两个格式下都能 200」
        的地方 —— 比如 asset 格式的 body 若也走 `parse_image_body`，
        `asset:12` 会解不出字节；若 image 格式的 body 若也走
        `parse_redirect_body`，则一张真图会被当成引用。
        """
        aid = await factory.asset(name="x", data=PNG, mime="image/png")
        cases = [
            ("asset", f"data:image/png;base64,{_b64(PNG)}"),  # 图字节写在 asset 格式
            ("asset", _b64(PNG)),                              # 裸 base64 同理
            ("image", f"asset:{aid}"),                         # 引用写在 image 格式
            ("image", f"asset:{aid} 后面还有字"),
        ]
        for fmt, body in cases:
            eid = await factory.example(response_format=fmt,
                                        response_body=body)
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 400, (fmt, body[:24], r.status_code, r.text)
            # 两个方向的文案分别来自两个解析层的规格 §9 逐字值
            msg = r.json()["message"]
            if fmt == "asset":
                assert msg == SPEC_ASSET_REF_MSG, (body[:24], r.text)
            else:
                assert msg == SPEC_INVALID_BASE64, (body[:24], r.text)

    async def test_empty_url_asset_is_400_on_both_preview_endpoints(
        self, client, factory, project, auth
    ):
        """第五类脏数据：url 型但地址为空/纯空白 → 两个预览端点都给 400。

        断言**两个端点都断**（而不是只断本端点）：这条不变式说的是
        「同一份损坏数据不许在一个端点 200、另一个报错」，只断一边就漏掉
        「两边都 200」这个更坏的情形 —— 前端只会拿到一个点不动的链接。
        """
        for label, url in (("null", None), ("blank", "   \t ")):
            aid = await factory.asset(name=f"u{label}", kind="url", url=url)
            eid = await factory.example(response_format="asset",
                                        response_body=f"asset:{aid}")
            image = await _get(client, project.id, eid, auth)
            raw = await client.get(
                f"/api/v1/projects/{project.id}/assets/{aid}/raw", headers=auth)
            for name, r in (("image", image), ("/raw", raw)):
                assert r.status_code == 400, (label, name, r.status_code, r.text)
                assert r.json()["message"] == SPEC_URL_CORRUPT, (label, name, r.text)

    async def test_non_empty_dirty_url_still_returned_verbatim(
        self, client, factory, project, auth
    ):
        """反向钉住：判据只查「空」，别把形态古怪的**非空**地址也拒了。

        这条是上一条的**对照面**。只写上一条的话，把判据改成「任何非 http
        开头的地址都拒」也能全绿 —— 而那会把一批手写/迁移来的合法地址挡在
        预览之外（mock 端点对这类地址也只查空与畸形，不是查 scheme）。
        """
        url = "https://cdn.example.com:8443/deep/path.png?x=1&y=2#frag"
        aid = await factory.asset(name="odd-but-real", kind="url", url=url)
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        # 原样：脱敏了就跳不动，指针必须与库里那一字不差
        assert r.json() == {"kind": "url", "url": url}

    @pytest.mark.parametrize("label,url", [
        ("javascript", "javascript:alert(1)"),
        ("data-uri", "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="),
        ("protocol-relative", "//evil.example.com/a.png"),
        ("no-scheme", "notaurl?access_token=SECRET"),
        ("scheme-only", "https:cdn.example.com/a.png"),
    ], ids=lambda v: v if isinstance(v, str) else v)
    async def test_dangerous_scheme_url_is_400_on_both_endpoints(
        self, client, factory, project, auth, label, url
    ):
        """复审 I-1：指针会变成 `<a :href>`，**渲染在平台域名下**。

        上一版只查「空」，理由写的是「url 只进 JSON 体、不进任何头，
        畸形地址只是点不开」—— **漏了第二跳**：脏行 `javascript:alert(1)`
        的后果是**点击即执行**，不是「点不开」。

        五个形态都是 `urlsplit` 能解析但**没有 netloc**（或 scheme 为空）的，
        所以 `url_unparseable` 恰好覆盖它们 —— 不必新造判据。
        两个端点都断：只断一边就留下「一个界面说不行、另一个给链接」。
        """
        aid = await factory.asset(name=f"x{label}", kind="url", url=url)
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        image = await _get(client, project.id, eid, auth)
        rawr = await client.get(
            f"/api/v1/projects/{project.id}/assets/{aid}/raw", headers=auth)
        for name, r in (("image", image), ("/raw", rawr)):
            assert r.status_code == 400, (label, name, r.status_code, r.text)
            assert r.json()["message"] == SPEC_URL_CORRUPT, (label, name, r.text)
            # 危险地址绝不能出现在响应体里（哪怕是 JSON 形式）
            assert "javascript" not in r.text.lower(), (label, name, r.text)

    async def test_url_pointer_is_json_not_bytes(self, client, factory,
                                                 project, auth):
        """URL 型回的是 **JSON 指针**，前端据此判形态。

        断「Content-Type 是 json」而不是「r.json() 能解」：后者在
        Content-Type 写错时也可能成立（httpx 有时仍按内容解），
        而前端 `readExampleImagePayload` 依赖的就是这个头。
        """
        aid = await factory.asset(
            name="ptr", kind="url", url="https://cdn.example.com/a.png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        r = await _get(client, project.id, eid, auth)
        assert r.status_code == 200, r.text
        assert _hdrs(r)["content-type"].startswith("application/json")
        # 且**不含**任何图片类 CT：否则前端会误走「渲染成图」那一支，
        # 拿一段 JSON 去 createObjectURL 当图片
        assert "image/" not in _hdrs(r)["content-type"]

    async def test_refs_to_an_asset_that_became_a_url(self, client, factory,
                                                      project, auth):
        """**形态漂移**：同一行资源的 kind 被改过之后，引用它的模板怎么判。

        场景是真实的：`PUT /assets/{id}` 允许 upload ↔ url 互转，而
        `asset_refs` 派生列**不会**因此变化 —— 引用照样在，但指向的东西换了形态。
        这里断的是「换形态后预览端点给的是**指针**而不是字节」，
        即判据来自**当前那一行**而不是引用建立时的快照。
        """
        aid = await factory.asset(name="flip", data=PNG, mime="image/png")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        before = await _get(client, project.id, eid, auth)
        assert before.status_code == 200 and before.content == PNG

        # 直改库模拟「转成 url 型」（走 PUT 还要过 name 校验，直接写最省）
        row = (await factory.session.get(Asset, aid))
        row.kind, row.url, row.content_b64 = "url", "https://cdn.example.com/b.png", None
        await factory.session.commit()

        after = await _get(client, project.id, eid, auth)
        assert after.status_code == 200, after.text
        assert after.json() == {"kind": "url",
                                "url": "https://cdn.example.com/b.png"}

    async def test_empty_b64_asset_is_bytes_not_error(
        self, client, factory, project, auth
    ):
        """空 base64 给的是 **200 + 0 字节**，不是 400。

        这一条是**钉住既有契约**，不是我在主张「0 字节合法」。
        事实：两个预览端点与 mock 端点都写 `decode_asset(row.content_b64 or "")`，
        所以 NULL 与 `""` 在下游**不可区分**，而 `b64decode("")` 给 `b""`。
        于是「NULL 的 upload」不是损坏数据，是**一个 0 字节的资源**。

        为什么值得钉：前一条判据（第三种 kind fail-closed）里那句
        「`content_b64` 为 NULL 时 `decode_asset("")` 给 200 + 0 字节、
        用户拿不到任何信号」正是这个 0 字节形态 —— 它在那条里是**症状**，
        在这里是**契约**。两条一起读才不会自相矛盾：那一条靠 **kind** 不可知
        来 fail-closed；这一条钉的是 kind 已知（upload）时的**正常**字节路径。

        断言三个端点对同一行一致（预览 / `/raw` / 且都要 200 + 空体）：
        一致性由「口径只有一份」保证，不是三处各判一次。
        """
        for label, raw in (("empty-str", ""), ("null", None)):
            aid = await factory.asset(name=f"z{label}", data=None,
                                      content_b64=raw)
            eid = await factory.example(response_format="asset",
                                        response_body=f"asset:{aid}")
            image = await _get(client, project.id, eid, auth)
            rawr = await client.get(
                f"/api/v1/projects/{project.id}/assets/{aid}/raw", headers=auth)
            assert image.status_code == rawr.status_code == 200, (
                label, image.status_code, rawr.status_code, image.text)
            assert image.content == rawr.content == b"", (label, image.content)

    async def test_corrupt_b64_is_400_whereas_empty_is_200(
        self, client, factory, project, auth
    ):
        """上一条的**对照面**：非法的 base64 必须 400。

        只写「空 → 200」的话，把 `decode_asset` 换成「任何异常都返回 b""」
        也全绿 —— 那正是「坏数据静默变空文件」这条路径。两条成对，
        判据才真的是「能解码就发字节，不能解码就报错」，而不是「总不发错」。
        """
        aid = await factory.asset(name="bad", data=PNG, content_b64="@@@@")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        image = await _get(client, project.id, eid, auth)
        rawr = await client.get(
            f"/api/v1/projects/{project.id}/assets/{aid}/raw", headers=auth)
        for name, r in (("image", image), ("/raw", rawr)):
            assert r.status_code == 400, (name, r.status_code, r.text)
            assert r.json()["message"] == SPEC_BODY_CORRUPT, (name, r.text)

    async def test_example_id_zero_and_negative_are_404_not_500(
        self, client, factory, project, auth
    ):
        """路径参数越界：0 / -1 / 超大值都必须 404，**不能 500**。

        `example_id: int` 由 FastAPI 转换，`-1` 能过转换；不查就是
        「查不到 → None → 404」，但如果哪天有人把它塞进某个 `except`
        分支就会变成 500。这条钉的是「不存在的 id 一律 404 且文案逐字相同」。
        """
        for eid in (0, -1, 2 ** 62):
            r = await _get(client, project.id, eid, auth)
            assert r.status_code == 404, (eid, r.status_code, r.text)
            assert EXAMPLE_GONE_RE.match(r.json()["message"]), (eid, r.text)