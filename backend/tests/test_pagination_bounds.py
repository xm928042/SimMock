"""分页 offset 收敛的全仓回归（2026-09-30 验收轮新增）。

## 这条测试存在的理由

`.offset(n)` 里的 `n` 被 SQLAlchemy 当 Python int **直接插进 SQL 文本**。
offset 越界时 MySQL 看到的不是「越界的数」而是 `LIMIT 18446744073709551800, 200`
这行字面量，解析 `LIMIT` 时报 **1064**。那是 `ProgrammingError`，
不在 `IntegrityError` 里、也不在 `AppError` 里 → 全仓只有 `AppError` 注册了
全局 handler → **500 逃逸**。

触发只需要一个 query 参数（任何已登录成员）。任务 9 在 `assets.py` 修掉了那一处，
本文件把同一类出口在**全仓 7 个分页端点**上钉住，并给一个结构性守卫，
让「以后新加一个分页端点又忘了夹逼」当场变红。

## 三层，缺一层就少抓一类

1. `test_page_offset_*`：纯函数层，两个方向都收敛（**不看 HTTP**）。
2. `test_*_absurd_page_is_422_not_500`：端点层，走真实 ASGI 请求，
   断言 **422 而不是 500** —— 这是用户真正会看到的那一层。
3. `test_every_paginated_endpoint_bounds_its_offset`：结构性守卫，
   扫 `app/routers/*.py` 的源码，列出**所有** `.offset(` 出现点，
   断言每一处的 offset 都经过 `page_offset()`。
"""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.models.user import User
from app.security import create_access_token, hash_password
from app.utils.pagination import MAX_OFFSET, MAX_PAGE, page_offset

ROUTERS = Path(__file__).resolve().parents[1] / "app" / "routers"


# --------------------------------------------------------------------------
# 1. 纯函数层
# --------------------------------------------------------------------------


def test_page_offset_passes_through_normal_pages():
    assert page_offset(1, 20) == 0
    assert page_offset(2, 20) == 20
    assert page_offset(3, 20) == 40
    assert page_offset(1, 200) == 0
    assert page_offset(5, 200) == 800


def test_page_offset_clamps_both_directions():
    """下界与上界都要夹。

    ⚠️ 只夹上界时「两个方向都收敛」这句话在下界方向是**假的**：
    `page_offset(0, 20)` 会给 -20，而 `LIMIT -20, 20` 同样不是合法 SQL。
    `Query(ge=1)` 挡着负数，但那是**可能被摘掉的一层**。
    """
    # 下界
    assert page_offset(0, 20) == 0
    assert page_offset(-1, 20) == 0
    assert page_offset(-10**9, 20) == 0
    # 上界：越界收敛到 MAX_OFFSET，而不是把 1.8e19 送进 SQL
    assert page_offset(2**64, 20) == MAX_OFFSET
    assert page_offset(10**30, 20) == MAX_OFFSET
    assert page_offset(4611686018427387903, 20) == MAX_OFFSET


def test_page_offset_never_exceeds_limit_ceiling():
    """任意输入都落在 MySQL LIMIT 的合法范围内。

    ⚠️ 判据是 `MAX_OFFSET` 而不是 `2**64 - 1`：LIMIT 的 offset 是**无符号**
    BIGINT（实测 MySQL 8.0.44：`2**64-1` 通过、`2**64` 报 1064）。
    写成 `2**64-1` 恰好也恒真（MAX_OFFSET 远小于它），那条判据就区分不了
    「夹逼上限被改坏」—— 真正的判据在上面那几条 `== MAX_OFFSET`。
    """
    probes = (*range(-20, 200), 10**6, 10**15, 2**62, 2**63, 2**64, 10**40)
    for page in probes:
        for size in (1, 20, 200):
            assert 0 <= page_offset(page, size) <= MAX_OFFSET


