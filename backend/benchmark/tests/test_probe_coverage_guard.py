"""探针覆盖的结构守卫。

第二轮审计最深的教训（已写进语料注释）：**判定层的强度 = 断言表达力 × 探针覆盖**。
前几轮我一直在加 op（表达力），但 28 条攻击里有一大半其实是**探针覆盖不足**——
加再多 op 也救不了「没测到的输入」。这条守卫把两类覆盖要求变成可执行检查：

- intent 说「每条 / 每个 / 全部」→ 必须有**逐元素**断言（`all_items` / `exact_items`），
  否则「只给第一条」的实现拿满分。
- intent 说「随机 / 当前 / uuid / 时间戳」→ 必须有**能区分「随机」与「写死常量」**
  的断言（跨探针 `distinct` / `distinct_items` / `near_now`），否则常量占位拿满分。

注意「不要任何随机内容」是**否定**语境（simple-01），必须排除——
关键词匹配不做这一步就会假报。
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/

from benchmark.reference import load_cases  # noqa: E402

#: 「缺失」哨兵。**必须用 repr 比较**——`vals` 里存的是 repr 后的字符串。
_ABSENT = "<absent>"

PER_ELEMENT_OPS = {"all_items", "exact_items"}
VARIABILITY_OPS = {"distinct_items", "near_now"}

#: 「不要/无需/禁止 … 随机」这类**否定**语境不算「要求随机」
_NEGATED = re.compile(r"(不要|无需|不用|禁止|避免)[^。；\n]{0,12}(随机|uuid|时间戳)")


def _intent_of(case: str) -> str:
    return next(c for c in load_cases(surface="template") if c["id"] == case)["intent"]


def _all_expects(case: dict):
    for p in case.get("probes") or []:
        for e in p.get("expect") or []:
            yield e


def _ops_deep(spec: dict):
    """递归收集 spec 及其 `inner` 里的 op——`all_items` 的变异性断言在 inner 里。"""
    yield spec.get("op")
    inner = spec.get("inner")
    if isinstance(inner, dict):
        yield from _ops_deep(inner)


def _has_any(case: dict, ops: set[str]) -> bool:
    if any(o in ops for e in _all_expects(case) for o in _ops_deep(e)):
        return True
    if "distinct" in ops:
        return any(x.get("op") == "distinct" for x in (case.get("cross_probes") or []))
    return False


def test_every_per_element_intent_has_per_element_assertions():
    missing = []
    for c in load_cases(surface="template"):
        intent = c["intent"]
        # 「全部写死」是**否定**语境（simple-01 要求「不要任何随机内容」），不算逐元素要求
        if "全部写死" in intent:
            continue
        if not any(h in intent for h in ("每条", "每个", "一条都不能少")):
            continue
        if not _has_any(c, PER_ELEMENT_OPS):
            missing.append(c["id"])
    assert not missing, (
        f"这些用例的 intent 要求「每条/每个」，但没有任何逐元素断言——"
        f"「只给第一条」的实现会拿满分：{missing}")


def test_every_random_intent_has_a_variability_assertion():
    missing = []
    for c in load_cases(surface="template"):
        intent = c["intent"]
        if _NEGATED.search(intent):
            continue
        if not any(h in intent for h in ("随机", "当前", "uuid", "时间戳", "md5")):
            continue
        # 跨探针 distinct 也算变异性断言
        if _has_any(c, VARIABILITY_OPS | {"distinct"}):
            continue
        missing.append(c["id"])
    assert not missing, (
        f"这些用例的 intent 要求随机/当前时间，但没有任何能区分「随机」与"
        f"「写死常量」的断言——常量占位模板会拿满分：{missing}")


def test_every_field_read_in_a_condition_is_omitted_by_some_probe():
    """**把 A5 的机械检出固化成守卫。**

    A5（我写的标准答案自己是错的）踩了四次，前三次都是**事后偶然发现**；
    第四次（2026-10-16）是审计员**机械扫描**找出来的——它扫的是
    「在条件表达式里被读、但没有任何探针省略过」的字段。那一扫一次就找出 10 个，
    其中 4 个的**参考实现自己就没兜底**（字段缺失时整份渲染崩溃）。

    这条守卫就是那次扫描：**任何在模板条件里被读的字段，都必须有探针省略过它**，
    否则「忘了 default 兜底」这类错在结构上不可见（实测占模板面漏判的 100%）。
    """
    import re as _re

    from benchmark.reference import load_reference as _ref

    from benchmark.reference import load_cases as _lc

    #: 豁免（每条都要写清理由）——**该字段在 intent 里是必填**，
    #: 缺失不是一个被定义的状态，强行要求「省略探针」是守卫过度约束。
    EXEMPT = {
        # intent 原文「考试查分：请求体 score 是数字」——未声明可缺失
        "adversarial-04::score",
        # intent 原文「把请求体里 user-id 字段的值放到响应的 uid 字段里返回」
        # ——user-id 就是要回显的那个值本身，必填
        "adversarial-06::user-id",
        # intent 原文「请求体 items 是数组，每个元素有 name 和 stock」
        # ——items 是请求体的数组本体，必填
        "nested-03::items",
    }
    READ = _re.compile(r"request\.(json|query|headers|form)\[?['\"]?([A-Za-z_][\w-]*)")

    missing = []
    for c in _lc(surface="template"):
        try:
            r = _ref(c["id"])
        except Exception:  # noqa: BLE001
            continue
        tmpl = r if isinstance(r, str) else r.get("template")
        if not tmpl:
            continue
        src = {"json": "body", "form": "body", "query": "query", "headers": "headers"}
        for ns, field in {(m.group(1), m.group(2)) for m in READ.finditer(tmpl)}:
            key = f"{c['id']}::{field}"
            if key in EXEMPT:
                continue
            vals = set()
            for p in c.get("probes") or []:
                vals.add(repr(((p.get("context") or {}).get(src[ns]) or {}).get(field, _ABSENT)))
            # ⚠️ `vals` 存的是 repr 后的字符串——必须比 `repr(_ABSENT)`，
            # 拿裸串比会**永远不相等**，这条判据就一直在空转通过（2026-10-16 自查发现）
            if repr(_ABSENT) not in vals:
                missing.append(key)
    assert not missing, (
        f"这些字段在参考模板的条件里被读，但**没有任何探针省略过它**——"
        f"「忘了 default 兜底」在结构上不可见（实测占模板面漏判 100%）：{sorted(set(missing))}")
