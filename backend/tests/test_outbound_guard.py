"""出站守门单测：DB/redis 连接与 sqlite 路径的口径。

分三层覆盖：
1. 纯函数口径（assert_host_allowed / assert_sqlite_path_allowed）——不碰 DB/网络，
   是"两套门口径必须一致"的防回归锚点；
2. step_runner 接入（_assert_datasource_outbound）——证明守门真的在建连前拦住，
   且只在私网/越界时拦，不误伤公网与 :memory:；
3. 策略读取端到端（is_db_private_allowed 等）——读的是 system_settings，
   跑在 MySQL 测试库上（本套件 2026-10-13 起唯一方言，无 SQLite 回退）。
"""


import pytest

from app.services.outbound_guard import (
    OutboundBlocked,
    assert_host_allowed,
    assert_sqlite_path_allowed,
)


def _dns(monkeypatch, table, seen=None):
    """把 DNS 解析入口换成本地表：``{"host": "ip"}``，表外主机一律 gaierror。

    守门与 HTTP 侧共用同一个解析入口（outbound_guard 直接复用 http_fns 的
    `_resolve_ip`，那里调的就是 `socket.gethostbyname`），所以这一处桩同时
    决定两边看到的 IP——"两套门结论一致"才有意义。

    为什么必须有它：下面几条要验的是**解析失败时**的行为，而"解析失败"是环境
    属性不是代码属性。本机（及若干容器/代理网络）是通配解析器，连 RFC 6761 保留、
    永不解析的 `no-such-host.invalid` 都回一个 `198.18.0.0/15` 地址——那落在
    `ipaddress.is_private` 与 `_PRIVATE_NETS` 的私网侧，于是"原串在名单里"会
    经"解析后 IP 相等"名正言顺命中：判定仍正确，但已不是被测的那条路径。
    前提由用例给，两个环境下的断言才等价成立。
    """
    import socket as _socket

    def _values(host):
        value = table[host]
        return value if isinstance(value, (list, tuple)) else [value]

    def _fake(host):
        if seen is not None:
            seen.append(host)
        if host not in table:
            raise _socket.gaierror(f"mock dns fail: {host}")
        # gethostbyname 只回 IPv4；IPv6 字面量走 getaddrinfo。
        return next((v for v in _values(host) if ":" not in v), _values(host)[0])

    def _fake_addrinfo(host, port=None, family=0, type=0, proto=0, flags=0):
        if seen is not None:
            seen.append(host)
        if host not in table:
            raise _socket.gaierror(f"mock dns fail: {host}")
        out = []
        for value in _values(host):
            if ":" in value:
                out.append((_socket.AF_INET6, _socket.SOCK_STREAM, 6, "", (value, 0, 0, 0)))
            else:
                out.append((_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (value, 0)))
        return out

    monkeypatch.setattr("app.template.functions.http_fns.socket.gethostbyname", _fake)
    monkeypatch.setattr(
        "app.template.functions.http_fns.socket.getaddrinfo", _fake_addrinfo
    )


@pytest.mark.parametrize("host,port", [
    ("127.0.0.1", 3306),
    ("10.0.0.5", 5432),
    ("192.168.1.1", 6379),
    ("169.254.169.254", 80),      # 云元数据
    ("localhost", 3306),
    ("::1", 3306),
])
def test_private_host_blocked_when_switch_off(host, port):
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(host, port, allow_private=False, allowlist=[])


def test_public_host_allowed_when_switch_off():
    assert_host_allowed("8.8.8.8", 3306, allow_private=False, allowlist=[])


def test_private_allowed_when_switch_on():
    """开关打开 = 放行进入白名单判定；名单命中才真放行。"""
    assert_host_allowed("10.0.0.5", 3306, allow_private=True, allowlist=["10.0.0.5"])


def test_private_still_blocked_when_switch_on_but_not_listed():
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("10.0.0.5", 3306, allow_private=True, allowlist=[])


def test_cidr_in_allowlist():
    assert_host_allowed("10.0.0.7", 3306, allow_private=True, allowlist=["10.0.0.0/8"])


def test_unresolvable_host_blocked():
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("no-such-host.invalid", 3306, allow_private=False, allowlist=[])


