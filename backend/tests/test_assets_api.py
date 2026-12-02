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

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.project import Project
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.asset_store import content_disposition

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


@pytest.mark.parametrize("pair", [
    ("logo.png", "logo.jpg"),          # 同 stem 不同扩展名：最常见的拖拽场景
    ("photo.png", "photo.PNG"),        # 扩展名大小写不同，stem 相同
    ("report.doc.png", "report.doc.jpg"),  # 多点文件名：stem 都是 report.doc
    ("我的照片.png", "我的照片.jpg"),    # 中文 stem
])
async def test_batch_same_stem_400_not_409(session, pair):
    """**批内撞名必须单独判 400，且文案与「跨请求真重复」不同**。

    `logo.png` 与 `logo.jpg` 归一化后都是 `logo` —— 拖两个同名不同扩展名的文件
    进上传框是日常操作。让它整批 409「资源名已存在」有双重问题：
    1. **文案是假的**：库里之前什么都没有，「已存在」指的是同批次的第二个文件；
    2. **是死路**：用户会去改名，而 multipart 端点没有改名入口。
    """
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            files=[("files", (pair[0], io.BytesIO(PNG), "image/png")),
                   ("files", (pair[1], io.BytesIO(PNG), "image/png"))],
        )
    assert r.status_code == 400, (pair, r.status_code, r.text)
    msg = r.json()["message"]
    # 文案必须点名两个原始文件名，并明确说清是「归一化后同名」
    assert pair[0] in msg and pair[1] in msg, msg
    assert "归一化" in msg
    # 且不能是「已存在」那种说法
    assert "已存在" not in msg


async def test_batch_same_stem_with_explicit_name_400(session):
    """显式 name + 多文件必然撞名：文案要点名两个文件名，而不是笼统报错。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            data={"name": "batch"},
            files=[("files", ("a.png", io.BytesIO(PNG), "image/png")),
                   ("files", ("b.jpg", io.BytesIO(PNG), "image/png"))],
        )
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "a.png" in msg and "b.jpg" in msg
    assert "batch" in msg


async def test_batch_same_stem_leaves_nothing_behind(session):
    """批内撞名时整批不落库（与其它 400 分支同口径：半批入库是留下垃圾）。"""
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            files=[("files", ("good.png", io.BytesIO(PNG), "image/png")),
                   ("files", ("good.jpg", io.BytesIO(PNG), "image/png"))],
        )
    assert r.status_code == 400, r.text
    assert (await session.execute(select(Asset))).scalars().all() == []


async def test_batch_different_stems_same_extension_still_ok(session):
    """等价类另一侧：stem 不同就必须能一起传（别把闸门收得过紧）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            files=[("files", ("alpha.png", io.BytesIO(PNG), "image/png")),
                   ("files", ("beta.png", io.BytesIO(PNG), "image/png"))],
        )
    assert r.status_code == 201, r.text
    assert sorted(x["name"] for x in r.json()) == ["alpha", "beta"]


async def test_upload_size_limit_checked_before_reading(session):
    """**M5**：单文件大小闸门必须在 `await f.read()` 之前就能拒。

    不这么做的话，「50 个文件 × 11MB」= 550MB 原始字节全部读进进程内存
    才轮到 check_single_file_limit 说话（base64 再膨胀到 ~733MB）。
    读后复判不是冗余：.size 是解析器的账，size_bytes / 配额 / base64 三处
    都按实际长度记账，取严的一边。

    本用例只断言**行为**（超限必 400、文案带文件名与上限）；「有没有真的
    提前拒」靠 f.size 那个分支存在 + 下面这条纯逻辑断言。
    """
    _, p = await _seed(session)
    session.add(SystemSetting(key="asset_max_file_mb", value="1"))
    await session.commit()
    async with _client() as c:
        r = await _upload(c, p.id, "big.png", PNG + b"\x00" * (1024 * 1024))
    assert r.status_code == 400, r.text
    msg = r.json()["message"]
    assert "1MB" in msg and "big.png" in msg


def test_size_reject_message_text():
    """纯函数层：`_size_reject_message` 的文案与判定边界。

    ⚠️ 本用例**只验纯函数**，不验调用顺序（那是下面那条的职责）。
    端到端分辨不出是哪一层拒的（同为 400 + 同一条文案），所以顺序必须
    由带计数的那条单独守。
    """
    from app.routers.assets import _size_reject_message

    msg = _size_reject_message("big.png", 20 * 1024 * 1024, 10)
    assert msg is not None
    assert "20.0MB" in msg and "10MB" in msg and "big.png" in msg
    # 恰好等于上限不拒（等价类另一侧）
    assert _size_reject_message("a.png", 10 * 1024 * 1024, 10) is None
    # 超一字节就拒
    assert _size_reject_message("a.png", 10 * 1024 * 1024 + 1, 10) is not None
    # size 未知（None）时放行，交给读后按实际长度复判
    assert _size_reject_message("a.png", None, 10) is None


async def test_oversized_upload_is_rejected_without_reading_body(session, monkeypatch):
    """**M5 的实质断言**：单文件超限时，**body 不能被读进内存**。

    「先按 `UploadFile.size` 判、再 `read()`」正是 M5 修复的全部意义
    （`asset_batch_files` 50 × `asset_max_file_mb` 11MB = 550MB 原始字节，
    不提前拒就全进进程内存，base64 再膨胀到 ~733MB）。只断言「返回 400」
    是**假保证**：把 `read()` 挪回闸门之前，两条旧测试照样全绿。

    做法：构造一个 `.size` 超限但 `read()` 会自增计数的假 UploadFile，
    走真实的 `upload_assets` 协程，断言 400 且**计数为 0**。
    用真实协程而不是 ASGI 客户端，是因为 ASGI 会先自己解析 multipart、
    替我们造好 `UploadFile`，插不进这个计数器。
    """
    from app.errors import AppError
    from app.routers.assets import upload_assets

    reads = []

    class CountingUpload:
        """只实现 upload_assets 用到的两个属性：filename 与 size，外加可数的 read。"""

        filename = "big.png"
        size = 20 * 1024 * 1024        # 超 10MB 默认上限

        async def read(self, *a, **kw):
            reads.append(1)
            return b"\x89PNG\r\n\x1a\n"

    monkeypatch.setattr("app.routers.assets._limits", _fake_limits(200, 10, 10))

    class _P:
        id = 1
        owner_id = 7

    class _U:
        id = 7

    class _S:
        def add(self, *_a, **_kw):
            raise AssertionError("超限时不得落库")

    with pytest.raises(AppError) as e:
        await upload_assets(project=_P(), session=_S(), user=_U(),
                            files=[CountingUpload()], name=None)
    assert e.value.code == "bad_request"
    assert "10MB" in e.value.message
    # 这才是本用例的实质断言
    assert reads == [], f"超限后仍然读了 body {len(reads)} 次 —— 闸门位置错了"


def _fake_limits(quota_mb: int, max_file_mb: int, batch: int):
    async def _limits(_session):
        return quota_mb, max_file_mb, batch
    return _limits


async def test_upload_reads_body_when_within_size_limit(monkeypatch):
    """等价类另一侧：未超限时 body **必须**被读（否则闸门收得太紧，功能坏了）。"""
    from app.routers.assets import upload_assets

    reads = []

    class CountingUpload:
        filename = "small.png"
        size = 1024

        async def read(self, *a, **kw):
            reads.append(1)
            return PNG

    monkeypatch.setattr("app.routers.assets._limits", _fake_limits(200, 10, 10))

    class _P:
        id = 1
        owner_id = 7

    class _U:
        id = 7
        # write_audit 记审计行需要 username；生产 User 一定有，这里补桩。
        username = "u7"

    added = []

    class _FakeResult:
        def scalar(self):
            return 0          # 已用配额 0

        def scalar_one_or_none(self):
            return None       # sha256 去重查询无命中（Task 4 存储层路径）

    class _S:
        def add(self, row):
            added.append(row)
            row.id = len(added)

        async def execute(self, _stmt):
            return _FakeResult()

        async def get(self, _model, _pk):
            return None       # save_object→effective_backend 等读路径不命中

        async def flush(self):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

    rows = await upload_assets(project=_P(), session=_S(), user=_U(),
                               files=[CountingUpload()], name=None)
    assert len(reads) == 1, "未超限时 body 必须被读一次"
    # Task 4：added 里现在也有 save_object 的 StorageObject 行，按类型过滤
    from app.models.asset import Asset as _Asset
    asset_rows = [r for r in added if isinstance(r, _Asset)]
    assert len(rows) == 1 and asset_rows[0].filename == "small.png"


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


@pytest.mark.parametrize("bad_url", [
    "http://例子.com/图片.png",      # CJK 主机 + CJK 路径
    "http://x/Ünï.png",              # 拉丁1 区间：latin-1 能编码，h11 才炸
    "http://x/🙂.png",               # emoji（4 字节 UTF-8）
    "http://naïve.example.com/a",    # 拉丁1 区间在主机名
    "https://例え.テスト/画像.png",   # 日文/片假名
])
async def test_create_asset_url_rejects_non_ascii(session, bad_url):
    """**承重约束**：URL 必须纯 ASCII —— B3 会把它原样搬进 302 的 `Location`，
    而那个 mock 端点是**免认证公开**的。

    - CJK/emoji：Starlette 的 MutableHeaders 用 latin-1 → UnicodeEncodeError → 500
    - 拉丁 1 区间（Ü/ï）：latin-1 静默通过，到 h11 的 bytesify（ascii）才炸 → 500

    这与 asset_store 花 14 行论证的「CJK 文件名会 500、重音符名静默上裸高位字节」
    是**同一个坑**，只是主语从文件名换成 URL。同一个坑只在一处设防等于没设。

    为什么拒绝而不自动 percent-encode：URL 型资源的信息量就是「这个地址」，
    悄悄改写会让「库里存的」与「用户填的」不一致，而 302 的 Location 是给人看的。
    让用户从浏览器地址栏复制（浏览器会自动转义）更诚实。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "bad", "url": bad_url},
        )
    assert r.status_code == 400, (bad_url, r.status_code, r.text)
    assert "网址" in r.json()["message"]
    # 一个都不能落库：非 ASCII URL 一旦入库，B3 就会在公开端点上炸
    assert (await session.execute(select(Asset))).scalars().all() == []


@pytest.mark.parametrize("label,url", [
    ("NUL", "http://x/a\x00b"),
    ("0x01", "http://x/a\x01b"),
    ("0x08", "http://x/a\x08b"),
    ("0x0e", "http://x/a\x0eb"),
    ("0x1b(ESC)", "http://x/a\x1bb"),
    ("0x1f", "http://x/a\x1fb"),
    ("DEL 0x7f", "http://x/a\x7fb"),
    ("末尾 NUL", "http://x/a.png\x00"),
])
async def test_create_asset_url_rejects_control_chars(session, label, url):
    r"""**N1 回归**：URL 里的控制字符（含 NUL）必须拒 —— 且**两条闸门都拦不住**。

    修 I1 时把「非 ASCII」当成了全部风险面，于是 `\x00` 从
    `_URL_RE` 的 `[^\s]+` 与 `_ascii_url` 的 `isascii()` **同时穿过**
    （`\x00` 不是 `\s`，`\x00` 是 ASCII），一路入库，到 B3 才炸成
    **免认证公开端点**上的 500。json 能承载 `\\u0000`，
    `body.url.strip()` 剥不掉它，pydantic 的 max_length 也不拦。

    ⚠️ 最后几个（`\\x01`/`\\x0e`/`\\x1b`/`\\x7f`）是 h11 **接受并原样上线**的 ——
    畸形头且**连报错都没有**。所以「跑起来没 500」不构成「它安全」，
    判据必须是「h11 头值正则不容的字符集」，不是「非 ASCII」。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "ctl", "url": url},
        )
    assert r.status_code == 400, (label, r.status_code, r.text)
    assert (await session.execute(select(Asset))).scalars().all() == []


def test_url_gate_matches_h11_field_value():
    """**判据对齐 h11**：我们拦的字符集必须覆盖 `field_value` 正则，不多不少。

    这是 N1 的根因测试 —— 把「我们拦什么」与「h11 容什么」逐码位对照。
    h11 的正则是 `([^\\x00\\s]+(?:[ \\t]+[^\\x00\\s]+)*)?`：只排 `\\x00` 与
    `\\s`，`\\x01`/`\\x0e`/`\\x1b`/`\\x7f` **一律放行**。我们按
    **C0 全集 + DEL** 拦（比 h11 严）—— 宁可多拦 h11 不报的，
    也不能让畸形头有机会上响应线。

    ASCII 全集 0x00-0x7F 逐码位跑一遍，任一「我们放行但 h11 拒」的字符
    都会让本测试红 —— 那就是又一条穿库路径。
    """
    import re

    from h11._headers import field_value

    from app.errors import AppError
    from app.routers.assets import _URL_RE, _ascii_url

    we_reject = set()
    for cp in range(0x80):
        ch = chr(cp)
        url = f"http://x/a{ch}b"
        try:
            _ascii_url(url)
            ours_ok = True
        except AppError:
            ours_ok = False
        h11_ok = bool(re.fullmatch(field_value, url, re.ASCII))
        if not ours_ok:
            we_reject.add(cp)
        elif not h11_ok:
            raise AssertionError(
                f"U+{cp:04X} 我们放行、h11 拒 → 会在 B3 的公开端点上炸 500"
            )

    # 空白字符由更早的 _URL_RE 那一层拦（两层合起来必须无缝）
    for cp in (0x20, 0x09):
        assert not _URL_RE.match(f"http://x/a{chr(cp)}b"), (
            f"U+{cp:04X} 必须在 _URL_RE 那一层就被拒"
        )

    # 剩下的恰好是 C0 全集 + DEL（空白已由 _URL_RE 拦掉，不在 _ascii_url 的职责里）
    assert we_reject == set(range(0x20)) | {0x7F}, (
        f"我们拦的集合应恰为 C0 + DEL，差集："
        f"{sorted(we_reject ^ (set(range(0x20)) | {0x7F}))}"
    )
    # h11 会静默接受（畸形头、无报错）的那批，必须在我们这里被拒
    assert {0x01, 0x0E, 0x1B, 0x7F} <= we_reject


def test_ascii_url_rejects_cjk_and_keeps_escaped():
    """`_ascii_url` 的行为面：非 ASCII 拒，已转义与 punycode 放行。"""
    from app.errors import AppError
    from app.routers.assets import _ascii_url

    assert _ascii_url("http://x/a.png") == "http://x/a.png"
    assert _ascii_url("https://x/%E5%9B%BE.png") == "https://x/%E5%9B%BE.png"
    assert _ascii_url("http://xn--fsqu00a.example/a") == "http://xn--fsqu00a.example/a"
    for bad in ("http://例子.com/图片.png", "http://x/🙂.png", "http://x/Ünï.png"):
        with pytest.raises(AppError):
            _ascii_url(bad)


