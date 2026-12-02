"""给定改动的文件，算出**哪些用例可能受影响**——用来做定向重跑（省时间）。

为什么需要（2026-10-16）：一次改动只影响少数用例时，全量重跑 31 条 × 3 轮 × 2 模型
要 36 分钟，定向 2 条只要 2 分钟。但**受影响集合必须机械算，不能靠印象**——
我第一次就是凭印象说「重跑全部」。

用法：
    cd backend && .venv/bin/python -m benchmark.affected_cases            # 用 git diff 自动判断
    cd backend && .venv/bin/python -m benchmark.affected_cases --files a.py,b.py
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

CASES_DIR = Path(__file__).resolve().parent / "cases" / "v2"

#: 撞名集合 = `dir(dict)` 的**全部 11 个公开方法名**。
#: ⚠️ 不要手写子集——漏一个就漏一类（第十三轮审计：`fromkeys`/`popitem` 原先没进这个表）。
COLLIDE = ("clear", "copy", "fromkeys", "get", "items", "keys", "pop", "popitem",
           "setdefault", "update", "values")

#: 受「字段优先」影响的**全部 8 个命名空间**（第十三轮审计更正）。
#: ⚠️ 原先只覆盖 `request.(json|query|headers|form)` 四个——而对象层版本恰恰
#: **只坏了前四个、漏了后四个**，漏算后四个就漏掉了那类回归。用例集里暂时没有
#: 模板用后四个撞名键，所以没暴露；换一批用例就会漏算。
NS_PATTERN = (r"(?:request\.(?:json|query|headers|form)|path|path_params|"
              r"vars(?:\.\w+)*)")

#: 改这些文件 → **所有**用例都受影响（提示词/判定层是全局的）
GLOBAL_FILES = ("ai_assist.py", "ai_knowledge.py", "judge.py", "asserts.py",
                "sections.py", "runner.py", "reference.py")


def _template_refs() -> dict[str, str]:
    out = {}
    for f in sorted((CASES_DIR / "_reference").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if d.get("template"):
            out[f.stem] = d["template"]
    return out


def _probe_keys() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in sorted(CASES_DIR.glob("*.json")):
        for c in json.loads(f.read_text(encoding="utf-8")).get("cases", []):
            if c.get("surface") != "template":
                continue
            ks: set[str] = set()
            for pr in c.get("probes") or []:
                for part in ("body", "query", "headers"):
                    v = (pr.get("context") or {}).get(part)
                    if isinstance(v, dict):
                        ks |= {str(k) for k in v}
            out[c["id"]] = ks
    return out


def affected_for_context_norm() -> list[str]:
    """改「请求上下文归一化」时受影响的用例：**探针里用了 query / headers / path_params 的**。

    2026-10-16 第十六轮实测：`context.py` 把 query/path_params/headers 归一化成真实
    HTTP 语义（消灭「预览通过但真跑不同」），本脚本按「撞名键」维度算出 8 条，
    而真值是**另外 8 条**（用这些容器的用例）——**零重合**。
    这是本脚本**第 4 次**犯「按文件目录分派、不按改动语义分派」的毛病
    （前三次：faker、manual.py、以及最初那次）。
    """
    hit = set()
    for f in sorted(CASES_DIR.glob("*.json")):
        for c in json.loads(f.read_text(encoding="utf-8")).get("cases", []):
            if c.get("surface") != "template":
                continue
            for pr in c.get("probes") or []:
                ctx = pr.get("context") or {}
                if any(ctx.get(k) for k in ("query", "headers", "path_params")):
                    hit.add(c["id"])
                    break
    return sorted(hit)


def affected_for_eval_layer() -> list[str]:
    """改「求值层 / 请求上下文」时受影响的用例：整包回显、json_dumps、撞名键。"""
    hit = set()
    for cid, t in _template_refs().items():
        if re.search(rf"\$\{{(json_dumps\()?{NS_PATTERN}\)?\}}", t):
            hit.add(cid)
        if "json_dumps(" in t:
            hit.add(cid)
        if any(re.search(rf"{NS_PATTERN}\[?['\"]?{c}\b", t) for c in COLLIDE):
            hit.add(cid)
    for cid, ks in _probe_keys().items():
        if ks & set(COLLIDE):
            hit.add(cid)
    return sorted(hit)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--files", help="改动的文件（逗号分隔）；缺省用 git diff 自动取")
    ap.add_argument("--base", default="HEAD~1", help="git diff 的基线（缺省 HEAD~1）")
    a = ap.parse_args()
    if a.files:
        files = [x.strip() for x in a.files.split(",") if x.strip()]
    else:
        out = subprocess.run(["git", "diff", "--name-only", f"{a.base}..HEAD"],
                             capture_output=True, text=True, cwd=CASES_DIR.parents[1]).stdout
        files = [x.strip() for x in out.splitlines() if x.strip()]
    print("改动文件：")
    for f in files:
        print("  ", f)
    if any(Path(f).name in GLOBAL_FILES for f in files):
        print("\n** 含全局文件（提示词/判定层）→ 所有用例都受影响，必须全量重跑 **")
        return
    # faker 改动 → 受影响 = **模板里用了 `faker.` 的用例**（与撞名键无关！）
    # 2026-10-16 实测：`db85351`（关掉 faker.items() 直通后门）时，本脚本按「模板求值层」
    # 分支算出 3 条撞名键用例，而真正用 faker 的是**另外 5 条**——一个都不重合。
    # **判据用错了维度**：撞名键与 faker 是两回事。
    # ⚠️ 各分支必须**并集**，不能早退（第十四轮审计实测）：
    # `--files faker_fns.py,sandbox.py` 早退时只报 faker 的 5 条、**漏掉求值层的 3 条**。
    hit: set[str] = set()
    why: list[str] = []
    # faker 改动 → 受影响 = 模板里用了 `faker.` 的用例（与撞名键无关，是两个维度）
    if any("faker" in Path(f).name for f in files):
        h = {cid for cid, t in _template_refs().items() if "faker" in t}
        hit |= h
        why.append(f"faker 改动 → {len(h)} 条（模板里用了 `faker.`）")
    # ⚠️ 注册 faker 命名空间的文件也属 faker 面（`context.py::build_default_namespace`
    # 就在这）——按「文件在哪个目录」分派会把它错分到撞名键分支（审计实测）。
    if any(Path(f).name in ("context.py", "functions/__init__.py") for f in files):
        h = {cid for cid, t in _template_refs().items() if "faker" in t}
        hit |= h
        why.append(f"命名空间注册处 → 含 faker 的 {len(h)} 条")
    # **提示词内容**维度（第十五轮审计更正）：`manual.py` 的正文会经
    # `ai_assist._fn_details_section → select_functions(intent)` 进系统提示词，
    # 所以改了它受影响的是「intent 命中被改函数名的用例」——**与撞名键毫无关系**。
    # 原先 `manual.py` 因「在 template/ 下」被分派到求值层分支，算出 3 条，
    # 而真值是另外 2 条（adversarial-01/04），**零重合**。
    # 这与 faker 那次「判据用错了维度」是同一个毛病，换个文件又犯一次——
    # **判据必须按「改动的语义」分派，不能按「文件在哪个目录」分派。**
    if any(Path(f).name in ("manual.py", "ai_knowledge.py", "ai_assist.py") for f in files):
        try:
            from app.services.ai_knowledge import select_functions
            from benchmark.reference import load_cases
            h = set()
            for c in load_cases(surface="template"):
                if select_functions(c["intent"] + " "):
                    h.add(c["id"])
            hit |= h
            why.append(f"提示词内容 → {len(h)} 条（intent 命中了函数详情）")
        except Exception as e:  # noqa: BLE001
            why.append(f"提示词内容 → **无法自动判定**（{type(e).__name__}），请全量重跑")
    if any(Path(f).name == "context.py" for f in files):
        h = set(affected_for_context_norm())
        hit |= h
        why.append(f"请求上下文归一化 → {len(h)} 条（探针用了 query/headers/path_params）")
    # ⚠️ **不要再按目录分派**（第十六轮审计：这是同类缺陷的第 5 次）。
    # 这里原有一行 `if any(Path(f).parent.name == "template" or "sandbox" in f ...)`——
    # 它把 `faker_fns.py` / `manual.py` / `context.py` 全按「在 template/ 下」当成求值层，
    # 而三者影响的是**三个完全不同的用例集合**。加了正确分支却没删掉错误分派，
    # 于是工具每次都同时给出「对的 8 条」和「错的 8 条」（实测 `manual.py` 单独改动时
    # 仍会多报 3 条求值层的）。
    # 求值层只在**确实动了 sandbox 的求值语义**时才相关——按**文件语义**判，不按目录。
    if any(Path(f).name in ("sandbox.py",) for f in files):
        h = set(affected_for_eval_layer())
        hit |= h
        why.append(f"求值层 → {len(h)} 条（整包回显/撞名键）")
    if hit or why:
        for w in why:
            print("  ·", w)
        out = sorted(hit)
        print(f"\n**受影响（并集）{len(out)} 条**：{out}")
        if len(out) > 15:
            print(f"\n⚠️ 受影响 {len(out)} 条（>15，超过一半）——**直接全量重跑更简单**")
        else:
            print(f"\n定向重跑：--case-ids {','.join(out)}")
        return
    print("\n无法自动判定——请人工确认受影响集合，或全量重跑。")


if __name__ == "__main__":
    main()