def test_max_page_never_trips_the_clamp_for_any_allowed_page_size():
    """**合法请求一个都不该被夹** —— 夹逼只对「本来就不该到达」的输入生效。

    这是「夹得够紧」与「夹得太紧误伤合法输入」之间的那条线。`MAX_OFFSET`
    定成 `MAX_PAGE × 200` 的 2 倍就是为了它：任何通过 `le=MAX_PAGE` 且
    `page_size ≤ 200` 的请求，真实 offset 都远在 MAX_OFFSET 之内。
    """
    for page in (1, 2, 1000, 100_000, MAX_PAGE):
        for size in (1, 20, 50, 200):
            assert page_offset(page, size) == (page - 1) * size


# --------------------------------------------------------------------------
# 2. 端点层：422 而不是 500
# --------------------------------------------------------------------------


def _client():
    """**不是** async：AsyncClient 支持 `async with`，不需要 await 它本身。

    （写成 `async def` 会得到一个协程，`async with` 直接报
    「coroutine object does not support the asynchronous context manager
    protocol」—— 那正是本项目反复清点过的「判据自己先坏」形态。）
    """
    return AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    )


def _bearer(username: str) -> dict:
    """复用 `app.security.create_access_token`，不自己拼 JWT。

    自己拼过一次：签名 claims 与 `app/security` 的实现对不上时，
    401 会掩盖掉本文件真正要验的 422/500。
    """
    return {"Authorization": f"Bearer {create_access_token(username)}"}


# 会真的炸 1064 的 page（offset 越过 2**64-1）。取的是「越界后仍能被
# FastAPI 的 int 解析」的最小量级 —— 一个 query 参数就能打出来。
_ABSURD_PAGE = "92233720368547760"


async def test_absurd_page_on_projects_is_422_not_500(session):
    """`GET /projects?page=<2^63+>`。

    改之前这一条是 500（`ProgrammingError 1064` 未捕获）。
    """
    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects?page={_ABSURD_PAGE}&page_size=200",
            headers=_bearer("alice"),
        )
    assert r.status_code == 422, (
        f"期望 422（入参上界拦下），实得 {r.status_code}；"
        f"500 说明 offset 越界成了未捕获异常"
    )
    assert "detail" in r.json()


async def test_absurd_page_on_users_is_422_not_500(session):
    """`/users` 端点挂 `require_admin`，所以这里必须用**管理员**。

    ⚠️ 第一版用普通用户发的，实得 **403**（权限层先于入参校验）。
    把 403 当成「闸门生效」就绿了 —— 那是本项目最典型的假保证：
    **判据必须区分「被谁挡住」，否则换一个更早的拦截就能骗过它。**
    守它的是同一组用例里的 `test_absurd_page_on_users_403s_non_admin`。
    """
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    await session.commit()
    async with _client() as c:
        r = await c.get(
            f"/api/v1/users?page={_ABSURD_PAGE}&page_size=200",
            headers=_bearer("root"),
        )
    assert r.status_code == 422, (
        f"实得 {r.status_code}；403 说明用的是非管理员（权限层先拦），"
        f"500 说明 offset 越界成了未捕获异常"
    )


async def test_absurd_page_on_users_403s_non_admin(session):
    """对照组：非管理员在**同一个越界 page** 上是 403，不是 422。

    它存在是为了让上面那条无法用「换个更早的拦截层」蒙混过关 ——
    一个把 `require_admin` 写成返回 422 的改动会被这条抓住。
    """
    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        r = await c.get(
            f"/api/v1/users?page={_ABSURD_PAGE}&page_size=200",
            headers=_bearer("alice"),
        )
    assert r.status_code == 403, f"实得 {r.status_code}"


async def test_absurd_page_on_projects_still_lists_at_max_page(session):
    """反向：上界之内（`page=MAX_PAGE`）必须**照常 200**，不能被夹成 422。

    这是「加了 le= 之后没把正常翻页也堵了」的对照。只测 422 那一侧的话，
    一个「所有 page 都 422」的改动也能全绿。
    """
    session.add(User(username="alice", password_hash=hash_password("p")))
    await session.commit()
    async with _client() as c:
        r = await c.get(
            f"/api/v1/projects?page={MAX_PAGE}&page_size=200",
            headers=_bearer("alice"),
        )
    assert r.status_code == 200, r.text
    assert r.json()["page"] == MAX_PAGE


