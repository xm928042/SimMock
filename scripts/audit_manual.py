#!/usr/bin/env python3
"""手册-前端-知识库三方对账。任一断裂 exit 1 并报文件:行。"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "docs" / "user-manual.md"
fails = []

text = MANUAL.read_text(encoding="utf-8")
heads = re.findall(r"^#{2,3} (.+?)（([a-z-]+)）\s*$", text, re.M)
anchors = {slug for _, slug in heads}
if "ai-assist" not in anchors:
    fails.append("docs/user-manual.md: 缺 ai-assist 锚点")

# anchor 分两条规则（final 修复：旧 `(?<![-\w:])anchor=` 把动态绑定静默丢弃）：
# - 静态 `anchor="slug"`：字面量，可静态判定；未命中 heading 即断裂（exit 1）。
#   lookbehind 保留 `:` 排除位（与 finding 原文 `(?<![-\w])` 差一个冒号，刻意为之：
#   否则 `:anchor="manualAnchor"` 会同时命中静态规则，把运行时变量名当 slug 判失败）。
#   另排除 SVG `text-anchor`。命中 ANCHOR_ALIASES 的旧锚点先解析再查（grants → auth）。
# - 动态 `:anchor="expr"`：值是运行时 JS 表达式（如 AppShell 的 manualAnchor，经
#   openManual() 调用链透传），静态无法判定——只打印人工核对清单，永不判失败。
#   二选一中选此方案：动态值不是 slug 常量，无法要求"只能是别名 key"。
static_used = set()
dynamic_hints = []
drawer = ROOT / "frontend" / "src" / "components" / "workbench" / "ManualDrawer.vue"
aliases = {}
_m = re.search(
    r"ANCHOR_ALIASES[^=]*=\s*\{([^}]*)\}",
    drawer.read_text(encoding="utf-8", errors="ignore"),
)
if _m:
    aliases = dict(re.findall(r"['\"]([^'\"]+)['\"]\s*:\s*['\"]([^'\"]+)['\"]", _m.group(1)))
for p in sorted((ROOT / "frontend" / "src").rglob("*.vue")):
    t = p.read_text(encoding="utf-8", errors="ignore")
    static_used.update(re.findall(r'(?<![-\w:])anchor="([^"]+)"', t))
    for m in re.finditer(r':\s*anchor\s*=\s*["\']([^"\']+)["\']', t):
        ln = t.count("\n", 0, m.start()) + 1
        dynamic_hints.append(f"{p.relative_to(ROOT)}:{ln} :anchor=\"{m.group(1)}\"")
missing = {aliases.get(a, a) for a in static_used} - anchors
for a in sorted(missing):
    fails.append(f"frontend: anchor {a} 在手册中无对应 heading")

sec_re = re.compile(r"^### (7\.\d+) (.+?)（([a-z-]+)）\s*$", re.M)
s7 = {m.group(1) for m in sec_re.finditer(text)}
for need in ["7.10", "7.1", "7.9"]:
    if need not in s7:
        fails.append(f"docs/user-manual.md: 缺 §{need}，ai_knowledge 解析会丢节")

if dynamic_hints:
    print("HINT: 动态 :anchor= 需人工核对（只提示，不判失败）：")
    print("\n".join(f"  {h}" for h in dynamic_hints))
print("\n".join(fails) if fails else "OK: 三方对账通过")
sys.exit(1 if fails else 0)