@pytest.mark.parametrize("good_url", [
    "http://x/a.png",
    "https://example.com/path/to/a.png?w=1&h=2#frag",
    "http://127.0.0.1/a.png",                     # 私网：不代抓故允许
    "https://example.com/%E5%9B%BE%E7%89%87.png",  # 已转义的 CJK 路径：ASCII，201
    "http://xn--fsqu00a.xn--0zwm56d.example/a",   # punycode 主机名：ASCII，201
    "HTTP://X/A.PNG",                             # 大写 scheme 与 host
])
async def test_create_asset_url_accepts_ascii(session, good_url):
    """上一条的等价类另一侧：纯 ASCII URL（含已转义与 punycode）必须 201。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "ok", "url": good_url},
        )
    assert r.status_code == 201, (good_url, r.text)
    assert r.json()["url"] == good_url


async def test_create_asset_url_records_created_by(session):
    """URL 型必须记 `created_by`。

    规格把 URL 型定位成「平台域名能当钓鱼跳板」，其风险边界**正是「只有项目成员
    能创建这种资源」** —— 恰恰是这一类原先漏了创建者，审计线索断在这里。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/url",
            headers=_bearer("alice"),
            json={"name": "ext", "url": "http://x/a.png"},
        )
    assert r.status_code == 201, r.text
    row = (await session.execute(select(Asset))).scalar_one()
    assert row.created_by == p.owner_id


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
    # 且不得回显被探测资源的任何标识（名字 / URL / 项目名）。
    # 这条替代原先的 `assert "b" not in msg or ...` —— 那个第二子句恒真，
    # 整条断言实际没验任何东西。资源名就叫单个字母 "b"，只查 "b" 会误伤
    # 文案里正常出现的字；所以改成「URL 与资源名都不在文案里」。
    msg = foreign.json()["message"]
    assert msg == "资源不存在"
    assert "http://x/b.png" not in foreign.text
    assert "assetother" not in foreign.text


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


# ---- 类型 / 资源ID 筛选（2026-10-09） ---------------------------------------
#
# 这两个筛选**必须在服务端**：本端点是服务端分页（先 count 再 offset/limit），
# 前端过滤只能筛当前 20 条，total 仍是未筛前的数，翻页还会漏项 ——
# 用户搜一个确实存在的资源 ID 却看到空列表，还以为资源没了。


async def _seed_upload(c: AsyncClient, pid: int, filename: str = "a.png",
                       name: str | None = None) -> int:
    r = await _upload(c, pid, filename, PNG, name)
    assert r.status_code == 201, r.text
    # 上传端点是**批量**语义（一次可传多个 files），返回的是列表而非单个对象
    return r.json()[0]["id"]


async def _seed_url(c: AsyncClient, pid: int, name: str = "u") -> int:
    r = await c.post(
        f"{_ASSETS_URL.format(pid=pid)}/url",
        headers=_bearer("alice"),
        json={"name": name, "url": "https://example.com/a.png"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_list_assets_kind_filter_selects_only_that_kind(session):
    _, p = await _seed(session)
    async with _client() as c:
        await _seed_upload(c, p.id, "a.png")
        await _seed_upload(c, p.id, "b.png")
        await _seed_url(c, p.id)

        r_url = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?kind=url",
                            headers=_bearer("alice"))
        r_upload = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?kind=upload",
                               headers=_bearer("alice"))
    assert r_url.status_code == 200
    body = r_url.json()
    # total 也要跟着筛 —— 只筛 items 不筛 total 的话，分页器会说谎
    assert body["total"] == 1
    assert [i["kind"] for i in body["items"]] == ["url"]
    assert r_upload.json()["total"] == 2


async def test_list_assets_kind_absent_returns_all(session):
    """不传 kind = 不过滤（不是「什么都不返回」，那是另一种 bug）。"""
    _, p = await _seed(session)
    async with _client() as c:
        await _seed_upload(c, p.id, "a.png")
        await _seed_url(c, p.id)
        r = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["total"] == 2


async def test_list_assets_asset_id_exact_hit(session):
    _, p = await _seed(session)
    async with _client() as c:
        first = await _seed_upload(c, p.id, "a.png")
        await _seed_upload(c, p.id, "b.png")
        third = await _seed_upload(c, p.id, "c.png")

        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?asset_id={third}",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert [i["id"] for i in body["items"]] == [third]
    assert first != third


async def test_list_assets_asset_id_is_exact_not_substring(session):
    """asset_id 必须精确匹配，**不是** LIKE '%x%'。

    构造刻意不依赖 id 的具体取值（测试库跨用例累积，id 不是从 1 开始的）：
    本项目只有 target 这一个资源，取它十进制串**去掉末位**得到的 sub，
    必然不等于 target。于是精确实现必然 0 条；
    若误写成 LIKE，str(sub) 是 str(target) 的前缀，会把 target 拽出来 —— 1 条。

    两条断言差的就是这一点，所以这条用例真的能判别，不是恒真。

    需要 target 是**两位数以上**：单个数字的十进制串没有「更短的子串」，
    而判别必须靠「比它短的那个数恰好是它的前缀」。所以这里循环建到 id 两位数为止
    —— 不能拿「id 还小就 skip」糊过去，skip 掉的判别式等于没有判别式。

    ⚠️ 断言写成「**target 不在结果里**」而不是「结果为空」：测试库从不清表，
    而 `_seed` 又是幂等的（复用同一个 project_code），项目里必然留着历次运行
    的资源。写成 total==0 会因为一条不相干的历史资源而误报失败。
    """
    _, p = await _seed(session)
    async with _client() as c:
        target = 0
        for i in range(20):
            target = await _seed_upload(c, p.id, f"probe{i}.png", name=f"probe{i}")
            if target >= 10:
                break
        assert target >= 10, "连建 20 个资源都没拿到两位数 id，判别式无从构造"
        sub = int(str(target)[:-1])
        assert sub != target and str(target).startswith(str(sub)), "子串构造失效"
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?asset_id={sub}",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    hit = [i["id"] for i in r.json()["items"]]
    assert target not in hit, (
        f"asset_id={sub} 命中了 id={target} —— 这正是子串匹配（LIKE '%{sub}%'）的表现")


async def test_list_assets_asset_id_no_match_is_empty(session):
    """不存在的 id → 空集（不是报错，也不是忽略该条件返回全部）。"""
    _, p = await _seed(session)
    async with _client() as c:
        await _seed_upload(c, p.id, "a.png")
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?asset_id=99999999",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["items"] == []


async def test_list_assets_filters_are_and_together(session):
    """三个条件是 AND：名字命中 + 类型对上 + id 对上，三者缺一不可。"""
    _, p = await _seed(session)
    async with _client() as c:
        # 名字**显式**给全：上传端点会从文件名推导资源名（去扩展名），
        # 推导出来的名字可能正好撞上下面那个 url 资源，409 会让本用例失去意义
        up = await _seed_upload(c, p.id, "logo-up.png", name="logo-up")
        await _seed_url(c, p.id, "logo-link")       # 同含 logo 但是 url 型
        await _seed_upload(c, p.id, "other.png", name="other")  # 同类型但不同名

        ok = await c.get(
            f"{_ASSETS_URL.format(pid=p.id)}?keyword=logo&kind=upload&asset_id={up}",
            headers=_bearer("alice"))
        wrong_kind = await c.get(
            f"{_ASSETS_URL.format(pid=p.id)}?keyword=logo&kind=url",
            headers=_bearer("alice"))
        wrong_name = await c.get(
            f"{_ASSETS_URL.format(pid=p.id)}?keyword=nope&kind=upload",
            headers=_bearer("alice"))
    assert ok.json()["total"] == 1
    assert ok.json()["items"][0]["id"] == up
    # 同名但类型不同 → 只剩 url 那条，说明 kind 真的参与了 AND
    assert wrong_kind.json()["total"] == 1
    assert wrong_kind.json()["items"][0]["kind"] == "url"
    assert wrong_name.json()["total"] == 0


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "1.5", ""])
async def test_list_assets_asset_id_rejects_non_positive_int(session, bad):
    """asset_id 必须是正整数：非法值 422，而不是被当成「不筛选」。

    静默忽略比报错更坏 —— 用户以为筛选生效了，实际拿到的是全量列表。
    """
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?asset_id={bad}",
                        headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_list_assets_kind_rejects_unknown_value(session):
    """kind 用 Literal：未知值 422，且 OpenAPI 里自文档化只有两种。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?kind=bogus",
                        headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_list_assets_asset_id_scoped_to_project(session, other_project):
    """别的项目的资源 id 查不到 —— 筛选不能成为跨项目探测存在性的旁路。"""
    _, p = await _seed(session)
    async with _client() as c:
        foreign = await _seed_upload(c, other_project.id, "x.png")
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?asset_id={foreign}",
                        headers=_bearer("alice"))
    assert r.status_code == 200
    assert r.json()["total"] == 0


async def test_list_assets_page_ge_1(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?page=0",
                        headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_list_assets_page_huge_never_500(session):
    """**C1 回归**：page 无上界时 offset 溢出 BIGINT → MySQL 1064 →
    ProgrammingError（**不在** IntegrityError 里）→ 500。

    触发它只需要一个 query 参数，任何项目成员都能打。本用例的 `page` 值就是
    实测会炸的那个（`offset ≈ 9.2e19`），不是随手挑的「大概安全的」值 ——
    原先探针挑了 999999999（offset 2e10），离阈值差七个数量级，
    于是给出了「page 越界已覆盖」的假保证。
    """
    _, p = await _seed(session)
    async with _client() as c:
        for page in (999_999_999, 10**15,
                     4611686018427387903,   # offset 恰好越 BIGINT 上限
                     10**18, 2**63 - 1):
            r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?page={page}",
                            headers=_bearer("alice"))
            assert r.status_code in (200, 422), (
                f"page={page} -> {r.status_code} {r.text}"
            )


async def test_list_assets_page_at_upper_bound_ok(session):
    """上界之内（含恰好等于 le）必须 200，不是 422。"""
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "a.png", PNG)
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}?page=1000000",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 1


def test_page_offset_clamps_below_mysql_limit_ceiling():
    """纯函数层：`page_offset` **两个方向**都收敛，绝不放行越界 offset。

    这是**第二道**防线（第一道是 Query 的 le/ge）：Query 的约束可以被将来的
    改动摘掉，这一层不依赖它。两道都不依赖对方才叫纵深防御 —— 而
    **只夹上界时这句话在下界方向是假的**：`page_offset(0, 20) = -20`，
    `LIMIT -20, 20` 同样不是合法 SQL（1064）。

    判据从 `app.routers.assets` 换到 `app.utils.pagination`：夹逼逻辑现在是
    全仓唯一一份（7 个分页端点），端点侧再留一个同名副本就又是分叉的温床。
    """
    from app.utils.pagination import MAX_OFFSET, page_offset

    assert page_offset(1, 20) == 0
    assert page_offset(2, 20) == 20
    # 上界：越界时收敛，而不是让 offset 变成 9.2e19
    assert page_offset(4611686018427387903, 20) == MAX_OFFSET
    assert page_offset(2**63 - 1, 20) == MAX_OFFSET
    # 下界：负 page 收敛到 0（Query(ge=1) 挡着，但这一层不能只依赖它）
    assert page_offset(0, 20) == 0
    assert page_offset(-1, 20) == 0
    assert page_offset(-999, 20) == 0
    # 实质断言：任意输入都落在 MySQL LIMIT 的合法范围内。
    #
    # ⚠️ 上界写 `MAX_OFFSET` 而不是 `2**63 - 1`：LIMIT 的 offset 是**无符号**
    # BIGINT，真实上界是 `2**64-1`。写成有符号上界在这个模块里恰好也恒真
    # （MAX_OFFSET 远小于它），所以它不是一条能区分「夹逼上限设得对不对」
    # 的判据 —— 真正的判据是上面那几条 `== MAX_OFFSET`。
    for page in (*range(-50, 1000), 10**15, 2**62, 2**63 - 1, 2**64):
        assert 0 <= page_offset(page, 20) <= MAX_OFFSET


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


async def test_update_asset_unknown_kind_is_not_exempt_from_inline_guard(session):
    """**第三种 kind 不豁免**（不变式：不许「看不懂的 kind 参与语义决策」）。

    这条守卫问的是「**谁豁免**」—— 只有 url 型豁免 → 谓词落在否定的右侧
    （`row.kind != "url"`）。把它「照抄」成 mock 端点的白名单式
    （`== "upload"`）就会真的 fail-open：第三种 kind 不再受守卫，
    非位图可以从「强制下载」退化成 inline。

    变异 M37 实测 **ESCAPED** 逼出来的 —— 也就是说：把不变式写进注释之前，
    这一半是**无人守**的（与 `/raw` 那条同源，都是「看不懂的行参与了语义决策」）。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        pdf = (await _upload(c, p.id, "doc.pdf", PDF)).json()[0]
    row = (await session.execute(
        select(Asset).where(Asset.id == pdf["id"]))).scalar_one()
    row.kind = "weird"   # 脏数据：第三种 kind（API 造不出来）
    await session.commit()
    async with _client() as c:
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{pdf['id']}",
                        headers=_bearer("alice"), json={"delivery": "inline"})
    assert r.status_code == 400, f"第三种 kind 不该被放行成 inline：{r.text[:200]}"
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
# 本地 → URL 转换（规格 §7、决策 D16）
#
# ## 判据独立性（本项目的核心纪律，栽过 11 次）
#
# 下面 `SPEC_*` 字面量全部是**独立抄写**的，**没有**一个是从
# `app.routers.assets` import 来的。`_URL_SHAPE_MSG` 那种模块常量看着
# 「正好可以从被测模块 import 来断言省事」，但那等于让判据与被测对象
# **共享同一个来源**：改文案时两侧一起变，用例恒绿 —— 守不住任何东西。
# 同理，配额回落不复用 `project_quota_bytes()`（那是被测实现），而是按
# 规格 §3.1 的口径在测试里**自己写一遍** `SUM(size_bytes) WHERE kind='upload'`。
#
# ## 断言的宽度按「与被测对象是否独立」定，不按「写得多严」定
#
# 每条用例的注释都说明它在守什么；写「我在守 X」这句话时，本文件的纪律是
# **对每条关键用例实际做过一次变异**（改坏实现看它是否变红），
# 对照表见 `.superpowers/sdd/2026-09-30-asset-library/d3-report.md`。
# ---------------------------------------------------------------------------

# 形状不合格（缺 scheme / 含空白 / scheme 非 http(s)）—— 与既有「建 URL 型」
# 端点**逐字同一条**。写成 dict 的独立副本而不是 import 路由里的常量。
SPEC_URL_SHAPE = (
    "网址需以 http:// 或 https:// 开头，且不能含空格或换行"
    "（不接受 file/javascript/data 等协议）"
)
# 非 ASCII：这条 URL 会被原样搬进 302 的 Location（免认证公开端点），
# Starlette 用 latin-1 → UnicodeEncodeError = 500。
SPEC_URL_NON_ASCII = (
    "网址不能含中文或特殊字符，请用浏览器地址栏复制已转义的完整网址"
    "（如 %E4%BD%A0%E5%A5%BD）"
)
# 控制字符：h11 不报错、裸高位/控制码原样上响应线的那一类。
SPEC_URL_CONTROL = "网址不能含控制字符或空格，请检查是否粘贴完整"
# 本地 → URL 转换自己的两条（这两条**不在**既有 §9 表里**，是本次新增；
# 候选文案已在报告里登记，见报告「§9 未覆盖的新增文案」）
SPEC_ALREADY_URL = "该资源已经是链接类型，无需转换"
SPEC_UNKNOWN_KIND = "该资源类型无法转换，请重新上传后再试"

