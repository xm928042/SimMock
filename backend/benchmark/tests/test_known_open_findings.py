"""已确认但**尚未修**的发现——钉在这里，不靠记忆。

标 `xfail(strict=True)`：修好时会变 XPASS 并报失败，逼我摘标记。
为什么现在不修：改动落在 `app/services/ai_assist.py` / `benchmark/judge.py`（**口径**），
而 2.3 基线正在跑——我的硬规则是基线期间不动口径文件（上次违反过一次，
整轮基线作废）。所以这一批和下一轮一起改，口径升 2.4 后统一重跑。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.reference import load_cases  # noqa: E402

_CASES = {c["id"]: c for c in load_cases(surface="template")}

_DOUBLE_DOT_LITERAL = '{"note": "see request..foo in the docs"}'


@pytest.mark.xfail(strict=True, reason="B2：双点号规则扫全文，但引擎只在 ${} 内归一化")
def test_literal_text_with_double_dot_is_left_alone():
    """实测：引擎渲染 `{"note":"see request..foo..."}` **原文不变**，
    但 `lint_request_double_dot` 拦它，且 `assist()` 的 `re.sub` 把字面文案
    改写成 `request.json.foo` —— **服务出去的字节与模型输出不同**（静默数据污染）。

    修法：双点号的扫描与修正都只作用于 `${...}` 区间。
    """
    from app.services.ai_assist import lint_template

    assert not lint_template(_DOUBLE_DOT_LITERAL, mode="json"), \
        "字面文案里的 request.. 不是语法错误，不该拦"


@pytest.mark.xfail(strict=True, reason="B4：replay 不做双点号归一化，与 live 判定相反")
def test_replay_agrees_with_live_on_double_dot_reply():
    """`assist()` 会把 `${request..orderNo}` 自动修正后渲染（判 PASS），
    而 `replay_template_case()` 只做 `_extract_template_payload` 就直接判（判 FAIL）。

    于是**同一份基线，live 判 PASS、replay 判 FAIL**——`--replay` 是文档化的一等
    模式（「改断言时零 LLM 重判」），它偏悲观就等于重判结论不可信。
    修法：把「归一化 → 判定」抽成 live 与 replay 共用的一个函数。
    """
    from benchmark.runner import replay_template_case

    raw = json.dumps({"template": '{"order_no": "${request..orderNo}"}',
                      "explain": "回显单号"}, ensure_ascii=False)
    r = replay_template_case(_CASES["simple-02"], raw, {"attempts": 1})

    assert r["semantic_ok"] is True, f"live 会判 PASS，replay 却判 {r['attribution']}"
