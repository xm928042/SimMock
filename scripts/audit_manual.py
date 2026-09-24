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

fe_src = (ROOT / "frontend" / "src").read_text if False else ""
used = set()
for p in (ROOT / "frontend" / "src").rglob("*.vue"):
    t = p.read_text(encoding="utf-8", errors="ignore")
    used.update(re.findall(r'anchor="([^"]+)"', t))
missing = used - anchors
for a in sorted(missing):
    fails.append(f"frontend: anchor {a} 在手册中无对应 heading")

sec_re = re.compile(r"^### (7\.\d+) (.+?)（([a-z-]+)）\s*$", re.M)
s7 = {m.group(1) for m in sec_re.finditer(text)}
for need in ["7.10", "7.1", "7.9"]:
    if need not in s7:
        fails.append(f"docs/user-manual.md: 缺 §{need}，ai_knowledge 解析会丢节")

print("\n".join(fails) if fails else "OK: 三方对账通过")
sys.exit(1 if fails else 0)