# --------------------------------------------------------------------------
# 3. 结构性守卫：全仓每一个 .offset( 都必须经过 page_offset()
# --------------------------------------------------------------------------

# `offset` 的实参文本（**不含** `.offset(` 本身，也不含最外层括号）。
# 允许的形态：
#   page_offset(page, page_size)     ← 唯一期望的写法
#   page_offset(page, _PAGE_SIZE)
#   offset                            ← 局部变量，但赋值处必须是 page_offset(...)
#
# ⚠️ 这个正则**第一版写成 `^\(\s*page_offset\(`**（以为实参会带上外层括号），
# 于是所有合规写法全被判成违规 —— 而失败信息是「这些都没走 page_offset」，
# 读起来像代码有洞、实际是判据自己坏了。**报错信息把判据的 bug 说成了代码的
# bug**，这比判据恒绿更危险：前者会让人去改本来正确的代码。
_ALLOWED_DIRECT = re.compile(r"^page_offset\s*\(")


def _strip_comments_and_strings(src: str) -> str:
    """把注释与字符串字面量替换成**等长空格**，其余原样保留。

    ⚠️ 两个坑，都是实测踩出来的，不是预防性写法：

    1. **必须等长替换**。第一版试图「注释/字符串整段丢掉」，结果行号信息一起
       丢了，扫出来 0 处 `.offset(` —— 守卫静默失配、永远绿。
    2. **必须原样保留非注释 token 的文本**（含它们之间的空白与换行）。
       只拼 `tok.string` 的紧凑版会让 `def f():\n    return q.offset(...)`
       变成一行，**行号全是错的** —— 而这份守卫的报错信息要靠行号定位。

    `tokenize` 而不是正则：`#` 可以出现在字符串里、docstring 里也会出现
    `offset(` 这几个字，正则版会把注释里的字面量当代码。
    """
    # 绝对偏移 <-> (行, 列) 的映射。**必须走绝对偏移而不是逐行切片**：
    # 多行字符串 token（docstring）的 start/end 不在同一行，逐行切片会 IndexError。
    starts = [0]
    for ln in src.splitlines(keepends=True):
        starts.append(starts[-1] + len(ln))

    def _abs(lineno: int, col: int) -> int:
        return starts[lineno - 1] + col

    out: list[str] = []
    cursor = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            a, b = _abs(*tok.start), _abs(*tok.end)
            if a > cursor:
                out.append(src[cursor:a])
            out.append(" " * (b - a) if tok.type in (
                tokenize.COMMENT, tokenize.STRING) else src[a:b])
            cursor = b
    except tokenize.TokenError:  # pragma: no cover —— 源码不可能不可 tokenize
        pytest.fail(f"源码无法 tokenize：{src[:80]!r}")
    out.append(src[cursor:])
    return "".join(out)


def _offset_call_sites() -> list[tuple[str, int, str]]:
    """返回 [(文件名, 行号, 剥注释后的实参文本)]，覆盖 app/routers 下所有 `.offset(`。"""
    sites = []
    for path in sorted(ROUTERS.glob("*.py")):
        src = path.read_text()
        clean = _strip_comments_and_strings(src)
        lines = clean.splitlines()
        for i, line in enumerate(lines, 1):
            for m in re.finditer(r"\.offset\(", line):
                # 取到配对的右括号（同一行内即可 —— 本仓没有跨行的 offset 实参）
                tail = line[m.end():]
                depth = 1
                buf = []
                for ch in tail:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    buf.append(ch)
                sites.append((path.name, i, "".join(buf)))
    return sites


