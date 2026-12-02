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

#: 两种输出模式都要算——`mode_note` 随模式变化，混流会打穿缓存
_MODES = ("json", "text")


def _sample_prompts(spec: dict) -> list[str]:
    """用**真实用例的 intent** × 两种 mode 渲染。

    ⚠️ 第一版只用 5 条**手挑**的意图，被第十二轮审计抓出两个实证假阴性：
      A. 那 5 条的 `fn_details` 长度**全是 0**，而真实 30 条里有 8 条非空（最长 470 字符）
         → `{"order": ["fn_details", "protocol", ...]}` 守卫给绿，真实 LCP 却是 **0**。
      B. 完全不看 `mode` → 把 `mode_note` 提到前面守卫给绿，而 json/text 两模式的
         公共前缀从 7753 塌到 **10** 字符。
    两个盲区合计覆盖 5040 种排列里的 **2436 种**。教训：**守卫的输入必须是真实分布**，
    手挑样本等于给自己留后门。
    """
    from benchmark.reference import load_cases

    texts = []
    for case in load_cases(surface="template"):
        for mode in _MODES:
            texts.append(apply_variant(
                render_sections(case["intent"], "", "zh", mode), spec))
    return texts


def _stable_prefix_len(spec: dict) -> int:
    texts = _sample_prompts(spec)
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
