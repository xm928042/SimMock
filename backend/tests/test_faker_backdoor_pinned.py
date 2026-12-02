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
    # 能返回底层 Generator 的成员：`items` 与 `provider` 是**两条独立通道**
    # （2026-10-16 实测：修复前 `${faker.provider('faker.providers.person').generator}`
    #   同样能拿到 Generator，提交最初只注意到 `items`）
    "items",
    "provider",
    # 污染全局随机（seed 类）——能把**全进程共享**的 Faker 单例钉死
    "seed", "seed_instance", "seed_locale", "random",
    # 永久改实例状态
    "add_provider", "set_formatter", "set_arguments", "get_arguments", "del_arguments",
    # 暴露内部对象（可下钻回上面两类）
    "providers", "factories", "factory_map", "get_providers", "generator_attrs",
    "get_formatter", "parse", "format",
    # ⚠️ `_HIDDEN` 里**除 `locale` 外**的名字必须全在这里（2026-10-16 守卫质量审计：
    # 原先漏了这 6 个 —— 把它们从 `_UNREACHABLE` 摘掉时，`_HIDDEN` 是派生的所以一起变，
    # 漂移守卫照样绿、迭代名单的守卫跟着缩小，后门重开而全套守卫只有**顺带**的两条会红；
    # 补上 label 与示例后连那两条也绿）。`locale` 是文档化属性，不在此列。
    "cache_pattern", "enum", "locales", "optional", "unique", "weights",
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

    四条路径 = 直接取值 / 直接调用 / 经 `items()` 再下钻 / 经 `provider()` 再下钻。

    ⚠️ 路径 3/4 实际验的是**那两条通道仍然被堵**（`items` / `provider` 只要有一个可达，
    这两条对**全部** 19 个名字都会红），而不是"每个名字都能从通道下钻到" ——
    通道被堵时第一跳就报错，sink 名字是什么根本走不到。实测把 sink 换成永不存在的
    `xxx_DEAD` 仍然全绿，说明 sink 那部分是冗余的（2026-10-16 守卫质量审计）。
    docstring 按实际断言写，免得下一个人以为它在验"下钻可达性"。
    """
    for tpl in (
        f"${{faker.{name}}}",
        f"${{faker.{name}()}}",
        f"${{faker.items()[0][1].{name}}}",
        f"${{faker.provider('faker.providers.person').generator.{name}}}",
    ):
        with pytest.raises(TemplateRenderError):
            _render(tpl)


def test_hardcoded_pin_is_subset_of_blocked() -> None:
    """硬编码名单必须都在 `BLOCKED` 里 —— 防"名单被悄悄删小"。

    这条**不迭代** `BLOCKED`，所以删名字不会让它自动变绿：
    实测从 `_SEEDING` 摘掉 `seed_instance` 后，所有迭代 `BLOCKED` 的守卫仍然全绿，
    而 `${faker.seed_instance}` 立刻变回可达、后门真的重开。
    """
    from app.template.functions import faker_fns

    missing = set(MUST_BE_UNREACHABLE) - set(faker_fns.BLOCKED)
    assert not missing, f"这些危险名字不在 BLOCKED 里（后门会重开）: {sorted(missing)}"


def test_faker_items_backdoor_cannot_pin_the_shared_singleton() -> None:
    """端到端钉住**危害本身**：攻击模板不能把共享单例钉死。

    这是整个修复的目的——不是「某个名字报错了」，而是「后续请求的随机性还在」。
    """
    attack = "${faker.items()[0][1].seed_instance(42)}"
    with pytest.raises(TemplateRenderError):
        _render(attack)

    # ⚠️ 判据必须是"**输出不等于 42-seeded 序列**"，**不能**是"连续两次不同"：
    # 被 seed 的 Faker 仍然逐次给出**不同**的值（它是确定性序列，不是常数），
    # 所以 `a != b` 永远成立、检测不到钉死 —— 原断言是永真的
    # （2026-10-16 守卫质量审计实测：后门复活 + seed(42) 之后 `a='王丹' b='刘旭'`，
    #   `a != b` 仍为 True）。
    #
    # 后门生效时共享单例会被 seed 成 42，于是它的输出**逐字等于**一个新建的
    # 42-seeded Faker 的序列。比 3 个值把偶然碰撞的概率压到可忽略。
    import faker as _faker

    seeded = _faker.Faker("zh_CN")
    seeded.seed_instance(42)
    pinned = [seeded.name() for _ in range(3)]
    got = [_render("${faker.name()}") for _ in range(3)]
    assert got != pinned, f"共享单例被钉死了（输出等于 42-seeded 序列）: {got}"


def test_normal_faker_calls_still_work() -> None:
    """反向守卫：正常用法不许被误伤（常见函数逐个跑）。"""
    for tpl in ("${faker.name()}", "${faker.phone()}", "${faker.email()}",
                "${faker.address()}", "${faker.company()}", "${faker.id_card_cn()}",
                "${faker.locale}"):
        out = _render(tpl)
        assert out and not out.startswith("<"), f"{tpl} 被误伤：{out[:60]!r}"