CONVERT_SUFFIX = "/convert-to-url"


def _convert_url(pid: int, aid: int) -> str:
    return f"{_ASSETS_URL.format(pid=pid)}/{aid}{CONVERT_SUFFIX}"


async def _uploaded_png_id(c: AsyncClient, pid: int, name: str = "a.png") -> int:
    r = await _upload(c, pid, name, PNG)
    assert r.status_code == 201, r.text
    return r.json()[0]["id"]


async def _asset_row(session, aid: int):
    """绕开 identity map 重新读那一行 —— 用例要验的是**落库**结果，
    而不是同一个 session 里那个还带着内存态的 ORM 对象。

    API 请求跑在**另一个** session（`get_session` 依赖）里，所以本 session
    之前读过的 Asset 必须**强制重取**。用 `populate_existing` 而不是
    `session.expire_all()`：后者把 Project/User 也一起过期，于是后面
    `p.id` 那种**同步**属性访问要去 lazy load → `MissingGreenlet`。
    """
    from app.models.asset import Asset

    return (await session.execute(
        select(Asset).where(Asset.id == aid)
        .execution_options(populate_existing=True))).scalar_one()


async def _asset_bytes_intact(session, row) -> bool:
    """「字节不得被丢」的统一判据（Task 4 两代行口径）。

    新格式行：object_id 非空且对象行的字节真实可解（db 后端 content_b64）；
    旧格式行：content_b64 非空。convert/PUT 拒绝路径的既有断言全部换用本
    helper——单一判据防两代行断言漂移（教训：两份手写判据必漂移）。
    """
    from app.models.storage_object import StorageObject

    if row.object_id is not None:
        obj = await session.get(StorageObject, row.object_id)
        if obj is None or obj.content_b64 is None:
            return False
        try:
            import base64 as _b64mod
            return _b64mod.b64decode(obj.content_b64) == PNG
        except Exception:
            return False
    return row.content_b64 is not None


async def _asset_example(session, project, body: str, path: str = "/conv") -> dict:
    """建一条 `response_format=asset` 的响应，返回可直接 GET 的 mock 路径。

    本文件没有这类夹具（`mock_example_factory` 在 test_mock_asset_response.py
    里），照那边 `_ExampleFactory.__call__` 的最简形态自建，只建本节需要的东西。
    """
    from app.models.api import Api
    from app.models.example import ApiExample

    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    ex = ApiExample(api_id=api.id, name="默认响应", is_default=True,
                    status_code=200, response_format="asset",
                    response_body=body)
    session.add(ex)
    await session.commit()
    await session.refresh(ex)
    return {"mock_path": f"/mock/{project.code}{path}", "api_id": api.id,
            "example_id": ex.id, "path": path}


async def test_convert_local_to_url_clears_bytes_and_metadata(session):
    """**主路径**：upload → url 之后，**每一个描述「字节」的字段都必须空掉**。

    我在守的是「丢字节」这件事**名副其实**：只改 `kind` 的话，这一行会同时
    声称「我是个外链」与「我还有 21 字节 PNG 内容、3×2 尺寸、image/png 类型」，
    而 B3 的 302 分支根本不看那些 —— 于是库里躺着一份没人能取回、却仍在占
    MEDIUMTEXT 与配额口径的字节（`content_b64` 非空时它照样计入 `kind` 判定
    之外的一切）。

    `mime` 为什么也清：mime 是**对字节**的描述，而字节已经没了；留着
    `image/png` 等于替那个外链的站断言它会返回 PNG —— 而我们拒绝去问它
    （不代抓）。清成 octet-stream 与 `create_url_asset` 收敛成同一形态。

    ⚠️ `name` / `delivery` / `created_by` 刻意**不动**（转换不是改名，
    delivery 是用户的展示偏好）。这一条同时钉住「动」与「不动」两侧 ——
    只断「该空的空了」的话，把 `name` 也一起清掉的实现照样绿。

    ## ⚠️ 「不动」那三样必须**先被改成别的值**，否则断言是空的

    变异实测（报告对照表 M8/M9/M10）：
    - `delivery`：位图上传的缺省值就是 `inline`，而「重置成 inline」这个变异
      写出来的值**恰好也是** `inline` → 断言两侧相等，**恒真**。所以本用例
      先用 PUT 把它翻成 `attachment` 再转换。
    - `created_by`：`_asset_row()` 每次返回的是 identity map 里的**同一个**
      ORM 对象。若断言写成 `after.created_by == src_row.created_by`，
      那就是**拿对象和自己比** —— 变异把两处同时改成 None，照样相等。
      所以「转换前」的值必须**取成普通 int**（`int(...)`）再比。
    这两条都不是理论担忧，是实测出来的两个 ESCAPED。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        before = (await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                              headers=_bearer("alice")))
        assert before.status_code == 200 and before.content == PNG, before.text
        # 先把 delivery 翻成 attachment：位图缺省是 inline，不翻的话
        # 「重置 delivery」这个变异写出来的值与缺省值相同，断言恒真。
        flipped = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{aid}",
                              headers=_bearer("alice"),
                              json={"delivery": "attachment"})
        assert flipped.status_code == 200 and flipped.json()["delivery"] \
            == "attachment", flipped.text
        src = (await c.get(_ASSETS_URL.format(pid=p.id),
                           headers=_bearer("alice"))).json()["items"][0]
    # ⚠️ 取成**普通值**再比：src_row 是 identity map 里的同一个对象，
    # 拿它跟转换后重新读到的自己比是恒真断言（实测 ESCAPED）。
    src_created_by = int((await _asset_row(session, aid)).created_by)
    assert src_created_by > 0, "上传时就该记下创建者（审计线索）"
    async with _client() as c:
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": "https://cdn.example.com/moved.png"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "url"
    assert body["url"] == "https://cdn.example.com/moved.png"
    assert body["size_bytes"] == 0, "不代抓 ⇒ 大小未知，不该猜"
    assert body["width"] is None and body["height"] is None, \
        "尺寸是对字节的描述，字节没了尺寸就是谎报"
    assert body["mime"] == "application/octet-stream"
    assert body["filename"] == "https://cdn.example.com/moved.png"
    # 刻意不动的那三样
    assert body["name"] == src["name"]
    assert body["delivery"] == "attachment", \
        "delivery 是用户的展示偏好，转换不该把它重置"

    row = await _asset_row(session, aid)
    assert row.content_b64 is None, "字节必须**真的**清空（不可逆，无回收站）"
    # Task 4：新格式行转 URL 还必须切断对象行关联（字节在存储层，留着
    # object_id 等于字节没丢）；存储行本身保留成孤儿（R2-2，归 Task 13 GC）
    assert row.object_id is None, "转 URL 必须切断对象行关联"
    assert row.size_bytes == 0 and row.width is None and row.height is None
    assert row.kind == "url" and row.url == "https://cdn.example.com/moved.png"
    # created_by 仍是原上传者：库里查得到「谁上传的」这条线索
    assert int(row.created_by) == src_created_by, "转换不得销毁「谁上传的」线索"

    # 不变式 2：content_b64 永不出现在任何响应体（转换的响应也算）
    assert "content_b64" not in r.text
    import base64
    assert base64.b64encode(PNG).decode() not in r.text


async def test_convert_frees_quota_bytes(session):
    """**配额确实回落** —— 断的是**可观察的回落**，不是「靠哪个字段回落」。

    口径（规格 §3.1）：`SUM(size_bytes) WHERE project_id=? AND kind='upload'`。
    转换后本行 `kind='url'` 且 `size_bytes=0`，**两个条件各自都足以**让它不计入。

    ⚠️ 因此本用例**不能**反过来证明 `size_bytes=0` 那一行是必要的：变异实测
    （报告对照表 M3「不清 size_bytes」）删掉它之后本用例**照样绿** —— 配额照样
    回落，因为 `kind` 已经变成 `'url'`。谁守 `size_bytes=0`？是主路径那条
    （`body["size_bytes"] == 0`，那是 `AssetRead` 对外的数字，21 配 0 字节是谎报）。
    把「配额回落」当成「字段被正确重置」的证据是这条用例最容易犯的误用。

    ⚠️ 这里**不复用** `asset_store.project_quota_bytes()` —— 那是被测实现，
    从它 import 再拿来比就是自己和自己比；口径在本测试里按规格重写一遍。
    两条断言都要：API 口径（用户看得见的 `used_bytes`）与 SQL 口径（规格原文）。
    """
    from sqlalchemy import func

    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        before = (await c.get(_ASSETS_URL.format(pid=p.id),
                              headers=_bearer("alice"))).json()["used_bytes"]
        assert before == len(PNG)
        await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                     json={"url": "https://cdn.example.com/moved.png"})
        after = (await c.get(_ASSETS_URL.format(pid=p.id),
                             headers=_bearer("alice"))).json()["used_bytes"]
    assert after == 0, f"转换后配额必须回落，used_bytes={after}"

    used = (await session.execute(
        select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
            Asset.project_id == p.id, Asset.kind == "upload"))).scalar()
    assert int(used) == 0


async def test_convert_referenced_asset_still_serves_302(session):
    """**最容易漏的一条**：被引用的资源转成 url 后，mock 端点必须**仍然能用**。

    我在守的是「转换不制造悬空引用」。`response_body` 里写的是 `asset:<id>`，
    与资源自身的 kind **无关**；mock 端点的分派读的是**当前那一行**的 kind。
    所以转成 url 型之后同一个 URL 应该变成 **302 + Location 原样**，而不是
    坏图、不是 500、不是 404。

    ⚠️ 如果实现给转换加了「被引用就拒绝」的闸门，这条会红（400）—— 那也是
    一种「安全」选择，但它把「用户有权做、后果可见、重新上传即可回退」的
    操作一律挡住，而引用链**根本没坏**。所以这条断言的是**设计选择**本身：
    闸门存在的话这里会是 400，请连同 docstring 一起重新评估。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        ex = await _asset_example(session, p, f"asset:{aid}")
        first = await c.get(ex["mock_path"], follow_redirects=False)
        assert first.status_code == 200 and first.content == PNG, first.text
        await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                     json={"url": "https://cdn.example.com/moved.png"})
        after = await c.get(ex["mock_path"], follow_redirects=False)
    assert after.status_code == 302, f"引用它的 mock 端点必须仍可用：{after.text[:300]}"
    assert after.headers["location"] == "https://cdn.example.com/moved.png"
    assert after.content == b"", "302 不得带 body"
    # 诊断头也还在（「试一试」与排障要能定位到是哪条响应）
    assert after.headers["x-mock-api-id"] == str(ex["api_id"])
    assert after.headers["x-mock-example-id"] == str(ex["example_id"])


async def test_convert_leaves_asset_refs_derived_column_untouched(session):
    """**`asset_refs` 不受转换影响** —— 它由 example 的 `response_body` 派生。

    我在守的是「转换不碰 example」。`api_examples.asset_refs` 是派生列，
    由 `models/example.py` 末尾注册的 `set` 事件维护；转换只写 `assets` 一行，
    事件不触发 ⇒ 引用数、引用保护都必须**照旧**。

    断三处，缺一不可：
    1. 列表里的 `ref_count` 仍是 1（不是被「转成外链 ⇒ 没人引用了」抹掉）；
    2. `DELETE` 仍被引用保护拦下（400 且**点名**那条响应）；
    3. 库里那行 `asset_refs` 逐字未变。
    只断 ①的话，一个「转换时顺手把引用摘掉」的实现照样绿 —— 而那会让
    「删掉这个资源」从 400 变成 204，**真的制造悬空引用**。
    """
    from app.models.example import ApiExample

    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        ex = await _asset_example(session, p, f"asset:{aid}")
        await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                     json={"url": "https://cdn.example.com/moved.png"})
        listed = (await c.get(_ASSETS_URL.format(pid=p.id),
                              headers=_bearer("alice"))).json()
        dele = await c.delete(f"{_ASSETS_URL.format(pid=p.id)}/{aid}",
                              headers=_bearer("alice"))
        # 被拦下的删除不得留下副作用：资源必须还在（没有 GET /assets/{id}，
        # 用列表口径验「这一行还存在」）
        after_list = (await c.get(_ASSETS_URL.format(pid=p.id),
                                  headers=_bearer("alice"))).json()
    item = next(i for i in listed["items"] if i["id"] == aid)
    assert item["ref_count"] == 1, "引用数必须照旧（它派生自 response_body）"
    assert dele.status_code == 400, f"引用保护必须照旧：{dele.text[:200]}"
    msg = dele.json()["message"]
    assert "正被响应引用" in msg and ex["path"] in msg and "默认响应" in msg
    assert any(i["id"] == aid for i in after_list["items"]), \
        "被拦下的删除不得留下副作用"

    row = await session.get(ApiExample, ex["example_id"])
    assert list(row.asset_refs) == [aid], f"派生列不该变，实际 {row.asset_refs!r}"


