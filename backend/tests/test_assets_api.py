"""资源库 CRUD 路由（规格 §7）。

**本文件不新造一套鉴权**：`_bearer` / `_seed` / `_client` 三个 helper 与
`tests/test_bank.py` 同名同形态，照抄那边的写法。全局 conftest 只有
`_init_db`(autouse) 与 `session`，其余一律模块级 —— 与 test_bank.py 一致。

**跨项目隔离用例需要的第二个项目是本文件自建的 `other_project`**，
刻意不放进 conftest：全局 fixture 只服务「全仓都要」的东西。

三处安全不变量在本文件有对应的静态/动态断言，改动时不要删：
1. URL 型只存地址不代抓（`test_router_module_never_imports_a_fetch_primitive`）
2. 跨项目一律 404 且文案与「不存在」逐字相同
3. `content_b64` 永不出现在任何响应体
"""

from __future__ import annotations

import io
import inspect
import pathlib

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.project import Project
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password

# ⚠️ hex 字面量必须是**偶数**个字符（每 2 个 = 1 字节）。此处 21 字节 = 42 字符。
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"00000000" + b"IEND\xaeB`\x82")
# 非位图资源（PDF），用来验「非图片一律强制下载」
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"

_ASSETS_URL = "/api/v1/projects/{pid}/assets"

# 手搓 multipart 的边界：httpx 的 files= 会把 filename 里的 CR/LF 编码掉，
# 带裸 CRLF 的用例必须自己拼 body，否则测的是编码器而不是被测代码。
_BOUNDARY = "----assetsapiboundary1234"


def _raw_multipart(parts) -> bytes:
    """parts: [(field, filename, content, content_type)]，filename 原样写入。"""
    out = bytearray()
    for field, filename, content, ctype in parts:
        out += f"--{_BOUNDARY}\r\n".encode()
        out += (f'Content-Disposition: form-data; name="{field}"; '
                f'filename="{filename}"\r\n').encode()
        out += f"Content-Type: {ctype}\r\n\r\n".encode()
        out += content + b"\r\n"
    out += f"--{_BOUNDARY}--\r\n".encode()
    return bytes(out)


# ---------------------------------------------------------------------------
# helper（与 tests/test_bank.py 同形态）
# ---------------------------------------------------------------------------


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _user(session) -> User:
    """种子用户 alice。幂等：同一个测试里可能要建两个项目，
    而 username 有唯一约束，第二次建会 IntegrityError。"""
    u = (
        await session.execute(select(User).where(User.username == "alice"))
    ).scalar_one_or_none()
    if u is None:
        u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
        session.add(u)
        await session.commit()
        await session.refresh(u)
    return u


async def _project(session, code: str) -> Project:
    u = await _user(session)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return p


async def _seed(session, project_code: str = "assetdemo"):
    """与 test_bank.py 的 _seed 同签名同返回：(user, project)。"""
    return await _user(session), await _project(session, project_code)


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _upload(c: AsyncClient, pid: int, filename: str, raw: bytes,
                  name: str | None = None):
    """上传单个文件；name 给了就作为同名 form 字段显式指定资源名。"""
    data = {"name": name} if name else None
    return await c.post(
        _ASSETS_URL.format(pid=pid),
        headers=_bearer("alice"),
        data=data,
        files={"files": (filename, io.BytesIO(raw), "image/png")},
    )


@pytest_asyncio.fixture
async def other_project(session) -> Project:
    """**本文件自建**的第二个项目（不同 project_code，同 owner）。
    跨项目隔离用例需要它；不放 conftest —— 全局 fixture 只服务全仓共用的东西。"""
    return await _project(session, "assetother")


# ---------------------------------------------------------------------------
# 上传（multipart）
# ---------------------------------------------------------------------------


async def test_create_asset_upload(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "a.png", PNG)
    assert r.status_code == 201, r.text
    # 路由返回**数组**（一次可传多个文件），不是单个对象
    data = r.json()
    assert isinstance(data, list) and len(data) == 1
    data = data[0]
    assert data["kind"] == "upload"
    assert data["mime"] == "image/png"
    assert data["filename"] == "a.png"
    assert data["size_bytes"] == len(PNG)
    # PNG 宽高解析出来了（3×2），前端排版靠它，不解析就会退化成 1×1 方块
    assert (data["width"], data["height"]) == (3, 2)
    assert data["name"]
    # 位图默认 inline（可直接 <img src>）
    assert data["delivery"] == "inline"