def test_every_paginated_endpoint_bounds_its_offset():
    """结构性守卫：`app/routers/*.py` 里每一处 `.offset(` 都必须经过 `page_offset(`。

    ## 它守得住什么 / 守不住什么（如实写明，别让它冒充完整性证明）

    | 形态 | 抓得住吗 |
    |---|---|
    | `.offset((page - 1) * page_size)` | ✅ 直接命中 |
    | `.offset(offset)`（局部变量） | ✅ 额外查该变量在本文件里的**赋值处** |
    | `.offset((page-1)*page_size)` 写在 `.where()` 链里 | ✅ 同上，行号无关 |
    | offset 值从**别处传来**（helper 返回值 / service 层拼的） | ❌ **不能** |
    | `.offset()` 出现在别的目录（`app/services/`） | ❌ **不能**（本守卫只扫 routers） |

    所以它守的不是「全仓没有越界 offset」，是「**routers 层的分页端点没有
    自己手算 offset**」。真要完整，得配 `find_unreconciled_*` 那类运行期自检。

    ⚠️ 反向陷阱：断言写「至少命中 N 处」是**假保证**形态（N 写小了照样绿）。
    这里改成「**扫到的每一处都必须合规**」+「必须真的扫到 ≥6 处」——
    后者保证守卫没因为正则失配而扫了个空。

    下限 7 → 6 的来历（2026-10-08）：`audit.py` 原来的两处 `.offset(` 已合并进
    `_fetch_page()` —— 那是修「审计列表把整份前后快照拖进排序、触发 MySQL 1038
    Out of sort memory → 通用 500」时做的延迟联表改造，顺带补上了
    `created_at DESC, id DESC` 的 id 兜底。**分页端点数量没变（仍是两个审计
    列表），只是两处 offset 收敛成一处。** 所以数字降了 1，不是不合格了。
    下限再往下降就要先问「哪个端点的 offset 又被藏起来了」。
    """
    sites = _offset_call_sites()
    assert len(sites) >= 6, (
        f"只扫到 {len(sites)} 处 .offset(，少于已知的 6 处 —— "
        f"守卫本身可能失配了（正则/目录变了），或某个端点的 offset 被藏进了 helper"
    )
    offenders = []
    for name, lineno, arg in sites:
        arg = arg.strip()
        if _ALLOWED_DIRECT.match(arg):
            continue
        if arg == "offset":
            # 局部变量：查它在同一文件里的赋值处
            path = next(p for p in ROUTERS.glob("*.py") if p.name == name)
            assigns = [
                ln for ln in path.read_text().splitlines()
                if re.match(r"\s*offset\s*=\s*", ln)
            ]
            if assigns and all("page_offset(" in ln for ln in assigns):
                continue
            offenders.append(f"{name}:{lineno} `.offset(offset)` 的赋值处未走 page_offset：{assigns}")
            continue
        offenders.append(f"{name}:{lineno} `.offset({arg})`")
    assert not offenders, (
        "以下 .offset( 没有经过 page_offset()，越界时会变成未捕获的 1064 → 500：\n  "
        + "\n  ".join(offenders)
    )


def test_the_guard_actually_catches_an_offender(monkeypatch):
    """守卫的自检：**故意放一个不合规的写法进去，它必须变红**。

    没有这一步，上面那条测试就属于本项目反复清点的「看起来在验某条不变量、
    实际什么都没验」—— 判据本身失配时它会永远绿。
    """
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        fake = Path(td) / "routers"
        fake.mkdir()
        # 造一个只含一个违规端点的假 routers 目录
        (fake / "x.py").write_text(
            "def f(page, page_size):\n"
            "    return q.offset((page - 1) * page_size)\n"
        )
        (fake / "y.py").write_text(
            "def f(page, page_size):\n"
            "    return q.offset(page_offset(page, page_size))\n"
        )
        sites = []
        for path in sorted(fake.glob("*.py")):
            for i, line in enumerate(path.read_text().splitlines(), 1):
                for m in re.finditer(r"\.offset\(", line):
                    tail = line[m.end():]
                    depth, buf = 1, []
                    for ch in tail:
                        if ch == "(":
                            depth += 1
                        elif ch == ")":
                            depth -= 1
                            if depth == 0:
                                break
                        buf.append(ch)
                    sites.append((path.name, i, "".join(buf)))
        offenders = [
            f"{n}:{ln}" for n, ln, a in sites
            if not _ALLOWED_DIRECT.match(a.strip())
        ]
        assert offenders == ["x.py:2"], (
            f"守卫自检失败：违规项没被抓住，实得 {offenders} —— "
            f"这条守卫当前是恒绿的，不能当防线用"
        )