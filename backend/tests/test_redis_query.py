"""redis 只读查询测试（TDD）。

fakeredis 跑单测（无外部依赖）；真 redis（127.0.0.1:6379，需预置 mock:* 数据）
跑集成验证，无服务时自动跳过。

末段是「预设联通测试按 db_type 分派探测语句」的回归：redis 预设曾对所有类型
都跑 SELECT 1 AS ok，被只读白名单拒 → last_test_ok 永远 False → fail-closed
硬门把 redis 预设彻底挡在个人授权之外（死功能）。
"""
from __future__ import annotations

import pytest

from app.errors import AppError
# 别名导入：直接 import test_connection 会被 pytest 当成本文件的测试用例收集
from app.services.step_runner import (
    normalize_db_type,
    run_redis_query,
    test_connection as _test_connection,
)


class _FakeDS:
    id = 1
    db_type = "redis"
    host = "127.0.0.1"
    port = 6379
    database_name = "0"
    password_enc = ""


def _needs_redis():
    import socket
    try:
        s = socket.create_connection(("127.0.0.1", 6379), timeout=1)
        s.close()
    except OSError:
        pytest.skip("无本地 redis 服务")


def test_normalize_accepts_redis():
    assert normalize_db_type("redis") == "redis"
    assert normalize_db_type("REDIS ") == "redis"


@pytest.mark.asyncio
async def test_redis_readonly_whitelist_blocks_write():
    for bad in ["SET x 1", "DEL x", "FLUSHALL", "EVAL return 1 0", "CONFIG GET x"]:
        try:
            await run_redis_query(_FakeDS(), bad, 1000, 10)
        except AppError as e:
            assert "只读" in e.message, bad
            continue
        raise AssertionError(f"not blocked: {bad!r}")
    # 空命令同样拒绝（文案不同，语义一致）
    try:
        await run_redis_query(_FakeDS(), "", 1000, 10)
    except AppError:
        pass
    else:
        raise AssertionError("empty command not blocked")


@pytest.mark.asyncio
async def test_redis_fakeredis_get_hgetall():
    fakeredis = pytest.importorskip("fakeredis")
    from fakeredis.aioredis import FakeRedis
    fake = FakeRedis(decode_responses=True)
    await fake.set("u:1", "hello")
    await fake.hset("cfg", mapping={"a": "1"})

    # run_redis_query 内部用 redis.asyncio.Redis 构造，patch 掉直连 fake
    import redis.asyncio as aioredis
    real_cls = aioredis.Redis
    aioredis.Redis = lambda **k: fake  # type: ignore
    try:
        r1 = await run_redis_query(_FakeDS(), "GET u:1", 2000, 10)
        assert r1["rows"] == [{"value": "hello"}], r1
        r2 = await run_redis_query(_FakeDS(), "HGETALL cfg", 2000, 10)
        assert r2["rows"] == [{"a": "1"}], r2
        print("PROBE fakeredis-get-hgetall: True")
    finally:
        aioredis.Redis = real_cls


@pytest.mark.asyncio
async def test_redis_live_integration():
    """真环境验证：需本地 redis 有 mock:* 预置数据（见 seeding 命令）。"""
    _needs_redis()
    r1 = await run_redis_query(_FakeDS(), "GET mock:user:1", 2000, 10)
    assert r1["rows"] and "Ada" in str(r1["rows"]), r1
    r2 = await run_redis_query(_FakeDS(), "HGETALL mock:cfg", 2000, 10)
    assert r2["rows"] == [{"theme": "dark", "lang": "zh-CN"}], r2
    r3 = await run_redis_query(_FakeDS(), "LRANGE mock:queue 0 -1", 2000, 10)
    assert [x["value"] for x in r3["rows"]] == ["a", "b", "c"], r3
    r4 = await run_redis_query(_FakeDS(), "TTL mock:user:1", 2000, 10)
    assert r4["row_count"] == 1
    r5 = await run_redis_query(_FakeDS(), "GET mock:no-such-key", 2000, 10)
    assert r5["rows"] == [] and r5["row_count"] == 0
    print("PROBE redis-live: True")


# ---------------------------------------------------------------------------
# 预设联通测试的探测语句按 db_type 分派
# ---------------------------------------------------------------------------


