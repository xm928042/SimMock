"""模型选择单测（不连库：用假行对象）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.providers import build_override


class _Row:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_build_override_shape(monkeypatch):
    import benchmark.providers as P
    monkeypatch.setattr(P, "decrypt_secret", lambda s: "PLAINKEY")
    row = _Row(id=5, name="Step-5-Preview", base_url="http://127.0.0.1:7863/v1",
               api_key_enc="ENC", model="cn:step-5-preview", api_format="openai_chat",
               timeout_s=180, proxy_url=None, temperature=None, max_tokens=None)
    ov = build_override(row)
    assert ov["api_key"] == "PLAINKEY"
    assert ov["base_url"] == "http://127.0.0.1:7863/v1"
    assert ov["model"] == "cn:step-5-preview"
    assert ov["api_format"] == "openai_chat"
    assert ov["timeout_s"] == 180


def test_build_override_requires_key(monkeypatch):
    import benchmark.providers as P
    monkeypatch.setattr(P, "decrypt_secret", lambda s: "")
    row = _Row(id=5, name="x", base_url="http://h/v1", api_key_enc=None,
               model="m", api_format="openai_chat", timeout_s=60,
               proxy_url=None, temperature=None, max_tokens=None)
    with pytest.raises(ValueError):
        build_override(row)


def test_build_override_requires_model(monkeypatch):
    import benchmark.providers as P
    monkeypatch.setattr(P, "decrypt_secret", lambda s: "K")
    row = _Row(id=5, name="x", base_url="http://h/v1", api_key_enc="ENC",
               model="", api_format="openai_chat", timeout_s=60,
               proxy_url=None, temperature=None, max_tokens=None)
    with pytest.raises(ValueError):
        build_override(row)


def test_safe_name_strips_path_unsafe_chars():
    from benchmark.providers import safe_name
    row = _Row(id=4, name="MiniMax-M3")
    assert safe_name(row) == "4-MiniMax-M3"
    weird = _Row(id=7, name="a/b c:d")
    assert "/" not in safe_name(weird) and " " not in safe_name(weird)


def test_route_variants_swaps_prefix():
    """双路由：cn:X ↔ global:X（实测前缀互换可切链路）。"""
    from benchmark.providers import override_for_model, route_variants
    assert route_variants("cn:glm-5.3") == ["cn:glm-5.3", "global:glm-5.3"]
    assert route_variants("global:gpt-5.5") == ["global:gpt-5.5", "cn:gpt-5.5"]
    assert route_variants("plain-model") == ["plain-model"]
    ov = override_for_model({"api_key": "k", "base_url": "u", "model": "cn:x"}, "global:x")
    assert ov["model"] == "global:x" and ov["api_key"] == "k" and ov["base_url"] == "u"


def test_runner_wires_the_fallback_into_the_per_case_path():
    """`_run_provider` 必须把 fallback 交给 `run_case_with_failover`。

    ⚠️ 这里**故意只断接线**，不断行为——原先本测试断言源码里出现
    "route_variants"/"fallback" 字样，实测它在 SQL 面完全没接 failover 时
    照样通过（形状守卫跟着实现烂掉）。**行为**由 `test_failover.py` 用注入
    假 runner 的方式断言，这里只保证闭包没把 fallback 弄丢。
    """
    import inspect

    from benchmark import runner
    src = inspect.getsource(runner._run_provider)
    assert "run_case_with_failover(" in src, "每用例路径必须走统一的切换包装"
    assert "fallback" in src, "备用链路必须真的传进去"