async def test_convert_url_asset_again_is_400_not_silent_noop(session):
    """**已是 url 型再转 → 明确 400**，不是静默成功、不是 500。

    静默 200 会让用户以为「转换生效了」，而实际什么都没发生（url 被原地
    覆盖还是被忽略都无从得知）。这条与「第三种 kind」分开判：两者的用户处境
    不同 —— 一个是「重复操作」，一个是「数据坏了」。

    同时断「报错时**什么都没改**」：已有的 url 必须是原值。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = (await c.post(f"{_ASSETS_URL.format(pid=p.id)}/url",
                            headers=_bearer("alice"),
                            json={"name": "ext",
                                  "url": "http://127.0.0.1:1/orig.png"})).json()["id"]
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": "https://cdn.example.com/second.png"})
    assert r.status_code == 400, f"重复转换不该 200（静默成功最坏）：{r.text[:200]}"
    assert r.json()["message"] == SPEC_ALREADY_URL
    row = await _asset_row(session, aid)
    assert row.url == "http://127.0.0.1:1/orig.png", "被拒的请求不得改动任何字段"


async def test_convert_unknown_kind_is_400_not_fail_open(session):
    """**不变式：不允许「看不懂的 kind 参与语义决策」。**

    我在守的是白名单式判定（`row.kind == "upload"`）。写成黑名单
    （`if row.kind != "url"` 就当可转换）的话，第三种 kind 会被**放行** ——
    而它根本没有「已上传的字节」可丢，转换等于凭空给一行坏数据造一个新 URL。

    ⚠️ 造这行时**故意填上合法 PNG 字节**：修前的症状更刺眼（成功转换、
    字节被静默丢弃），而 `content_b64` 为 NULL 那一支由
    `test_convert_local_to_url_clears_bytes_and_metadata` 覆盖。
    断「被拒且**一行未改**」——只断状态码的话，一个「拒了但顺手清了字节」的
    实现照样绿，而那正是不可逆的那半边。
    """
    import base64 as _b64

    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
    row = await _asset_row(session, aid)
    row.kind = "weird"
    row.content_b64 = _b64.b64encode(PNG).decode()
    await session.commit()

    async with _client() as c:
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": "https://cdn.example.com/x.png"})
    assert r.status_code == 400, f"第三种 kind 不该被当成可转换：{r.text[:200]}"
    assert r.json()["message"] == SPEC_UNKNOWN_KIND
    after = await _asset_row(session, aid)
    assert after.kind == "weird", "被拒的请求不得改动 kind"
    assert after.url is None, "被拒的请求不得写 url"
    # Task 4：这行是手工造的旧格式行（content_b64 手填），旧断言语义保留；
    # 新格式行的「字节不丢」由 _asset_bytes_intact 统一判据覆盖
    assert after.content_b64 == _b64.b64encode(PNG).decode(), "字节不得被丢"


@pytest.mark.parametrize("label,bad_url,expected", [
    ("缺 scheme", "cdn.example.com/a.png", SPEC_URL_SHAPE),
    ("javascript:", "javascript:alert(1)", SPEC_URL_SHAPE),
    ("file://", "file:///etc/passwd", SPEC_URL_SHAPE),
    ("data:", "data:text/html,<script>1</script>", SPEC_URL_SHAPE),
    ("gopher", "gopher://x/a", SPEC_URL_SHAPE),
    ("内部空格", "http://x/a b.png", SPEC_URL_SHAPE),
    ("内部换行", "http://x/a\nb.png", SPEC_URL_SHAPE),
    ("CRLF 注入", "http://x/a\r\nSet-Cookie: a=1", SPEC_URL_SHAPE),
    ("CJK 主机+路径", "http://例子.com/图片.png", SPEC_URL_NON_ASCII),
    ("emoji", "http://x/\U0001f642.png", SPEC_URL_NON_ASCII),
    ("拉丁1 区间", "http://x/Ünï.png", SPEC_URL_NON_ASCII),
    ("NUL", "http://x/a\x00b", SPEC_URL_CONTROL),
    ("ESC", "http://x/a\x1bb", SPEC_URL_CONTROL),
    ("DEL", "http://x/a\x7fb", SPEC_URL_CONTROL),
])
async def test_convert_rejects_bad_url_with_the_existing_copy(
        session, label, bad_url, expected):
    """**逐字复用既有 URL 文案**：转换端点不另发明一套说法。

    同一批输入在「建 URL 型」与「转 URL 型」两个端点必须给出**同一句**文案 ——
    两处各判一遍必然分叉，而分叉的后果是「同一个地址在建资源时能过、在转资源
    时被拒」这种没法向用户解释的差别。

    三个子判据各有归属，分开断：
    - 形状（缺 scheme / 非 http(s) / 含空白）：`_URL_RE` 那道
    - 非 ASCII：会原样搬进 302 的 `Location`，latin-1 编不了 → 公开端点 500
    - 控制字符：h11 **不报错**、裸控制码上响应线，畸形头连现象都没有
    全部断 400 + **逐字**文案，且**一个字节都不许落库**（含原资源不变）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": bad_url})
    assert r.status_code == 400, (label, r.status_code, r.text[:200])
    assert r.json()["message"] == expected, label
    row = await _asset_row(session, aid)
    assert row.kind == "upload" and row.url is None, \
        f"{label}: 被拒的请求不得改动原资源"
    assert await _asset_bytes_intact(session, row), f"{label}: 字节不得被丢"


async def test_convert_does_not_fetch_the_target(session):
    """**转换零出站调用**（D16 的安全根据）：目标是**关着的端口**也照样 200。

    判据独立于被测对象：不数 HTTP 客户端的调用（那要 import httpx 去打桩，
    反而给被测模块递刀子），而是让「如果它真去抓」这件事**必然失败** ——
    `127.0.0.1:1` 没有监听，任何一次 connect 都是 ConnectionRefused，
    表现会是 500。这条测试因此也顺带证明了 D16 的核心论断：
    URL → 本地之所以不能做，是因为它**必须**引入这种出站调用。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": "http://127.0.0.1:1/closed.png"})
    assert r.status_code == 200, (
        f"连不上的目标不该影响转换（说明服务端去抓了）：{r.text[:200]}")
    assert r.json()["url"] == "http://127.0.0.1:1/closed.png"


async def test_convert_long_url_is_truncated_not_500(session):
    """**边界**：url 列宽 2048、filename 列宽 255，截断必须发生在入库前。

    不截会撞 MySQL 严格模式的 DataError → 500（规格 §9 禁 500）。URL 本身
    收在 2048（pydantic 层 422，与 `AssetUrlCreate` 同口径），但 filename
    只有 255 —— 于是 300 字符的 URL 是**合法输入**且必须成功，`filename`
    必须被截到 255。
    """
    _, p = await _seed(session)
    long_url = "https://cdn.example.com/" + "a" * 300 + ".png"
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": long_url})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"] == long_url, "url 列收得下就不许改写用户给的地址"
    assert len(body["filename"]) == 255
    row = await _asset_row(session, aid)
    assert len(row.filename) == 255


async def test_convert_over_2048_chars_is_422_not_500(session):
    """**边界**：超 2048 在 pydantic 层就 422，不走到 DB。

    与 `AssetUrlCreate` 同口径（同一个列宽），所以是 422 而不是本项目的 400：
    长度是 schema 契约，不是业务判定。断它是 422 的目的就是**钉住这个分层**
    —— 哪天有人为了「文案友好」把它挪到路由层手写 400，这条会提醒重新评估。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={"url": "https://cdn.example.com/" + "a" * 2100})
    assert r.status_code == 422, r.text[:200]
    row = await _asset_row(session, aid)
    assert row.kind == "upload" and row.url is None


async def test_convert_requires_url_field(session):
    """缺 `url` → 422，且资源**一字未改**（没有半个「空转换」）。"""
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                         json={})
    assert r.status_code == 422, r.text[:200]
    row = await _asset_row(session, aid)
    assert row.kind == "upload" and await _asset_bytes_intact(session, row)


async def test_put_does_not_convert(session):
    """**「转换不在 PUT 上」这条设计决定必须是可观察的**。

    PUT 带着一个「看起来像是要换类型」的 `url` 字段，资源必须**仍然是 upload 型、
    字节仍然在、地址仍然是空**。反过来实现（把转换挂到 PUT）的话这条会红
    —— 而那正是 D16 否掉的形态：PUT 可安全重试，不该带着丢数据。

    ## ⚠️ 2026-10-09：`url` 成了 PUT 的**真字段**，期望状态码从 200 变成 400

    本用例的第一版断言的是「PUT 带 url → 200 且什么也不做（pydantic 忽略
    多余字段）」。需求②给 url 型加了改地址的能力，`url` 于是不再是被忽略的
    多余字段，而是一个要被校验的真字段 —— upload 型带它就是**非法输入**，
    明确 400 比「静默忽略」好（后者让用户以为改成功了）。

    ⚠️ **要守的不变量没变，而且更严了**：以前「静默 no-op」与「真的执行了
    转换但恰好失败了」在这条用例里同为 200；现在 400 把「压根不接受这种请求」
    变成可观察的，而 kind / url / 字节三侧的断言**逐条保留** —— 它们才是
    D16 的正题（PUT 不碰类型、不丢字节、不写地址）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{aid}",
                        headers=_bearer("alice"),
                        json={"url": "https://cdn.example.com/sneaky.png",
                              "name": "renamed"})
        assert r.status_code == 400, (
            f"PUT 带 url 绝不能顺带转换类型（成功或静默忽略都不行）：{r.text[:200]}")
        assert "外部链接" in r.json()["message"], r.json()
    row = await _asset_row(session, aid)
    assert row.kind == "upload", "PUT 不得顺带转换类型"
    assert row.url is None
    assert await _asset_bytes_intact(session, row), "PUT 不得丢字节"
    # ⚠️ **同名与「资源名冲突」无关**：这里断的是「这一行没被改坏」，
    # 不是「改名能不能成功」（那是 test_update_asset_rename 的职责）。
    # 400 的路径必须**整条事务放弃** —— 实现若在闸门之前 commit 了 name，
    # 下一行会挂在别的资源上，而本例断不出来；那种写法由 409 那条断。


def test_no_url_to_local_conversion_endpoint_exists():
    """**D16 的负向守卫**：「URL → 本地」必须**不存在**，且不留钩子。

    断的是**不存在**而不是行为：转换方向的另一半必须由服务端代抓才能拿到
    字节，而 mock 端点**免认证公开**（`/mock/{code}/**` 无需任何 token）——
    于是「把任意外部 URL 抓成字节」的原语对**匿名请求者**开放，那正是
    **开放代理**（规格 §6/D9 的不变式）。将来谁想加这个端点，这一条会逼他
    先改规格、并在报告里论证 SSRF 闸门。

    ⚠️ 判据是「路径里含 convert 的路由**只有** convert-to-url 这一条」。
    写成 `assert "convert-to-local" not in paths` 的话，改个名字
    （`import-from-url`、`pull-into-asset`）就绕过去了 —— 那才是钩子该有的
    自由度。
    """
    paths = {getattr(r, "path", "") for r in app.routes}
    convert_paths = {p for p in paths if "convert" in p}
    assert convert_paths == {
        "/api/v1/projects/{project_id}/assets/{asset_id}/convert-to-url"
    }, f"出现了 D16 之外的转换端点：{sorted(convert_paths)}"


async def test_convert_requires_authentication(session):
    """未登录 → 401（转换会丢字节，比读危险得多，权限门不能松）。"""
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid),
                         json={"url": "https://cdn.example.com/x.png"})
    assert r.status_code == 401, r.text


async def test_convert_public_project_stranger_is_403(session):
    """公开项目：读走 require_member、写走 require_member_strict（与上传同口径）。"""
    _, p = await _seed(session)
    p.is_public = True
    await session.commit()
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        r = await c.post(_convert_url(p.id, aid), headers=_bearer("stranger"),
                         json={"url": "https://cdn.example.com/x.png"})
    assert r.status_code == 403, r.text
    assert r.json()["message"] == "公开项目仅项目成员可编辑"
    row = await _asset_row(session, aid)
    assert row.kind == "upload" and await _asset_bytes_intact(session, row)


async def test_convert_cross_project_404_is_identical_to_missing(
        session, other_project):
    """**跨项目一律 404，且与「不存在」逐字相同**（与既有隔离口径同一个形状）。

    判据与 `test_cross_project_404_is_identical_to_missing` 同款：断的是
    `foreign.json() == missing.json()`（整份响应体相等），不是状态码相等。
    断状态码的话，一个「跨项目 404 + 另一句文案」的实现照样绿 ——
    而那句话本身就是存在性探测接口（规格 §9）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        other_id = (await c.post(
            f"{_ASSETS_URL.format(pid=other_project.id)}/url",
            headers=_bearer("alice"),
            json={"name": "b", "url": "http://x/b.png"})).json()["id"]
        foreign = await c.post(_convert_url(p.id, other_id),
                               headers=_bearer("alice"),
                               json={"url": "https://cdn.example.com/stolen.png"})
        missing = await c.post(_convert_url(p.id, 99999999),
                               headers=_bearer("alice"),
                               json={"url": "https://cdn.example.com/none.png"})
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    assert foreign.json()["message"] == "资源不存在"
    # 不得回显被探测资源的任何标识
    assert "http://x/b.png" not in foreign.text
    assert "cdn.example.com/stolen.png" not in foreign.text
    # 且 B 项目那行必须**原封不动**（越权写入是最坏的结果）
    row = await _asset_row(session, other_id)
    assert row.url == "http://x/b.png"


async def test_convert_keeps_raw_endpoint_working(session):
    """转换后 `/raw` 与预览端点给的是**指针**，不是坏字节。

    同一份损坏数据不允许在一个端点是 200、在另一个是错误；反过来也一样：
    转成 url 型之后两个预览端点都必须走 `_url_pointer` 那条路。断的是
    **端到端契约**（前端只有一套判读逻辑），不是某一行实现。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = await _uploaded_png_id(c, p.id)
        await c.post(_convert_url(p.id, aid), headers=_bearer("alice"),
                     json={"url": "https://cdn.example.com/moved.png"})
        ex = await _asset_example(session, p, f"asset:{aid}")
        raw = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                          headers=_bearer("alice"))
        prev = await c.get(
            f"/api/v1/projects/{p.id}/examples/{ex['example_id']}/image",
            headers=_bearer("alice"))
    pointer = {"kind": "url", "url": "https://cdn.example.com/moved.png"}
    assert raw.status_code == 200 and raw.json() == pointer, raw.text
    assert prev.status_code == 200 and prev.json() == pointer, prev.text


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
    """**安全不变量：`or not is_bitmap_mime(mime)` 承载 XSS 防线**。

    嗅探只读前 256 字节，「大量空白填充 + <script>」会被判成 text/plain 而
    不进脚本类 denylist。已接受的边界 —— 正因如此任何非位图都强制下载，
    即便 mime 判错，浏览器也只会下载而不会执行。

    判据是**白名单**（`asset_sniff.IMAGE_MIME_WHITELIST`）而不是
    `mime.startswith("image/")`：前缀判定会把 `image/svg+xml` 划进可内联
    渲染那一侧，而 nosniff 不阻止浏览器执行 SVG 里的 `<script>`。
    共享出口是 `asset_store.is_bitmap_mime`（B3 起 mock 端点、PUT 守卫、
    上传默认 delivery 共用同一个函数）。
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
    "Ünï.png", "naïve.pdf", "café.txt",
])
async def test_raw_non_ascii_filename_produces_pure_ascii_disposition(session, filename):
    """**不可删**：非 ASCII 文件名走 attachment 分支时，头值必须恒为纯 ASCII。

    ⚠️ 这条曾经是**空转的**：载荷是 PNG → mime=image/png → delivery 默认
    `inline` → 条件 `delivery=="attachment" or not is_bitmap_mime(mime)`
    两个分支都为假 → **根本不发 Content-Disposition** → 断言走
    `cd is None or cd.isascii()` 的短路分支，`h11.bytesify` 那两行一次都没跑。
    「注释声称在守的」与「实际验了的」必须对得上，所以：
    - 载荷是 **PDF**（非位图 → 必走 attachment 分支）
    - 先 `assert cd is not None`，把「没发头」判成失败而不是通过
    - 再判 ASCII，并手工过 h11(ascii) 与 Starlette(latin-1) 两个编码器
      （⚠️ h11 只是**测试里的一个编码器**：生产上 uvicorn `--http auto` 选
      httptools，响应头零校验 —— 见 asset_store.url_header_problem 的 docstring）

    为什么必须是纯 ASCII：Starlette 的 MutableHeaders 用 latin-1、h11 的
    bytesify 用 ascii。CJK(>U+00FF) 在 Starlette 就 UnicodeEncodeError → 500；
    拉丁 1 区间字符（Ü/ï/é）静默通过、到 h11 仍是裸高位字节，直接落上
    响应线成畸形头（连报错都没有）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, filename, PDF)).json()[0]
        assert created["mime"] == "application/pdf"
        assert created["delivery"] == "attachment"
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    cd = r.headers.get("content-disposition")
    # 先确认头真的发了 —— 不给「短路通过」留缝
    assert cd is not None, "非位图必须带 Content-Disposition，本例却没发"
    assert cd.isascii(), f"non-ascii header: {cd!r}"
    assert cd.startswith("attachment; ")
    # 手工过一遍两个编码器（ASGITransport 观察不到 h11，见下方注释）
    import h11
    from starlette.datastructures import MutableHeaders

    h11._headers.bytesify(cd)
    MutableHeaders(raw=[]).__setitem__("content-disposition", cd)


async def test_raw_non_ascii_filename_after_put_attachment(session):
    """同一不变量的第二条路径：位图先 inline，PUT 翻成 attachment 后再取。

    只验「非位图必下载」这一条分支会漏掉「位图被显式改成下载」这条 ——
    两者都调同一个函数，但只有这条能证明**位图 + 非 ASCII 名**也不炸。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "头像.png", PNG)).json()[0]
        assert created["delivery"] == "inline"
        r_put = await c.put(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}",
                            headers=_bearer("alice"),
                            json={"delivery": "attachment"})
        assert r_put.status_code == 200, r_put.text
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{created['id']}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    cd = r.headers.get("content-disposition")
    assert cd is not None, "delivery=attachment 必须发 Content-Disposition"
    assert cd.isascii(), f"non-ascii header: {cd!r}"
    import h11

    h11._headers.bytesify(cd)


