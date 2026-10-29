#!/usr/bin/env python3
"""把 scripts/i18n/chunks/*.py 的 ENTRIES 合并成 errors_map.json。

冲突（同一模板两条键 / 同一键两种译文）直接报错 —— 这类错误人工审 1290 行看不出来。
"""
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "errors_map.json"


def load(path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(f"chunk_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.ENTRIES


def main() -> int:
    by_template: dict[str, dict] = {}
    by_key: dict[str, dict] = {}
    for path in sorted((HERE / "chunks").glob("*.py")):
        for template, key, en in load(path):
            where = f"{path.name}:{key}"
            if template in by_template:
                print(f"重复模板：{where} 与 {by_template[template]['key']}", file=sys.stderr)
                return 1
            if key in by_key:
                print(f"重复键：{where} 与 {by_key[key]['template']}", file=sys.stderr)
                return 1
            entry = {"template": template, "key": key, "en": en}
            by_template[template] = entry
            by_key[key] = entry
    entries = sorted(by_template.values(), key=lambda e: (e["key"], e["template"]))
    OUT.write_text(json.dumps({"entries": entries}, ensure_ascii=False, indent=1) + "\n")
    print(f"{len(entries)} 条 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
