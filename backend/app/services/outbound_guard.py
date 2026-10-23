"""出站守门：DB / redis 连接与 sqlite 文件路径的私网与越界拦截。

存在的理由：0037 把接口级前后置步骤挂上了公开 mock 端点——匿名请求会触发
项目成员配置的数据源连接，而此前 DB/redis 路径完全没有私网判定
（_is_private 只在 http_fns 的 HTTP 分支生效），与 HTTP 步骤形成"两套门"：
同一个成员既能通过 HTTP 回调把内网端口扫一遍，也能通过 DB 步骤直接连。

判定口径复用 http_fns 的同一份网段表与白名单判定（_PRIVATE_NETS /
_is_allowlisted / _resolve_ip），**不另写一份**：两份网段表迟早漂移，
漂移方向通常是"新增的段忘了加到新那份"。

开关与名单独立（db_allow_private / db_allowlist），不与 HTTP 回调混用：
语义上 HTTP 回调与数据库是两回事，且存量自托管部署的数据库地址在环回上，
挂到"HTTP 回调白名单"名下运维反直觉、排查时也容易被误读成配置错误。

sqlite 路径用独立的 sqlite_data_dir 收敛，默认留空=不限制（仅告警）：
sqlite 数据源的 database_name 就是一个本地文件路径，匿名流量可借此读
/etc/passwd 之类，但存量部署里可能真的配了任意路径，贸然默认收紧会直接打断
调用；由管理员主动填写目录才生效，是把"收紧"这一步交回给知情的人。
"""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path

from app.template.functions.http_fns import (
    _ip_is_private,
    _is_allowlisted,
    _parse_allowlist_tolerant,
    _read_setting_sync,
    _resolve_ips,
)

log = logging.getLogger(__name__)


class OutboundBlocked(Exception):
    """命中私网/名单外/路径越界。调用方转成 AppError(BAD_REQUEST)。"""


def _is_private_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """是否私网/环回/链路本地/保留段。

    两个条件取并集：
    - `_PRIVATE_NETS` 命中：与 http_fns._is_private 逐段同源，保证两套门口径一致
      （该表额外封了 0.0.0.0/8、100.64.0.0/10、文档段等 Python 属性未全覆盖的段）
    - ipaddress 属性命中：兜住 _PRIVATE_NETS 尚未枚举的段（含未来新增保留段）
    """
    # 直接复用 http_fns 的完整判定：它会先还原 IPv4-mapped/NAT64/6to4/
    # Teredo 里内嵌的 IPv4，避免同一个地址在 HTTP 门被拦、DB 门被放。
    return _ip_is_private(ip)


def assert_host_allowed(
    host: str, port: int, *, allow_private: bool, allowlist: list[str],
) -> str | None:
    """私网默认拒绝；allow_private 只是放它"进入名单判定"，不命中名单仍拒。

    port 只为与调用方签名对齐/日志可读，判定不参与（与 HTTP 白名单同口径：
    同一主机的不同端口不该需要分别放行，那只会把名单变成端口清单）。

    两个分支都先解析再判定，且**没有**"host 原串在名单里就直接放行"的捷径：
    捷径会让"解析不出但字面在名单里"的主机零判定通过（如 .invalid 域名），
    与 http_fns._safe_url 的口径相反——那边 _is_private 解析失败即视为不安全，
    _is_allowlisted 解析失败即 return False，两处都不放。域名条目要生效，
    必须先解析得出 IP，与 http_allowlist 完全一致。
    """
    ips = _resolve_ips((host or "").strip())
    if not ips:
        raise OutboundBlocked(f"数据源地址无法解析：{host}")
    private_ips = [ip for ip in ips if _is_private_ip(ip)]
    if not allow_private and private_ips:
        raise OutboundBlocked(f"数据源地址命中私网/保留网段：{host}")
    # 每一条私网记录都必须被名单命中：只按 host 判定时，攻击者可用
    # "公网 A + 私网 AAAA"让 host 解析到公网条目而放行私网记录。
    if allow_private and private_ips:
        all_private = len(private_ips) == len(ips)
        # localhost 常同时解析出 ::1 + 127.0.0.1，而存量白名单往往只写
        # 127.0.0.1；全私网主机允许用 host 条目整体命中，避免升级后直接
        # 400。公+私混合仍逐条校验，堵住"公网条目放行私网记录"。
        if not (all_private and _is_allowlisted(host, allowlist)) and not all(
            _is_allowlisted(str(ip), allowlist) for ip in private_ips
        ):
            raise OutboundBlocked(f"数据源地址命中私网且不在数据源白名单：{host}")
    # 两个分支都钉 IP：allow_private=True 时优先钉名单命中的那条记录
    # （localhost 常是 ::1 + 127.0.0.1，名单只写 127.0.0.1 时驱动若拿 ::1
    # 会连不上），没有命中再回退首个记录。私网域名同样不能在校验后重绑定到
    # 未放行的内网/metadata（R4 P2-9）。
    if allow_private:
        for ip in ips:
            if _is_allowlisted(str(ip), allowlist):
                return str(ip)
    return str(ips[0])