def test_asgitransport_cannot_observe_h11_encoding():
    """**方法论守卫**：涉及真实 h11 头编码行为的断言，不能只靠 ASGITransport。

    httpx 的 ASGITransport 直接拿 ASGI 消息里的 headers（已是 str），
    **不经过 h11 的 bytesify**，也看不到 latin-1 编码是否抛异常。所以
    「非 ASCII 头值会不会 500」在 ASGITransport 下**测不出来** ——
    脏值含裸 CRLF 时它甚至会安静地 200（CRLF 在头值内部，不会变成独立头键）。

    这条测试记下事实本身：**用 `h11._headers.normalize_and_validate` 直接断言
    字节层**，那才是 h11 真正校验响应头的地方（`bytesify` 只做 ascii 编码，
    不查 `field_value` 正则 —— 实测它放过裸 CRLF，所以只断言 bytesify 会
    给出「CRLF 也安全」的假结论）。或起真 uvicorn。
    """
    from h11._headers import normalize_and_validate
    from starlette.datastructures import MutableHeaders

    def _h11_accepts(value: str) -> bool:
        try:
            normalize_and_validate([("content-disposition", value)])
            return True
        except Exception:
            return False

    # ① 裸 CRLF：h11 的 field_value 正则不容 \s → LocalProtocolError
    assert not _h11_accepts('attachment; filename="a\r\nX-Injected: 1"')
    # ② CJK：在 h11 的 ascii 编码就炸；Starlette 的 latin-1 编码更早炸
    assert not _h11_accepts('attachment; filename="头像.png"')
    with pytest.raises(UnicodeEncodeError):
        MutableHeaders(raw=[]).__setitem__(
            "content-disposition", 'attachment; filename="头像.png"')
    # ③ 拉丁 1 区间（Ü/ï）才是**最难发现**的那个：Starlette 的 latin-1 编码
    #    成功（不抛），到 h11 的 ascii 编码才炸。所以「不抛异常」根本不是
    #    判据 —— 唯一能验的是产物恒为纯 ASCII。①②验「危险输入被拒」，
    #    ③验「危险输入被转成安全形态」，三条合起来才覆盖两个失效模式。
    for name in ("Ünïcode.png", "头像.png", "naïve.pdf", "日本語.txt"):
        value = content_disposition(name)
        assert value.isascii(), f"{name} 产生了非 ASCII 头值：{value!r}"
        assert _h11_accepts(value), f"{name} 的头值 h11 不接受：{value!r}"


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
    """**脏数据边界**：字节取不出来时必须 400。

    Task 4 两代行各造一次：新格式行把对象行的 content_b64 改成非法 base64
    （读路径 open_object 的 binascii 异常要在 read_asset_bytes 内归一成
    AppError 400）；旧格式行（object_id=NULL）在 Asset.content_b64 塞非法
    base64（decode_asset 的 ValueError 同样归一）。全仓只注册 AppError，
    ValueError 逃出去就是 500，撞规格 §9 的 500 禁令。回 400 而非 500：
    字节取不出来是「这行数据坏了」，不是「服务炸了」。
    """
    from app.models.asset import Asset
    from app.models.storage_object import StorageObject

    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    obj = await session.get(StorageObject, row.object_id)
    obj.content_b64 = "!!!not-valid-base64!!!"  # 新格式行：坏在对象行
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "bad_request"

    # 旧格式行：object_id 置空 + content_b64 塞非法 base64
    row.object_id = None
    row.content_b64 = "!!!not-valid-base64!!!"
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert r.json()["error"] == "bad_request"


async def test_raw_unknown_kind_is_400_not_empty_200(session):
    """**第三种 kind 必须 400**：同一份损坏数据不允许在一个端点是 200。

    `kind='weird'` 原来落进字节分支，而 `content_b64` 是 NULL 时
    `decode_asset("")` 给 `b""` → **200 + 0 字节附件**：资源库 UI 只能显示一个
    坏预览，**没有任何信号让用户重传**；同一行在 mock 端点却是受控 500。
    理由是**契约不一致**，不是「与 mock.py 对称」。

    顺带把 `content_b64` 填成**合法** PNG：那样修前的症状更刺眼（200 + 一张
    完整图片，但 kind 语义完全不对），而 NULL 那一支由本条的默认路径覆盖。
    """
    import base64 as _b64

    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    row.kind = "weird"
    row.content_b64 = _b64.b64encode(PNG).decode()
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 400, f"第三种 kind 不该有响应体：{r.text[:200]}"
    assert r.json()["error"] == "bad_request"
    assert "损坏" in r.json()["message"]


async def test_raw_svg_mime_is_not_treated_as_bitmap(session):
    """`image/svg+xml` 不在位图白名单 → /raw 也必须强制下载（B3 的 I-1 同形态）。

    端点是成员权限级，但判据必须是同一个：`startswith("image/")` 会把 svg
    划进可内联渲染那一侧，而 nosniff 不阻止浏览器执行 SVG 里的 `<script>`。
    """
    from app.models.asset import Asset

    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">'
           b"<script>alert(1)</script></svg>")
    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    row.mime = "image/svg+xml"
    row.filename = "x.svg"
    row.delivery = "inline"
    row.content_b64 = __import__("base64").b64encode(svg).decode()
    await session.commit()
    async with _client() as c:
        r = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                        headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    cd = r.headers.get("content-disposition")
    assert cd is not None, "svg 不是位图，必须强制下载，本例却内联下发了"
    assert cd.startswith("attachment; ")
    assert r.headers["x-content-type-options"] == "nosniff"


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


async def test_public_project_stranger_cannot_read_assets(session):
    """公开项目：访客连资源库列表/原始字节都不可读（管理界面只对成员开放）。"""
    _, p = await _seed(session)
    p.is_public = True
    await session.commit()
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        up = await _upload(c, p.id, "a.png", PNG)
        aid = up.json()[0]["id"]
        r_list = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("stranger"))
        r_raw = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                            headers=_bearer("stranger"))
        r_write = await c.post(
            _ASSETS_URL.format(pid=p.id), headers=_bearer("stranger"),
            files={"files": ("b.png", io.BytesIO(PNG), "image/png")})
    assert r_list.status_code == 403, r_list.text
    assert "仅项目成员可查看资源库" in r_list.text
    assert r_raw.status_code == 403, r_raw.text
    assert r_write.status_code == 403, r_write.text
    assert r_write.json()["message"] == "公开项目仅项目成员可编辑"


async def test_viewer_can_read_assets(session):
    """viewer 是真实成员：列表与 raw 都 200。"""
    from app.models.project import ProjectMember
    _, p = await _seed(session)
    v = User(username="viewer1", password_hash=hash_password("p"))
    session.add(v)
    await session.commit()
    await session.refresh(v)
    session.add(ProjectMember(project_id=p.id, user_id=v.id, role="viewer"))
    await session.commit()
    async with _client() as c:
        up = await _upload(c, p.id, "a.png", PNG)
        aid = up.json()[0]["id"]
        r_list = await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("viewer1"))
        r_raw = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                            headers=_bearer("viewer1"))
    assert r_list.status_code == 200, r_list.text
    assert r_raw.status_code == 200, r_raw.text