class _RecordingRedis:
    """记录真正下发的 execute_command 参数，用来证明"确实探了一次活"。

    只断言 ok is True 是不够的：把探测命令换成任何被拒的白名单外命令，
    一样能拿到一个"没抛错"的假象。必须核对下发的命令头在白名单内、
    且服务端真的回了应答。
    """

    def __init__(self, inner):
        self._inner = inner
        self.commands: list[tuple] = []

    def execute_command(self, *args):
        self.commands.append(args)
        return self._inner.execute_command(*args)

    async def aclose(self):
        await self._inner.aclose()


def _patch_fake_redis(monkeypatch):
    """把 redis.asyncio.Redis 指向 fakeredis，返回记录器。"""
    pytest.importorskip("fakeredis")
    from fakeredis.aioredis import FakeRedis

    import redis.asyncio as aioredis

    rec = _RecordingRedis(FakeRedis(decode_responses=True))
    monkeypatch.setattr(aioredis, "Redis", lambda **k: rec)
    return rec


@pytest.mark.asyncio
async def test_redis_preset_probe_uses_whitelisted_redis_command(monkeypatch):
    """redis 探测必须下发白名单内的 redis 命令并真的拿到应答。

    回归点：曾对所有 db_type 都下发 "SELECT 1 AS ok"，被只读白名单 400 拒，
    预设永远测不通。
    """
    from app.services import step_runner as sr

    rec = _patch_fake_redis(monkeypatch)

    r = await _test_connection(_FakeDS())

    assert r["ok"] is True, r
    # 真的下发了一条命令（而不是"没报错就算过"）
    assert len(rec.commands) == 1, rec.commands
    cmd = rec.commands[0]
    # 命令头必须在只读白名单内——这一条才是锚点，任何白名单外的命令都过不了
    # （不额外排除某个具体命令名：白名单本身才是判据，日后合法扩容不该把这里搞红）
    assert cmd[0].upper() in sr._REDIS_READONLY_CMDS, cmd
    # 服务端确实回了应答（连通性成立），不是静默空跑
    assert r["detail"]["row_count"] == 1, r


@pytest.mark.asyncio
async def test_preset_probe_redis_sets_last_test_ok_and_opens_grant_gate(session, monkeypatch):
    """端到端：redis 预设测通 → last_test_ok 落库为 True → 个人授权门才放行。

    这才是本次修复要复活的那条链：门是 fail-closed 的，探测不通就永远授权不了。
    """
    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from app.models.datasource_preset import DataSourcePreset
    from app.models.project import Project
    from app.models.user import User
    from app.security import create_access_token, hash_password

    _patch_fake_redis(monkeypatch)
    H = {"Authorization": f"Bearer {create_access_token('root')}"}

    u = User(username="root", password_hash=hash_password("p"), is_admin=True)
    bob = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([u, bob])
    await session.commit()
    await session.refresh(u)
    await session.refresh(bob)
    p = Project(code="rp1", name="rp1", owner_id=u.id)
    session.add(p)
    pre = DataSourcePreset(
        name="缓存", db_type="redis", host="127.0.0.1", port=6379,
        database_name="0", username="", last_test_ok=False,
    )
    session.add_all([p, pre])
    await session.commit()
    await session.refresh(p)
    await session.refresh(pre)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        # 前置：未测通时门是关着的（否则下面那句"不再 400"就没有对照，
        # 哪怕把 grant_ds_users 的门整条删掉这条用例也会全绿）
        pre_grant = await c.post(f"/api/v1/datasource-presets/{pre.id}/user-grants",
                                 headers=H, json={"project_id": p.id, "user_ids": [bob.id]})
        assert pre_grant.status_code == 400, pre_grant.text
        assert "联通测试" in pre_grant.text, pre_grant.text

        r = await c.post(f"/api/v1/datasource-presets/{pre.id}/test",
                         headers=H, json={"password": "x"})
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True, r.text

        # 落库断言：必须真为 True（不是"没报错"），last_test_at 也要盖上时间戳
        await session.refresh(pre)
        assert pre.last_test_ok is True, "探测通过了但 last_test_ok 没置 True"
        assert pre.last_test_at is not None

        # 死功能复活的终点：fail-closed 门被这次测通打开，个人授权不再 400
        r2 = await c.post(f"/api/v1/datasource-presets/{pre.id}/user-grants",
                          headers=H, json={"project_id": p.id, "user_ids": [bob.id]})
        assert r2.status_code == 201, r2.text


