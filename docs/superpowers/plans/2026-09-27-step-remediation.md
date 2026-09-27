# 前后置步骤遗留缺陷 修复迭代计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 清掉 0037 前后置上移 + 预览区统一这两批合并带进来的 9 项遗留缺陷，其中 2 项是安全缺口（出站私网无守门、URL 凭据明文落库），其余是错误边界、迁移可逆性、功能承诺与实现不符、测试债。

**架构：** 迭代 1 建一个可复用的出站守门件（`outbound_guard.py`），让 DB/redis 连接与已有的 HTTP 步骤走同一套私网判定口径（`_is_private` + `get_http_allowlist`），并加 URL 脱敏器供日志与 `steps_detail` 共用。迭代 2 补错误边界与迁移门禁。迭代 3 修三处「承诺与实现不符」。迭代 4 补纯函数测试债、并把无法修的限制写成诚实文案。

**技术栈：** Python 3.13 / FastAPI / SQLAlchemy 2.x async / alembic / pytest（**测试库必须是 MySQL**）。前端仅一处纯函数测试，用 `node --experimental-strip-types` 跑 `/tmp` 脚本（仓库无 vitest，勿引入）。

**依据：** `docs/superpowers/reports/2026-09-27-merge-audit-report.md`（三份并行审计）。本计划所有缺陷均已逐条复核代码位置，审计结论若与代码冲突以代码为准。

---

## 全局约定（四条，违反即返工）

1. **测试库唯一性**：验证统一用 MySQL，命令固定为
   `MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest <文件> -q -p no:randomly`
   （`-p no:randomly` 必须带：历史上并发/乱序跑会互相 drop 同名临时库，把结果污染成假红）。sqlite 会漏检 `NULLS LAST`、保留字裸写、布尔语义三类问题，本计划涉及的 DDL 与索引尤其依赖 MySQL 方言。
2. **串行跑测试**。同一时刻只允许一个 pytest 进程。两份并发跑 `test_migrations.py` 会互相删 `mockapi_0035tmp_*`，曾把 51 passed 变成 3 failed 并压死 MySQL。
3. **迁移改动必须临时库试跑 upgrade + downgrade**：
   `MOCKAPI_DB_URL=.../<新建临时库> .venv/bin/alembic upgrade head` → `downgrade <上一版>` → `upgrade head`，三步 exit 0 才算完成。建库要用 root（`mockuser` 无 CREATE 权限）：
   `docker exec mockapi-mysql mysql -uroot -proot -e "CREATE DATABASE x CHARACTER SET utf8mb4; GRANT ALL ON x.* TO 'mockuser'@'%';"`
4. **改动前先 `grep` 确认符号只有这一处引用**。`step_runner.py` 有 8600+ 行、`mock.py` 有 900+ 行，审计报告给的行号会随前面任务的改动漂移，一律以 grep 结果为准。

---

## 文件结构

**新增：**
- `backend/app/services/outbound_guard.py` —— 出站守门。解析 host → IP → 私网判定 → 白名单复验。DB/redis 连接与 sqlite 文件路径共用。
- `backend/tests/test_outbound_guard.py` —— 守门件单测，结构照抄既有 `tests/test_http_fns_ssrf.py`。
- `backend/app/utils/redact.py` —— URL 脱敏（剥 userinfo、遮敏感 query），供步骤日志与 `steps_detail` 共用。

**修改：**
- `backend/app/services/step_runner.py` —— 连接前调守门（`run_db_query` / `run_redis_query` / sqlite 路径）、`entry["url"]` 改脱敏、`test_connection` 按 db_type 分派探测语句。
- `backend/app/routers/bank.py` —— 建/改数据源时校验 host 与 sqlite 路径；行数预览传 binds。
- `backend/app/routers/mock.py` —— 两处步骤边界补 `except Exception`。
- `backend/app/schemas/bank.py` —— host 字段加格式校验。
- `backend/app/routers/datasource_presets.py` —— 探测语句按 db_type 分派。
- `backend/app/schemas/log.py` + `frontend/src/components/workbench/LogDetailDrawer.vue` —— `steps_detail` 读路径（任务 7，**需产品决策**）。
- `backend/alembic/versions/0037_prestep_poststep.py` —— downgrade 加破坏性门禁。
- `backend/tests/test_migrations.py` —— 补 0037 downgrade 用例。
- `backend/tests/test_step_runner_gate.py` / `test_step_timeout.py` —— 补对应回归。
- `docs/user-manual.md` —— 任务 9 的限制说明。

---

# 迭代 1：出站安全收口（最高优先，含 2 项安全缺口）

> 这两项都属「不可信输入直达敏感汇聚点」。I8 尤其要紧：0037 把步骤挂上公开 mock 端点后，**匿名流量**能触发项目成员配置的任意内网地址连接；sqlite 的 `database_name` 还是服务端任意文件路径。

## 任务 1：DB/redis 出站私网与 sqlite 文件路径守门

> **设计决策（2026-09-27 用户已确认）**：采用独立开关 `db_allow_private` + 独立名单 `db_allowlist`，
> **不复用** `http_allow_private` / `http_allowlist`。理由：① 存量两个 mysql 数据源在
> `127.0.0.1`，而 `http_allowlist` 为空，复用 HTTP 名单等于要求把数据库地址挂到
> "HTTP 回调白名单"名下，运维反直觉且易误导排查；② 语义上 HTTP 与数据库是两回事。
> sqlite 路径用 `sqlite_data_dir`，**默认为空 = 不限制（仅告警）**，管理员主动收紧才生效，
> 避免打断可能存在真实文件路径的存量部署。
>
> **落地注意**：现网 `mockplat_data_sources` 有两个 mysql 源在 `127.0.0.1`（id 4 / id 6）。
> 新开关默认 `false`（安全默认，与 `http_allow_private` 一致），**本任务收尾时需把当前开发库的
> `db_allow_private` 置 true**（自托管场景），并在报告中显式说明；生产部署由管理员自行决策。