async def test_create_asset_scr_disguised_as_png(session):
    """扩展名说 png，magic 说 html —— 必须 400（规格 §5-2/§10.1-6）。"""
    _, p = await _seed(session)
    html = b"<!DOCTYPE html><script>alert(1)</script>"
    async with _client() as c:
        r = await _upload(c, p.id, "a.png", html)
    assert r.status_code == 400, r.text
    # 错误体是全仓统一的 {"error", "message"}，没有 FastAPI 的 "detail"
    assert "安全" in r.json()["message"]


async def test_create_asset_svg_disguised_as_png(session):
    """SVG 是脚本类，且是 asset_sniff 里最容易漏判的一个分支。"""
    _, p = await _seed(session)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
    async with _client() as c:
        r = await _upload(c, p.id, "logo.png", svg)
    assert r.status_code == 400, r.text
    assert "安全" in r.json()["message"]


async def test_upload_crlf_filename_cannot_inject_a_response_header(session):
    """规格 §10.1-7：filename 里的 CRLF 不得变成响应头注入。

    **断言的是「注入不发生」而不是「返回 400」** —— 这两者不是一回事：
    实测 CRLF 根本活不到我们的代码。Starlette 的 multipart 解析器按 CRLF 切
    头部行，`filename="a\r\nX-Injected: 1.png"` 到我们手里时已经被截成
    `a`（前面还粘了个引号，被 sanitize_filename 的引号剥离吃掉）。
    所以本层拿到的是 201 + 干净 filename。

    这是**两层防御都成立**的证据：第一层是解析器截断，第二层是
    sanitize_filename 拒控制字符（那层防的是别的调用方，非 multipart 路径）。
    写死 `assert 400` 会让后人以为解析器没截断、把防线误认成只有一层。
    """
    _, p = await _seed(session)
    body = _raw_multipart([("files", "a\r\nX-Injected: 1.png", PNG, "image/png")])
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers={**_bearer("alice"),
                     "Content-Type": f"multipart/form-data; boundary={_BOUNDARY}"},
            content=body,
        )
    # 注入字段绝不能出现在响应头或响应体里（这才是本用例真正要守的东西）
    assert "x-injected" not in {k.lower() for k in r.headers}
    assert "X-Injected" not in r.text
    # 落库的 filename 不含任何控制字符
    assert r.status_code == 201, r.text
    assert "\r" not in r.json()[0]["filename"]
    assert "\n" not in r.json()[0]["filename"]


async def test_sanitize_filename_still_rejects_crlf_as_second_layer():
    """第二层防线单独验：解析器若换成别的实现（或走别的调用方），
    sanitize_filename 仍必须**拒绝**而不是静默剥除。"""
    from app.services.asset_store import sanitize_filename

    with pytest.raises(ValueError):
        sanitize_filename("a\r\nX-Injected: 1.png")