@pytest.mark.asyncio
async def test_preset_probe_redis_still_passes_outbound_guard(monkeypatch):
    """redis 探测不得绕过出站守门（SSRF 面）。

    锚住"探测走 run_db_query（内含 _assert_datasource_outbound）"这条实现选择：
    若改成直接调 run_redis_query，建连前的私网拦门就被跳过了。
    """
    from app.services import step_runner as sr

    rec = _patch_fake_redis(monkeypatch)
    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))

    class _Blocked(_FakeDS):
        host = "10.0.0.5"

    r = await _test_connection(_Blocked())

    # 守门拦下 → ok False（不抛错，口径与旧行为一致），且驱动一个都没被构造
    assert r["ok"] is False, r
    assert "私网" in r["detail"], r
    assert rec.commands == [], "守门必须在建连/下发命令之前"


@pytest.mark.asyncio
async def test_test_connection_dispatch_keeps_sql_probe_for_sql_dialects(monkeypatch):
    """mysql/postgres/sqlite 的探测语句与分派路径不得被改坏（自审 ②）。"""
    from app.services import step_runner as sr

    seen: list[tuple[str, str]] = []

    async def _fake_run_db_query(datasource, sql, timeout_ms, max_rows):
        seen.append((datasource.db_type, sql))
        return {"rows": [{"ok": 1}], "row_count": 1}

    monkeypatch.setattr(sr, "run_db_query", _fake_run_db_query)

    class _DS:
        id = 1
        host = "127.0.0.1"
        port = 3306
        database_name = "demo"
        password_enc = ""

        def __init__(self, db_type):
            self.db_type = db_type

    for db_type in ("mysql", "postgres", "sqlite"):
        r = await _test_connection(_DS(db_type))
        assert r["ok"] is True, (db_type, r)
    assert seen == [
        ("mysql", "SELECT 1 AS ok"),
        ("postgres", "SELECT 1 AS ok"),
        ("sqlite", "SELECT 1 AS ok"),
    ], seen


@pytest.mark.asyncio
async def test_test_connection_sqlite_still_runs_real_sql():
    """sqlite 走真实执行体跑一次 SELECT 1（证明不是只换了分派、驱动层也通）。"""

    class _DS:
        id = 1
        db_type = "sqlite"
        host = ""
        port = None
        database_name = ":memory:"
        password_enc = ""

    r = await _test_connection(_DS())
    assert r["ok"] is True, r
    assert r["detail"]["row_count"] == 1, r


@pytest.mark.asyncio
async def test_test_connection_failure_is_masked_and_never_raises():
    """失败口径不丢：返回 ok False + 已脱敏 detail，不抛错、不外泄连接串/密码。"""
    from app.services import secret_box

    class _DS:
        id = 1
        db_type = "mysql"
        host = "127.0.0.1"
        port = 1  # 无人监听 → 必然连不上
        database_name = "demo"
        password_enc = secret_box.encrypt_secret("sup3r-s3cret-pw")

    r = await _test_connection(_DS(), timeout_ms=2000)
    assert r["ok"] is False, r
    assert isinstance(r["detail"], str) and r["detail"], r
    assert "sup3r-s3cret-pw" not in r["detail"], r
    assert "mysql://" not in r["detail"] and "aiomysql" not in r["detail"].lower(), r


# ---------------------------------------------------------------------------
# fail-closed 属性的入库回归（redis 探测失败必须回落，而不是把门留在开启态）
#
# 为什么单列一组：这两条原本只在我自己的临时脚本里覆盖，仓库里没有。
# 而 fail-closed 被打破是静默的——把 redis 分支挪出 try，套件照样全绿
# （守门锚会因为 AppError 逃逸而 ERROR，但那是被动副作用，不是这条属性的
# 守护）。将来若有人重构 test_connection 又顺手调掉守门锚，就没人拦了。
# ---------------------------------------------------------------------------