**文件：**
- 修改：`backend/app/services/system_settings.py`（`SETTING_DEFS` 新增 3 项）
- 修改：`backend/app/config.py`（新增 3 个同名字段，作为"未保存时"的环境变量兜底）
- 创建：`backend/app/services/outbound_guard.py`
- 创建：`backend/tests/test_outbound_guard.py`
- 修改：`backend/app/services/step_runner.py`（`run_db_query` / `run_redis_query` 分发处、sqlite 连接处 770 与 947 附近、`test_connection`）

- [ ] **步骤 1：确认现状（写下证据再动手）**

```bash
cd backend
grep -n "is_private\|allowlist" app/routers/bank.py app/schemas/bank.py   # 预期：无输出
grep -n "_is_private" app/services/step_runner.py                        # 预期：只在 1090/1119（HTTP 分支）
sed -n '/"http_allow_private": {/,/^    },/p' app/services/system_settings.py   # 抄这个形状
docker exec mockapi-mysql mysql -umockuser -pmockpass mockapi \
  -e "SELECT id,db_type,host,port FROM mockplat_data_sources;"           # 预期：两个 127.0.0.1
```

- [ ] **步骤 2：新增三个配置项**

`app/services/system_settings.py` 的 `SETTING_DEFS` 里，紧跟 `http_allowlist` 之后加：

```python
    "db_allow_private": {
        "type": "bool",
        "default": "false",
        "label": "允许内网数据源",
        "description": (
            "打开后内网数据源地址进入白名单判定，命中才放行。默认关闭。"
            "库里已保存优先，未保存沿用环境变量。"
        ),
        "group": "出站安全",
    },
    "db_allowlist": {
        "type": "str",
        "default": "",
        "placeholder": "如 127.0.0.1, 10.0.0.0/8（逗号分隔）",
        "label": "数据源白名单",
        "description": (
            "IP/域名/CIDR 三形态，端口不参与判定。为空时一个不放。"
            "非法条目保存时拒绝，判定时刻跳过。"
        ),
        "group": "出站安全",
    },
    "sqlite_data_dir": {
        "type": "str",
        "default": "",
        "placeholder": "留空=不限制（仅告警）；如 /var/lib/mockapi/sqlite",
        "label": "sqlite 数据目录",
        "description": (
            "填写后 sqlite 数据源的 database_name 必须落在该目录内，"
            "否则拒绝执行。留空表示不限制，仅在命中可疑路径时记告警。"
        ),
        "group": "出站安全",
    },
```

`app/config.py` 照 `http_allow_private` / `http_allowlist` 的既有写法加三个同名字段
（`bool` / `str`，默认值与 SETTING_DEFS 一致，环境变量前缀 `MOCKAPI_`）。

- [ ] **步骤 3：编写失败的测试**

创建 `backend/tests/test_outbound_guard.py`：

```python
"""出站守门单测：DB/redis 连接与 sqlite 路径的口径。"""
import pytest

from app.services.outbound_guard import (
    OutboundBlocked, assert_host_allowed, assert_sqlite_path_allowed,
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
```

- [ ] **步骤 4：运行测试验证失败**

运行：`cd backend && .venv/bin/pytest tests/test_outbound_guard.py -q`
预期：FAIL，`ModuleNotFoundError: No module named 'app.services.outbound_guard'`

- [ ] **步骤 5：实现守门件**

创建 `backend/app/services/outbound_guard.py`：

```python
"""出站守门：DB / redis 连接与 sqlite 文件路径的私网与越界拦截。

存在的理由：0037 把接口级前后置步骤挂上了公开 mock 端点——匿名请求会触发
项目成员配置的数据源连接，而此前 DB/redis 路径完全没有私网判定
（_is_private 只在 http_fns 的 HTTP 分支），与 HTTP 步骤形成"两套门"。

口径与 http_fns 的 _is_private + _is_allowlisted 一致，但开关与名单独立
（db_allow_private / db_allowlist），不与 HTTP 回调混用。
"""
from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path

from app.template.functions.http_fns import (
    _is_allowlisted, _is_private, _resolve_ip,
)

log = logging.getLogger(__name__)


class OutboundBlocked(Exception):
    """命中私网/名单外/路径越界。调用方转成 AppError(BAD_REQUEST)。"""


def _to_ip(host: str) -> ipaddress._BaseAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        resolved = _resolve_ip(host)
    except Exception:        # 解析失败按"拦"处理，fail-closed
        return None
    if not resolved:
        return None
    try:
        return ipaddress.ip_address(resolved)
    except ValueError:
        return None


def assert_host_allowed(
    host: str, port: int, *, allow_private: bool, allowlist: list[str],
) -> None:
    """私网默认拒绝；allow_private 只是放它"进入名单判定"，不命中名单仍拒。"""
    if not allow_private:
        if _is_private(host):
            raise OutboundBlocked(f"数据源地址命中私网/保留网段：{host}")
        ip = _to_ip(host)
        if ip is None:
            raise OutboundBlocked(f"数据源地址无法解析：{host}")
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved:
            raise OutboundBlocked(f"数据源地址命中私网/保留网段：{host}")
        return
    if host in allowlist:
        return
    ip = _to_ip(host)
    if ip is None:
        raise OutboundBlocked(f"数据源地址无法解析：{host}")
    if (ip.is_loopback or ip.is_private or ip.is_link_local
            or ip.is_reserved) and not _is_allowlisted(ip, allowlist):
        raise OutboundBlocked(f"数据源地址命中私网且不在数据源白名单：{host}")


def assert_sqlite_path_allowed(database_name: str, *, data_dir: str) -> None:
    """data_dir 为空 = 不限制（仅告警），非空则必须落在其内。"""
    if not database_name or database_name == ":memory:":
        return
    if not data_dir:
        log.warning(
            "sqlite 数据源未配置 sqlite_data_dir，路径不做限制：%s", database_name)
        return
    root = Path(data_dir).resolve()
    try:
        target = Path(database_name).resolve()
    except OSError as e:
        raise OutboundBlocked(f"sqlite 路径不可解析：{e}") from e
    if not str(target).startswith(str(root) + os.sep):
        raise OutboundBlocked(f"sqlite 文件路径越出数据目录：{database_name}")
```

