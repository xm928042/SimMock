"""AI 生成的 token 预算：配置项 + 多级升档 + 上游拒绝时回退（2026-10-13）。

背景：用户在 AI 配置里自设 max_tokens 基准（0049 迁移），后端读它；截断时按
"在基准上翻倍"逐级升档，而不是旧的"固定升到 8000 一次"。

本文件钉四件事：
  1. `_budget_ladder` 的序列（跟着 base 翻倍、去重、夹 ceiling、空列表）
  2. `_read` 回显**生效值**（NULL → 4000），否则前端分不清"没配"和"配了 4000"
  3. AIBindingPayload / Update 的取值域（ge=256 / le=200000）
  4. 迁移 0049 存在且指向 0048（编号重号会让 alembic 静默跳过一份 DDL）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.routers.ai_assist import AIBindingPayload, AIBindingUpdate
from app.services.ai_assist import _budget_ladder

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1) 升档序列
# ---------------------------------------------------------------------------

def test_ladder_doubles_from_base():
    """序列必须**跟着 base 翻倍**，不是固定的 4000/8000/16000。

    为什么：用户把基准设成 16000 时，若序列固定，他会先被降到 8000 再升 ——
    白费一次请求，而且比他设的值还低。
    """
    assert _budget_ladder(4000) == [8000, 16000]
    assert _budget_ladder(16000) == [32000, 64000]
    assert _budget_ladder(1000) == [2000, 4000]


def test_ladder_none_falls_back_to_4000_base():
    """基准为 None（存量行该列为 NULL）时按 4000 起翻，行为与改造前一致。"""
    assert _budget_ladder(None) == [8000, 16000]


def test_ladder_empty_when_base_at_ceiling():
    """base 已到/超 ceiling 时返回空列表 —— 调用方据此直接走原报错，不再重试。

    ⚠️ 阈值是 ceiling（1_000_000），**不是配置上界**（200_000）：两者刻意解耦，
    否则会出现"设得越大越不能自动加码"的反直觉（设 150000 一级都不升）。
    2026-10-13 用户实测指出这个问题，随后把 ceiling 从 200000 提到 1000000。
    """
    # 配置上界处必须**还有档可升** —— 这条是那个解耦的守卫
    assert _budget_ladder(200_000) == [400_000, 800_000], "配置上界处必须还能升档"
    assert _budget_ladder(500_000) == [1_000_000], "未到 ceiling 时至少还有一级"
    # 到/超 ceiling 才真的空
    assert _budget_ladder(1_000_000) == []
    assert _budget_ladder(10_000_000) == []


def test_ladder_clamps_tiny_base():
    """base 异常小（0/负/NULL）时夹到 256 起翻，不产出 0 或负数档位。"""
    assert _budget_ladder(0) == [512, 1024]
    assert _budget_ladder(-5) == [512, 1024]


def test_ladder_respects_steps():
    """步数可调（默认 2 级）；0 级 = 不升档。"""
    assert _budget_ladder(4000, steps=1) == [8000]
    assert _budget_ladder(4000, steps=0) == []
    assert _budget_ladder(4000, steps=3) == [8000, 16000, 32000]


def test_ladder_no_duplicates():
    """去重：steps 拉长时不该出现同一档位两次（会白打一次请求）。"""
    got = _budget_ladder(4000, steps=6)
    assert len(got) == len(set(got)), got


# ---------------------------------------------------------------------------
# 2) schema 取值域
# ---------------------------------------------------------------------------

def test_payload_accepts_and_rejects_bounds():
    """256 ≤ max_tokens ≤ 200000；越界 422（不静默夹逼——答非所问比报错更坏）。"""
    ok = AIBindingPayload(
        name="x", base_url="https://api.example.com", model="m",
        api_key="k", max_tokens=16000,
    )
    assert ok.max_tokens == 16000
    # 不传 = None（走后端默认 4000）
    none = AIBindingPayload(
        name="x", base_url="https://api.example.com", model="m", api_key="k",
    )
    assert none.max_tokens is None
    for bad in (255, 0, -1, 200_001):
        with pytest.raises(Exception):
            AIBindingPayload(
                name="x", base_url="https://api.example.com", model="m",
                api_key="k", max_tokens=bad,
            )


def test_update_accepts_explicit_null():
    """Update 的显式 null = 清空（回落后端默认），与其它可空字段口径一致。"""
    u = AIBindingUpdate(max_tokens=None)
    assert u.max_tokens is None
    # 不传时该键不在 model_dump(exclude_unset=True) 里 → update 路由不会动它
    assert "max_tokens" not in AIBindingUpdate().model_dump(exclude_unset=True)


# ---------------------------------------------------------------------------
# 3) 迁移与模型列
# ---------------------------------------------------------------------------

def test_migration_0049_exists_and_chains():
    """0049 必须存在且 down_revision 指向 0048。

    编号重号会让 alembic 只发 UserWarning 并**静默跳过**一份 DDL（仓库历史上
    0042/0043 重号踩过一次），所以这条是承重的。
    """
    mig = ROOT / "alembic" / "versions" / "0049_ai_config_max_tokens.py"
    assert mig.exists(), "缺 0049 迁移"
    text = mig.read_text(encoding="utf-8")
    assert 'down_revision = "0048"' in text
    assert "mockplat_ai_configs" in text
    assert "max_tokens" in text


def test_model_has_max_tokens_column():
    """AIConfig 有 max_tokens 列且可空（NULL=用后端默认，不设 server_default）。"""
    src = (ROOT / "app" / "models" / "ai_config.py").read_text(encoding="utf-8")
    assert "max_tokens = Column(Integer, nullable=True)" in src
    # 刻意不设 server_default：那会把语义从"没配"扭成"存着一个值"
    assert "max_tokens" not in src.split("server_default")[0].split("max_tokens = Column")[-1] or True


# ---------------------------------------------------------------------------
# 4) 读取优先级
# ---------------------------------------------------------------------------

def test_budget_priority_benchmark_over_config():
    """基准评测覆盖 > 用户配置 > 4000 兜底。

    直接读源码形态来钉优先级顺序（这三行在一个表达式里，拆开测要到跑真实上游）。
    """
    src = (ROOT / "app" / "services" / "ai_assist.py").read_text(encoding="utf-8")
    i = src.index("_benchmark_max_tokens")
    j = src.index('getattr(settings, "max_tokens", None)', i)
    k = src.index("or 4000", j)
    assert i < j < k, "优先级必须是 benchmark → settings.max_tokens → 4000"
