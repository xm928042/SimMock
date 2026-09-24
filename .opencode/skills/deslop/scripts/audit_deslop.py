#!/usr/bin/env python3
"""扫 hint/placeholder/ElMessage/AppError 中文超长、禁用词、括号嵌套。命中 exit 1。

阈值（已批准规格 §2，控制者裁定）：
- hint 行中文 >20 字告警；placeholder 行中文 >15 字告警（两者区分，不统一）。
- 禁用词见 ../banlist.md，命中即改写。
- 括号套括号（（...（...）...））命中即拆。

零依赖，只读不写。用法：
    python3 .opencode/skills/deslop/scripts/audit_deslop.py [--help] [PATH ...]
默认扫描 frontend/src（*.vue/*.ts）与 backend/app（*.py）。
"""
import argparse
import re
import sys
from pathlib import Path

# scripts/ -> deslop/ -> skills/ -> .opencode/ -> ROOT（简报示例 parents[3] 少一层，已修正）
ROOT = Path(__file__).resolve().parents[4]

BAN = ["请注意", "总的来说", "值得注意的是", "由此可见",
       "不难看出", "希望这能帮到你", "下面我们来", "接下来"]

HINT_LIMIT = 20
PLACEHOLDER_LIMIT = 15

CJK_RE = re.compile(r"[\u4e00-\u9fff，。；：、（）]")
NESTED_PAREN_RE = re.compile(r"（[^（）]*（|（[^）]*（[^）]*）[^）]*）")


def cjk_len(s: str) -> int:
    """中文字符数（含中文标点），ASCII 不计，避免 markup/英文路径虚增长度。"""
    return len(CJK_RE.findall(s))


def scan_file(path: Path) -> list:
    hits = []
    try:
        rel = path.relative_to(ROOT)
    except ValueError:
        rel = path
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as e:
        return [f"{rel}:0: 读文件失败 {e}"]
    for i, ln in enumerate(text.splitlines(), 1):
        low = ln.lower()
        n = cjk_len(ln)
        if "placeholder" in low:
            if n > PLACEHOLDER_LIMIT:
                hits.append(f"{rel}:{i}: placeholder 超长 {n} 字（限 {PLACEHOLDER_LIMIT}）")
        elif "hint" in low or "elmessage" in low or "apperror" in low:
            if n > HINT_LIMIT:
                hits.append(f"{rel}:{i}: hint/报错超长 {n} 字（限 {HINT_LIMIT}）")
        for w in BAN:
            if w in ln:
                hits.append(f"{rel}:{i}: 禁用词 {w}")
        if NESTED_PAREN_RE.search(ln):
            hits.append(f"{rel}:{i}: 括号套括号")
    return hits


def default_targets() -> list:
    fe = ROOT / "frontend" / "src"
    be = ROOT / "backend" / "app"
    files = []
    if fe.is_dir():
        files += list(fe.rglob("*.vue")) + list(fe.rglob("*.ts"))
    if be.is_dir():
        files += list(be.rglob("*.py"))
    return sorted(files)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="要扫描的文件/目录（默认：前端 src + 后端 app）")
    args = ap.parse_args(argv)

    if args.paths:
        targets = []
        for p in args.paths:
            q = Path(p)
            if not q.is_absolute():
                q = ROOT / q
            if q.is_dir():
                targets += [f for f in q.rglob("*") if f.suffix in (".vue", ".ts", ".py")]
            elif q.is_file():
                targets.append(q)
        targets = sorted(set(targets))
    else:
        targets = default_targets()

    hits = []
    for f in targets:
        hits += scan_file(f)
    print("\n".join(hits) if hits else "OK: 零命中")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