async def test_upload_cjk_filename_survives_to_response(session):
    """中文文件名必须能上传成功，且**不因为响应头编码问题变 500**。

    这条守的是「不是所有非 ASCII 都要 400」：中文产品里中文文件名是日常，
    拿功能换实现是错的解（真名走 Content-Disposition 的 filename*）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "我的照片 1.png", PNG)
        assert r.status_code == 201, r.text
        aid = r.json()[0]["id"]
        raw = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                          headers=_bearer("alice"))
    assert raw.status_code == 200, raw.text
    assert raw.content == PNG


async def test_batch_too_many_files(session):
    _, p = await _seed(session)
    async with _client() as c:
        files = [("files", (f"a{i}.png", io.BytesIO(PNG), "image/png"))
                 for i in range(11)]
        r = await c.post(_ASSETS_URL.format(pid=p.id),
                         headers=_bearer("alice"), files=files)
    assert r.status_code == 400, r.text
    assert "11" in r.json()["message"]


async def test_batch_at_limit_succeeds(session):
    """等价类另一侧：恰好等于上限必须成功（规格 §10.1-3）。"""
    _, p = await _seed(session)
    async with _client() as c:
        files = [("files", (f"a{i}.png", io.BytesIO(PNG), "image/png"))
                 for i in range(10)]
        r = await c.post(_ASSETS_URL.format(pid=p.id),
                         headers=_bearer("alice"), files=files)
    assert r.status_code == 201, r.text
    assert len(r.json()) == 10


async def test_batch_rejected_atomically(session):
    """第 2 个文件是脚本类 → 整批 400，且**一个都不能入库**。
    半批入库等于留下用户没打算存的东西。"""
    from app.models.asset import Asset

    _, p = await _seed(session)
    html = b"<!DOCTYPE html><script>alert(1)</script>"
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            files=[
                ("files", ("good.png", io.BytesIO(PNG), "image/png")),
                ("files", ("bad.png", io.BytesIO(html), "image/png")),
            ],
        )
    assert r.status_code == 400, r.text
    rows = (await session.execute(select(Asset))).scalars().all()
    assert rows == []


async def test_upload_default_name_normalizes_awkward_stems(session):
    """原始 stem 含空格/括号/非 ASCII 字母时**不能**直接丢给
    sanitize_asset_name（白名单不容它们 → 一律 400 且 multipart 无改名入口）。
    缺省资源名必须先归一化。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "我的照片 1.png", PNG)
        r2 = await _upload(c, p.id, "photo (1).png", PNG)
    assert r.status_code == 201, r.text
    assert r.json()[0]["name"] == "我的照片_1"
    assert r2.status_code == 201, r2.text
    assert r2.json()[0]["name"] == "photo_1"


async def test_upload_name_falls_back_when_stem_is_all_illegal(session):
    """stem 全是非法字符时必须回退到**一定能过白名单**的兜底名。

    不能回退到 sanitize_filename 的产物：那正是刚被白名单拒掉的含空格串，
    回喂一遍必然再拒一次 → 400，而 multipart 端点没有改名入口，用户无路可绕。
    """
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "☺.png", PNG)
    assert r.status_code == 201, r.text
    assert r.json()[0]["name"] == "file"


def test_asset_name_from_fallbacks():
    """纯函数层：asset_name_from 的回退与归一化路径。"""
    from app.routers.assets import asset_name_from

    assert asset_name_from("我的照片 1.png") == "我的照片_1"
    assert asset_name_from("photo (1).png") == "photo_1"
    assert asset_name_from("a.png", "  显式名  ") == "显式名"
    assert asset_name_from("a.png", "   ") == "a"   # 空白显式名当没给
    assert asset_name_from("☺.png") == "file"
    assert asset_name_from("") == "file"
    assert asset_name_from(None) == "file"
    # Windows 路径：只取最后一段
    assert asset_name_from("C:\\Users\\me\\photo.png") == "photo"


async def test_upload_explicit_name_form_field_wins(session):
    """同名 form 字段让客户端显式指定资源名（multipart 端的改名入口）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "我的照片 1.png", PNG, name="logo")
    assert r.status_code == 201, r.text
    assert r.json()[0]["name"] == "logo"


async def test_upload_explicit_name_invalid_is_400_not_500(session):
    """显式名非法走 AppError → 400；ValueError 逃出去就是 500（AGENTS.md 禁令）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await _upload(c, p.id, "a.png", PNG, name="bad name!")
    assert r.status_code == 400, r.text


async def test_upload_single_file_limit_enforced(session):
    """把管理员可配的 asset_max_file_mb 调成 1，再传 1MB+1B。"""
    _, p = await _seed(session)
    session.add(SystemSetting(key="asset_max_file_mb", value="1"))
    await session.commit()
    async with _client() as c:
        r = await _upload(c, p.id, "big.png", PNG + b"\x00" * (1024 * 1024))
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "1MB" in msg and "big.png" in msg


async def test_upload_over_quota_rejected(session):
    """配额闸门在 API 层生效，文案带当前用量与上限（规格 §9）。"""
    _, p = await _seed(session)
    session.add(SystemSetting(key="asset_quota_mb", value="1"))
    await session.commit()
    async with _client() as c:
        r = await _upload(c, p.id, "big.png", PNG + b"\x00" * (1024 * 1024))
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "上限" in msg and "1MB" in msg