- [ ] **步骤 6：在连接路径接入**

`app/services/step_runner.py` 顶部：

```python
from app.services.outbound_guard import OutboundBlocked, assert_host_allowed, assert_sqlite_path_allowed
```

加一个读开关的小助手（与 `is_http_private_allowed` 同款的同步短会话读法）：

```python
def _db_outbound_policy() -> tuple[bool, list[str], str]:
    from app.services.system_settings import get_str_setting, parse_bool
    from app.template.functions.http_fns import _read_setting_sync
    allow_private = parse_bool(_read_setting_sync("db_allow_private"), False)
    allowlist = get_str_setting("db_allowlist") or ""
    data_dir = get_str_setting("sqlite_data_dir") or ""
    return allow_private, parse_allowlist_tolerant(allowlist), data_dir
```

> `get_str_setting` / `parse_allowlist_tolerant` 的实际名字先
> `grep -n "def get_str_setting\|def parse_allowlist_entry\|def _parse_allowlist_tolerant" app/services/system_settings.py app/template/functions/http_fns.py` 核对，
> **沿用既有实现，不要另写一份解析**。

在 `run_db_query` / `run_redis_query` 的连接建立**之前**插入：

```python
    allow_private, allowlist, data_dir = _db_outbound_policy()
    if normalize_db_type(datasource.db_type) == "sqlite":
        try:
            assert_sqlite_path_allowed(datasource.database_name or "", data_dir=data_dir)
        except OutboundBlocked as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e
    else:
        try:
            assert_host_allowed(datasource.host, datasource.port or 0,
                                allow_private=allow_private, allowlist=allowlist)
        except OutboundBlocked as e:
            raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e
```

- [ ] **步骤 7：运行守门测试**

运行：`cd backend && .venv/bin/pytest tests/test_outbound_guard.py -q`
预期：全部 PASS

- [ ] **步骤 8：放开当前开发库（否则两个 127.0.0.1 源会断）**

```bash
docker exec mockapi-mysql mysql -umockuser -pmockpass mockapi -e "
INSERT INTO mockplat_system_settings(\`key\`, value) VALUES ('db_allow_private','true')
ON DUPLICATE KEY UPDATE value='true';"
```

并在报告里写明：这是自托管开发环境（数据源在环回），生产部署需管理员按需决策。

- [ ] **步骤 9：跑既有 SSRF 与步骤测试确认没打破原行为**

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_http_fns_ssrf.py tests/test_step_runner_gate.py tests/test_post_steps.py tests/test_bank.py -q -p no:randomly`
预期：全 PASS。**若出现"连接被拦"的失败**，把该测试夹具的 sqlite 路径改成 `:memory:` 或放进配置目录，**不要**放宽守门。

- [ ] **步骤 10：前端门槛**（新增了系统设置项，页面会自动渲染）

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：exit 0

- [ ] **步骤 11：Commit**

```bash
git add backend/app/services/outbound_guard.py backend/tests/test_outbound_guard.py \
        backend/app/services/system_settings.py backend/app/config.py \
        backend/app/services/step_runner.py
git commit -m "fix(security): DB/redis 出站加私网守门，sqlite 路径按目录收敛

0037 把接口级前后置步骤挂上公开 mock 端点后，匿名流量会触发项目成员配置的
数据源连接，而 DB/redis 路径此前零私网判定（_is_private 只在 HTTP 分支）。

新增 db_allow_private / db_allowlist（不复用 HTTP 那套：存量源在 127.0.0.1，
挂到 HTTP 白名单名下运维反直觉），sqlite_data_dir 默认空=不限制仅告警，
避免打断可能有真实文件路径的存量部署。"
```


## 任务 2：URL 凭据脱敏（禁入日志与 steps_detail）

**文件：**
- 创建：`backend/app/utils/redact.py`
- 修改：`backend/app/services/step_runner.py:1386`（`entry["url"]`）与 `:1137-1142`（失败 warning）
- 创建：`backend/tests/test_redact.py`

- [ ] **步骤 1：确认现状**

```bash
cd backend
grep -n 'entry\["url"\]' app/services/step_runner.py     # 预期：1386 行原样写入
grep -n 'http_url' app/schemas/bank.py                   # 预期：只有长度限制，无净化
```

- [ ] **步骤 2：编写失败的测试**

创建 `backend/tests/test_redact.py`：

```python
"""URL 脱敏：凭据不得进日志与 steps_detail。"""
from app.utils.redact import redact_url


def test_strips_userinfo():
    assert redact_url("https://user:pass@host/x") == "https://host/x"


def test_redacts_sensitive_query():
    got = redact_url("https://host/x?api_key=AKIA123&page=2")
    assert "AKIA123" not in got
    assert "page=2" in got


def test_redacts_multiple_sensitive_keys():
    got = redact_url("https://h/x?token=t1&password=p1&secret=s1&access_token=a1")
    for leaked in ("t1", "p1", "s1", "a1"):
        assert leaked not in got


def test_clean_url_unchanged():
    assert redact_url("https://host/a/b?page=2#frag") == "https://host/a/b?page=2#frag"


def test_empty_and_garbage_safe():
    assert redact_url("") == ""
    assert redact_url(None) == ""
    assert redact_url("not a url") == "not a url"
