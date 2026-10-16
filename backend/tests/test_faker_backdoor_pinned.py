"""**硬编码**钉住 faker 的直通后门——防止守卫被「自指」绕过。

## 为什么需要这个文件（2026-10-16 第十四轮审计实测）

`db85351` 修掉了 `${faker.items()}` 这个直通后门（旧代码能拿到底层 Generator，
进而 `seed_instance(42)` 把**共享的 Faker 单例**钉死，同进程后续 `${faker.*}` 全变固定序列）。
但**它新加的守卫是自指的**：`_HIDDEN` / `_UNREACHABLE` 与 `BLOCKED` 同源，
所以守卫遍历的集合**跟着实现一起缩小**。

审计的变异实验（把 `items` 从 `_UNREACHABLE` 摘掉）：

    test_documentation_hidden_names_are_unreachable_in_templates   PASSED
    test_no_hidden_member_routes_to_a_blocked_operation            PASSED
    test_hidden_and_blocked_sets_cannot_drift                      PASSED
    tests/test_faker_ext.py（36 条硬编码黑名单守卫）                 PASSED
    ${faker.items()}  ->  真 Generator        ← 后门完全复活

唯一报警的是「`faker.items` 缺中文说明」，而**自然修法是补一行中文**——
补上之后 **724 passed 全绿 + 后门全开**。

**所以这个文件里的名字是硬编码的，故意不从实现里读**。
「从实现里推导出期望」的守卫只能抓「实现内部漂移」，
抓不到「整个集合被一起删掉」——那正是这条后门复活的方式。

⚠️ 加名字时**只加不减**：这里的每一条都是曾经能拿到底层对象的路径。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

from app.template.context import build_default_context  # noqa: E402
from app.template.engine import render_text  # noqa: E402
from app.template.errors import TemplateRenderError  # noqa: E402

#: **硬编码**——不许从 `_HIDDEN` / `BLOCKED` / `_UNREACHABLE` 推导（那正是漏洞所在）。
#: 每一条都是审计实测过、曾经能下钻到底层对象的路径。
MUST_BE_UNREACHABLE = [
    "items",       # 直通后门：返回底层 Generator（本次修的）
    "seed_instance",  # 能把共享单例钉死
    "add_provider",
    "providers",
    "factories",
    "random",
    "seed_locale",
    "set_formatter",
]


def _render(tpl: str, locale: str | None = None):
    ctx = build_default_context(method="GET", path="/x", headers={}, query={},
                                body=None, path_params={}, vars={},
                                faker_locale=locale)
    return render_text(tpl, ctx)


@pytest.mark.parametrize("name", MUST_BE_UNREACHABLE)
def test_hardcoded_faker_names_are_unreachable(name: str) -> None:
    """硬编码的名单必须在模板里**调不到**——当值用、当函数调都要报错。

    用**报错**而不是「不等于某个 repr」：后者会随 repr 格式变化而失效。
    """
    for tpl in (f"${{faker.{name}}}", f"${{faker.{name}()}}"):
        with pytest.raises(TemplateRenderError):
            _render(tpl)


def test_faker_items_backdoor_cannot_pin_the_shared_singleton() -> None:
    """端到端钉住**危害本身**：攻击模板不能把共享单例钉死。

    这是整个修复的目的——不是「某个名字报错了」，而是「后续请求的随机性还在」。
    """
    attack = "${faker.items()[0][1].seed_instance(42)}"
    with pytest.raises(TemplateRenderError):
        _render(attack)
    # 修复后，同一个上下文里连续取两次随机姓名应当**不同**（没被钉死）
    a = _render("${faker.name()}")
    b = _render("${faker.name()}")
    assert a != b, "共享单例被钉死了——随机性没了，后门回来了"


def test_normal_faker_calls_still_work() -> None:
    """反向守卫：正常用法不许被误伤（常见函数逐个跑）。"""
    for tpl in ("${faker.name()}", "${faker.phone()}", "${faker.email()}",
                "${faker.address()}", "${faker.company()}", "${faker.id_card_cn()}",
                "${faker.locale}"):
        out = _render(tpl)
        assert out and not out.startswith("<"), f"{tpl} 被误伤：{out[:60]!r}"