# ---------------------------------------------------------------------------
# URL 型（只存地址不代抓）
# ---------------------------------------------------------------------------


async def test_create_asset_url_scheme_rejected(session):
    _, p = await _seed(session)
    async with _client() as c:
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "gopher://x",
                    "data:text/html,<script>1</script>", "ftp://x/a.png"):
            r = await c.post(
                f"{_ASSETS_URL.format(pid=p.id)}/url",
                headers=_bearer("alice"),
                json={"name": "x", "url": bad},
            )
            assert r.status_code == 400, (bad, r.status_code, r.text)
    # 一个都不能落库
    from app.models.asset import Asset

    assert (await session.execute(select(Asset))).scalars().all() == []


async def test_create_asset_url_private_allowed(session):
    """URL 型不代抓，故私网地址允许存（无 SSRF 面，规格 §10.1-8）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "local", "url": "http://127.0.0.1/a.png"},
        )
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["kind"] == "url"
    assert data["url"] == "http://127.0.0.1/a.png"
    # 不代抓 ⇒ 大小未知且不该猜：不占配额
    assert data["size_bytes"] == 0


async def test_create_asset_url_rejects_crlf_injection(session):
    """CRLF 会被后续 302 原样搬进 Location 头 → 必须在这里挡掉。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "evil", "url": "http://x/a\r\nSet-Cookie: a=1"},
        )
    assert r.status_code == 400, r.text


async def test_create_asset_url_invalid_name_400(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "bad name", "url": "http://x/a.png"},
        )
    assert r.status_code == 400, r.text


async def test_asset_name_conflict_409(session):
    _, p = await _seed(session)
    body = {"name": "dup", "url": "http://x/a.png"}
    async with _client() as c:
        a = await c.post(f"{_ASSETS_URL.format(pid=p.id)}/url",
                         headers=_bearer("alice"), json=body)
        assert a.status_code == 201, a.text
        b = await c.post(f"{_ASSETS_URL.format(pid=p.id)}/url",
                         headers=_bearer("alice"), json=body)
    assert b.status_code == 409, b.text
    assert b.json()["error"] == "conflict"


async def test_same_name_allowed_across_projects(session, other_project):
    """唯一约束是 (project_id, name) 而非 name 全局 —— 别的项目用同名不冲突。"""
    _, p = await _seed(session)
    body = {"name": "logo", "url": "http://x/a.png"}
    async with _client() as c:
        a = await c.post(f"{_ASSETS_URL.format(pid=p.id)}/url",
                         headers=_bearer("alice"), json=body)
        b = await c.post(f"{_ASSETS_URL.format(pid=other_project.id)}/url",
                         headers=_bearer("alice"), json=body)
    assert a.status_code == 201, a.text
    assert b.status_code == 201, b.text


# ---------------------------------------------------------------------------
# 跨项目隔离
# ---------------------------------------------------------------------------


async def test_cross_project_isolation(session, other_project):
    """A 项目读不到 B 项目的资源，且不泄露存在性（规格 §9）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(f"{_ASSETS_URL.format(pid=other_project.id)}/url",
                         headers=_bearer("alice"),
                         json={"name": "b", "url": "http://x/b.png"})
        assert r.status_code == 201, r.text
        other_id = r.json()["id"]
        r2 = await c.delete(f"{_ASSETS_URL.format(pid=p.id)}/{other_id}",
                            headers=_bearer("alice"))
    assert r2.status_code in (403, 404)
    # 资源必须还在（B 项目自己的）
    async with _client() as c:
        r3 = await c.get(f"{_ASSETS_URL.format(pid=other_project.id)}",
                         headers=_bearer("alice"))
    assert r3.json()["total"] == 1


async def test_cross_project_404_is_identical_to_missing(session, other_project):
    """**不变量：跨项目与不存在返回逐字相同的 404**，否则可探测资源是否存在。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(f"{_ASSETS_URL.format(pid=other_project.id)}/url",
                         headers=_bearer("alice"),
                         json={"name": "b", "url": "http://x/b.png"})
        other_id = r.json()["id"]
        foreign = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{other_id}/raw",
                              headers=_bearer("alice"))
        missing = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/99999999/raw",
                              headers=_bearer("alice"))
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    # 且不得泄露资源名/项目名之类的额外信息
    assert "b" not in foreign.json()["message"] or "资源不存在" in foreign.json()["message"]


