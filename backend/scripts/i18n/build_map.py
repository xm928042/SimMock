#!/usr/bin/env python3
"""把 scripts/i18n/chunks/*.py 的 ENTRIES 合并成 errors_map.json。

冲突（同一模板两条键 / 同一键两种译文）直接报错 —— 这类错误人工审 1290 行看不出来。
"""
import importlib.util
import json
import re
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
CHECK = "--check" in sys.argv
OUT = HERE / "errors_map.json"


def load(path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(f"chunk_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.ENTRIES


def main() -> int:
    by_template: dict[str, dict] = {}
    by_key: dict[str, dict] = {}
    entries: list[dict] = []
    # 诊断码与 AppError 分属两个命名空间，同一句中文可以合法地挂两个键
    # （errors.template.x 与 errors.validate.x）。除这两个命名空间外，
    # 同模板两键一律视为写重了 —— 那会让 apply 随机挑一个。
    diag = ("errors.template.", "errors.validate.")
    for path in sorted((HERE / "chunks").glob("*.py")):
        for template, key, en in load(path):
            where = f"{path.name}:{key}"
            if template in by_template:
                prev = by_template[template]["key"]
                if not (prev.startswith(diag) and key.startswith(diag) and prev != key):
                    print(f"重复模板：{where} 与 {prev}", file=sys.stderr)
                    return 1
            if key in by_key:
                print(f"重复键：{where} 与 {by_key[key]['template']}", file=sys.stderr)
                return 1
            holes = template.count("{}")
            expected = {f"{{p{i + 1}}}" for i in range(holes)}
            # 每个中文槽位在英文里必须**恰好**消费一次：要么 {pN}，要么
            # 双语参数 {pN_en}（后端同时下发中英标签，英文目录取后者）。
            # 多一个/少一个/写错序号/同一槽位两种写法并用都会被拦下。
            en_names = set(re.findall(r"\{(p\d+(?:_en)?)\}", en))
            ok = True
            for i in range(holes):
                forms = {f"p{i + 1}", f"p{i + 1}_en"}
                if len(en_names & forms) != 1:
                    ok = False
            allowed = {
                form
                for i in range(holes)
                for form in (f"p{i + 1}", f"p{i + 1}_en")
            }
            if not ok or en_names - allowed:
                print(f"占位符不匹配：{where} 中文 {holes} 个，英文 {en!r}", file=sys.stderr)
                return 1
            entry = {"template": template, "key": key, "en": en}
            by_template.setdefault(template, entry)
            by_key[key] = entry
            entries.append(entry)
    entries = sorted(entries, key=lambda e: (e["key"], e["template"]))
    text = json.dumps({"entries": entries}, ensure_ascii=False, indent=1) + "\n"
    # --check：只比对不落盘，给守卫用（守卫复跑构建器而不是照抄一份实现，
    # 否则"照抄的那份"和真构建器会慢慢漂移）
    if CHECK:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT} 与 chunks 不一致 —— 请跑 python3 scripts/i18n/build_map.py", file=sys.stderr)
            return 1
        print(f"{len(entries)} 条，与 {OUT} 一致")
        return 0
    OUT.write_text(text)
    print(f"{len(entries)} 条 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