def test_unresolvable_host_blocked_even_if_listed_verbatim(monkeypatch):
    """回归（审查 I-1）：名单里原串命中不能零判定放行不可解析的主机。

    曾经有过 `if host in allowlist: return` 的捷径，于是
    assert_host_allowed("no-such-host.invalid", allowlist=["no-such-host.invalid"])
    直接 ALLOWED——而 http_fns 那边 _is_private 解析失败视为不安全、
    _is_allowlisted 解析失败 return False，两处都不放。这条锁死两套门口径一致。

    守住的东西没动：字面原串在名单里 ≠ 放行，主机必须先解析得出 IP。
    变的只是"解析不出来"这个前提由桩给出（空表 = 全解析失败），
    不再由这台机器的 DNS 行为决定。
    """
    seen: list[str] = []
    _dns(monkeypatch, {}, seen)  # 空表 = 一律解析失败

    with pytest.raises(OutboundBlocked):
        assert_host_allowed(
            "no-such-host.invalid", 3306,
            allow_private=True, allowlist=["no-such-host.invalid"])
    assert "no-such-host.invalid" in seen, (
        "守门必须先解析再判定：原串命中就 return 的捷径会一步都走不到解析口")


def test_http_side_would_also_refuse_that_host(monkeypatch):
    """对照组：把上一条的 host/path 喂给 HTTP 侧，两边结论必须一致（拒）。"""
    from app.template.functions.http_fns import _is_allowlisted, _is_private

    h = "no-such-host.invalid"
    _dns(monkeypatch, {})  # 解析失败前提由用例给，不问环境
    assert _is_private(h) is True, "HTTP 侧应把解析失败视为不安全"
    assert _is_allowlisted(h, [h]) is False, "HTTP 侧解析失败不放行"
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(h, 3306, allow_private=True, allowlist=[h])

    # 反向对照（控制变量）：解析得出 IP 时，同一 host + 同一条目按"解析后 IP
    # 相等"命中、且守门放行。钉住上面两个 False/拒来自"解析失败"这条前提，
    # 而不是"域名条目一律不认"或"该 host 一律被拒"——否则本条会空转成恒绿。
    _dns(monkeypatch, {h: "192.168.1.50"})
    assert _is_allowlisted(h, [h]) is True, "能解析时同名域名条目应命中"
    assert_host_allowed(h, 3306, allow_private=True, allowlist=[h])  # 不抛：命中即放行


def test_sqlite_path_unrestricted_when_dir_empty():
    """2A 决策：默认不限制，只告警。"""
    assert_sqlite_path_allowed("/etc/passwd", data_dir="")   # 不抛


def test_sqlite_path_confined_when_dir_set(tmp_path):
    assert_sqlite_path_allowed(str(tmp_path / "a.db"), data_dir=str(tmp_path))


@pytest.mark.parametrize("path", ["/etc/passwd", "/Users/x/.ssh/id_rsa"])
def test_sqlite_path_blocked_outside_dir(path, tmp_path):
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(path, data_dir=str(tmp_path))


def test_sqlite_traversal_blocked(tmp_path):
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(str(tmp_path / ".." / ".." / "etc" / "passwd"),
                                   data_dir=str(tmp_path))


def test_sqlite_memory_allowed_even_when_dir_set(tmp_path):
    assert_sqlite_path_allowed(":memory:", data_dir=str(tmp_path))


# ---------------------------------------------------------------------------
# 边界用例（超出上表的等价类/边界值）
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("host", [
    "0.0.0.5",        # 0.0.0.0/8 unspecified
    "100.64.0.1",     # CGNAT
    "192.0.2.1",      # 文档段 TEST-NET-1
    "198.18.0.1",     # 基准测试段
    "172.16.0.1",     # RFC1918 下界
    "fe80::1",        # IPv6 link-local
    "2001:db8::1",    # IPv6 文档段
])
def test_reserved_and_documentation_nets_blocked(host):
    """守门口径必须与 http_fns._PRIVATE_NETS 覆盖同一批段，否则两套门会漂移。"""
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(host, 3306, allow_private=False, allowlist=[])


def test_gate_verdicts_match_http_fns_is_private():
    """口径锚点：http_fns._is_private 判私网的每个 host，本守门也必须判私网。

    逐条对拍而不是抄一份网段表——网段表只有一处（_PRIVATE_NETS），
    这里锁的是"两套门至少一样严"。
    """
    from app.template.functions.http_fns import _is_private

    for host in ("127.0.0.1", "10.1.2.3", "172.31.255.254", "192.168.0.1",
                 "169.254.1.1", "0.0.0.1", "100.127.255.254", "::1",
                 "fc00::1", "fe80::1", "8.8.8.8", "1.1.1.1"):
        blocked = False
        try:
            assert_host_allowed(host, 3306, allow_private=False, allowlist=[])
        except OutboundBlocked:
            blocked = True
        # 守门是超集：拦了什么都行；一旦放行，就必须与 HTTP 侧一致地不判私网
        if not blocked:
            assert not _is_private(host), f"{host} 守门放行但 _is_private 判私网，比 HTTP 松"


