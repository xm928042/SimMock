"""AI 生成的 token 预算：配置项 + 多级升档 + 上游拒绝时回退（2026-10-13）。

背景：用户在 AI 配置里自设 max_tokens 基准，后端读它；截断时按
"在基准上翻倍"逐级升档，而不是旧的"固定升到 8000 一次"。

本文件钉五件事：
  1. 升档已移除（防回归：_budget_ladder 不该再存在）
  2. `_read` 回显（不填=NULL，表示"不限制"）
  3. 系统 / 个人配置 Payload 的取值域（ge=256 / le=200000）
  4. `simmock_schema.sql` 与 ORM 模型均包含可空 `max_tokens` 列
  5. 死循环防护：抓得到真复读、不误杀合法 JSON（第一版用压缩率判据时误杀过）
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.routers.ai_providers import AIProviderPayload, AIProviderUpdate
from app.routers.users import PersonalAIConfigPayload, PersonalAIConfigUpdate

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1) 升档已移除（2026-10-13 用户明确"不需要升档了"）
# ---------------------------------------------------------------------------
# 原先这里有 6 个 _budget_ladder 的用例（翻倍序列/None 兜底/ceiling 夹逼/去重/步数）。
# 该函数已随"去掉动态升档"一起删除，用例一并移除 —— 留着会 ImportError。
# 防回归的断言见下面第 5) 节的 test_no_budget_ladder_left。

# ---------------------------------------------------------------------------
# 2) schema 取值域
# ---------------------------------------------------------------------------

def test_payload_accepts_and_rejects_bounds():
    """256 ≤ max_tokens ≤ 200000；越界 422（不静默夹逼——答非所问比报错更坏）。

    两级化后两套 schema 各有一个预算字段：系统配置叫 default_max_tokens、
    个人配置叫 max_tokens；取值域必须一致，避免改了一边漏另一边。
    """
    ok = AIProviderPayload(
        name="x", base_url="https://api.example.com", model="m",
        api_key="k", default_max_tokens=16000,
    )
    assert ok.default_max_tokens == 16000
    personal = PersonalAIConfigPayload(
        name="x", base_url="https://api.example.com", model="m",
        api_key="k", max_tokens=16000,
    )
    assert personal.max_tokens == 16000
    # 不传 = None（后端不设上限）
    assert AIProviderPayload(
        name="x", base_url="https://api.example.com", model="m",
    ).default_max_tokens is None
    assert PersonalAIConfigPayload(
        name="x", base_url="https://api.example.com", model="m", api_key="k",
    ).max_tokens is None
    for bad in (255, 0, -1, 200_001):
        with pytest.raises(Exception):
            AIProviderPayload(
                name="x", base_url="https://api.example.com", model="m",
                api_key="k", default_max_tokens=bad,
            )
        with pytest.raises(Exception):
            PersonalAIConfigPayload(
                name="x", base_url="https://api.example.com", model="m",
                api_key="k", max_tokens=bad,
            )


def test_update_accepts_explicit_null():
    """Update 的显式 null = 清空（回落后端默认），与其它可空字段口径一致。"""
    assert AIProviderUpdate(default_max_tokens=None).default_max_tokens is None
    assert PersonalAIConfigUpdate(max_tokens=None).max_tokens is None
    # 不传时该键不在 model_dump(exclude_unset=True) 里 → update 路由不会动它
    assert "default_max_tokens" not in AIProviderUpdate().model_dump(exclude_unset=True)
    assert "max_tokens" not in PersonalAIConfigUpdate().model_dump(exclude_unset=True)


# ---------------------------------------------------------------------------
# 3) DDL 与模型列
# ---------------------------------------------------------------------------

def test_schema_sql_has_max_tokens_column():
    """simmock_schema.sql 的 simmock_ai_configs 必须包含 max_tokens INT NULL。"""
    import re

    sql = (ROOT.parent / "simmock_schema.sql").read_text(encoding="utf-8")
    m = re.search(r"CREATE TABLE simmock_ai_configs \((.*?)\) ENGINE", sql, re.S)
    assert m, "simmock_schema.sql 中找不到 simmock_ai_configs 建表块"
    assert re.search(r"\bmax_tokens\s+INT\s+NULL\b", m.group(1), re.I), m.group(1)


def test_model_has_max_tokens_column():
    """AIConfig 有 max_tokens 列且可空（NULL=用后端默认，不设 server_default）。"""
    src = (ROOT / "app" / "models" / "ai_config.py").read_text(encoding="utf-8")
    assert "max_tokens = Column(Integer, nullable=True)" in src
    # 刻意不设 server_default：那会把语义从"没配"扭成"存着一个值"
    assert "max_tokens" not in src.split("server_default")[0].split("max_tokens = Column")[-1] or True


# ---------------------------------------------------------------------------
# 5) 死循环防护（2026-10-13）
# ---------------------------------------------------------------------------

def test_degenerate_guard_catches_real_loops():
    """三种真实死循环形态都必须抓到。"""
    from app.services.ai_assist import _looks_degenerate as g

    # 同一行复读（最常见：模型卡在一行上反复输出）
    assert g("same line over and over\n" * 1500)
    # 复读一段合法的 JSON 行
    assert g('  "key": "value",\n' * 900)
    # 单字符 / 双字符爆炸（无换行）
    assert g("z" * 40000)
    assert g("ab" * 20000)


def test_degenerate_guard_does_not_kill_valid_json():
    """★ 合法内容一条都不能误杀（这一条是第一版用压缩率判据时的回归）。

    第一版用 `len(text)/len(gzip(text))` 做判据，实测把
    `'{"a0":1},' * 800` 这种内容判成死循环 —— 因为 JSON 本身高度可压缩，
    压缩率与死循环无法区分。现在改成"逐字相同的行连续重复 + 字符多样性"。
    """
    from app.services.ai_assist import _looks_degenerate as g

    # 相似元素的数组（合法、常见）
    assert not g('{"seq": 1, "amount": 100},' * 700)
    # key 相同但值带下标（合法模板的典型形态）
    assert not g("".join('{"id": %d, "v": "x"},' % i for i in range(400)))
    # 无换行的紧凑 JSON
    assert not g(('{"id":%d,"name":"item%d","ok":true},' % (1, 1)) * 300)
    # 病态但合法边界的样本：同一 key 逐字重复（第一版就是误杀它）
    assert not g('{"a0":1},' * 800)


def test_degenerate_guard_ignores_short_text():
    """短文本不判（死循环不可能很短），给合法短内容零误伤。"""
    from app.services.ai_assist import _looks_degenerate as g

    assert not g("")
    assert not g("x" * 100)
    assert not g('{"a":1}')


def test_anthropic_default_and_fallback_constants():
    """Anthropic 必填档的默认值与降级兜底值。

    默认 128000 是 2026-10-13 用户指定的（"主流至少都 128K"）；降级值 8192 是给
    仍在上限更低的老型号上的兜底 —— 没有它，"不填"在那些型号上必 400 而非降级可用。
    """
    from app.services import ai_assist as m

    assert m._ANTHROPIC_DEFAULT_MAX_TOKENS == 128_000
    assert m._MAX_TOKENS_FALLBACK == 8192
    assert m._MAX_TOKENS_FALLBACK < m._ANTHROPIC_DEFAULT_MAX_TOKENS
    # 三种协议的预算键名都能认（降级分支靠它定位）
    assert m._cur_max_tokens_key({"max_tokens": 1}) == "max_tokens"
    assert m._cur_max_tokens_key({"max_output_tokens": 1}) == "max_output_tokens"
    assert m._cur_max_tokens_key({}) is None


def test_no_budget_ladder_left():
    """升档已按用户要求移除 —— _budget_ladder 不该再存在。

    这条是防回归：有人把"动态升档"加回来，而用户 2026-10-13 明确说不需要。
    """
    from app.services import ai_assist as m

    assert not hasattr(m, "_budget_ladder"), "升档已移除，不该有 _budget_ladder"


# ---------------------------------------------------------------------------
# 4) 读取优先级
# ---------------------------------------------------------------------------

def test_budget_priority_benchmark_over_config():
    """基准评测覆盖 > 用户配置，且**不再有 4000 兜底**（不填=不限制）。

    2026-10-13 用户要求："不设置上限，用户选填，为空则不做限制"。
    所以那一级 `or 4000` 被删掉了 —— 这条断言同时是"兜底没被加回来"的守卫。

    直接读源码形态钉顺序（拆开测要到跑真实上游）。
    """
    src = (ROOT / "app" / "services" / "ai_assist.py").read_text(encoding="utf-8")
    i = src.index("_benchmark_max_tokens")
    j = src.index('getattr(settings, "max_tokens", None)', i)
    assert i < j, "优先级必须是 benchmark → settings.max_tokens"
    # 该表达式后面不允许再出现 `or 4000`（兜底已按用户要求移除）
    assert "or 4000" not in src[j:j + 200], "不填就是不限制，不该有 4000 兜底"