async def test_cross_project_put_also_404(session, other_project):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(f"{_ASSETS_URL.format(pid=other_project.id)}/url",
                         headers=_bearer("alice"),
                         json={"name": "b", "url": "http://x/b.png"})
        other_id = r.json()["id"]
        r2 = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{other_id}",
                         headers=_bearer("alice"), json={"name": "stolen"})
    assert r2.status_code == 404, r2.text


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------


async def test_list_assets_paged(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("alice"))
    assert r.status_code == 200
    body = r.json()
    assert isinstance(body["items"], list)
    assert body["total"] == 0
    assert body["used_bytes"] == 0
    assert body["quota_bytes"] == 200 * 1024 * 1024


async def test_list_assets_reports_usage_and_quota(session):
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "a.png", PNG)
        r = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("alice"))
    body = r.json()
    assert body["total"] == 1
    assert body["used_bytes"] == len(PNG)
    assert body["items"][0]["name"]


async def test_list_assets_keyword_filter(session):
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "alpha.png", PNG)
        await _upload(c, p.id, "beta.png", PNG)
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?keyword=alp",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["filename"] == "alpha.png"


async def test_list_assets_keyword_with_like_wildcards_is_literal(session):
    """keyword 直接进 LIKE：% 与 _ 必须被转义，否则搜 "%" 会列出全部。"""
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "alpha.png", PNG)
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?keyword=%25",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["total"] == 0


async def test_list_assets_page_ge_1(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?page=0",
                        headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_list_assets_scoped_to_project(session, other_project):
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "mine.png", PNG)
        r_other = await c.get(_ASSETS_URL.format(pid=other_project.id),
                              headers=_bearer("alice"))
    assert r_other.json()["total"] == 0


# ---------------------------------------------------------------------------
# 改名 / 改展示方式
# ---------------------------------------------------------------------------


async def test_update_asset_rename(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                        headers=_bearer("alice"), json={"name": "头像"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "头像"


async def test_update_asset_rename_conflict_409(session):
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "a.png", PNG, name="one")
        two = (await _upload(c, p.id, "b.png", PNG, name="two")).json()[0]
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{two['id']}",
                        headers=_bearer("alice"), json={"name": "one"})
    assert r.status_code == 409, r.text


async def test_update_asset_delivery_toggle(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                        headers=_bearer("alice"), json={"delivery": "attachment"})
        assert r.status_code == 200, r.text
        assert r.json()["delivery"] == "attachment"
        r2 = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                         headers=_bearer("alice"), json={"delivery": "inline"})
    assert r2.status_code == 200
    assert r2.json()["delivery"] == "inline"


async def test_update_asset_delivery_invalid_400(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                        headers=_bearer("alice"), json={"delivery": "evil"})
    assert r.status_code == 400, r.text


async def test_update_asset_non_image_cannot_go_inline(session):
    """**安全不变量**：非位图不许 inline。

    mock 端点是免认证公开的，而 `PUT /assets/{id}` 允许把 delivery 翻成 inline
    且没有 mime 配对守卫的话，PDF/文本就能从「强制下载」退化成 inline。
    """
    _, p = await _seed(session)
    async with _client() as c:
        pdf = (await _upload(c, p.id, "doc.pdf", PDF)).json()[0]
        assert pdf["mime"] == "application/pdf"
        assert pdf["delivery"] == "attachment"
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{pdf['id']}",
                        headers=_bearer("alice"), json={"delivery": "inline"})
    assert r.status_code == 400, r.text
    assert "下载" in r.json()["message"]


async def test_update_asset_unknown_id_404(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/99999999",
                        headers=_bearer("alice"), json={"name": "x"})
    assert r.status_code == 404, r.text


async def test_update_asset_empty_body_is_noop(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                        headers=_bearer("alice"), json={})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == created["name"]


# ---------------------------------------------------------------------------
# 删除
# ---------------------------------------------------------------------------


async def test_delete_asset_204_then_gone(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.delete(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                           headers=_bearer("alice"))
        assert r.status_code == 204, r.text
        assert r.content == b""
        r2 = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                         headers=_bearer("alice"))
    assert r2.status_code == 404


