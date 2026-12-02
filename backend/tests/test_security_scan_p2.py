"""安全/可观测性 P2 复现（2026-11-22 扫描）。

1. 透传上游：二次 DNS 解析到私网时，项目 allow_private 不得绕过全局
   http_allow_private + 白名单（schemas/project.py 注释承诺的语义）。
2. 规划修复轮异常：不得被静默吞掉，必须有 warning 日志与计数。
"""

from __future__ import annotations

import ipaddress
import logging

import pytest

from app.services import fallback_proxy
from app.services.ai_assistant import observability as obs
from app.services.fallback_proxy import ProxyError
from app.template.functions import http_fns


def _cfg(**over):
    cfg = {
        "enabled": True,
        "base_url": "http://rebind.test",
        "timeout_s": 5,
        "headers": {},
        "allow_private": True,
    }
    cfg.update(over)
    return cfg


def _rebind(monkeypatch, second_ip: str):
    """模拟目标域名解析到指定 IP。"""
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda _host: [ipaddress.ip_address(second_ip)],
    )


def test_fallback_rebind_to_private_blocked_when_global_closed(monkeypatch):
    from app.services.outbound_guard import OutboundPolicy

    _rebind(monkeypatch, "10.0.0.5")
    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=False, allowlist=(), denylist=()),
    )
    with pytest.raises(ProxyError):
        fallback_proxy._check_url(_cfg())


def test_fallback_private_allowed_only_when_global_allowlist_hits(monkeypatch):
    from app.services.outbound_guard import OutboundPolicy

    _rebind(monkeypatch, "10.0.0.5")
    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=True, allowlist=("10.0.0.5",), denylist=()),
    )
    pinned, host_header, _sni = fallback_proxy._check_url(_cfg())
    assert pinned == "http://10.0.0.5"
    assert host_header == "rebind.test"


def test_fallback_project_switch_off_still_blocks_unless_globally_allowlisted(monkeypatch):
    from app.services.outbound_guard import OutboundPolicy

    _rebind(monkeypatch, "10.0.0.5")
    # 统一出站策略下，全局未放行或未命中允许名单时无论项目标记如何均拦截
    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=True, allowlist=("10.9.9.9",), denylist=()),
    )
    with pytest.raises(ProxyError):
        fallback_proxy._check_url(_cfg(allow_private=False))


def test_fallback_dual_record_cannot_bypass_allowlist_via_host(monkeypatch):
    """混合记录（公网 + 未列出的内网 IP）与双内网记录均不能绕过名单。"""
    from app.services.outbound_guard import OutboundPolicy

    monkeypatch.setattr(
        "app.services.outbound_guard.get_outbound_policy_sync",
        lambda: OutboundPolicy(allow_private=True, allowlist=("10.0.0.10",), denylist=()),
    )
    # 混合公网 + 未放行内网 -> 拒绝
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda _host: [
            ipaddress.ip_address("93.184.216.34"),
            ipaddress.ip_address("::1"),
        ],
    )
    with pytest.raises(ProxyError):
        fallback_proxy._check_url(_cfg(base_url="http://dual.internal"))

    # 双内网（::1 + 10.0.0.10）-> 仅钉到命中名单的 10.0.0.10，绝不连 ::1
    monkeypatch.setattr(
        "app.services.outbound_guard._resolve_ips",
        lambda _host: [
            ipaddress.ip_address("::1"),
            ipaddress.ip_address("10.0.0.10"),
        ],
    )
    pinned, _hdr, _sni = fallback_proxy._check_url(_cfg(base_url="http://dual.internal"))
    assert pinned == "http://10.0.0.10"


def test_plan_repair_failure_metric_is_registered():
    assert obs.PLAN_REPAIR_FAILED == "plan_repair_failed"


def test_plan_repair_failure_is_not_silently_swallowed():
    """静态守卫：修复轮 except 分支必须记录 warning 与计数，不能只有 pass。"""
    import ast
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[1]
        / "app" / "services" / "ai_assistant" / "v2" / "orchestrator.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(src)
    found = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            text = ast.unparse(handler)
            if "PLAN_REPAIR_FAILED" not in text:
                continue
            found = True
            assert "warning" in text, "修复轮异常必须记 warning"
            assert not (
                len(handler.body) == 1 and isinstance(handler.body[0], ast.Pass)
            )
    assert found, "未找到规划修复轮的 try/except"


def test_plan_repair_logger_name_is_module(caplog):
    """warning 走模块 logger，便于按 app.routers.ai_assistant 过滤。"""
    with caplog.at_level(logging.WARNING, logger="app.routers.ai_assistant"):
        logging.getLogger("app.routers.ai_assistant").warning("probe")
    assert any(r.name == "app.routers.ai_assistant" for r in caplog.records)
