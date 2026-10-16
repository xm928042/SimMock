"""命名空间里存在**撞名键**时的行为——第十三轮审计发现的窄回归。

**回归**：手册 §7.2 原先教的 `${default(vars.my_ns, {}).get('k', 'N/A')}`，
在 `my_ns` 里**恰好有一个变量叫 `get`** 时，`.get` 取到的是那个字段（字段优先），
调用它 → `TemplateRenderError` → 500。触发窄，但**报错是响亮的**（不是静默错值）。

**根因**：字段优先与「调用 dict 方法」天然互斥——一个名字只能有一种解释。
**结论**：这是**已知代价**，不是可修的 bug；解法是**手册教安全写法**（下标形式），
并把代价钉成测试，避免下次有人「修」出一个更坏的版本。

⚠️ 现有守卫 `test_dict_method_call_still_works_when_key_absent` 只覆盖了
「命名空间**缺失**」这一种，**没覆盖「存在且有撞名键」**——正是「一个样本堵不住一类」。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from app.template.context import build_default_context  # noqa: E402
from app.template.engine import render_text  # noqa: E402


def _render(tpl: str, my_ns):
    kw = dict(method="GET", path="/x", headers={}, query={}, body=None,
              path_params={}, vars={} if my_ns is None else {"my_ns": my_ns})
    return render_text(tpl, build_default_context(**kw))


#: 手册现在教的安全写法（双层 default + 下标）
_SAFE = "${default(default(vars.my_ns, {})['k'], 'N/A')}"


@pytest.mark.parametrize("my_ns,expected", [
    (None, "N/A"),                    # 命名空间缺失
    ({"k": "V"}, "V"),                # 正常
    ({"k": "V", "get": "G"}, "V"),    # **有撞名键**——旧写法在这里炸
    ({"get": "G"}, "N/A"),            # 只有撞名键
], ids=["缺失", "正常", "有get键", "只有get键"])
def test_manual_safe_form_works_in_all_cases(my_ns, expected):
    """手册教的安全写法必须在四种情况下都对。"""
    assert _render(_SAFE, my_ns) == expected


def test_old_get_form_breaks_only_when_namespace_has_a_colliding_key():
    """把**代价**钉住：`.get()` 在命名空间有撞名键时必炸（这是已知代价，不是 bug）。"""
    from app.template.errors import TemplateRenderError

    old = "${default(vars.my_ns, {}).get('k','N/A')}"
    assert _render(old, None) == "N/A"          # 缺失：OK
    assert _render(old, {"k": "V"}) == "V"      # 无撞名：OK
    with pytest.raises(TemplateRenderError):    # 有 get 键：炸（响亮，非静默）
        _render(old, {"k": "V", "get": "G"})


def test_bracket_form_alone_does_not_survive_missing_namespace():
    """反向钉子：只加下标、不套外层 default 也不安全——说明「双层」不是冗余。"""
    from app.template.errors import TemplateRenderError

    with pytest.raises(TemplateRenderError):
        _render("${default(vars.my_ns['k'], 'N/A')}", None)