```

- [ ] **步骤 3：运行测试验证失败**

运行：`cd backend && .venv/bin/pytest tests/test_redact.py -q`
预期：FAIL，`ModuleNotFoundError: No module named 'app.utils.redact'`

- [ ] **步骤 4：实现脱敏器**

创建 `backend/app/utils/redact.py`：

```python
"""URL 脱敏：剥 userinfo、遮敏感 query 值。

step_runner 把 http_url 原样写进 request_logs.steps_detail，失败 warning 里
也带完整 URL，而 http_url 允许 userinfo 与任意 query，于是
https://user:pass@host/ 与 ?api_key=... 会明文落库——与手册「口令/密钥永不入库」
的表述冲突。日志与明细共用这一个函数，避免两处口径漂移。
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

_SENSITIVE = {"api_key", "apikey", "key", "token", "access_token", "password",
              "passwd", "pwd", "secret", "signature", "auth"}


def redact_url(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw                      # 不是 URL，原样返回，不加工
        netloc = parts.netloc.rsplit("@", 1)[-1]      # 剥 userinfo
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if pairs:
            q = urlencode(
                [(k, "***" if k.lower() in _SENSITIVE else v) for k, v in pairs])
        else:
            q = parts.query
        return urlunsplit((parts.scheme, netloc, parts.path, q, parts.fragment))
    except ValueError:
        return raw
```

- [ ] **步骤 5：接入两处汇聚点**

`app/services/step_runner.py`：

```python
from app.utils.redact import redact_url
```

- `:1386` 改为：

```python
            entry["url"] = redact_url(getattr(op, "http_url", None))
```

- `:1137-1142` 的失败 warning 里，把插值 `url` 换成 `redact_url(url)`（变量名按该处实际写法调整，只替换**插值表达式**，不要改整条日志格式串）。

- [ ] **步骤 6：运行测试**

运行：`cd backend && .venv/bin/pytest tests/test_redact.py -q -p no:randomly`
预期：全部 PASS

- [ ] **步骤 7：加一条回归：凭据不进 steps_detail**

在 `backend/tests/test_post_steps.py` 末尾追加：

```python
async def test_http_step_url_credentials_not_persisted(client, session, ...):
    """http_url 里的 userinfo/query 凭据不得原样落进 steps_detail。"""
    # 造一个带 http_url="https://u:p@api.example.com/x?api_key=AKIA_LEAK" 的接口步骤，
    # 触发一次后查 request_logs.steps_detail，断言 "AKIA_LEAK" 与 "u:p@" 均不在其中。
    ...
```

> 夹具照抄同文件既有的"造项目 + 造接口 + 造步骤 + 发请求"用例（同文件 `test_steps_detail_recorded` 一类），断言部分必须是上面两处 `not in`。**不要**留 `...` 空实现，按既有夹具补全。

- [ ] **步骤 8：Commit**

```bash
git add backend/app/utils/redact.py backend/tests/test_redact.py \
        backend/app/services/step_runner.py backend/tests/test_post_steps.py
git commit -m "fix(security): URL 凭据脱敏，禁入日志与 steps_detail

http_url 允许 userinfo 与任意 query，step_runner 原样写进
request_logs.steps_detail，失败 warning 也带完整 URL，口令/密钥会明文落库。"
```

---

# 迭代 2：错误边界与迁移可逆

## 任务 3：步骤抛非 AppError 时兜底（消除 500 逃逸与日志丢失）

**文件：**
- 修改：`backend/app/routers/mock.py:586`（前置边界）、`:720`（后置边界）
- 修改：`backend/tests/test_post_steps.py`

- [ ] **步骤 1：确认现状**

```bash
cd backend
grep -n "except AppError as e:" app/routers/mock.py    # 预期：190 / 587 / 720
sed -n '586,596p' app/routers/mock.py
```

- [ ] **步骤 2：编写失败的测试**

在 `backend/tests/test_post_steps.py` 追加：

```python
async def test_non_apperror_in_step_returns_standard_body(client, session, monkeypatch):
    """步骤执行器抛非 AppError（驱动 bug/NoneType）时：标准错误体 + 写调用日志。"""
    from app.routers import mock as mock_mod

    async def boom(*a, **k):
        raise TypeError("模拟驱动内部 NoneType")

    monkeypatch.setattr(mock_mod, "_resolve_and_run_steps", boom)
    r = await client.get("/mock/demo/pre-boom")
    assert r.status_code == 500
    body = r.json()
    assert body["error"] == "pre_steps_failed"
    assert "Traceback" not in r.text and "NoneType" not in r.text   # 不外泄
    # 调用日志里必须留痕（原来这条路径直接逃逸，日志也没写）
    assert await _log_rows_for(client) >= 1
```

> `_log_rows_for` 用同文件既有的日志断言辅助函数；若没有，就直接查
> `mockplat_request_logs` 最近一行的 `response_body` 非空。**按同文件既有写法补全，不要新造辅助层。**

- [ ] **步骤 3：运行测试验证失败**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_post_steps.py -q -p no:randomly -k non_apperror`
预期：FAIL（500 变成 FastAPI 默认纯文本错误，或状态码不是 500 标准体）

- [ ] **步骤 4：补兜底分支**

`app/routers/mock.py` 前置边界（`:586` 之后）：

```python
        except AppError as e:
            # 生产排障主入口：对外 500 已脱敏，细节只在这里与调用日志
            logger.warning(
                "前置步骤执行失败：project=%s api=%s example=%s code=%s detail=%.500s",
                project.id, result.api.id, example.id, e.code, e.message,
            )
            pre_steps_error = e
        except Exception as e:  # noqa: BLE001 —— 兜底：非 AppError 不许逃逸成裸 500
            # 逃逸后果有二：响应变成 FastAPI 默认纯文本 500（体裁与其它失败不一致、
            # 无 vendor-neutral 文案），且 write_log 不执行 → steps_detail 随异常丢失，
            # 排障没有入口。这里转成标准 AppError 走同一条失败出口。
            logger.warning(
                "前置步骤执行异常：project=%s api=%s example=%s %s: %.500s",
                project.id, result.api.id, example.id, type(e).__name__, str(e),
            )
            pre_steps_error = AppError(
                ErrorCode.INTERNAL, f"前置步骤执行异常：{type(e).__name__}")
```

后置边界同理，变量名换 `post_steps_error`，日志前缀改「后置步骤执行异常」。

- [ ] **步骤 5：运行测试验证通过**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_post_steps.py -q -p no:randomly`
预期：全 PASS（原有 28 条 + 新增 1 条）

- [ ] **步骤 6：Commit**

```bash
git add backend/app/routers/mock.py backend/tests/test_post_steps.py
git commit -m "fix(mock): 步骤非 AppError 兜底，消除 500 逃逸与调用日志丢失

两处步骤边界只 except AppError，驱动层抛别的异常会一路逃到 FastAPI：
响应变成默认纯文本 500（体裁不一致、无脱敏文案），且 write_log 不执行，
steps_detail 随异常丢失，排障无入口。改为兜底转 AppError 走同一出口。"
```

## 任务 4：0037 downgrade 加破坏性门禁 + 补 downgrade 测试

**文件：**
- 修改：`backend/alembic/versions/0037_prestep_poststep.py:108-116`（`downgrade`）
- 修改：`backend/tests/test_migrations.py`

- [ ] **步骤 1：确认现状与门禁样板**

```bash
cd backend
grep -c "RuntimeError\|备份" alembic/versions/0037_prestep_poststep.py   # 预期：0
grep -n "RuntimeError" -B 4 -A 4 alembic/versions/0035_ai_config_flatten.py  # 门禁样板
```

- [ ] **步骤 2：编写失败的测试**

在 `backend/tests/test_migrations.py` 追加：

```python
def test_0037_downgrade_gate_blocks_when_steps_configured():
    """0037 downgrade 遇到已配置的接口级步骤/授权行时必须拦下并指向备份。"""
    # 临时库跑到 0037 → 造 api 级 pre_steps + 一条 user_grant
    # → command.downgrade(cfg, "0036") 预期 RuntimeError 且消息含「备份」
    # → 清掉造的数据后再 downgrade，预期成功且版本落到 0036
    ...
```

> 夹具照抄同文件既有的 `_recreate_mysql_db` + `command.upgrade(cfg, "0037")` 写法（`test_0037_new_columns_exist_mysql` 一类）。**不要**留 `...`。

- [ ] **步骤 3：运行测试验证失败**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_migrations.py -q -p no:randomly -k 0037_downgrade`
预期：FAIL（downgrade 未被拦，直接成功）

- [ ] **步骤 4：加门禁**

`0037_prestep_poststep.py` 的 `downgrade()` 开头插入：

```python
def downgrade() -> None:
    # 破坏性回退门禁：本次会 drop 7 列 + 1 张授权表，永久丢失
    #   1) 接口级 pre_steps/post_steps 配置（整个特性的产出，无处备份）
    #   2) request_logs.steps_detail 全部历史
    #   3) mockplat_datasource_user_grants 全部授权行（无人能重建）
    # 参照 0035 的同款约定：有数据就拦下并指引先备份。
    conn = op.get_bind()
    tbls = set(sa.inspect(conn).get_table_names())
    if "mockplat_datasource_user_grants" in tbls:
        n_grant = conn.execute(sa.text(
            "SELECT COUNT(*) FROM mockplat_datasource_user_grants")).scalar() or 0
    else:
        n_grant = 0
    n_steps = 0
    if "mockplat_apis" in tbls:
        for col in ("pre_steps", "post_steps"):
            if col in {c["name"] for c in sa.inspect(conn).get_columns("mockplat_apis")}:
                n_steps += conn.execute(sa.text(
                    f"SELECT COUNT(*) FROM mockplat_apis WHERE {col} IS NOT NULL")).scalar() or 0
    if n_grant or n_steps:
        raise RuntimeError(
            f"0037 downgrade 会永久丢失数据：接口级步骤配置 {n_steps} 行、"
            f"数据源个人授权 {n_grant} 行。请先备份并清理后再降级。"
        )
    ...  # 原 drop 序列不变
```

- [ ] **步骤 5：临时库三步试跑（约定 3）**

```bash
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE IF EXISTS m37t; CREATE DATABASE m37t CHARACTER SET utf8mb4; GRANT ALL ON m37t.* TO 'mockuser'@'%';"
cd backend
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/m37t .venv/bin/alembic upgrade head   # 预期 exit 0
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/m37t .venv/bin/alembic downgrade 0036  # 预期 exit 0（空库无数据，不拦）
docker exec mockapi-mysql mysql -uroot -proot -e "DROP DATABASE m37t;"
```

- [ ] **步骤 6：运行测试验证通过**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_migrations.py -q -p no:randomly`
预期：全 PASS（含新增 1 条）

- [ ] **步骤 7：Commit**

```bash
git add backend/alembic/versions/0037_prestep_poststep.py backend/tests/test_migrations.py
git commit -m "fix(migration): 0037 downgrade 加破坏性门禁并补 downgrade 测试

原 docstring 写「无损」，实际会永久丢失接口级步骤配置、steps_detail 历史与
全部数据源个人授权行，且全仓无 0037 downgrade 测试。参照 0035 的同款约定：
有数据就拦下并指引备份；同时把 docstring 的「无损」改成准确的丢失清单。"
```

---

# 迭代 3：功能承诺与实现对齐

## 任务 5：行数预览对 `:request.*` 绑定参数生效

**文件：**
- 修改：`backend/app/routers/bank.py:549`
- 修改：`backend/tests/test_bank.py`

- [ ] **步骤 1：确认现状**

```bash
cd backend
sed -n '540,556p' app/routers/bank.py
grep -n "async def run_db_query" -A 4 app/services/step_runner.py   # 第 5 个参数是 binds
```

已知症状：派生 SQL 里 `:request.query.x` 占位未被替换，报「查询执行失败（详情见服务端日志）」。手册要求「写入试运行先过红框 → 先调行数预览」，而**最该被拦的参数化写入恰好是预览唯一失效的形态**。

- [ ] **步骤 2：编写失败的测试**

在 `backend/tests/test_bank.py` 追加：

```python
async def test_write_count_preview_with_request_bind(client, session):
    """写入操作 + :request.* 绑定的行数预览必须成功，不得报查询执行失败。"""
    # 造项目/数据源/操作：is_write=True，preview_sql 或 derive_count_sql 的
    # WHERE 含 :request.query.name；发预览请求带 ?name=x
    r = await client.post("/api/v1/projects/1/bank/operations/1/count",
                          json={...}, headers=_bearer("root"))
    assert r.status_code == 200, r.text
```

> 请求路径与载荷照抄同文件既有的 count 预览用例（搜 `count` 找现有那条），只把操作换成带 `:request.*` 的那条。**不要**新造端点。

- [ ] **步骤 3：运行测试验证失败**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_bank.py -q -p no:randomly -k count_preview`
预期：FAIL（400/500，消息含「查询执行失败」）

- [ ] **步骤 4：传 binds**

`bank.py:549`：

```python
    result = await run_db_query(eff, count_sql, op.timeout_ms, 1, binds=preview_binds)
```

`preview_binds` 用该函数已有的 `binds` 入参（与步骤执行同款 `bind_sql_params` 产出的 `dict`）。若该函数当前没有 `binds` 形参，本步先加一个 `binds: dict | None = None` 形参并从调用处传入，**不要**在函数内部重新解析请求。

- [ ] **步骤 5：运行测试验证通过**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_bank.py -q -p no:randomly`
预期：全 PASS

- [ ] **步骤 6：Commit**

```bash
git add backend/app/routers/bank.py backend/tests/test_bank.py
git commit -m "fix(bank): 行数预览对 :request.* 绑定生效

count 预览调 run_db_query 时不传 binds，派生 SQL 里的占位符原样送进驱动，
凡是用 :request.* 绑定的操作预览必失败——而这正是写入操作最该被拦住的形态。"
```

## 任务 6：redis 预设探测语句按 db_type 分派

**文件：**
- 修改：`backend/app/services/step_runner.py:1181-1194`（`test_connection`）
- 修改：`backend/tests/test_redis_query.py`

- [ ] **步骤 1：确认现状**

```bash
cd backend
sed -n '1181,1195p' app/services/step_runner.py
grep -n "READONLY\|_ALLOWED" app/services/step_runner.py | head -5   # redis 只读白名单
```

已知症状：`test_preset` 对所有 db_type 都跑 `SELECT 1 AS ok`；redis 走 `run_redis_query` 的只读白名单，`SELECT` 必被拒 ⇒ redis 预设永远 `last_test_ok=False` ⇒ `grant_ds_users` 的 fail-closed 硬门（`if not p.last_test_ok: 400`）永远拦住个人授权，即 redis 预设无法授权。

- [ ] **步骤 2：编写失败的测试**

在 `backend/tests/test_redis_query.py` 追加：

```python
async def test_preset_probe_uses_redis_ping(client, session, ...):
    """redis 预设的联通测试必须用 redis 语法的探测命令，不得被只读白名单拒。"""
    r = await client.post("/api/v1/datasource-presets/{id}/test",
                          json={"password": "x"}, headers=_bearer("root"))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
```

> 夹具照抄同文件既有的 redis 用例（fakeredis / 假 redis 连接），**不要**新造 redis 依赖。

- [ ] **步骤 3：运行测试验证失败**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_redis_query.py -q -p no:randomly -k preset_probe`
预期：FAIL（`ok` 为 False，detail 含只读白名单拒绝）

- [ ] **步骤 4：按 db_type 分派探测语句**

`step_runner.py:1181` 的 `test_connection` 改为：

```python
_PROBE_SQL: dict[str, str] = {
    "mysql": "SELECT 1 AS ok",
    "postgres": "SELECT 1 AS ok",
    "sqlite": "SELECT 1 AS ok",
    # redis 走 run_redis_query 的只读白名单，SQL 语法必被拒；用 PING
    "redis": "PING",
}


async def test_connection(datasource, timeout_ms: int = 5000) -> dict[str, Any]:
    probe_sql = _PROBE_SQL.get(normalize_db_type(datasource.db_type), "SELECT 1 AS ok")
    if normalize_db_type(datasource.db_type) == "redis":
        result = await run_redis_query(datasource, probe_sql,
                                       timeout_ms=timeout_ms, max_rows=1)
        return {"ok": True, "detail": result}
    try:
        result = await run_db_query(datasource, probe_sql,
                                    timeout_ms=timeout_ms, max_rows=1)
        return {"ok": True, "detail": result}
    except AppError as e:
        return {"ok": False, "detail": e.message}
```

（`run_redis_query` 的形参名以文件内既有定义为准，先 `grep -n "async def run_redis_query" -A 4` 核对再改。）

- [ ] **步骤 5：运行测试验证通过**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_redis_query.py tests/test_datasource_types.py -q -p no:randomly`
预期：全 PASS

- [ ] **步骤 6：Commit**

```bash
git add backend/app/services/step_runner.py backend/tests/test_redis_query.py
git commit -m "fix(datasource): 预设联通测试按 db_type 分派探测语句

test_preset 对所有类型都跑 SELECT 1 AS ok，redis 走只读白名单必被拒，
导致 redis 预设永远 last_test_ok=False，fail-closed 硬门把它彻底挡在个人授权之外。"
```

## 任务 7：⚠️ `steps_detail` 读路径 —— **需产品决策后再动手**

**背景（已核实）：** 写入侧齐全（`mock.py` 组装 → `log_writer.py` → `models/request_log.py:76`），但 `app/schemas/log.py` 的 `LogBrief`/`LogDetail` **都没有该字段**，`frontend/src/` 零消费。而 `docs/user-manual.md` 两处承诺用户能看到（「调用日志的步骤明细里记着每步实际生效的超时毫秒数」「变量值只记掩码」）。

**两个选项，请先选一个再执行：**

| 选项 | 做法 | 代价 | 适用 |
|---|---|---|---|
| **A（推荐）** | 补读路径：`LogDetail.steps_detail` + `LogDetailDrawer.vue` 渲染（复用 `BodyPreviewBox`，与预览区统一形态一致） | 约 1 天，含前端 | 数据已经在写了，用户确实需要这个排障入口 |
| **B** | 改手册：删掉两处承诺，注明明细暂不展示 | 约 10 分钟 | 想先止血，排到后续迭代 |

**选 A 时，本任务的具体步骤：**

- [ ] **步骤 1：加 schema 字段**

`backend/app/schemas/log.py` 的 `LogDetail` 加：

```python
    steps_detail: list[dict[str, Any]] | None = None
```

- [ ] **步骤 2：确认读路径已填值**

```bash
cd backend
grep -n "steps_detail" app/routers/logs.py app/services/log_writer.py app/models/request_log.py
```

若 `logs.py` 的查询没带上该列，补 `select(...)`；若 `log_writer` 写入的是 JSON 字符串，读取侧做 `json.loads` 并对非 list 降级为 `None`（脏数据不许把接口打挂）。

- [ ] **步骤 3：编写失败的测试**

在 `backend/tests/test_logs.py` 追加：

```python
async def test_log_detail_exposes_steps_detail(client, session, ...):
    """调用日志详情必须返回 steps_detail（用户手册承诺了这两处能力）。"""
    ...
    assert "steps_detail" in r.json()
```

- [ ] **步骤 4：后端测试通过后**，在 `frontend/src/components/workbench/LogDetailDrawer.vue` 用 `BodyPreviewBox` 渲染 `steps_detail`（`format="auto"`），并加 `data-testid="log-steps-detail"` 便于巡检。
- [ ] **步骤 5：前端门槛**：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 必须干净。
- [ ] **步骤 6：浏览器巡检**：日志详情抽屉里能看到步骤明细盒，且变量值是掩码（不含明文）。
- [ ] **步骤 7：Commit**

```bash
git add backend/app/schemas/log.py backend/app/routers/logs.py backend/tests/test_logs.py \
        frontend/src/components/workbench/LogDetailDrawer.vue
git commit -m "feat(logs): 补 steps_detail 读路径，兑现手册两处承诺"
```

**选 B 时：** 只改 `docs/user-manual.md` 那两行，注明「步骤明细暂未在界面展示，明细已记录在调用日志表中」，并在本计划里把本任务标为 deferred。

---

# 迭代 4：测试债与限制文档化

## 任务 8：`matchOps.ts` 补纯函数边界测试

**文件：**
- 创建：`/tmp/match_ops_test.mts`（**临时脚本，按仓库既有约定放 /tmp，不进仓库**）
- 修改（仅当测试暴露真 bug 时）：`frontend/src/utils/matchOps.ts`

> 仓库**没有前端测试运行器**（无 vitest/jest）。既有约定见 `docs/superpowers/plans/2026-09-27-preview-unify.md`「纯函数测试怎么跑」：用 `node --experimental-strip-types` 跑 `/tmp` 脚本。**不要**为这一个文件引入 vitest。

- [ ] **步骤 1：确认 7 个 export（1 个 interface + 6 个函数）与可导入性**

```bash
cd frontend
grep -n "^export" src/utils/matchOps.ts
MATCHOPS_SRC="$PWD/src/utils/matchOps.ts" node --experimental-strip-types -e "1" 2>/dev/null; echo ok
```

- [ ] **步骤 2：写测试脚本**

创建 `/tmp/match_ops_test.mts`：

```typescript
import {
  MATCH_OPERATOR_OPTIONS, resolveOperatorOptions, matchValuePlaceholder,
  showsCaseToggle, showsRegexTest, showsValueInput,
} from process.env.MATCHOPS_SRC!;

let fail = 0;
const eq = (name: string, got: unknown, want: unknown) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) { fail++; console.log(`  FAIL ${name}: got ${JSON.stringify(got)} want ${JSON.stringify(want)}`); }
  else console.log(`  ok   ${name}`);
};

// 算子集合：7 项、value 唯一、label 非空
eq('算子数量=7', MATCH_OPERATOR_OPTIONS.length, 7);
eq('value 唯一', new Set(MATCH_OPERATOR_OPTIONS.map(o => o.value)).size, 7);
eq('label 非空', MATCH_OPERATOR_OPTIONS.every(o => o.label.trim().length > 0), true);

// 未知算子：补原值，不抛
const unknown = [...MATCH_OPERATOR_OPTIONS, { label: 'X', value: 'zzz' }];
eq('未知算子补原值', resolveOperatorOptions('zzz', unknown).map(o => o.value).includes('zzz'), true);
eq('空算子回退全集', resolveOperatorOptions('', unknown).length, unknown.length);

// 三组判定与算子集合一致（交叉校验，防止改集合时漏改判定）
for (const o of MATCH_OPERATOR_OPTIONS) {
  eq(`${o.value} 有值输入`, typeof showsValueInput(o.value), 'boolean');
  eq(`${o.value} 占位符非空`, typeof matchValuePlaceholder(o.value), 'string');
}
// absent/exists 不需要值输入；其余需要
eq('absent 无值输入', showsValueInput('absent'), false);
eq('exists 无值输入', showsValueInput('exists'), false);
eq('equalTo 有值输入', showsValueInput('equalTo'), true);
// 正则才有「测」；Aa 只对字面比较算子显示
eq('matches 可测', showsRegexTest('matches'), true);
eq('equalTo 不可测', showsRegexTest('equalTo'), false);

console.log(fail === 0 ? '\n全部通过' : `\n${fail} 条失败`);
process.exit(fail === 0 ? 0 : 1);
```

- [ ] **步骤 3：运行**

运行：`cd frontend && MATCHOPS_SRC="$PWD/src/utils/matchOps.ts" node --experimental-strip-types /tmp/match_ops_test.mts`
预期：全部 ok，`全部通过`，exit 0

- [ ] **步骤 4：若失败**，按断言逐条修 `matchOps.ts`（每条失败都是真不一致，**不要**改测试去迁就实现）。修完重跑至 exit 0。
- [ ] **步骤 5：把测试脚本与结果记进 `frontend/src/utils/matchOps.ts` 文件头注释**（约定要求：纯函数"可直接用 node 跑真测试"，须留可复现的跑法与断言清单）。脚本本身仍不入仓。
- [ ] **步骤 6：Commit**（仅当改了 `matchOps.ts`）

```bash
git add frontend/src/utils/matchOps.ts
git commit -m "test(utils): matchOps 补纯函数边界测试并修暴露的不一致"
```

## 任务 9：sqlite 步骤超时的诚实文案 + 手册限制说明

**文件：**
- 修改：`backend/app/services/step_runner.py:770`、`:947` 附近的超时错误分支
- 修改：`docs/user-manual.md`

**背景（已实测）：** `aiosqlite.connect(db_path, timeout=timeout_s)` 的 `timeout` 是 sqlite 的 busy timeout，**不是语句超时**。外层 `asyncio.wait_for` 只取消 await，不中断工作线程，`__aexit__` 的 `close()` 会等在飞语句跑完。实测 40M 行递归 CTE：配 0.1s 实际占住 4.37s，配 1s 仍是 4.38s —— **配置放大完全无效**，而错误文案却宣称「查询超时（0.1s）」。mysql/postgres/redis 逐 await `wait_for` + `socket_timeout`，超时是真的。

- [ ] **步骤 1：确认现状**

```bash
cd backend
sed -n '765,775p' app/services/step_runner.py
grep -n "查询超时" app/services/step_runner.py | head -4
```

- [ ] **步骤 2：编写失败的测试**

在 `backend/tests/test_step_timeout.py` 追加：

```python
async def test_sqlite_timeout_message_states_not_enforced():
    """sqlite 步骤超时无法中断执行，文案必须如实说明，不得宣称已按配置超时。"""
    ...
    assert "sqlite" in err.message.lower()
    assert "不生效" in err.message or "未强制" in err.message
```

- [ ] **步骤 3：改文案**

sqlite 分支的超时错误改为如实描述：

```python
            raise AppError(
                ErrorCode.UPSTREAM,
                f"sqlite 查询超过 {timeout_ms}ms 仍未返回（sqlite 驱动无法中断执行，"
                f"该限制当前不生效，实际耗时可能更长）；请改用 mysql/postgres 或调小查询量",
            )
```

- [ ] **步骤 4：手册补限制说明**

在 `docs/user-manual.md` 前后置步骤章节补一条：

```markdown
> **sqlite 数据源不强制单步超时**：sqlite 驱动的语句超时只表现为 busy 等待，
> 无法中断正在执行的语句，步骤超时对 sqlite **不生效**（配置值仅作提示）。
> 需要硬超时请用 mysql / postgres / redis 数据源。
```

- [ ] **步骤 5：运行测试**

运行：`cd backend && MOCKAPI_DB_URL=...mockapi_test .venv/bin/pytest tests/test_step_timeout.py -q -p no:randomly`
预期：全 PASS

- [ ] **步骤 6：Commit**

```bash
git add backend/app/services/step_runner.py backend/tests/test_step_timeout.py docs/user-manual.md
git commit -m "fix(step): sqlite 超时文案改为如实描述并在手册标注限制

aiosqlite 的 timeout 是 busy 等待不是语句超时，wait_for 只取消 await 不中断
工作线程；实测配 0.1s 实际跑 4.37s、配 1s 跑 4.38s，配置完全无效，而文案却
宣称「查询超时（0.1s）」。改为如实说明，并要求需要硬超时者改用 mysql/postgres。"
```

---

## 自检

**1. 覆盖度** — 9 项遗留缺陷逐条对号：

| 审计编号 | 缺陷 | 落在哪 |
|---|---|---|
| I8 | DB/redis 无 SSRF 守门、sqlite 任意文件路径 | 任务 1 |
| I7 | URL 凭据明文落库 | 任务 2 |
| I2 | 非 AppError → 500 逃逸 + 日志丢失 | 任务 3 |
| I9 | 0037 downgrade 无门禁、无测试 | 任务 4 |
| I3 | 行数预览对 `:request.*` 必失败 | 任务 5 |
| I6 | redis 预设拿不到 `last_test_ok` | 任务 6 |
| I1 | `steps_detail` 只写不读、手册承诺两处 | 任务 7（**需产品决策**） |
| I4 | sqlite 步骤超时不生效 | 任务 9 |
| 前端 I4 | `matchOps.ts` 零测试 | 任务 8 |

**2. 占位符扫描** — 任务 7 的选项 A、任务 3/4/5/6/8/9 的测试夹具均写明「照抄同文件既有夹具」并给了断言本体；无 "TODO/待定/类似任务 N"。任务 7 选项 A 的步骤 1-2 有完整代码，步骤 3-7 指明复用对象。

**3. 类型一致性** — 全程统一用 `AppError(ErrorCode.INTERNAL, msg)`（与 `app/errors.py:54` 一致）、`OutboundBlocked`（任务 1 新定义，任务 1 后续步骤统一引用）、`redact_url`（任务 2 新定义）、`_PROBE_SQL`（任务 6 新定义）。`normalize_db_type` 与 `run_redis_query` 的实际签名以文件内定义为准，已在对应步骤注明先 grep 核对。

**4. 决策已确认（2026-09-27，用户已拍板）**
- 任务 1：采用**独立开关** `db_allow_private` + 独立名单 `db_allowlist`，**不复用** HTTP 那套
  （理由与落地注意事项见任务 1 开头的设计决策块）
- 任务 7：走**选项 A**（补 `steps_detail` 读路径 + 前端渲染），不选 B
- 任务 9：走**选项 A**（只改诚实文案 + 手册注明限制），不换驱动
- 范围：**4 轮全做**；执行方式：子代理逐任务实现 + 两阶段审查
