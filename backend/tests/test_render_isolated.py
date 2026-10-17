"""进程隔离渲染的守卫（2026-10-17 第 14 轮审计的架构结论）。

⚠️ 为什么必须用**进程**：静态闸（AST 估算结果规模）连续三轮每轮都被审计抓出 2–5 条 P0，
而且有**关不掉的残留**（`"x" * request.json.n` 这类变量参数）。唯一能中断"GIL 内 C 调用"
的是 `kill` 一个进程。这组守卫钉三件事：

1. 正常渲染照常；
2. 闸拦不住的炸弹**到点被 kill**（不是无限排队）；
3. 被 kill 之后 worker 自动重建、还能继续干活。
"""

from __future__ import annotations

import json
import time

import pytest

from app.services import render_isolated as ri
from app.template.errors import TemplateRenderError


def _ctx(**body) -> dict:
    return {
        "method": "GET", "path": "/x", "headers": {}, "query": {},
        "body": json.dumps(body or {"n": 5}), "path_params": {},
        "client_ip": "1.2.3.4", "vars": {}, "faker_locale": None,
    }


def test_normal_render_works() -> None:
    out = ri.render_isolated(
        {"template": '{"a": "${request.json.n}"}', "is_json_mode": True, "ctx": _ctx()}
    )
    assert json.loads(out) == {"a": 5}


def test_render_error_comes_back_structured() -> None:
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated(
            {"template": '{"a": "${nope_var}"}', "is_json_mode": True, "ctx": _ctx()}
        )
    assert ei.value.code == "undefined_variable"


def test_ungated_bomb_is_killed_and_worker_recovers(monkeypatch) -> None:
    """**闸拦不住**的那一类必须被硬 kill，而且 kill 之后还能继续渲染。

    ⚠️ 把超时**只在这一个用例里**压到 1 s（monkeypatch 模块常量），这样既走真实的
    kill 路径、又不用等满 10 s。
    """
    monkeypatch.setattr(ri, "RENDER_HARD_TIMEOUT_S", 1.0)
    # `request.json.a ** request.json.b`：闸的 `_pow_reason` 对"变量底数 × 变量指数"
    # 判不出来（`_fold` 两边都是 None）→ 只能靠进程级硬界兜。
    bomb_ctx = _ctx(a=10**400, b=10**6)
    t0 = time.perf_counter()
    with pytest.raises(TemplateRenderError) as ei:
        ri.render_isolated(
            {
                "template": '{"a": "${request.json.a ** request.json.b}"}',
                "is_json_mode": True,
                "ctx": bomb_ctx,
            }
        )
    assert ei.value.code == "render_timeout"
    assert time.perf_counter() - t0 < 8.0
    # worker 已重建 → 还能继续干活
    out = ri.render_isolated(
        {"template": '{"a": "${1+1}"}', "is_json_mode": True, "ctx": _ctx()}
    )
    assert json.loads(out) == {"a": 2}


def test_shutdown_is_idempotent() -> None:
    ri.shutdown()
    ri.shutdown()