def test_guard_and_http_share_ip_normalization():
    """契约：DB 守门与 HTTP 门复用同一套内嵌 IPv4 归一化，不再各写一份。

    2026-10-23 红队实测：只比外层 IPv6 段时 `::ffff:127.0.0.1` /
    `64:ff9b::127.0.0.1` / `2002:7f00:1::` 可绕过 HTTP 私网判定；
    outbound_guard 也必须按同一规则拦，否则同一个地址在 DB 门被放行。
    """
    from app.template.functions.http_fns import _is_private

    embedded_private = (
        "::ffff:127.0.0.1",
        "64:ff9b::127.0.0.1",
        "2002:7f00:1::",
        "2001:0:0:0:0:0:0:1",
    )
    for h in embedded_private:
        assert _is_private(h), f"{h} 必须被 _is_private 判私网"
        with pytest.raises(OutboundBlocked):
            assert_host_allowed(h, 3306, allow_private=False, allowlist=[])


def test_allowlisted_host_stronger_than_http_still_passes():
    """超集只加严默认判定，不妨碍管理员显式放行：名单命中该放仍放。"""
    assert_host_allowed("240.0.0.1", 3306, allow_private=True, allowlist=["240.0.0.1"])


def test_public_host_allowed_when_switch_on_with_unrelated_allowlist():
    """开关打开不改变公网判定：名单为空也应放行公网（名单只管私网）。"""
    assert_host_allowed("8.8.8.8", 3306, allow_private=True, allowlist=[])
    assert_host_allowed("8.8.8.8", 3306, allow_private=True, allowlist=["10.0.0.0/8"])


def test_switch_on_allowlist_does_not_open_other_private_hosts():
    """名单只放行自己那一条：同网段的另一台私网主机仍拒（防"一个入口开全段"）。"""
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("10.0.0.6", 3306, allow_private=True, allowlist=["10.0.0.5"])


def test_port_not_part_of_decision():
    """端口不参与判定：同一主机的任意端口结论一致（名单不是端口清单）。"""
    for port in (0, 3306, 65535):
        assert_host_allowed("8.8.8.8", port, allow_private=False, allowlist=[])
        with pytest.raises(OutboundBlocked):
            assert_host_allowed("127.0.0.1", port, allow_private=False, allowlist=[])


def test_empty_host_blocked():
    """空主机不得因"解析不出来"而被当公网放行（fail-closed）。"""
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("", 3306, allow_private=False, allowlist=[])


def test_empty_allowlist_and_switch_on_still_blocks_private():
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("10.0.0.5", 3306, allow_private=True, allowlist=[])


def test_allowlist_entry_without_matching_prefix_not_a_hit():
    """CIDR 边界：条目 10.0.0.0/24 不得放行 10.0.1.5（网段包含，不是前缀字符串）。"""
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("10.0.1.5", 3306, allow_private=True, allowlist=["10.0.0.0/24"])
    assert_host_allowed("10.0.0.255", 3306, allow_private=True, allowlist=["10.0.0.0/24"])


def test_ipv6_cidr_allowlist_hit():
    assert_host_allowed("fc00::5", 3306, allow_private=True, allowlist=["fc00::/7"])


def test_sqlite_empty_path_allowed():
    """空 database_name 走内存库（见 _run_sqlite_query 的 ":memory:" 兜底），不该拦。"""
    assert_sqlite_path_allowed("", data_dir="/var/lib/simmock/sqlite")


def test_sqlite_sibling_dir_with_shared_prefix_blocked(tmp_path):
    """`/tmp/data_evil` 不是 `/tmp/data` 的子目录：纯 startswith(无分隔符) 会漏放。"""
    root = tmp_path / "data"
    root.mkdir()
    evil = tmp_path / "data_evil"
    evil.mkdir()
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(str(evil / "x.db"), data_dir=str(root))
    assert_sqlite_path_allowed(str(root / "x.db"), data_dir=str(root))


def test_sqlite_dir_itself_blocked(tmp_path):
    """data_dir 本身不是 sqlite 文件：指向目录应拒（避免把目录当库打开的怪癖）。"""
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(str(tmp_path), data_dir=str(tmp_path))


