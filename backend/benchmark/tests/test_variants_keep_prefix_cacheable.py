"""变体**不许缩短可缓存前缀**——这是「省 token」实验最容易踩的坑。

2026-10-16 实测（硬规则 20）：`hits`（按意图动态裁目录）与 `names`（静态裁目录）
**都让缓存命中崩掉**（Deepseek 93.7% → 46.0% / 62.0%），而计费口径是
`effective_input = token_in − cached`——raw prompt 变小了，**账单反而涨 6–7 倍**。

根因：函数目录在提示词**最前面**，裁它就是**缩短稳定前缀**；而稳定前缀越短，
可缓存的部分越少（很可能还撞到缓存的最小前缀长度阈值）。

这个守卫把那条教训机械化：**任何变体的「跨意图最长公共前缀」不得短于基线**。
想省 token，只能往「让前缀变长」的方向做（例如把随意图变化的段落挪到末尾）。

⚠️ 只渲染，**零 LLM 调用**。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.variants.sections import apply_variant, render_sections  # noqa: E402

_VARIANTS_DIR = Path(__file__).resolve().parents[1] / "variants"

#: 一组**差异尽可能大**的意图——前缀长度按它们的最长公共前缀算
_INTENTS = [
    "如果请求头 X-Vip 为 true 则返回 tier=vip，否则 tier=normal",
    "生成 20 条测试数据，每条有随机中文姓名、手机号、身份证号",
    "query 的 channel 是 app 时每条多给 push_id，否则不给",
    "统计每个项目下有多少个接口，列名叫 cnt",
    "把项目名拼上它的 code，拼成 name (code) 的形式",
]


def _stable_prefix_len(spec: dict) -> int:
    texts = [apply_variant(render_sections(i, ""), spec) for i in _INTENTS]
    n = min(len(t) for t in texts)
    i = 0
    while i < n and all(t[i] == texts[0][i] for t in texts):
        i += 1
    return i


def _variant_specs() -> list[tuple[str, dict]]:
    out = []
    for f in sorted(_VARIANTS_DIR.glob("*.json")):
        spec = json.loads(f.read_text(encoding="utf-8"))
        if spec.get("_why"):          # 文档键，不是 spec
            spec = {k: v for k, v in spec.items() if k != "_why"}
        out.append((f.stem, spec))
    return out


def test_baseline_prefix_is_the_reference():
    """基线（空 spec）的前缀长度作为参照——顺带记录它，避免以后忘了量。"""
    assert _stable_prefix_len({}) > 0


@pytest.mark.parametrize("name,spec", _variant_specs(), ids=[n for n, _ in _variant_specs()])
def test_variant_does_not_shrink_the_cacheable_prefix(name: str, spec: dict):
    base = _stable_prefix_len({})
    got = _stable_prefix_len(spec)
    assert got >= base, (
        f"变体 {name!r} 把可缓存前缀从 {base} 缩短到 {got} 字符"
        f"（−{100 * (base - got) / base:.1f}%）。\n"
        f"**缩短前缀 = 打穿前缀缓存 = 账单上涨**，即使 raw prompt 变短了。\n"
        f"要省 token 请往「让前缀变长」的方向做（把随意图变化的段落挪到末尾），"
        f"而不是裁剪前缀里的内容。")