async def test_public_project_stranger_can_still_preview_example_image(session):
    """刻意的不对称：资源库管理面收紧，但模板 asset:<id> 的预览字节仍对访客可读
    （它本来就通过匿名 mock 暴露；收紧只会打断访客看公开项目模板预览）。"""
    _, p = await _seed(session)
    p.is_public = True
    await session.commit()
    session.add(User(username="stranger", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        _created, ex = await _mk_asset_example(session, c, p)
        r = await c.get(
            f"/api/v1/projects/{p.id}/examples/{ex['id']}/image",
            headers=_bearer("stranger"))
    assert r.status_code == 200, r.text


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


def test_router_never_builds_content_disposition_by_hand():
    """**唯一出口的守卫**：Content-Disposition 只能由 `content_disposition()` 拼。

    路由层自己 f-string 拼这个头有两种失效模式，f-string 只能挡住第一种：
    CJK 文件名在 Starlette 的 latin-1 编码就 UnicodeEncodeError → 500；
    重音符文件名 latin-1 编码成功、裸高位字节直接上响应线成畸形头（连报错都没有）。
    I3 修复（中文名不 500）正是靠这条约束兜着。

    ⚠️ 判据必须**大小写不敏感**（`line.lower()`）。这个测试的第一版写成
    `'"content-disposition"' in line`，而源码里用的是 title case 的
    `headers["Content-Disposition"]` —— 全文件匹配数 0，循环体一次都不跑，
    **恒真**。实测注入 title case 版本它绿、注入小写版本它红：
    守不住它 docstring 声称的那条不变量。

    合法形态只有一种（`headers["Content-Disposition"] = content_disposition(...)`
    拆两行），所以判据用「出现头名的行必须同时出现 `content_disposition(`」——
    同一行的直接赋值、以及任何形式的字符串拼接/手写都会被这条抓住。
    """
    from app.routers import assets as assets_router

    with open(inspect.getfile(assets_router), encoding="utf-8") as fh:
        src = fh.read()
    hits = 0
    for lineno, line in enumerate(src.splitlines(), 1):
        # 跳过纯注释行：模块 docstring 里**点名**了 Content-Disposition
        # （说明为什么只能走那一个出口），把注释也算成「手写头」会逼后人删注释
        if line.lstrip().startswith("#"):
            continue
        if "content-disposition" in line.lower():
            hits += 1
            assert "content_disposition(" in line, (
                f"assets.py:{lineno} 手写了 Content-Disposition 头名 —— "
                f"必须走 asset_store.content_disposition()：{line.strip()}"
            )
    # 守卫本身要有效：先确认这个判据真能看见路由里那些 Content-Disposition 行
    # （上面的循环每次都在跑，就说明命中数不为 0；这里把「会不会恒真」写成断言）
    assert hits >= 1, (
        "源码里一处 Content-Disposition 都没匹配到 —— 判据已失效（大小写？"
        "还是头名被改名了？），这条守卫现在是恒真的"
    )


# ---------------------------------------------------------------------------
# PUT 改网址（需求②）
#
# ## 判据独立性
#
# 文案写成**独立字面量**，不从 `app.routers.assets` import `_URL_SHAPE_MSG` ——
# 常量从被测模块 import 就是「自己和自己比」，改文案两侧一起变、用例恒绿
# （本文件 1322 行起的纪律）。下面只断**语义片段**（"外部链接" / "2048" /
# "http://" / "中文"），这些片段即使文案润色也应当保留。
# ---------------------------------------------------------------------------

_URL_LEN_LIMIT = 2048
# 构造「恰好 2048 字符」与「2049 字符」两个地址。基准前缀固定 20 字符，
# 让两条用例共用同一个前缀 ⇒ 差异**只在长度**上，不掺 scheme/字符集别的变量。
_URL_PREFIX = "https://example.com/"
_URL_EXACT_2048 = _URL_PREFIX + "a" * (_URL_LEN_LIMIT - len(_URL_PREFIX))
_URL_OVER_2048 = _URL_EXACT_2048 + "a"

# 「本次不传该字段」的哨兵：不能用 None，因为 None 本身是一个**有语义**的取值
# （asset_delivery 的 null = 继承；AssetUpdate.url 的 null = 不改）。
_UNSET = object()


async def _url_asset(c: AsyncClient, pid: int, name: str = "外链",
                     url: str = "https://example.com/old.png") -> dict:
    """建一条 URL 型资源。走真实端点，这样 url 型那一行的形状天然一致。"""
    r = await c.post(f"{_ASSETS_URL.format(pid=pid)}/url",
                     headers=_bearer("alice"), json={"name": name, "url": url})
    assert r.status_code == 201, r.text
    return r.json()


async def _put_asset(c: AsyncClient, pid: int, aid: int, **body):
    return await c.put(f"{_ASSETS_URL.format(pid=pid)}/{aid}",
                       headers=_bearer("alice"), json=body)


async def _api_row(session, project, path: str = "/dl") -> int:
    """建一条 GET 接口，返回 api_id（mock 端点用得上 response_body 的那条路径）。"""
    from app.models.api import Api

    api = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(api)
    await session.commit()
    await session.refresh(api)
    return api.id


async def _post_asset_example(c: AsyncClient, api_id: int, body: str,
                              *, asset_delivery=_UNSET):
    """**经真实端点**建一条引用资源的响应模板。

    刻意不走 ORM 直接插行：那样会漏掉「schema 校验 → 路由逐字段构造 → 读回」
    这一整段 —— 而 `create_example` 是**逐字段白名单**构造的，漏一列不会有任何
    报错，只是那一列永远是 NULL（本轮实际差点就这么发生，见该 handler 里的注释）。
    """
    payload = {
        "name": "默认响应", "status_code": 200, "is_default": True,
        "response_format": "asset", "response_body": body,
    }
    if asset_delivery is not _UNSET:
        payload["asset_delivery"] = asset_delivery
    return await c.post(f"/api/v1/apis/{api_id}/examples",
                        headers=_bearer("alice"), json=payload)


async def _example_asset_delivery(session, example_id: int):
    """绕开 identity map 重读模板行的 asset_delivery（验的是**落库**结果）。"""
    from app.models.example import ApiExample

    return (await session.execute(
        select(ApiExample).where(ApiExample.id == example_id)
        .execution_options(populate_existing=True))).scalar_one().asset_delivery


async def test_update_asset_url_changes_address(session):
    """**主路径**：url 型资源的网址可改，且**真的落库**。

    断三处而不断一处：响应体、库里的行、以及 mock 端点的 Location。只断响应体的话，
    「写到了别处 / 事务回滚 / 读的是内存态对象」都能通过 ——
    `_asset_row` 用 `populate_existing` 就是为了绕开 identity map（见它的 docstring）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"],
                             url="https://example.com/new.png")
        assert r.status_code == 200, r.text
        assert r.json()["url"] == "https://example.com/new.png"
        row = await _asset_row(session, created["id"])
        assert row.url == "https://example.com/new.png"
        api_id = await _api_row(session, p)
        ex = await _post_asset_example(c, api_id, f"asset:{created['id']}")
        assert ex.status_code == 201, ex.text
        # mock 端点免认证：改完的地址必须**原样**出现在 302 的 Location 上。
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 302, mock.text
    assert mock.headers["location"] == "https://example.com/new.png", mock.headers


async def test_update_asset_upload_kind_rejects_url(session):
    """**只有 url 型能改网址**。upload 型带 url → 400，且**一个字节都不许写**。

    最后那半（「不许写」）是这条用例真正的价值：只断 400 的实现里，
    「先 `row.url = ...` 再判 kind」的写法照样绿，而它会把一个 upload 型资源
    悄悄填上一个它根本不使用的地址 —— 那行会在 D16 的转换/删除判定里变成噪音。
    """
    _, p = await _seed(session)
    async with _client() as c:
        png = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await _put_asset(c, p.id, png["id"],
                             url="https://example.com/x.png")
    assert r.status_code == 400, r.text
    assert "外部链接" in r.json()["message"], r.json()
    row = await _asset_row(session, png["id"])
    assert row.url is None, "upload 型被写上了地址（改网址只给 url 型）"
    assert row.kind == "upload"


async def test_update_asset_unknown_kind_rejects_url(session):
    """**第三种 kind 不许改网址**（不变式：不许「看不懂的 kind」参与语义决策）。

    这里问的是「**这是** url 吗」→ 白名单式 `!= "url"`。把实现「照抄」成
    `kind != "upload"`（`convert_asset_to_url` 的问法）就真的 fail-open：
    脏 kind 会被当成有地址可改的资源。这与
    `test_update_asset_unknown_kind_is_not_exempt_from_inline_guard` 是同一个
    不变量的两个方向（那里问「谁豁免」，这里问「这是谁」）。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    async with _client() as c:
        png = (await _upload(c, p.id, "a.png", PNG)).json()[0]
    row = (await session.execute(
        select(Asset).where(Asset.id == png["id"]))).scalar_one()
    row.kind = "weird"   # 脏数据：第三种 kind（API 造不出来）
    await session.commit()
    async with _client() as c:
        r = await _put_asset(c, p.id, png["id"], url="https://example.com/x.png")
    assert r.status_code == 400, f"第三种 kind 不该被放行改网址：{r.text[:200]}"
    assert "外部链接" in r.json()["message"]


@pytest.mark.parametrize("bad_url", [
    "javascript:alert(1)",          # 前端 :href 上点击即执行
    "data:text/html;base64,PHN2Zz4=",  # 同样能带 <script>
    "ftp://example.com/a.png",
    "file:///etc/passwd",
    "//evil.example.com/a.png",     # 无 scheme，协议相对
    "http://example.com/a b.png",   # 裸空格（合法 URL 必须 percent-encode）
    "http://example.com/a\nb.png",  # 末尾换行：Python 的 `$` 会放过它
])
async def test_update_asset_url_rejects_bad_scheme(session, bad_url):
    """scheme / 空白 / 换行三道闸门，与**创建端点同一个正则、同一个文案常量**。

    「同一个正则」是本条的核心：改网址若另写一份正则（比如漏了 `\\Z` 那一半），
    这条会红；而一个 `http://…/a\\nb.png` 混进库里之后，mock 端点会把它**原样**
    搬进 302 的 Location —— 那是**免认证公开**端点上的头注入。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=bad_url)
    assert r.status_code == 400, f"{bad_url!r} 本该被拒：{r.text[:200]}"
    msg = r.json()["message"]
    assert "http://" in msg and "https://" in msg, msg   # 形状文案的语义片段
    row = await _asset_row(session, created["id"])
    assert row.url == "https://example.com/old.png", "非法地址不许落库"


@pytest.mark.parametrize("label, bad_url, expect", [
    ("非 ASCII", "https://例子.example.com/a.png", "中文"),
    ("控制字符", "https://example.com/a\x01b.png", "控制字符"),
])
async def test_update_asset_url_rejects_header_unsafe_chars(session, label, bad_url,
                                                            expect):
    """`_ascii_url` 那道闸门在**改网址这条路上也必须跑**。

    这道闸门挡的不是形状（`\\x01` 与 `\\n` 都不是 `\\s`，能过 `_URL_RE`），
    而是「能不能原样搬进 HTTP 响应头」。漏掉它的后果是：改地址这条路上
    什么提示都没有，而 mock 端点在**免认证公开**的 URL 上抛 UnicodeEncodeError
    或 LocalProtocolError ⇒ 500 逃逸（规格 §9 禁令）。

    `_ascii_url` 是与创建/转换端点**同一个函数**，所以这里是三条写路径的第三份
    覆盖，不是第四套判据。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=bad_url)
    assert r.status_code == 400, f"{label} 本该被拒：{r.text[:200]}"
    assert expect in r.json()["message"], r.json()
    row = await _asset_row(session, created["id"])
    assert row.url == "https://example.com/old.png", f"{label} 混进了库"


async def test_update_asset_url_over_2048_rejected(session):
    """超长 → 400（中文），**不是** 500：越界必须在入库前挡住。

    `url` 列是 `String(2048)`，MySQL 严格模式下超长是 DataError ⇒ 500，
    而用户做的事只是「粘了个长地址」。注意这条**没有** pydantic 兜底
    （`AssetUpdate.url` 刻意不给 max_length，见 schema 的 docstring），
    所以删掉路由里的长度判断时**只有这条用例会红**。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=_URL_OVER_2048)
    assert r.status_code == 400, f"超长地址不该走到 DB：{r.text[:200]}"
    assert "2048" in r.json()["message"], r.json()
    row = await _asset_row(session, created["id"])
    assert row.url == "https://example.com/old.png", "超长地址落库了"


async def test_update_asset_url_at_exact_2048_accepted(session):
    """**边界对侧**：恰好 2048 字符**必须**通过（判据是 `> 2048`，不是 `>=`）。

    与上一条成对：只有「超长被拒」一条时，`>= 2048` 这个 off-by-one 照样绿
    —— 而它会让一条合法地址在用户手里莫名其妙存不进去。
    """
    assert len(_URL_EXACT_2048) == _URL_LEN_LIMIT
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=_URL_EXACT_2048)
    assert r.status_code == 200, f"恰好 {_URL_LEN_LIMIT} 字符不该被拒：{r.text[:200]}"
    row = await _asset_row(session, created["id"])
    assert row.url == _URL_EXACT_2048
    assert len(row.url) == _URL_LEN_LIMIT


async def test_update_asset_without_url_field_keeps_existing_address(session):
    """**省略 = 不改**（需求②的核心语义）。

    URL 型资源的地址是用户填进去的；一次「只改名字」的保存请求把它清成 NULL，
    后果是运行时的 302 分支判定「地址已损坏」⇒ **免认证公开**端点上的受控 500。
    只断 200 的实现里，`if body.url is not None:` 写成 `if True:` / `row.url = None`
    都能过；所以这条断的是「**库里的原值还在**」。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], name="只改名字")
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "只改名字"
    assert r.json()["url"] == "https://example.com/old.png", r.json()
    row = await _asset_row(session, created["id"])
    assert row.url == "https://example.com/old.png", "没传 url 却把地址清了"


async def test_update_asset_explicit_null_url_is_noop(session):
    """**显式传 `{"url": null}` 也是「不改」**，不是「清空」。

    `AssetUpdate` 的三个字段统一用 `is not None` 判「本次不改」，
    所以显式 null 与省略等价。钉它的理由：`_delivery` 守卫之外，另一条同样
    常见的实现是 `exclude_unset` + 「显式 null 即清空」，那条实现会让前端一个
    `{...form, url: null}` 的整体回传把地址清成 NULL（见 schema docstring
    「三态语义」一节 —— 清空地址没有正路，只有删资源）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=None)
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://example.com/old.png", r.json()
    row = await _asset_row(session, created["id"])
    assert row.url == "https://example.com/old.png", "显式 null 把地址清了"


async def test_update_asset_empty_body_is_noop_for_url_asset(session):
    """空 body 对 url 型资源同样 no-op（name 与 url 都得留住）。"""
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"])
    assert r.status_code == 200, r.text
    assert r.json()["name"] == created["name"]
    assert r.json()["url"] == created["url"]
    row = await _asset_row(session, created["id"])
    assert row.url == created["url"] and row.name == created["name"]


async def test_update_asset_name_and_url_together(session):
    """**同一次 PUT 改两个字段，两个都要生效**（PUT 是幂等的整体替换，不是增量补丁）。

    钉的是「后一段覆盖前一段」这类实现：把 name 块和 url 块写成同一个
    `row.url = ...; row.name = ...` 分支、或在 url 块里 `continue` 掉后面的逻辑，
    只有这条会红。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], name="新名字",
                             url="https://cdn.example.org/avatar.png")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "新名字" and body["url"] == "https://cdn.example.org/avatar.png"
    row = await _asset_row(session, created["id"])
    assert row.name == "新名字"
    assert row.url == "https://cdn.example.org/avatar.png"


async def test_update_asset_url_keeps_filename_within_column_width(session):
    """改网址时 `filename` 跟着走，且**截断到 255**（该列列宽）。

    `create_url_asset` 与 `convert_asset_to_url` 都把 filename 定成 `url[:255]`；
    PUT 若只改 url 不改它，这一行就成了三条写路径里唯一形状不一致的 ——
    而列表页展示的文件名会与实际地址对不上。不截断则撞 DataError ⇒ 500。
    载荷取恰好 2048 的那条：它长于 255，**不截断必然红**。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created = await _url_asset(c, p.id)
        r = await _put_asset(c, p.id, created["id"], url=_URL_EXACT_2048)
    assert r.status_code == 200, r.text
    row = await _asset_row(session, created["id"])
    assert row.filename == _URL_EXACT_2048[:255]
    assert len(row.filename) <= 255


# ---------------------------------------------------------------------------
# 模板级资源展示方式 asset_delivery（需求④）
#
# ## 语义（必读，否则看不懂下面每条在守什么）
#
# 生效值 = `example.asset_delivery or asset_row.delivery`，三态：
#   NULL          继承资源库那一行
#   inline        本模板预览（**仅位图**）
#   attachment    本模板强制下载
#
# ## 承重的安全不变量：**模板覆盖不是绕过 XSS 防线的开关**
# mock 端点是免认证公开的，而 `is_bitmap_mime(mime)` 那一半防的是
# 「空白填充的 <script> 被嗅探成 text/plain，于是 SVG/HTML 被浏览器执行」。
# 模板级 inline **不能**把非位图放回可内联渲染的那一侧。
# ---------------------------------------------------------------------------


async def _mk_asset_example(session, c, p, *, filename="a.png", raw=PNG,
                            asset_delivery="inline", example_delivery=_UNSET,
                            path="/dl"):
    """建一条 upload 型资源 + 一条引用它的模板（模板**经端点**建）。

    `asset_delivery` 走 PUT 改资源库那一行；`example_delivery` 走模板。
    两者刻意分开成两个参数：下面每条用例要验的正是「谁赢」，
    混成一个参数就没法表达「资源库 inline + 模板 attachment」。
    """
    created = (await _upload(c, p.id, filename, raw)).json()[0]
    if asset_delivery != created["delivery"]:
        flipped = await _put_asset(c, p.id, created["id"],
                                   delivery=asset_delivery)
        assert flipped.status_code == 200, flipped.text
        # ⚠️ 同步回 `created`：它是**上传时**的响应体，不跟着 PUT 变。
        # 留着旧值的话，下面每条用例的「前提」断言（`created["delivery"] == ...`）
        # 断的是一个已经不成立的设定，而断言本身看着还是绿的。
        created = flipped.json()
    api_id = await _api_row(session, p, path=path)
    r = await _post_asset_example(c, api_id, f"asset:{created['id']}",
                                  asset_delivery=example_delivery)
    assert r.status_code == 201, r.text
    return created, r.json()


async def test_example_asset_delivery_attachment_sends_disposition(session):
    """模板设 `attachment` → mock 端点**真的**发 `Content-Disposition: attachment`。

    前提：资源库那一行是位图 + inline（缺省）。所以这条**只能**由模板覆盖实现，
    不存在「碰巧资源库就是 attachment」的恒真路径。
    另外断资源库那一行**没被改** —— 覆盖必须是模板级、一次性的，
    否则「改一个接口的展示方式」会变成「改整个资源」。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="inline",
            example_delivery="attachment")
        assert created["delivery"] == "inline", "前提：资源库默认就是 inline"
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    assert mock.headers["content-disposition"].startswith("attachment"), (
        f"模板设了下载却内联下发了：{dict(mock.headers)}")
    assert mock.content == PNG
    row = await _asset_row(session, created["id"])
    assert row.delivery == "inline", "模板覆盖不该改资源库那一行"


async def test_example_asset_delivery_inline_omits_disposition_for_bitmap(session):
    """模板设 `inline` + **白名单位图** → **不发**该头（覆盖压过资源库的 attachment）。

    前提是资源库那一行是 attachment（位图 + attachment 合法），所以这条同样
    只能由「模板覆盖生效」实现。⚠️ 断言写成 `not in r.headers`：
    用 `get(...) or startswith(...)` 那种短路写法的话，「没发头」会判成通过，
    而这里「没发头」正是要断的东西（`test_mock_asset_response.py` 踩过这个坑，
    它把「没发头」显式判成失败）。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="attachment",
            example_delivery="inline")
        assert created["delivery"] == "attachment", "前提：资源库被翻成了下载"
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    assert "content-disposition" not in mock.headers, (
        f"模板说预览却发了下载头：{dict(mock.headers)}")
    assert mock.content == PNG


async def test_example_asset_delivery_none_follows_asset_attachment(session):
    """`None` 跟随资源库的 attachment（**方向一**：NULL = 继承，不是「总是预览」）。"""
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="attachment",
            example_delivery=None)
        assert ex["asset_delivery"] is None
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    assert mock.headers["content-disposition"].startswith("attachment"), (
        f"模板为 None 时没跟随资源库的下载设置：{dict(mock.headers)}")


async def test_example_asset_delivery_none_follows_asset_inline(session):
    """`None` 跟随资源库的 inline（**方向二**：与上一条成对）。

    只测方向一时，`effective = example.asset_delivery or "attachment"`
    （把 None 当成 attachment 的实现）能过；只测方向二时，
    `effective = example.asset_delivery or "inline"` 能过。两条都在才夹住。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="inline", example_delivery=None)
        assert ex["asset_delivery"] is None
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    assert "content-disposition" not in mock.headers, (
        f"资源库是预览、模板为 None，却发了下载头：{dict(mock.headers)}")