def _patch_dead_redis(monkeypatch):
    """把 redis 驱动桩成"连不上"：execute_command 抛 ConnectionError。

    桩在驱动构造之后、下发命令处，不碰出站守门——被测的是失败回落，
    不是守门（守门由 test_preset_probe_redis_still_passes_outbound_gate 管）。
    """

    class _DeadRedis:
        def execute_command(self, *args):
            raise ConnectionError("Error 111 connecting to 10.255.255.254:6399. Connection refused.")

        async def aclose(self):
            pass

    import redis.asyncio as aioredis

    monkeypatch.setattr(aioredis, "Redis", lambda **k: _DeadRedis())


@pytest.mark.asyncio
async def test_redis_probe_failure_returns_ok_false_and_never_raises(monkeypatch):
    """redis 探测失败：返回 ok False + 脱敏 detail，绝不抛错。

    「不抛错」是接口契约（调用方 test_preset / test_datasource 都直接吃返回值）。
    一旦改成抛，调用方的落库赋值就不会执行——见下面那条端到端用例。
    """
    from app.services import secret_box

    _patch_dead_redis(monkeypatch)

    class _DS:
        id = 1
        db_type = "redis"
        host = "10.255.255.254"
        port = 6399
        database_name = "0"
        password_enc = secret_box.encrypt_secret("sup3r-s3cret-pw")

    r = await _test_connection(_DS(), timeout_ms=2000)  # 不抛即通过
    assert r["ok"] is False, r
    assert isinstance(r["detail"], str) and r["detail"], r
    # 脱敏：连接串 / 地址 / 端口 / 驱动原文都不该出现在对外文案里
    for leak in ("10.255.255.254", "6399", "sup3r-s3cret-pw",
                 "redis://", "ConnectionError", "Connection refused"):
        assert leak not in r["detail"], (leak, r)


@pytest.mark.asyncio
async def test_preset_retest_failure_closes_grant_gate_again(session, monkeypatch):
    """端到端钉 fail-closed：重测失败 → last_test_ok 从 True 打回 False。

    根因锚点：datasource_presets.test_preset 里 `p.last_test_ok = bool(result["ok"])`
    必须真的执行到。异常一旦逃出 test_connection，这一行连同后面的 commit 都被跳过，
    行里的 True 原样留着——一个已经连不上的预设，个人授权门却仍然开着。
    这就是 fail-open，套件其余部分不会报警，所以只能靠这条断言钉住。
    """
    from httpx import ASGITransport, AsyncClient

    from app.main import app
    from app.models.datasource_preset import DataSourcePreset
    from app.models.project import Project
    from app.models.user import User
    from app.security import create_access_token, hash_password

    _patch_dead_redis(monkeypatch)
    H = {"Authorization": f"Bearer {create_access_token('root')}"}

    u = User(username="root", password_hash=hash_password("p"), is_admin=True)
    bob = User(username="bob", password_hash=hash_password("p"), is_admin=False)
    session.add_all([u, bob])
    await session.commit()
    await session.refresh(u)
    await session.refresh(bob)
    p = Project(code="rf1", name="rf1", owner_id=u.id)
    pre = DataSourcePreset(
        name="缓存", db_type="redis", host="10.255.255.254", port=6399,
        database_name="0", username="", last_test_ok=True,  # 曾经测通过
    )
    session.add_all([p, pre])
    await session.commit()
    await session.refresh(p)
    await session.refresh(pre)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(f"/api/v1/datasource-presets/{pre.id}/test",
                         headers=H, json={"password": "x"})
        # 探测失败仍是 200 + ok False（不是 400/500 逃逸）
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is False, r.text

        await session.refresh(pre)
        assert pre.last_test_ok is False, "重测失败了 last_test_ok 仍是 True（fail-open）"
        assert pre.last_test_at is not None, "重测失败也应盖新时间戳"

        # 门必须重新关上：探不通就不许授权个人
        r2 = await c.post(f"/api/v1/datasource-presets/{pre.id}/user-grants",
                          headers=H, json={"project_id": p.id, "user_ids": [bob.id]})
        assert r2.status_code == 400, r2.text
        assert "联通测试" in r2.text, r2.text