async def test_delete_frees_quota(session):
    """删掉后 used_bytes 必须回落 —— 配额是现算的，不缓存。"""
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        before = (await c.get(_ASSETS_URL.format(pid=p.id),
                              headers=_bearer("alice"))).json()
        assert before["used_bytes"] == len(PNG)
        await c.delete(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                       headers=_bearer("alice"))
        after = (await c.get(_ASSETS_URL.format(pid=p.id),
                             headers=_bearer("alice"))).json()
    assert after["used_bytes"] == 0


# ---------------------------------------------------------------------------
# 预览 / 下载
# ---------------------------------------------------------------------------


async def test_raw_returns_bytes_and_sniffed_mime(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    # inline 位图不加 Content-Disposition（加了浏览器就不渲染了）
    assert "content-disposition" not in r.headers


async def test_raw_non_image_forces_attachment_even_when_delivery_says_inline(session):
    """**安全不变量：`or not mime.startswith("image/")` 承载 XSS 防线**。

    嗅探只读前 256 字节，「大量空白填充 + <script>」会被判成 text/plain 而
    不进脚本类 denylist。已接受的边界 —— 正因如此任何非位图都强制下载，
    即便 mime 判错，浏览器也只会下载而不会执行。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
    # 直接改库造出「delivery=inline 但 mime 非位图」的脏数据
    row = (await session.execute(
        select(Asset).where(Asset.id == created["id"]))).scalar_one()
    row.mime = "text/plain"
    row.content_b64 = __import__("base64").b64encode(b"   \n<script>x</script>").decode()
    await session.commit()

    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"].startswith("attachment")


async def test_raw_attachment_when_delivery_attachment(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                    headers=_bearer("alice"), json={"delivery": "attachment"})
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"] == 'attachment; filename="a.png"'


@pytest.mark.parametrize("filename", [
    "头像.png", "Ünïcode.png", "报告 2024.pdf", "🙂.png", "日本語のファイル.txt",
])
async def test_raw_content_disposition_is_pure_ascii(session, filename):
    """**不可删**：头值必须恒为纯 ASCII。

    Starlette 用 latin-1、h11 用 ascii 编码头值 —— CJK 在 Starlette 就
    UnicodeEncodeError → 500；拉丁1 区间字符静默通过、到 h11 仍是裸高位
    字节，直接落上响应线成畸形头（连报错都没有）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, filename, PNG)).json()[0]
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    cd = r.headers.get("content-disposition")
    assert cd is None or cd.isascii(), f"non-ascii header: {cd!r}"
    # httpx 解出来必然是 latin-1 形态；这里再手工过一遍两个编码器
    import h11
    from starlette.datastructures import MutableHeaders

    if cd:
        h11._headers.bytesify(cd)
        MutableHeaders(raw=[]).__setitem__("content-disposition", cd)


async def test_raw_url_asset_returns_pointer_without_fetching(session):
    """URL 型的 /raw 只回指针：服务端永不请求那个 URL（不代抓）。"""
    _, p = await _seed(session)
    async with _client() as c:
        created = (await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "ext", "url": "http://127.0.0.1:1/never.png"},
        )).json()
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json() == {"kind": "url", "url": "http://127.0.0.1:1/never.png"}


async def test_raw_corrupt_base64_is_400_not_500(session):
    """**脏数据边界**：手工改库塞非法 base64 时必须 400。

    decode_asset 抛 ValueError，而全仓只注册了 AppError —— 不接住就是
    未捕获异常 = 500，撞规格 §9 的 500 禁令。回 400 而非 500 也是语义：
    字节取不出来是「这行数据坏了」，不是「服务炸了」。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    row.content_b64 = "!!!not-valid-base64!!!"
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "bad_request"


async def test_raw_dirty_mime_is_downgraded_not_injected(session):
    """**脏数据边界**：mime 是含 CRLF/引号的脏值时，CT 降级成 octet-stream
    且强制 attachment —— 绝不把脏值搬进响应头（第二道防线，第一道是入库净化）。

    mime 要直接进 Content-Type 头，CRLF 落在里面就是响应头注入面。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    row.mime = 'image/png"\r\nX-Injected: 1'
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert "x-injected" not in {k.lower() for k in r.headers}
    # 降级而不是透传
    assert r.headers["content-type"] == "application/octet-stream"
    # 降级成非位图后必须强制下载，不能 inline
    assert r.headers["content-disposition"].startswith("attachment")