def test_sqlite_traversal_inside_dir_resolves_back_in(tmp_path):
    """`data/../data/a.db` 归一化后仍在目录内：收敛按解析后路径判，不按字符串前缀。"""
    path = str(tmp_path / "sub" / ".." / "a.db")
    assert_sqlite_path_allowed(path, data_dir=str(tmp_path))


def test_sqlite_symlink_escape_blocked(tmp_path):
    """目录内的软链指向目录外：靠字符串前缀判会漏放，必须按 resolve 后的真实路径判。"""
    root = tmp_path / "data"
    root.mkdir()
    outside = tmp_path / "secret.db"
    outside.write_text("x")
    (root / "sneaky.db").symlink_to(outside)
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(str(root / "sneaky.db"), data_dir=str(root))


def test_sqlite_trailing_slash_data_dir_still_confines(tmp_path):
    """data_dir 带结尾斜杠（配置里很常见）不能把判定废掉。"""
    assert_sqlite_path_allowed(
        str(tmp_path / "a.db"), data_dir=str(tmp_path) + "/")


def test_sqlite_path_with_embedded_nul_blocked_not_500(tmp_path):
    """内嵌 NUL 让 Path 抛 ValueError：必须转 400，不能逃成 500（成员可填此值）。"""
    with pytest.raises(OutboundBlocked):
        assert_sqlite_path_allowed(str(tmp_path / "a\x00.db") + "/../../etc", data_dir=str(tmp_path))


async def test_step_sqlite_nul_path_becomes_app_error(monkeypatch, tmp_path):
    """接入层同样：脏路径只应是 400，不能让 ValueError 逃出 run_db_query。"""
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], str(tmp_path)))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_query(
            _DS("sqlite", "localhost", None, str(tmp_path) + "/a\x00.db"),
            "SELECT 1", 1000, 1)
    assert ei.value.status == 400
    assert "不可解析" in ei.value.message


# ---------------------------------------------------------------------------
# step_runner 接入层
# ---------------------------------------------------------------------------
class _DS:
    """轻量数据源替身（免 DB 落库）。"""

    def __init__(self, db_type="mysql", host="10.0.0.5", port=3306, database_name="demo"):
        self.id = 1
        self.db_type = db_type
        self.host = host
        self.port = port
        self.database_name = database_name


async def test_step_query_blocked_before_connect(monkeypatch):
    """守门拦下私网源时，驱动一个都不能被 import/构造（拦在建连之前）。"""
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_query(_DS(), "SELECT 1", 1000, 1)
    assert ei.value.status == 400
    assert "内网" in ei.value.message


async def test_step_write_blocked_before_connect(monkeypatch):
    """写路径同守同门：只守住读会等于把只读闸门作废。"""
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_write(_DS(), "UPDATE t SET a=1", 1000)
    assert ei.value.status == 400
    assert "内网" in ei.value.message


async def test_step_redis_blocked_when_switch_off(monkeypatch):
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_query(_DS("redis", "127.0.0.1", 6379), "GET k", 1000, 1)
    assert ei.value.status == 400
    assert "内网" in ei.value.message


async def test_step_public_host_passes_gate(monkeypatch):
    """公网源过门后落到既有连接体（此处只验守门不误伤，用例会真去连故打桩驱动）。"""
    from unittest import mock

    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    with mock.patch.object(sr, "_run_mysql_query", return_value={"rows": [], "row_count": 0}) as m:
        r = await sr.run_db_query(_DS(host="8.8.8.8"), "SELECT 1", 1000, 1)
    assert r == {"rows": [], "row_count": 0}
    assert m.call_count == 1


async def test_step_allowlisted_private_passes_gate(monkeypatch):
    from unittest import mock

    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (True, ["10.0.0.0/8"], ""))
    with mock.patch.object(sr, "_run_mysql_query", return_value={"rows": [], "row_count": 0}) as m:
        await sr.run_db_query(_DS(), "SELECT 1", 1000, 1)
    assert m.call_count == 1


async def test_step_sqlite_path_outside_dir_blocked(monkeypatch):
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], "/var/lib/simmock/sqlite"))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_query(
            _DS("sqlite", "localhost", None, "/etc/passwd"), "SELECT 1", 1000, 1)
    assert ei.value.status == 400
    assert "越出数据目录" in ei.value.message


async def test_step_sqlite_host_not_judged(monkeypatch, tmp_path):
    """sqlite 只看路径不看 host：host 写 10.0.0.5 的 sqlite 源不该被主机门误伤。"""
    from unittest import mock

    from app.services import step_runner as sr

    db = tmp_path / "a.db"
    monkeypatch.setattr(
        sr, "_db_outbound_policy", lambda: (False, [], str(tmp_path)))
    with mock.patch.object(sr, "_run_sqlite_query", return_value={"rows": [], "row_count": 0}) as m:
        await sr.run_db_query(_DS("sqlite", "10.0.0.5", None, str(db)), "SELECT 1", 1000, 1)
    assert m.call_count == 1