async def test_example_asset_delivery_inline_cannot_defeat_non_bitmap_guard(session):
    """**安全不变量**：模板说 inline，但资源是 PDF → 仍然强制下载。

    这是本轮最承重的一条。`or not is_bitmap_mime(mime)` 那一半承载 XSS 防线：
    嗅探只读前 256 字节，「大量空白填充 + <script>」会被判成 text/plain 而不进
    脚本类 denylist，于是任何非位图都必须强制下载。模板级 inline 是用户可写的
    字段，把它当成「可以关掉这半」的开关就等于开了一个免认证端点上的
    存储型 XSS 口子。

    载荷刻意用 **PDF**：它在 `/raw` 与上传路径上都是 application/pdf，
    且上传时缺省 delivery 就是 attachment —— 断的是「模板覆盖 + 白名单守卫」
    两者的合成，而不是任何一个单独的机制。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, filename="doc.pdf", raw=PDF,
            asset_delivery="attachment", example_delivery="inline")
        assert created["mime"] == "application/pdf"
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    cd = mock.headers.get("content-disposition")
    assert cd is not None, (
        "非位图被模板的 inline 放进了可内联渲染的一侧 —— XSS 防线被绕过了："
        f"{dict(mock.headers)}")
    assert cd.startswith("attachment"), cd
    assert mock.headers["x-content-type-options"] == "nosniff"


async def test_example_asset_delivery_inline_cannot_defeat_svg_guard(session):
    """同一条不变式的**判据边界**：svg 不是位图（白名单判定，不是 `image/` 前缀）。

    `startswith("image/")` 会把 `image/svg+xml` 划进可内联渲染那一侧，而 nosniff
    只禁止「纠正 CT」、不禁止浏览器按 CT 执行 SVG 里的 `<script>`。所以资源行是
    **直接写 ORM 造的脏 mime**（上传路径会把这种脚本收掉，见 sniff 的 denylist），
    而模板上写 inline —— 这正是「绕过判据」最可能发生的形态。
    """
    from app.models.asset import Asset

    _, p = await _seed(session)
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1">'
           b"<script>alert(1)</script></svg>")
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
    row = (await session.execute(
        select(Asset).where(Asset.id == aid))).scalar_one()
    row.mime = "image/svg+xml"
    row.filename = "x.svg"
    row.delivery = "inline"
    row.content_b64 = __import__("base64").b64encode(svg).decode()
    await session.commit()
    api_id = await _api_row(session, p, path="/dl")
    async with _client() as c:
        r = await _post_asset_example(c, api_id, f"asset:{aid}",
                                      asset_delivery="inline")
        assert r.status_code == 201, r.text
        mock = await c.get(f"/mock/{p.code}/dl")
    assert mock.status_code == 200, mock.text
    cd = mock.headers.get("content-disposition")
    assert cd is not None and cd.startswith("attachment"), (
        f"svg 被模板的 inline 放行了：{dict(mock.headers)}")


async def test_example_asset_delivery_does_not_loosen_member_preview(session):
    """**成员预览端点恒为最保守值**：模板覆盖只作用于 mock 端点。

    「试一试」预览端点（`GET .../examples/{id}/image`）要成员权限，而 mock 端点
    免认证公开；它的 Content-Disposition 传**字面量 "attachment"**、
    **不透传模板覆盖**（见该端点 docstring「让唯一出口的入参恒为最保守值」）。

    这条是**刻意的不对称**，钉它是为了防止有人把「预览应该和线上看到的一致」
    当成 bug 去「修」：改完之后，一个免认证公开端点上就多了一个由用户可写字段
    驱动的渲染面。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="inline",
            example_delivery="attachment")
        # ⚠️ 预览端点在 `/projects/{pid}/examples/{eid}/image`，**不在 /assets 下**
        # （它读的是 example，不是资源；挂到 assets 下会让人以为它要 asset_id）。
        preview = await c.get(
            f"/api/v1/projects/{p.id}/examples/{ex['id']}/image",
            headers=_bearer("alice"))
        mock = await c.get(f"/mock/{p.code}/dl")
    assert preview.status_code == 200, preview.text
    # 资源库那一行是 inline，位图 ⇒ 预览端点不发头；mock 端点发。
    assert "content-disposition" not in preview.headers, dict(preview.headers)
    assert mock.headers["content-disposition"].startswith("attachment"), (
        "前提失效：mock 端点没发下载头，说明覆盖根本没生效")


@pytest.mark.parametrize("bad_value", [
    "evil", "INLINE", "inline ", " inline", "attach", "attachment\n",
    "下载", "", "1",
])
def test_asset_delivery_whitelist_rejects_everything_else(bad_value):
    """**schema 层**白名单：create 与 update 共用同一个判定。

    走 pydantic 直接构造（不经 HTTP）：HTTP 层的 422 用例断的是「端点拒了」，
    这里断的是「**两个 schema 都拒**」—— 复制一份白名单到 `ExampleUpdate` 时
    只改一边的话，只有这条会红。
    大小写与前后空白都在参数里：`"INLINE"` 与 `"inline "` 在任何「先 strip /
    先 lower」的宽容实现下都会变成合法，而宽容正是这里要防的（省得前端枚举
    与后端列值对不上时静默存进去）。
    """
    from app.schemas.example import ExampleCreate, ExampleUpdate

    for schema in (ExampleCreate, ExampleUpdate):
        with pytest.raises(ValueError) as ei:
            schema(name="x", asset_delivery=bad_value)
        assert "展示方式" in str(ei.value), (
            f"{schema.__name__} 拒了 {bad_value!r} 但文案不是中文：{ei.value}")


def test_asset_delivery_allows_none_and_both_legal_values():
    """对照组：三个合法取值（含 None）都必须**通过**。

    没有这条的话，把白名单写成「一律拒绝」的实现能让上一条全绿。
    """
    from app.schemas.example import ExampleCreate, ExampleUpdate

    for value in (None, "inline", "attachment"):
        assert ExampleCreate(name="x", asset_delivery=value).asset_delivery == value
        assert ExampleUpdate(name="x", asset_delivery=value).asset_delivery == value


async def test_example_asset_delivery_invalid_value_rejected_by_create(session):
    """**经端点**：非法值在创建时就是 422，且**响应里不能出现英文 Pydantic 文案**。

    后半条是规格 §9 的 vendor-neutral：`Literal` 会吐
    "Input should be 'inline' or 'attachment'"。所以这里断「英文枚举文案不存在」，
    而不只是「状态码是 422」—— 后者对 Literal 与手写判定同样成立，守不住任何东西。
    另外断**没有半条数据入库**（422 的路径必须整条失败）。
    """
    from app.models.example import ApiExample

    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
        api_id = await _api_row(session, p)
        r = await _post_asset_example(c, api_id, f"asset:{aid}",
                                      asset_delivery="attachment!")
    assert r.status_code == 422, r.text
    assert "展示方式" in r.text, r.text
    assert "Input should be" not in r.text, (
        f"英文 Pydantic 文案漏给了用户（规格 §9）：{r.text}")
    rows = (await session.execute(
        select(ApiExample).where(ApiExample.api_id == api_id))).scalars().all()
    assert rows == [], f"422 之后仍落了行：{[x.id for x in rows]}"


async def test_example_asset_delivery_invalid_value_rejected_by_update(session):
    """**经端点**：更新时非法值也拒，且**原值不许被清掉**。

    只断 422 的实现里，「先 `setattr` 再校验」的写法照样绿，而它把一个本来
    正确的 attachment 覆盖改成了 NULL（= 跟随资源库）—— 用户没要求任何改动，
    线上行为却变了。所以断的是「库里那行没变」。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="attachment",
            example_delivery="attachment")
        r = await c.put(f"/api/v1/examples/{ex['id']}",
                        headers=_bearer("alice"),
                        json={"asset_delivery": "inline-please"})
    assert r.status_code == 422, r.text
    assert "展示方式" in r.text, r.text
    assert await _example_asset_delivery(session, ex["id"]) == "attachment", (
        "被拒的更新仍改了库里的覆盖值")


async def test_example_asset_delivery_roundtrip_create_update_clear(session):
    """创建 → 读回 → 改 → 读回 → **显式置 null 清除覆盖** → 读回。

    钉的是三件事：
    1. `create_example` 的逐字段构造**没有漏掉**这一列（漏了不报错、201 成功、
       只是永远 NULL —— 本轮实际差点发生）；
    2. `ExampleRead` 带这一列，否则编辑页看不出「被覆盖了」；
    3. **显式 null = 取消覆盖**（`exclude_unset` 会把它写回）。没有第 3 条的话，
       覆盖一旦设上就再也撤不掉，只能删模板重配。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
        api_id = await _api_row(session, p)
        made = await _post_asset_example(c, api_id, f"asset:{aid}",
                                         asset_delivery="attachment")
        assert made.status_code == 201, made.text
        eid = made.json()["id"]
        assert made.json()["asset_delivery"] == "attachment"
        read = await c.get(f"/api/v1/examples/{eid}", headers=_bearer("alice"))
        assert read.json()["asset_delivery"] == "attachment"
        upd = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                          json={"asset_delivery": "inline"})
        assert upd.status_code == 200, upd.text
        assert upd.json()["asset_delivery"] == "inline", upd.json()
        cleared = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                              json={"asset_delivery": None})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["asset_delivery"] is None, cleared.json()
    assert await _example_asset_delivery(session, eid) is None, "库里还是旧值"


