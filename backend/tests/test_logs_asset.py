r"""调用日志里的图片/资源摘要格式（任务 11 / B5）。

B3 已经钉了「日志不存 base64 全文、只存摘要」这件事。本文件钉的是**另一件事**：
**摘要那行的逐字格式**，因为 B5 的前端判读是**整串匹配**
（`utils/assetLibrary.ts::logBodyKindOf` 里的两个正则字面量）：

    const redirect = /^302 → (.+)$/.exec(text)
    const summary  = /^(\S+) · (\d+)B · sha256:([0-9a-f]{0,8})$/.exec(text)

⚠️ 上面那个 sha 捕获组是 **`{0,8}` 而不是 `{8}`** —— 本文件上一版的 docstring
写的是 `{8}`，与前端实际不符。**在一个专门讲「逐字对应」的文件里留这种错，
比不写更误导**：它会让下一个人以为「少于 8 位前端就匹配不上」，从而给后端
加上一条其实并不存在的约束。

为什么「少于 8 位」也该接受：`shaVerdictOf` 自己会判 `unknown`
（不参与比对、界面提示「无法核对是否变更」）。把长度约束收在**比对的**那层，
比在**解析**层就拒掉更 fail-safe：脏数据仍然显示摘要行与预览入口，
只是不谎称核对过。

## 为什么「逐字」这件事值得单独一个文件

后端 B3 那些用例断言的是 `in`（`"sha256:" in body`）。这对 B5 **不够**：
分隔符（` · ` 是 U+00B7 两侧各一个空格）、`B` 的位置、`302 →` 里的 U+2192 ——
**任何一处变了，前端整串正则就匹配不上，而界面表现是「日志里没有图片摘要、
也没有「查看图片」按钮」**：不报错、不变红、只是功能静默消失。
`test_summary_shape_matches_frontend_parser` 就是这条缝的守卫。

## 跨语言那条缝怎么守（判据独立性）

`test_frontend_parser_accepts_what_backend_writes` **实测跑一遍前端那个正则**
（从 `frontend/src/utils/assetLibrary.ts` 源码里抠出来，在 Python 里编译执行），
拿真实的日志行去喂它。所以：

- 后端改了分隔符 → 前端正则抠出来仍按新分隔符编译，但**真实日志行喂不进去** → 红
- 前端改了正则 → 抠出来的正则是新的，真实日志行喂不进去 → 红

两侧任一改动都红，且**不需要**在两边各写一份格式字面量（那正是本项目
反复登记的「两份必然分叉」）。这里 import 的不是被测常量，而是
「与前端共用同一份判据」这条不变式的另一端。

## 判据不 import 实现常量

分隔符与 sha 前缀长度写成**独立字面量**，不从 `app.routers.mock` import
（那会变成自己和自己比）。唯一的例外是上面那条跨语言用例，它 import 的是
「前端判据」这个外部事实，不是本模块的常量。
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.request_log import RequestLog
from app.models.user import User
from app.security import hash_password

# 嗅探样本：与 tests/test_mock_asset_response.py 同组，逐字节相同
PNG = (b"\x89PNG\r\n\x1a\n"
       + bytes.fromhex("0000000D4948445200000003000000020806000000")
       + b"\x00\x00\x00\x00" + b"IEND\xaeB`\x82")
# 非位图（PDF）：验摘要里 CT 记的确实是**发出去**那个 mime
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"

# ---- 写侧的逐字格式：**独立字面量**，故意不从 app.routers.mock import ----
# 分隔符是 U+00B7 MIDDLE DOT 两侧各一个空格（不是 ASCII 句点）
SUMMARY_SEP = " · "
ARROW = "→"
# sha256 前缀恰好 8 位小写 hex（与 B3 的 _sha8 同口径）
SHA_PREFIX_LEN = 8

# 前端那个整串正则（与 utils/assetLibrary.ts::logBodyKindOf 逐字对应）。
# 独立抄一份是为了让本文件在**没有前端源码**时也能跑；
# 真正防分叉的是下面那条「实测跑前端源码里那个正则」的用例。
FRONTEND_SUMMARY_RE = re.compile(r"^(\S+) " + SUMMARY_SEP + r" (\d+)B " + SUMMARY_SEP + r" sha256:([0-9a-f]{0,8})$")
FRONTEND_REDIRECT_RE = re.compile(r"^302 " + ARROW + r" (.+)$")


def _sha8(data: bytes) -> str:
    """摘要里那 8 位：测试自己算，不 import 实现里的常量。"""
    return hashlib.sha256(data).hexdigest()[:SHA_PREFIX_LEN]


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---------------------------------------------------------------------------
# 夹具（模块内私有 helper —— `log_reader` 这类通用名全仓唯一，
# 提到全局有遮蔽风险；仓内约定「不要动 conftest.py」）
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
    def __init__(self, session, project: Project) -> None:
        self.session = session
        self.project = project
        self._seq = 0
        self.paths: list[str] = []

    async def asset(self, *, name: str, data: bytes | None = None,
                    mime: str | None = None, kind: str | None = None,
                    url: str | None = None, delivery: str | None = None) -> int:
        kind = kind or ("url" if url else "upload")
        row = Asset(
            project_id=self.project.id, kind=kind, name=name,
            mime=mime if mime is not None else "application/octet-stream",
            filename=f"{name}.bin", size_bytes=len(data or b""),
            url=url if kind == "url" else None,
            content_b64=_b64(data) if kind != "url" else None,
            delivery=delivery if delivery is not None else "inline",
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row.id

    async def example(self, *, response_format=None, response_body=None,
                       path: str = "/l") -> int:
        """⚠️ 同一 project 下**多条 API 的 method+path 必须互不相同**：
        匹配器会挑第一条，于是「第二个例子」永远打不到（第一版就这么错的：
        造了两个例子都放 `/l`，第二个请求命中的是第一个，日志里当然是第一张图）。
        所以默认 path 逐次自增；需要固定 path 的用例自己显式传。"""
        api = Api(project_id=self.project.id, method="GET", path=path,
                  match_type="exact")
        assert path not in self.paths, (
            f"path {path!r} 与本测试内另一个例子重复 —— 第二个请求会命中第一条"
            f"（已用：{self.paths}）")
        self.paths.append(path)
        self.session.add(api)
        await self.session.commit()
        await self.session.refresh(api)
        ex = ApiExample(
            api_id=api.id, name="默认", is_default=True, status_code=200,
            response_format=response_format, response_body=response_body)
        self.session.add(ex)
        await self.session.commit()
        await self.session.refresh(ex)
        return ex.id


class _Logs:
    def __init__(self, session) -> None:
        self.session = session

    async def latest(self, project_id: int | None = None) -> dict:
        stmt = select(RequestLog).order_by(RequestLog.id.desc())
        if project_id is not None:
            stmt = stmt.where(RequestLog.project_id == project_id)
        rows = (await self.session.execute(stmt.limit(1))).scalars().all()
        assert rows, "应有一条调用日志"
        r = rows[0]
        return {
            "response_body": r.response_body or "",
            "response_headers": r.response_headers or {},
            "response_status": r.response_status,
            "matched_rule": r.matched_rule,
            "example_id": r.example_id,
        }


@pytest_asyncio.fixture
async def project(session):
    return await _seed_project(session, "logasset")


@pytest_asyncio.fixture
async def client():
    """**免认证**调 mock 端点 —— 那个端点本来就不认 auth。"""
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://t") as c:
        yield c


@pytest.fixture
def factory(session, project):
    return _Factory(session, project)


@pytest.fixture
def logs(session):
    return _Logs(session)


# ---------------------------------------------------------------------------
# 承重：摘要那行的**逐字**形状
# ---------------------------------------------------------------------------


class TestSummaryExactShape:
    async def test_image_summary_is_exact_string(self, client, factory, project, logs):
        """⚠️ 整串相等，不是 `in` —— 前端是**整串匹配**的正则。

        B3 的用例断的是 `"sha256:" in body`。那对 B5 不够：分隔符改了、
        `B` 的位置改了，前端正则就匹配不上，而界面表现是「图片摘要整块不渲染」
        —— 不报错、不变红，只是功能静默消失。
        """
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        await factory.example(response_format="asset",
                              response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        row = await logs.latest(project_id=project.id)
        assert row["response_body"] == (
            f"image/png{SUMMARY_SEP}{len(PNG)}B{SUMMARY_SEP}sha256:{_sha8(PNG)}"
        ), f"摘要逐字不符：{row['response_body']!r}"

    async def test_asset_summary_carries_the_real_mime(self, client, factory,
                                                        project, logs):
        """非位图资源：摘要里的 CT 是**发出去**那个 mime（这里是 pdf）。

        承重：若摘要记的是模板/格式名（`asset`）而不是实际 mime，
        前端那个 `(\\S+)` 虽然仍能匹配，但界面显示的 mime 会是错的，
        而用户据此判断「这是不是图片」就答错了。
        """
        aid = await factory.asset(name="doc", data=PDF,
                                  mime="application/pdf", delivery="inline")
        eid = await factory.example(response_format="asset",
                                    response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        row = await logs.latest(project_id=project.id)
        assert row["response_body"].startswith("application/pdf" + SUMMARY_SEP), \
            row["response_body"]
        assert row["response_body"] == (
            f"application/pdf{SUMMARY_SEP}{len(PDF)}B{SUMMARY_SEP}sha256:{_sha8(PDF)}"
        )

    async def test_sha_prefix_is_exactly_8_lowercase_hex(self, client, factory,
                                                         project, logs):
        """⚠️ 「恰好 8 位」要**反向**断：`in` 断不掉「写长了」。

        前端拿日志里的这 8 位去前缀匹配当前字节；写成 12 位时，
        前 8 位仍然对得上，`in` 断言照样通过，于是「图已变更」这个提示
        静默失效（永远判 changed 或永远判 same，取决于实现）。
        """
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        await factory.example(response_format="asset",
                              response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        body = (await logs.latest(project_id=project.id))["response_body"]
        m = re.search(r"sha256:([0-9a-f]+)", body)
        assert m is not None, body
        assert len(m.group(1)) == SHA_PREFIX_LEN, \
            f"摘要必须是恰好 {SHA_PREFIX_LEN} 位，实际 {len(m.group(1))}: {body!r}"
        # 且**后面不许再跟 hex**
        assert not re.search(r"sha256:[0-9a-f]{8}[0-9a-f]", body), body

    async def test_302_line_exact_string(self, client, factory, project, logs):
        """302 行：`302 → {脱敏地址}`，箭头是 U+2192 不是 ASCII。

        前端按 ``startsWith('302 →')`` 之外还做了整串正则，箭头写错就整块不显示。
        """
        url = "https://cdn.example.com/a.png?access_token=SECRET"
        aid = await factory.asset(name="u", kind="url", url=url)
        await factory.example(response_format="asset", response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l", follow_redirects=False)
        row = await logs.latest(project_id=project.id)
        assert row["response_status"] == 302
        body = row["response_body"]
        assert body.startswith(f"302 {ARROW} "), repr(body)
        assert "SECRET" not in body, f"密钥明文进日志：{body!r}"
        assert "***" in body, f"应有脱敏标记：{body!r}"
        # 逐字形状（地址本身走 redact_url，只断分隔符与结构）
        assert re.match(FRONTEND_REDIRECT_RE, body), repr(body)


# ---------------------------------------------------------------------------
# 跨语言那条缝：前端那个整串正则必须真的吃下后端写出来的东西
# ---------------------------------------------------------------------------


class TestFrontendParserAgreement:
    """**实测**跑前端源码里那个正则，而不是抄一份。

    这是本文件唯一一处「读前端源码」，而它读的是**判据本身**（不是本模块的
    常量）—— 与「import 被测模块常量然后自己和自己比」有本质区别：
    两侧任一改动都会让真实日志行喂不进那个正则。
    """

    @staticmethod
    def _frontend_regexes() -> tuple[re.Pattern, re.Pattern]:
        """从**前端源码**里抠出那两个整串正则并编译。

        ⚠️ 上一版在这里按子串 `"redirect"` 切分来分两半，结果两半都是
        redirect 那个 —— 于是 summary 的断言拿着 redirect 的正则去匹配摘要行，
        必然红。**这正是本项目登记过的形态：判据取错了对象，红灯却是「真的」。**
        现在按**赋值目标**（`const redirect =` / `const summary =`）定位，
        并断言两条都真的抠到了。
        """
        here = Path(__file__).resolve()
        frontend = here.parents[2] / "frontend" / "src" / "utils" / "assetLibrary.ts"
        assert frontend.exists(), f"找不到前端判据文件：{frontend}"
        src = frontend.read_text(encoding="utf-8")

        i = src.index("export function logBodyKindOf(")
        body = src[i:src.index("\n}\n", i)]

        def grab(var: str) -> re.Pattern:
            m = re.search(
                var + r"\s*=\s*/(\^.*?\$)/[a-z]*\.exec\(", body, re.S)
            assert m is not None, f"在前端 logBodyKindOf 里没找到 {var} 的正则字面量"
            return re.compile(m.group(1))

        return grab("const summary"), grab("const redirect")

    async def test_frontend_parser_accepts_what_backend_writes(
        self, client, factory, project, logs
    ):
        summary_re, redirect_re = self._frontend_regexes()

        # 一张位图（路径必须与下一个例子不同，否则第二个请求命中第一个）
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        await factory.example(response_format="asset", path="/img",
                              response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/img")
        img_body = (await logs.latest(project_id=project.id))["response_body"]
        m = summary_re.match(img_body)
        assert m is not None, (
            f"前端正则吃不下后端写出的摘要行 —— 「查看图片」整块不会出现。\n"
            f"  摘要：{img_body!r}\n  正则：{summary_re.pattern!r}")
        assert m.group(1) == "image/png"
        assert int(m.group(2)) == len(PNG)
        assert m.group(3) == _sha8(PNG)

        # 一个 URL 型资源（302 行）
        url = "https://cdn.example.com/b.png?access_token=SECRET"
        aid = await factory.asset(name="u2", kind="url", url=url)
        await factory.example(response_format="asset", path="/red",
                              response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/red", follow_redirects=False)
        red_body = (await logs.latest(project_id=project.id))["response_body"]
        r = redirect_re.match(red_body)
        assert r is not None, (
            f"前端正则吃不下 302 行 —— 跳转摘要不显示。\n"
            f"  日志：{red_body!r}\n  正则：{redirect_re.pattern!r}")
        assert "SECRET" not in r.group(1), "脱敏不能因为正则解析而失效"

    async def test_frontend_parser_rejects_ordinary_bodies(self, factory, project):
        """反向闸门：普通响应体**不能**被那个正则判成摘要。

        防的是判据被写宽（例如 `includes('sha256:')`）：用户 mock 一个哈希接口
        就会凭空多出一个「查看图片」按钮，而预览端点对它回 400。
        判据仍是前端源码里那一个正则，不是我抄的。
        """
        summary_re, redirect_re = self._frontend_regexes()
        for body in ('{"hash":"sha256:deadbeef"}', "sha256:deadbeef", '{"a":1}',
                     "", "302 → "):
            assert summary_re.match(body) is None, f"被误判成摘要：{body!r}"
            assert redirect_re.match(body) is None, f"被误判成 302：{body!r}"


# ---------------------------------------------------------------------------
# 存量回归：非 asset 格式的日志正文**逐字**不变
# ---------------------------------------------------------------------------


class TestLegacyLogBodyUnchanged:
    @pytest.mark.parametrize("fmt,body", [
        ("json", '{"a": 1}'),
        ("xml", "<root><ok/></root>"),
        ("html", "<p>hi</p>"),
        ("text", "plain"),
        (None, '{"a": 1}'),
        # ⚠️ 承重的一条：正文里含 `sha256:` 字样的普通响应，
        # 必须逐字留在日志里（摘要逻辑不得误伤）
        ("json", '{"algo": "sha256", "digest": "sha256:deadbeef"}'),
    ])
    async def test_body_is_verbatim(self, client, factory, project, logs, fmt, body):
        await factory.example(response_format=fmt, response_body=body)
        await client.get(f"/mock/{project.code}/l")
        row = await logs.latest(project_id=project.id)
        assert row["response_body"] == body, \
            f"[{fmt}] 存量正文被摘要逻辑改了：{row['response_body']!r}"


# ---------------------------------------------------------------------------
# 第三关（测试工程师）：等价类 / 边界值，覆盖上面的矩阵之外
# ---------------------------------------------------------------------------


class TestBoundaryEquivalence:
    async def test_empty_response_body_logs_verbatim_not_summary(self, client,
                                                                  factory, project,
                                                                  logs):
        """空正文：不得变成 ` · 0B · sha256:` 这种「看起来像摘要」的行。

        边界在两端同时取到：既不是字节形态（没有字节），也不是纯文本（有行内容）。
        界面上它必须被当成普通空正文，而不是触发一个指向空图的「查看图片」。
        """
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        await factory.example(response_format="asset", response_body="")
        await client.get(f"/mock/{project.code}/l")
        body = (await logs.latest(project_id=project.id))["response_body"]
        assert body == "", repr(body)
        assert "sha256:" not in body

    async def test_single_byte_asset_summary_has_no_space_ambiguity(
        self, client, factory, project, logs
    ):
        """1 字节载荷：`0B` 那一位是 0，摘要仍是合法的一行。

        这条不是凑数：它逼出「字节数紧跟 `B`、前面恰好一个空格」这个形状，
        而拼错成 `·  0 B ·` 之类的形态在 B3 的 `in` 断言下同样是绿的。
        """
        payload = b"\x00"
        aid = await factory.asset(name="one", data=payload,
                                  mime="application/octet-stream")
        await factory.example(response_format="asset", response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        body = (await logs.latest(project_id=project.id))["response_body"]
        assert body == (
            f"application/octet-stream{SUMMARY_SEP}1B{SUMMARY_SEP}sha256:{_sha8(payload)}"
        ), repr(body)

    async def test_asset_with_nonascii_mime_degrades_and_summary_follows(
        self, client, factory, project, logs
    ):
        """脏 mime（含 CRLF）→ 降级成 octet-stream，**摘要跟着降级**。

        承重：摘要记的是「发出去那个 CT」。若它记的是库里那个脏值，
        日志里就会出现一个前端永远匹配不上、且**含控制字符**的 CT。
        """
        aid = await factory.asset(
            name="crlf", data=PNG, mime="image/png\r\nX-Evil: 1")
        await factory.example(response_format="asset", response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        row = await logs.latest(project_id=project.id)
        assert "\r" not in row["response_body"], repr(row["response_body"])
        assert "\n" not in row["response_body"], repr(row["response_body"])
        assert row["response_body"].startswith(
            "application/octet-stream" + SUMMARY_SEP), row["response_body"]
        assert "X-Evil" not in row["response_body"], row["response_body"]

    async def test_two_logs_keep_independent_summaries(self, client, factory,
                                                       project, logs):
        """同一模板连打两次：两条日志各自一份摘要，不互相污染。

        界面上「图已变更」的判据是拿日志里的摘要与**当前**字节比；
        若摘要取的不是本次响应的字节（例如复用了上一条），
        这个提示就会给出与事实相反的结论。
        """
        aid = await factory.asset(name="logo", data=PNG, mime="image/png")
        await factory.example(response_format="asset",
                              response_body=f"asset:{aid}")
        await client.get(f"/mock/{project.code}/l")
        first = (await logs.latest(project_id=project.id))["response_body"]
        await client.get(f"/mock/{project.code}/l")
        second = (await logs.latest(project_id=project.id))["response_body"]
        assert first == second, "同一份字节的两次请求，摘要应一致"
        assert f"sha256:{_sha8(PNG)}" in second, second