def assert_sqlite_path_allowed(database_name: str, *, data_dir: str) -> None:
    """data_dir 为空 = 不限制（仅告警），非空则必须落在其内。

    收尾仍用 `startswith(root + os.sep)` 而不是 Path.is_relative_to：后者在
    3.8-3.11 上对 `..` 的处理依赖是否已 resolve，这里两侧都 resolve 过，
    前缀比较跨版本行为一致，且天然挡住 `/data_evil` 冒充 `/data` 的兄弟目录。

    resolve 的异常一并兜住：Path 对内嵌 NUL 抛 ValueError、对软链环抛
    OSError/RuntimeError。这些都源自成员可填的 database_name，放出去就是
    一个匿名请求可触发的 500，必须转成可读的 400 而不是让异常逃出去。
    """
    if not database_name or database_name == ":memory:":
        return
    if not data_dir:
        log.warning(
            "sqlite 数据源未配置 sqlite_data_dir，路径不做限制：%s", database_name
        )
        return
    try:
        root = Path(data_dir).resolve()
        target = Path(database_name).resolve()
    except (OSError, ValueError, RuntimeError) as e:
        raise OutboundBlocked(f"sqlite 路径不可解析：{e}") from e
    if not str(target).startswith(str(root) + os.sep):
        raise OutboundBlocked(f"sqlite 文件路径越出数据目录：{database_name}")


# --------------------------------------------------------------------------
# 策略读取（同步短会话，供 step_runner 在事件循环外调用）
#
# 读法照抄 http_fns.is_http_private_allowed：库里已保存优先、未保存沿用环境变量、
# 任何异常兜底到安全值。兜底方向是"不误伤存量"，两个方向各带理由，不是同一个"更严"：
# - 私网开关读不到 → 按**关闭**（拒绝内网）：方向朝严，宁可先拦住自托管部署的内网库，
#   也不能让一次 DB 抖动把守门敞开。
# - sqlite_data_dir 读不到 → 按**不限制**（仅告警）：方向朝松，但这是有意的——
#   目录一收紧就是硬边界，DB 抖一下就让所有内存库 sqlite 步骤一起报错，是拿可用性
#   换一个还没发生的风险；"不限制 + 告警"至少还留着可观测性。
# 两条都是"该挡的挡住"，不能笼统叫"更严"——sqlite 那条明明是往松了写。
# --------------------------------------------------------------------------
def _read_str(key: str, env_attr: str) -> str:
    """库里已保存优先，未保存沿用同名环境变量兜底；空值统一收敛成 ""。"""
    from app.config import get_settings

    stored = _read_setting_sync(key)
    if stored is None:
        return str(getattr(get_settings(), env_attr, "") or "")
    return str(stored)


def _read_bool(key: str, env_attr: str) -> bool:
    """bool 型策略读取。走 _read_str 统一成"库值或环境变量的字符串"再 parse_bool。

    不写成 `bool(get_settings().env_attr)`：那样库里存 "0"/"off" 这类假值时，
    一旦哪天 env_attr 变成 str 类型，bool("0") 恒为 True 就成了 fail-open。
    统一交给 parse_bool，两种落库/落环境变量的写法都只认 true/false/1/0/on/off。

    `or None` 是必需的：出厂默认（库里无行 + env 未配）下 _read_str 返回 "",
    而 parse_bool("") 会走"既非真值也非假值"抛 ValueError——被上层的宽 except
    吞掉后返回值仍是对的（False），但正常配置被塞进异常兜底分支，每跑一次
    数据源步骤就刷一条"读取 db_allow_private 失败"+栈，把值班同学引向不存在的
    数据库故障。parse_bool(None) 直接返回默认值，才是"未配置"该走的路。
    """
    from app.services.system_settings import parse_bool

    return parse_bool(_read_str(key, env_attr) or None, False)


def is_db_private_allowed() -> bool:
    """数据源私网总开关（同步短会话版）。

    库里已保存优先，未保存沿用环境变量 MOCKAPI_DB_ALLOW_PRIVATE；
    任何异常 fail-closed（False，保持出站防护）。
    """
    try:
        return _read_bool("db_allow_private", "db_allow_private")
    except Exception:
        log.warning("读取 db_allow_private 失败，fail-closed", exc_info=True)
        return False


def get_db_allowlist() -> list[str]:
    """数据源白名单（同步短会话版）。

    非法条目 warning 后跳过（不整单拒绝，判定时刻不该因一条笔误让整库不可连）；
    任何异常 fail-closed（[] = 一个不放）。
    """
    try:
        return _parse_allowlist_tolerant(_read_str("db_allowlist", "db_allowlist"))
    except Exception:
        log.warning("读取 db_allowlist 失败，fail-closed", exc_info=True)
        return []


def get_sqlite_data_dir() -> str:
    """sqlite 数据目录（同步短会话版）。读不到返回空串=不限制（仅告警）。"""
    try:
        return _read_str("sqlite_data_dir", "sqlite_data_dir")
    except Exception:
        log.warning("读取 sqlite_data_dir 失败，退化为不限制", exc_info=True)
        return ""