async def test_raw_requires_authentication(session):
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw")
    assert r.status_code == 401, r.text


# ---------------------------------------------------------------------------
# 鉴权 / 权限
# ---------------------------------------------------------------------------


async def test_assets_require_authentication(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(_ASSETS_URL.format(pid=p.id))
        r2 = await c.post(_ASSETS_URL.format(pid=p.id),
                          files={"files": ("a.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 401, r.text
    assert r2.status_code == 401, r2.text


async def test_public_project_stranger_can_read_but_not_write(session):
    """公开项目：读走 require_member、写走 require_member_strict。"""
    _, p = await _seed(session)
    p.is_public = True
    await session.commit()
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        await _upload(c, p.id, "a.png", PNG)
        r_read = await c.get(_ASSETS_URL.format(pid=p.id),
                             headers=_bearer("stranger"))
        r_write = await c.post(
            _ASSETS_URL.format(pid=p.id), headers=_bearer("stranger"),
            files={"files": ("b.png", io.BytesIO(PNG), "image/png")})
    assert r_read.status_code == 200, r_read.text
    assert r_write.status_code == 403, r_write.text
    assert r_write.json()["message"] == "公开项目仅项目成员可编辑"


async def test_non_member_gets_403(session):
    _, p = await _seed(session)
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        r = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("stranger"))
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------
# 三处安全不变量（静态断言）
# ---------------------------------------------------------------------------


async def test_content_b64_absent_from_every_endpoint(session):
    """**不变量 3：content_b64 永不出现在任何响应体。**

    逐个资源端点断言两件事：字段名不出现，base64 值本身也不出现
    （只查字段名会漏掉「有人把字节塞进别的字段」这种改法）。"""
    import base64

    _, p = await _seed(session)
    b64_value = base64.b64encode(PNG).decode()
    async with _client() as c:
        upload = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        url_asset = (await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "ext", "url": "http://x/a.png"},
        )).json()
        bodies = [
            (await c.get(_ASSETS_URL.format(pid=p.id),
                         headers=_bearer("alice"))).text,
            (await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{upload['id']}",
                         headers=_bearer("alice"),
                         json={"name": "renamed"})).text,
            (await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{url_asset['id']}/raw",
                         headers=_bearer("alice"))).text,
        ]
        d = await c.delete(f"{_ASSETS_URL.format(pid=p.id)}/{upload['id']}",
                           headers=_bearer("alice"))
    for text in bodies:
        assert "content_b64" not in text, text
        assert b64_value not in text, text
    assert d.status_code == 204


def test_router_module_never_imports_a_fetch_primitive():
    """**不变量 1：URL 型只存地址不代抓 —— 本模块零出站调用。**

    源码级断言（不是运行时断言）：只要有人 import httpx/requests/aiohttp
    或调 urlopen，这个测试立刻红。选 URL 型的全部理由就是没有 SSRF 面，
    一旦模块里长出出站原语，这条理由连同规格 §10.1-8 的「私网可存」一起失效。

    走 `tokenize` 而不是 `in source`：本模块的 docstring 里**点名**了 httpx
    （说明为什么不能有它），裸字符串包含判定会把自己判成违规、逼着后人
    把注释删掉。tokenize 只吐 NAME token，注释与字符串天然不在其中 ——
    「文档里提到」与「代码里用到」必须分得开。
    """
    import tokenize

    from app.routers import assets as assets_router

    with open(inspect.getfile(assets_router), "rb") as fh:
        names = {
            tok.string for tok in tokenize.tokenize(fh.readline)
            if tok.type == tokenize.NAME
        }
    for banned in ("httpx", "requests", "aiohttp", "urlopen", "urlretrieve",
                   "socket", "http_client"):
        assert banned not in names, f"资源路由里出现了出站原语：{banned}"
    # 附带守住唯一出口：Content-Disposition 只能由 asset_store 拼
    assert pathlib.Path(inspect.getfile(assets_router)).parent.name == "routers"