async def test_mysql_database_name_looking_like_path_is_not_path_gated(monkeypatch):
    """跨协议字段串扰（反向）：mysql 的 database_name 是库名不是路径，不该被路径门拦。"""
    from unittest import mock

    from app.services import step_runner as sr

    monkeypatch.setattr(
        sr, "_db_outbound_policy", lambda: (False, [], "/var/lib/simmock/sqlite"))
    with mock.patch.object(sr, "_run_mysql_query", return_value={"rows": [], "row_count": 0}) as m:
        await sr.run_db_query(_DS("mysql", "8.8.8.8", 3306, "/etc/passwd"), "SELECT 1", 1000, 1)
    assert m.call_count == 1


async def test_step_blank_host_judged_as_loopback(monkeypatch):
    """host 留空按驱动的环回兜底判（redis 客户端就是这么连的），不因"空"而放行。"""
    from app.services import step_runner as sr

    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    with pytest.raises(sr.AppError) as ei:
        await sr.run_db_query(_DS("redis", "", None), "GET k", 1000, 1)
    assert ei.value.status == 400
    assert "内网" in ei.value.message


async def test_step_uses_to_thread_for_policy_read(monkeypatch):
    """策略读是同步短会话，必须离开事件循环（否则一次 DB 往返卡住整个 loop）。"""
    import threading

    from app.services import step_runner as sr

    seen: list[str] = []

    def _policy():
        seen.append(threading.current_thread().name)
        return False, [], ""

    monkeypatch.setattr(sr, "_db_outbound_policy", _policy)
    with pytest.raises(sr.AppError):
        await sr.run_db_query(_DS(), "SELECT 1", 1000, 1)
    assert seen, "策略读取函数未被调用"
    assert threading.current_thread().name not in seen, "策略读取跑在事件循环线程上"


# ---------------------------------------------------------------------------
# 策略读取端到端（同步短会话直读真实共享库）
# ---------------------------------------------------------------------------
# 2026-10-13：此处原有 `needs_mysql` 守卫（sqlite :memory: 跨连接不共享，同步
# 短会话读不到）。测试基线已是 MySQL 唯一方言，守卫恒真，删掉让用例真跑。


def _clear_sync_engine():
    """同步引擎池持有 MySQL 连接会挡住后续测试的 DDL：主动释放。"""
    from app.services import outbound_guard as _og

    eng, _og._sync_engine = _og._sync_engine, None
    if eng is not None:
        eng.dispose()