async def test_example_asset_delivery_survives_clone(session):
    """**克隆要带上这一项**（`clone_example` 的构造是逐字段白名单，漏列不报错）。

    与 `create_example` 同一类风险：白名单式构造里漏掉一列，schema 校验通过、
    201 返回成功，只是那一列永远是 NULL。副本的存在意义是「拿现成的改一改」，
    而档位是用户已经做出的决定 —— 副本的正文与匹配条件全对得上，唯独下载方式
    悄悄变回「跟随资源库」，用户看不出发生了什么。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="attachment",
            example_delivery="attachment")
        cloned = await c.post(f"/api/v1/examples/{ex['id']}/clone",
                              headers=_bearer("alice"))
    assert cloned.status_code == 201, cloned.text
    assert cloned.json()["asset_delivery"] == "attachment", cloned.json()
    assert await _example_asset_delivery(session, cloned.json()["id"]) == "attachment"


async def test_example_asset_delivery_lands_in_audit_snapshot(session):
    """**审计快照**带这一项（快照 = `ExampleRead` 全字段 `model_dump`，天然带上）。

    断它是因为审计快照是「谁把这一项改成什么」的证据：前端审计页与「还原」
    都读它。快照构造是 `ExampleRead.model_validate(example).model_dump(mode="json")`
    （`routers/examples.py` 三处），所以**只要 `ExampleRead` 带这一列就自动带上**
    —— 本条钉的是「`ExampleRead` 别把它摘掉」。

    ⚠️ 刻意**不**断版本快照（`GET .../versions/{n}` 的 `snapshot`）：
    那份是 `services/example_versions.py::SNAPSHOT_FIELDS` 这个**显式白名单**，
    本轮未改（不在本任务的文件范围内）。两者的差别写在下面报告的遗留缺口里。
    """
    _, p = await _seed(session)
    async with _client() as c:
        aid = (await _upload(c, p.id, "a.png", PNG)).json()[0]["id"]
        api_id = await _api_row(session, p)
        made = await _post_asset_example(c, api_id, f"asset:{aid}",
                                         asset_delivery="attachment")
        assert made.status_code == 201, made.text
        logs = await c.get("/api/v1/audit-logs?resource_type=example&page_size=50",
                           headers=_bearer("alice"))
    assert logs.status_code == 200, logs.text
    items = logs.json()["items"]
    created = [i for i in items
               if i["action"] == "create" and i["resource_id"] == made.json()["id"]]
    assert created, f"没有创建那条审计记录：{[(i['action'], i['resource_id']) for i in items]}"
    snap = created[0]["snapshot_after"]
    assert "asset_delivery" in snap, f"审计快照里没有这一项：{sorted(snap)}"
    assert snap["asset_delivery"] == "attachment", snap.get("asset_delivery")


async def test_example_asset_delivery_update_audit_records_both_sides(session):
    """更新时审计快照的**前后两侧**分别记着旧值与新值。

    只断「快照里有这一项」的话，一个永远写 `snapshot_after=新值、
    snapshot_before=新值` 的实现也能过 —— 而那让「谁把它从继承改成下载」这条
    审计线索彻底失效。所以断的是**两侧不同**。
    """
    _, p = await _seed(session)
    async with _client() as c:
        created, ex = await _mk_asset_example(
            session, c, p, asset_delivery="inline", example_delivery="inline")
        upd = await c.put(f"/api/v1/examples/{ex['id']}", headers=_bearer("alice"),
                          json={"asset_delivery": "attachment"})
        assert upd.status_code == 200, upd.text
        logs = await c.get("/api/v1/audit-logs?resource_type=example&page_size=50",
                           headers=_bearer("alice"))
    assert logs.status_code == 200, logs.text
    rows = [i for i in logs.json()["items"]
            if i["action"] == "update" and i["resource_id"] == ex["id"]]
    assert rows, "没有更新那条审计记录"
    row = rows[0]
    assert row["snapshot_before"]["asset_delivery"] == "inline", row["snapshot_before"]
    assert row["snapshot_after"]["asset_delivery"] == "attachment", row["snapshot_after"]


# ---------------------------------------------------------------------------
# 批量删除（2026-10-10 新增）
# ---------------------------------------------------------------------------

# 2026-10-13：此处原有 `_needs_json_contains` 守卫（测试库默认是内存 SQLite
# 时，`referencing_examples` 的 MySQL `json_contains` 查派生列 asset_refs 会
# OperationalError，只能整组 skip）。测试基线已切成 MySQL 唯一方言，守卫恒真、
# 等于零覆盖，删掉让下面三条用例真跑。


_ASSETS_BATCH_URL = "/api/v1/projects/{pid}/assets/batch-delete"


async def test_batch_delete_removes_all_when_unreferenced(session):
    """全部无引用 → 全删，且逐条点名返回。"""
    _, p = await _seed(session)
    async with _client() as c:
        ids = []
        for i in range(3):
            created = (await _upload(c, p.id, f"a{i}.png", PNG)).json()[0]
            ids.append(created["id"])
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": ids}, headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert sorted(body["deleted"]) == sorted(ids)
        assert body["failed"] == []
        # 真的没了
        for aid in ids:
            r2 = await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{aid}/raw",
                             headers=_bearer("alice"))
            assert r2.status_code == 404


async def test_batch_delete_is_not_atomic_and_reports_each_failure(session):
    """★ 本组最承重的一条：**不整批原子**。

    做成原子只有两种下场 —— ① 一个被引用就整批回滚，用户选中 20 条只为
    一个删不掉而全部失败；② 忽略引用判定硬删，那正是单删拚命要拦的事
    （模板运行时直接坏掉，且从「删了资源」到「接口返回坏图」之间没有任何线索）。
    所以：能删的照常删，删不掉的进 failed 并点名原因。
    """
    _, p = await _seed(session)
    async with _client() as c:
        good = (await _upload(c, p.id, "good.png", PNG)).json()[0]
        # 让 bad 被一个响应模板引用。⚠️ 用本文件现成的 `_asset_example` 夹具，
        #   不要自己拼 POST /examples：那条路的报文形状与这里的需要不同，
        #   拼错会拿到 404，而 404 会让「bad 其实没被引用」伪装成测试失败。
        bad = (await _upload(c, p.id, "bad.png", PNG)).json()[0]
        await _asset_example(session, p, f"asset:{bad['id']}")
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": [good["id"], bad["id"]]},
                         headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["deleted"] == [good["id"]]
        assert [f["id"] for f in body["failed"]] == [bad["id"]]
        # 失败原因必须点名引用位置（照单删的口径），不能只说「被引用」。
        # ⚠️ 路径断 `/conv` —— 那是 _asset_example 夹具的默认 path，不是我
        #   原来随手写的 /x。断具体路径而不是只断「非空」：只说「被引用」的
        #   文案对用户没用，他要知道去改哪一条响应。
        reason = body["failed"][0]["reason"]
        assert "asset:" in reason and "/conv" in reason, reason
        # 好的那个真没了，坏的那个还在
        assert (await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{good['id']}/raw",
                            headers=_bearer("alice"))).status_code == 404
        assert (await c.get(f"{_ASSETS_URL.format(pid=p.id)}/{bad['id']}/raw",
                            headers=_bearer("alice"))).status_code == 200


async def test_batch_delete_missing_id_goes_to_failed_not_500(session):
    """不存在的 id 进 failed，不能 500 —— 批量接口最怕一条脏数据带崩整批。"""
    _, p = await _seed(session)
    async with _client() as c:
        created = (await _upload(c, p.id, "a.png", PNG)).json()[0]
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": [created["id"], 999999]},
                         headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["deleted"] == [created["id"]]
        assert [f["id"] for f in body["failed"]] == [999999]


async def test_batch_delete_rejects_empty_ids(session):
    """空 ids 必须 422（min_length=1）—— 空批量是个无声的无操作请求。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": []}, headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_batch_delete_caps_at_200(session):
    """超过 200 条必须 422（le=200）—— 与前端一页最大 page_size 对齐。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": list(range(1, 202))},
                         headers=_bearer("alice"))
    assert r.status_code == 422, r.text


async def test_batch_delete_requires_write_permission(session):
    """只读成员不能批量删（ProjectWriteDep 的 403 与单删同源）。

    ⚠️ bob 必须**先建出来**：不建的话 token 能签但用户不存在，拿到的是 401
       而不是 403 —— 那样这条断言测的是「未登录」而不是「没权限」，两件事。
    """
    _, p = await _seed(session)
    u = (await session.execute(select(User).where(User.username == "bob"))).scalar_one_or_none()
    if u is None:
        u = User(username="bob", password_hash=hash_password("p"), is_admin=False)
        session.add(u)
        await session.commit()
    async with _client() as c:
        r = await c.post(_ASSETS_BATCH_URL.format(pid=p.id),
                         json={"ids": [1]}, headers=_bearer("bob"))
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------
# 同项目配额去重 + SHA-256 预检秒传
# ---------------------------------------------------------------------------


async def test_duplicate_uploads_in_same_project_dedupe_quota_and_cross_project_meters_separately(session):
    """同项目重复上传同字节只占一份配额，跨项目仍各自计费，删至最后一份才释放配额。"""
    _, p1 = await _seed(session)
    p2 = await _project(session, "p2")
    async with _client() as c:
        a1 = (await _upload(c, p1.id, "dup1.png", PNG)).json()[0]
        a2 = (await _upload(c, p1.id, "dup2.png", PNG)).json()[0]
        b1 = (await _upload(c, p2.id, "other.png", PNG)).json()[0]

        u1 = (await c.get(_ASSETS_URL.format(pid=p1.id), headers=_bearer("alice"))).json()["used_bytes"]
        u2 = (await c.get(_ASSETS_URL.format(pid=p2.id), headers=_bearer("alice"))).json()["used_bytes"]
        assert u1 == len(PNG)
        assert u2 == len(PNG)

        # 删掉其中一份，项目配额仍按物理对象保留
        assert (await c.delete(f"{_ASSETS_URL.format(pid=p1.id)}/{a1['id']}", headers=_bearer("alice"))).status_code == 204
        u1_mid = (await c.get(_ASSETS_URL.format(pid=p1.id), headers=_bearer("alice"))).json()["used_bytes"]
        assert u1_mid == len(PNG)

        # 删掉最后一份才归零，且不影响 p2
        assert (await c.delete(f"{_ASSETS_URL.format(pid=p1.id)}/{a2['id']}", headers=_bearer("alice"))).status_code == 204
        u1_after = (await c.get(_ASSETS_URL.format(pid=p1.id), headers=_bearer("alice"))).json()["used_bytes"]
        u2_after = (await c.get(_ASSETS_URL.format(pid=p2.id), headers=_bearer("alice"))).json()["used_bytes"]
        assert u1_after == 0
        assert u2_after == len(PNG)
        assert (await c.get(f"{_ASSETS_URL.format(pid=p2.id)}/{b1['id']}/raw", headers=_bearer("alice"))).status_code == 200


async def test_batch_duplicate_content_allows_quota_fit(session):
    """同项目已占满或接近配额时，再次上传同内容（净增量=0）不因重复字节误拒。"""
    _, p = await _seed(session)
    big = PNG + b"\x00" * (600 * 1024)
    session.add(SystemSetting(key="asset_quota_mb", value="1"))
    await session.commit()
    async with _client() as c:
        r1 = await _upload(c, p.id, "first.png", big)
        assert r1.status_code == 201, r1.text
        # 600KB + 600KB > 1MB，但因同项目物理对象去重，净增量=0，仍可再创建别名
        r2 = await _upload(c, p.id, "second.png", big)
        assert r2.status_code == 201, r2.text
        used = (await c.get(_ASSETS_URL.format(pid=p.id), headers=_bearer("alice"))).json()["used_bytes"]
        assert used == len(big)


async def test_instant_upload_same_project_and_audit(session):
    """同项目命中秒传返回 201 + matched=True，共享同一 StorageObject 且写审计日志。"""
    import hashlib
    from app.models.asset import Asset
    from app.models.audit_log import AuditLog

    _, p = await _seed(session)
    digest = hashlib.sha256(PNG).hexdigest()
    async with _client() as c:
        first = (await _upload(c, p.id, "orig.png", PNG)).json()[0]
        r = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={"sha256": digest.upper(), "filename": "fast-copy.png", "size_bytes": len(PNG)},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["matched"] is True
        assert body["asset"]["name"] == "fast-copy"
        assert body["asset"]["size_bytes"] == len(PNG)
        raw_resp = await c.get(
            f"{_ASSETS_URL.format(pid=p.id)}/{body['asset']['id']}/raw",
            headers=_bearer("alice"),
        )
        assert raw_resp.status_code == 200
        assert raw_resp.content == PNG

    a1 = await session.get(Asset, first["id"])
    a2 = await session.get(Asset, body["asset"]["id"])
    assert a1 is not None and a2 is not None and a1.object_id == a2.object_id
    audits = (await session.execute(
        select(AuditLog).where(AuditLog.resource_type == "asset", AuditLog.resource_id == a2.id)
    )).scalars().all()
    assert len(audits) == 1 and audits[0].action == "create"


async def test_instant_upload_cross_project_authorization_isolation(session):
    """非管理员仅可秒传有权限项目内的资源，无权限项目的哈希必须返回 matched=False。"""
    import hashlib
    from app.models.project import ProjectMember

    owner_a = User(username="owner_a", password_hash=hash_password("p"), is_admin=False)
    user_b = User(username="user_b", password_hash=hash_password("p"), is_admin=False)
    session.add_all([owner_a, user_b])
    await session.flush()

    proj_secret = Project(code="sec_p", name="sec_p", owner_id=owner_a.id)
    proj_shared = Project(code="shr_p", name="shr_p", owner_id=owner_a.id)
    proj_b = Project(code="b_p", name="b_p", owner_id=user_b.id)
    session.add_all([proj_secret, proj_shared, proj_b])
    await session.flush()
    session.add(ProjectMember(project_id=proj_shared.id, user_id=user_b.id, role="member"))
    await session.commit()

    secret_bytes = PNG + b"secret-only"
    shared_bytes = PNG + b"shared-ok"

    async with _client() as c:
        r1 = await c.post(
            _ASSETS_URL.format(pid=proj_secret.id),
            headers=_bearer("owner_a"),
            files={"files": ("secret.png", io.BytesIO(secret_bytes), "image/png")},
        )
        assert r1.status_code == 201, r1.text
        r2 = await c.post(
            _ASSETS_URL.format(pid=proj_shared.id),
            headers=_bearer("owner_a"),
            files={"files": ("shared.png", io.BytesIO(shared_bytes), "image/png")},
        )
        assert r2.status_code == 201, r2.text

        # user_b 无权访问 proj_secret → 不得探测出哈希存在
        r_miss = await c.post(
            f"{_ASSETS_URL.format(pid=proj_b.id)}/instant",
            headers=_bearer("user_b"),
            json={
                "sha256": hashlib.sha256(secret_bytes).hexdigest(),
                "filename": "probe.png",
                "size_bytes": len(secret_bytes),
            },
        )
        assert r_miss.status_code == 200, r_miss.text
        assert r_miss.json() == {"matched": False, "asset": None}

        # user_b 是 proj_shared 成员 → 可以跨项目秒传到 proj_b，并计入 proj_b 配额
        r_hit = await c.post(
            f"{_ASSETS_URL.format(pid=proj_b.id)}/instant",
            headers=_bearer("user_b"),
            json={
                "sha256": hashlib.sha256(shared_bytes).hexdigest(),
                "filename": "reused.png",
                "size_bytes": len(shared_bytes),
            },
        )
        assert r_hit.status_code == 201, r_hit.text
        assert r_hit.json()["matched"] is True
        used_b = (await c.get(_ASSETS_URL.format(pid=proj_b.id), headers=_bearer("user_b"))).json()["used_bytes"]
        assert used_b == len(shared_bytes)


async def test_instant_upload_never_exposes_ai_image_or_avatar_objects(session):
    """AIImage / User.avatar 对象即使在同一后端也不能被 /assets/instant 命中。"""
    import hashlib
    from app.models.ai_image import AIImage
    from app.services.storage import save_object

    u, p = await _seed(session)
    avatar_bytes = b"avatar-secret-bytes"
    ai_bytes = b"ai-secret-bytes"
    avatar_obj = await save_object(session, data=avatar_bytes, mime="image/png", kind="avatar")
    session.add(SystemSetting(key="ai_image_storage_backend", value="db"))
    await session.flush()
    ai_obj = await save_object(session, data=ai_bytes, mime="image/png", kind="ai_image")
    u.avatar_object_id = avatar_obj.id
    session.add(AIImage(user_id=u.id, object_id=ai_obj.id))
    await session.commit()

    async with _client() as c:
        for name, payload in (("av.png", avatar_bytes), ("ai.png", ai_bytes)):
            r = await c.post(
                f"{_ASSETS_URL.format(pid=p.id)}/instant",
                headers=_bearer("alice"),
                json={
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "filename": name,
                    "size_bytes": len(payload),
                },
            )
            assert r.status_code == 200, r.text
            assert r.json() == {"matched": False, "asset": None}


async def test_instant_upload_validation_conflicts_and_corrupt_bytes_fallback(session):
    """秒传覆盖重名 409、坏哈希 400、超限/超配额 400、缺字节回退 matched=False 与只读 403。"""
    import hashlib
    from app.models.asset import Asset
    from app.models.storage_object import StorageObject

    _, p = await _seed(session)
    bob = User(username="bob_inst", password_hash=hash_password("p"), is_admin=False)
    session.add(bob)
    await session.commit()

    digest = hashlib.sha256(PNG).hexdigest()
    async with _client() as c:
        created = (await _upload(c, p.id, "dup.png", PNG)).json()[0]

        # 非成员 / 访客 -> 403
        r_403 = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("bob_inst"),
            json={"sha256": digest, "filename": "x.png", "size_bytes": len(PNG)},
        )
        assert r_403.status_code == 403

        # 坏哈希 -> 400
        r_bad_hash = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={"sha256": "not-a-sha256", "filename": "x.png", "size_bytes": len(PNG)},
        )
        assert r_bad_hash.status_code == 400
        assert r_bad_hash.json().get("message_key") == "errors.asset.invalidSha256"

        # size_bytes <= 0 -> 400
        r_zero = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={"sha256": digest, "filename": "x.png", "size_bytes": 0},
        )
        assert r_zero.status_code == 400

        # 重名 -> 409
        r_409 = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={"sha256": digest, "filename": "dup.png", "size_bytes": len(PNG)},
        )
        assert r_409.status_code == 409

        # 超配额：先上传 600KB 到另一个有权限项目，目标项目限额 1MB 且已用 600KB -> 秒传新内容 400
        p2 = await _project(session, "p2_quota")
        p2_bytes = PNG + b"\x01" * (600 * 1024)
        p_bytes = PNG + b"\x02" * (600 * 1024)
        session.add(SystemSetting(key="asset_quota_mb", value="1"))
        await session.commit()
        await _upload(c, p.id, "fill1.png", p_bytes)
        await _upload(c, p2.id, "fill2.png", p2_bytes)
        r_quota = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={
                "sha256": hashlib.sha256(p2_bytes).hexdigest(),
                "filename": "over.png",
                "size_bytes": len(p2_bytes),
            },
        )
        assert r_quota.status_code == 400
        assert "上限" in r_quota.json()["message"]

        # 字节缺失时回退 matched=False，不创建坏资源
        asset_row = await session.get(Asset, created["id"])
        obj = await session.get(StorageObject, asset_row.object_id)
        obj.content_b64 = None
        await session.commit()
        r_corrupt = await c.post(
            f"{_ASSETS_URL.format(pid=p.id)}/instant",
            headers=_bearer("alice"),
            json={"sha256": digest, "filename": "fallback.png", "size_bytes": len(PNG)},
        )
        assert r_corrupt.status_code == 200
        assert r_corrupt.json() == {"matched": False, "asset": None}


async def test_batch_upload_with_name_collision_returns_409_not_500(session):
    """回归 F4：多文件批量上传时即使首文件与存量资源重名，也必须返回 409 而不触发 autoflush 500。"""
    _, p = await _seed(session)
    async with _client() as c:
        await _upload(c, p.id, "taken.png", PNG)
        r = await c.post(
            _ASSETS_URL.format(pid=p.id),
            headers=_bearer("alice"),
            files=[
                ("files", ("taken.png", io.BytesIO(PNG), "image/png")),
                ("files", ("second.png", io.BytesIO(PNG + b"2"), "image/png")),
            ],
        )
    assert r.status_code == 409, r.text
    assert r.json().get("message_key") == "errors.asset.nameTaken"