async def test_db_policy_readers_end_to_end(session, monkeypatch):
    """库里已保存优先于环境变量；未保存先查新版 env，再回退旧版环境变量。"""
    from app.config import get_settings as _gs
    from app.services.outbound_guard import (
        get_db_allowlist, get_outbound_policy_sync, get_sqlite_data_dir,
        is_db_private_allowed,
    )
    from app.services.system_settings import set_setting

    for var in ("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "SIMMOCK_OUTBOUND_ALLOWLIST",
                "SIMMOCK_OUTBOUND_DENYLIST", "SIMMOCK_DB_ALLOW_PRIVATE",
                "SIMMOCK_DB_ALLOWLIST", "SIMMOCK_SQLITE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    _gs.cache_clear()
    try:
        # 安全默认：开关关、名单空、目录空
        assert is_db_private_allowed() is False
        assert get_db_allowlist() == []
        assert get_sqlite_data_dir() == ""

        # 未保存 → 旧版环境变量仍作兼容兜底
        monkeypatch.setenv("SIMMOCK_DB_ALLOW_PRIVATE", "1")
        monkeypatch.setenv("SIMMOCK_DB_ALLOWLIST", "127.0.0.1,10.0.0.0/8")
        monkeypatch.setenv("SIMMOCK_SQLITE_DATA_DIR", "/var/lib/simmock/sqlite")
        _gs.cache_clear()
        assert is_db_private_allowed() is True
        assert get_db_allowlist() == ["127.0.0.1", "10.0.0.0/8"]
        assert get_sqlite_data_dir() == "/var/lib/simmock/sqlite"

        # 统一库值优先
        await set_setting(session, "outbound_allow_private", "false", None)
        await set_setting(session, "outbound_allowlist", "192.168.1.50", None)
        await set_setting(session, "outbound_denylist", "169.254.169.254", None)
        await set_setting(session, "sqlite_data_dir", "/srv/db", None)
        pol = get_outbound_policy_sync()
        assert pol.allow_private is False
        assert list(pol.allowlist) == ["192.168.1.50"]
        assert list(pol.denylist) == ["169.254.169.254"]
        assert get_sqlite_data_dir() == "/srv/db"
    finally:
        _gs.cache_clear()
        _clear_sync_engine()


# ---------------------------------------------------------------------------
# 真实策略接线（审查 I-2）
#
# conftest 的 autouse 桩把 _db_outbound_policy 换成"全放行"，这让纯函数层与
# 接入层用例都能各自控制策略，代价是**真实读取链一次都没被任何测试走过**。
# 可假绿的缺陷很具体：返回值元组顺序写错（(data_dir, allowlist, allow_private)），
# 或把 get_db_allowlist() 接到 data_dir 位置——989 条测试照样全绿，生产里
# 所有数据源步骤却要么全 400、要么 sqlite 路径判定永远读空串。
#
# 下面几条用 monkeypatch.undo() 把 autouse 桩一起回滚（autouse fixture 与测试体
# 拿的是同一个函数级 monkeypatch 实例，undo 会一并撤销桩），然后走真实
# _db_outbound_policy → 三个读取器 → 同步短会话 → 库 的完整链路。
# ---------------------------------------------------------------------------


def _unpatch_stub(monkeypatch):
    """撤销 conftest autouse 桩，恢复真实 _db_outbound_policy；桩没撤干净就报错。

    不做这个自检的话，"monkeypatch.undo() 撤不掉 autouse 桩"会让下面三条
    全部静默变成又一层桩，I-2 就等于没修。
    """
    from app.services import step_runner as sr

    monkeypatch.undo()  # 同一函数级实例，桩一并回滚
    assert sr._db_outbound_policy.__module__ == sr.__name__, (
        "autouse 桩未被回滚，接线用例会假绿（桩的 __module__ 是 conftest 而非 step_runner）"
    )


async def test_real_policy_default_blocks_loopback_source(session, monkeypatch):
    """安全默认真的生效：库里没存、环境变量没配 → 环回数据源 400 且提示私网。"""
    from app.config import get_settings as _gs
    from app.services import step_runner as sr

    _unpatch_stub(monkeypatch)
    for var in ("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "SIMMOCK_OUTBOUND_ALLOWLIST",
                "SIMMOCK_OUTBOUND_DENYLIST", "SIMMOCK_DB_ALLOW_PRIVATE",
                "SIMMOCK_DB_ALLOWLIST", "SIMMOCK_SQLITE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    _gs.cache_clear()
    try:
        # 统一出站策略真读（真同步短会话 + 真库）：安全默认
        assert sr._db_outbound_policy() == (False, [], [], "")

        with pytest.raises(sr.AppError) as ei:
            await sr.run_db_query(
                _DS("mysql", "127.0.0.1", 3306, "demo"), "SELECT 1", 1000, 1)
        assert ei.value.status == 400
        assert "内网" in ei.value.message
    finally:
        _gs.cache_clear()
        _clear_sync_engine()


async def test_real_policy_allowlist_lands_in_right_tuple_slot(session, monkeypatch):
    """元组接线：真读到 allow_private=True + 名单后，环回源必须**过门**。

    这条是"顺序写错"的照妖镜——若 allow_private 拿到的是 data_dir（空串/falsy），
    守门会拒、本用例会红；而上一条"默认拒"在同样的错位下仍然会绿，钉不住顺序。
    """
    from unittest import mock

    from app.services import step_runner as sr
    from app.services.system_settings import set_setting

    _unpatch_stub(monkeypatch)
    try:
        await set_setting(session, "outbound_allow_private", "true", None)
        await set_setting(session, "outbound_allowlist", "127.0.0.1", None)
        assert sr._db_outbound_policy() == (True, ["127.0.0.1"], [], "")

        with mock.patch.object(
                sr, "_run_mysql_query", return_value={"rows": [], "row_count": 0}) as m:
            await sr.run_db_query(_DS("mysql", "127.0.0.1", 3306, "demo"), "SELECT 1", 1000, 1)
        assert m.call_count == 1, "名单命中的环回源被误拒：allow_private/allowlist 位置可能串了"
    finally:
        _clear_sync_engine()


async def test_real_policy_data_dir_lands_in_right_tuple_slot(session, monkeypatch, tmp_path):
    """data_dir 位置接线：真配了目录后，目录内的 sqlite 放行、目录外拦。"""
    from unittest import mock

    from app.services import step_runner as sr
    from app.services.system_settings import set_setting

    _unpatch_stub(monkeypatch)
    try:
        await set_setting(session, "sqlite_data_dir", str(tmp_path), None)
        allow_private, allowlist, denylist, data_dir = sr._db_outbound_policy()
        assert (allow_private, allowlist, denylist) == (False, [], [])
        assert data_dir == str(tmp_path), "data_dir 位置串了（可能拿到 allowlist）"

        with mock.patch.object(
                sr, "_run_sqlite_query", return_value={"rows": [], "row_count": 0}) as m:
            await sr.run_db_query(
                _DS("sqlite", "localhost", None, str(tmp_path / "ok.db")),
                "SELECT 1", 1000, 1)
        assert m.call_count == 1

        with pytest.raises(sr.AppError) as ei:
            await sr.run_db_query(
                _DS("sqlite", "localhost", None, "/etc/passwd"), "SELECT 1", 1000, 1)
        assert ei.value.status == 400
        assert "越出数据目录" in ei.value.message
    finally:
        _clear_sync_engine()


async def test_db_policy_readers_env_fallback_when_unstored(monkeypatch):
    """库读不到值（非异常，是"未保存"）时沿用环境变量兜底。"""
    from app.config import get_settings as _gs
    from app.services import outbound_guard as og

    monkeypatch.setattr(og, "_read_setting_sync", lambda k: None)
    monkeypatch.setattr(og, "_read_many_sync", lambda ks: {})
    monkeypatch.setenv("SIMMOCK_DB_ALLOW_PRIVATE", "true")
    monkeypatch.setenv("SIMMOCK_DB_ALLOWLIST", "127.0.0.1")
    monkeypatch.setenv("SIMMOCK_SQLITE_DATA_DIR", "/srv/db")
    _gs.cache_clear()
    try:
        assert og.is_db_private_allowed() is True
        assert og.get_db_allowlist() == ["127.0.0.1"]
        assert og.get_sqlite_data_dir() == "/srv/db"
    finally:
        _gs.cache_clear()


async def test_db_policy_readers_fail_closed_on_missing_value(monkeypatch):
    """库未保存且无环境变量：开关按关（拦），目录按不限制（不打断内存 sqlite）。"""
    from app.config import get_settings as _gs
    from app.services import outbound_guard as og

    monkeypatch.setattr(og, "_read_setting_sync", lambda k: None)
    monkeypatch.setattr(og, "_read_many_sync", lambda ks: {})
    for var in ("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "SIMMOCK_OUTBOUND_ALLOWLIST",
                "SIMMOCK_OUTBOUND_DENYLIST", "SIMMOCK_DB_ALLOW_PRIVATE",
                "SIMMOCK_DB_ALLOWLIST", "SIMMOCK_SQLITE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    _gs.cache_clear()
    assert og.is_db_private_allowed() is False
    assert og.get_db_allowlist() == []
    assert og.get_sqlite_data_dir() == ""


async def test_db_policy_unconfigured_is_quiet_not_a_fault(monkeypatch, caplog):
    """回归：出厂默认（库无行 + env 未配）是**正常条件**，不该被当故障刷 warning。

    这条钉住的是"日志卫生"而非返回值——返回值一直是 False（方向没破），
    但曾经每跑一次数据源步骤就刷一条「读取 db_allow_private 失败」+ 栈：
    _read_str 在未配置时返回 ""，而 parse_bool("") 抛 ValueError，被上层宽 except
    吞掉。返回值对、却把正常配置塞进异常兜底分支，值班同学会照着文案去查
    根本不存在的数据库故障。assert 那句 warning 不出现，才是这条的判据。
    """
    import logging

    from app.config import get_settings as _gs
    from app.services import outbound_guard as og

    monkeypatch.setattr(og, "_read_setting_sync", lambda k: None)
    monkeypatch.setattr(og, "_read_many_sync", lambda ks: {})
    for var in ("SIMMOCK_OUTBOUND_ALLOW_PRIVATE", "SIMMOCK_OUTBOUND_ALLOWLIST",
                "SIMMOCK_OUTBOUND_DENYLIST", "SIMMOCK_DB_ALLOW_PRIVATE",
                "SIMMOCK_DB_ALLOWLIST", "SIMMOCK_SQLITE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    _gs.cache_clear()

    with caplog.at_level(logging.WARNING, logger="app.services.outbound_guard"):
        assert og.is_db_private_allowed() is False
        assert og.get_db_allowlist() == []
        assert og.get_sqlite_data_dir() == ""

    assert not [r for r in caplog.records if "读取 db_allow_private 失败" in r.getMessage()], (
        f"未配置被当故障告警：{[r.getMessage() for r in caplog.records]}"
    )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], (
        f"未配置路径不应产生任何 warning：{[r.getMessage() for r in caplog.records]}"
    )



async def test_db_policy_reader_raises_still_fails_closed(monkeypatch):
    """读设置抛异常（如表缺失/连接断）不得逃逸成 500：按"最严"落。"""
    from app.services import outbound_guard as og

    def _boom(key):
        raise RuntimeError("db down")

    monkeypatch.setattr(og, "_read_setting_sync", _boom)
    monkeypatch.setattr(og, "_read_many_sync", _boom)
    assert og.is_db_private_allowed() is False
    assert og.get_db_allowlist() == []
    assert og.get_sqlite_data_dir() == ""


async def test_db_allowlist_tolerates_illegal_entries(monkeypatch):
    """判定时刻容错：非法条目跳过不整单拒绝。"""
    from app.services import outbound_guard as og

    monkeypatch.setattr(
        og, "_read_many_sync",
        lambda ks: {"outbound_allowlist": "127.0.0.1, nope!!!,10.0.0.0/8"},
    )
    assert og.get_db_allowlist() == ["127.0.0.1", "10.0.0.0/8"]


async def test_setting_defs_registered_with_expected_shape():
    """统一出站项注册齐全、默认安全（开关关/名单空/目录空）、归在「出站安全」。"""
    from app.services.system_settings import SETTING_DEFS

    assert SETTING_DEFS["outbound_allow_private"]["type"] == "bool"
    assert SETTING_DEFS["outbound_allow_private"]["default"] == "false"
    assert SETTING_DEFS["outbound_allowlist"]["type"] == "str"
    assert SETTING_DEFS["outbound_allowlist"]["default"] == ""
    assert SETTING_DEFS["outbound_denylist"]["type"] == "str"
    assert SETTING_DEFS["outbound_denylist"]["default"] == ""
    assert SETTING_DEFS["sqlite_data_dir"]["type"] == "str"
    assert SETTING_DEFS["sqlite_data_dir"]["default"] == ""
    for key in ("outbound_allow_private", "outbound_allowlist", "outbound_denylist", "sqlite_data_dir"):
        meta = SETTING_DEFS[key]
        assert meta["group"] == "出站安全", key
        assert meta["label"] and meta["description"], key


def test_public_a_plus_private_aaaa_blocked(monkeypatch):
    """DNS 返回公网 A + 私网 AAAA：任一记录私网即拒，不能被首条 A 放行。"""
    _dns(monkeypatch, {"evil.example": ["93.184.216.34", "10.0.0.7"]})
    with pytest.raises(OutboundBlocked):
        assert_host_allowed("evil.example", 3306, allow_private=False, allowlist=[])


def test_public_a_plus_private_aaaa_not_opened_by_public_allowlist(monkeypatch):
    """开关打开时，白名单只放行公网记录也不够：私网记录仍需名单命中。"""
    _dns(monkeypatch, {"evil.example": ["93.184.216.34", "10.0.0.7"]})
    with pytest.raises(OutboundBlocked):
        assert_host_allowed(
            "evil.example", 3306, allow_private=True,
            allowlist=["93.184.216.34"],
        )


def test_assert_host_allowed_returns_pinned_ip(monkeypatch):
    """守门返回已校验 IP，调用方建连用它而不是再解析一次 host。"""
    _dns(monkeypatch, {"db.example": "93.184.216.34"})
    assert assert_host_allowed(
        "db.example", 3306, allow_private=False, allowlist=[]) == "93.184.216.34"


def test_step_runner_pins_guard_ip(monkeypatch):
    """接入层把守门 IP 写到 datasource 上，驱动建连走 _ds_connect_host。"""
    from app.services import step_runner as sr

    ds = _DS("mysql", "db.example", 3306, "x")
    monkeypatch.setattr(sr, "_db_outbound_policy", lambda: (False, [], ""))
    _dns(monkeypatch, {"db.example": "93.184.216.34"})
    import asyncio

    asyncio.get_event_loop_policy()
    # 直接跑协程（pytest 未启用 asyncio 插件时也能跑）
    asyncio.run(sr._assert_datasource_outbound(ds, "mysql"))
    assert ds._outbound_ip == "93.184.216.34"
    assert sr._ds_connect_host(ds) == "93.184.216.34"
