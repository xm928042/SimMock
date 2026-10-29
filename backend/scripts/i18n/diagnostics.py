#!/usr/bin/env python3
"""诊断类错误（非 AppError）的机器码清单：TemplateRenderError / ValidateIssue。

## 为什么单独一份清单

这两类文案不走 `AppError` 的 `message_key`：
  - `TemplateRenderError` 自己带 `code`，前端按 `errors.template.<code>` 查；
  - `ValidateIssue` / preview / try 带 `{code, message}`，前端按
    `errors.validate.<code>` 查。

能不能按键翻译，取决于**这个 code 的文案是不是唯一的**：
`output_too_large` 的文案里带着本次的上限数字、`faker_member_not_called`
带着成员名，按键翻译会把这些信息丢掉 —— 这类必须回退中文 `message`（设计 §6.2）。
所以清单里区分 stable / dynamic，前端守卫据此断言：
  - stable：目录里**必须**有键（缺了就是英文界面漏中文）；
  - dynamic：目录里**不许**有键（有键就会盖掉带细节的中文，属于退化）。

跑法：
    python3 scripts/i18n/diagnostics.py            # 写 json
    python3 scripts/i18n/diagnostics.py --check    # 只比对（守卫用）
"""
from __future__ import annotations

import ast
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "app"
OUT = pathlib.Path(__file__).with_name("diagnostics_codes.json")


def _scan() -> dict[str, dict[str, dict]]:
    per: dict[str, dict[str, set]] = {"template": {}, "validate": {}}
    for path in sorted(APP.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            kw = {k.arg: k.value for k in node.keywords}
            if fn == "TemplateRenderError":
                code = node.args[0] if node.args else None
                msg = node.args[1] if len(node.args) > 1 else None
                bucket = "template"
            elif "code" in kw and "message" in kw:
                code, msg, bucket = kw["code"], kw["message"], "validate"
            else:
                continue
            if not (isinstance(code, ast.Constant) and isinstance(code.value, str)):
                continue
            texts = per[bucket].setdefault(code.value, {"const": set(), "dynamic": 0})
            if isinstance(msg, ast.Constant) and isinstance(msg.value, str):
                texts["const"].add(msg.value)
            else:
                texts["dynamic"] += 1
    out: dict[str, dict[str, dict]] = {"template": {}, "validate": {}}
    for bucket, codes in per.items():
        for code, info in sorted(codes.items()):
            stable = info["dynamic"] == 0 and len(info["const"]) == 1
            entry: dict[str, object] = {
                "stable": stable,
                "sites": len(info["const"]) + info["dynamic"],
            }
            # 中文原文一并带出去：前端守卫拿它当**期望值**逐字比对渲染结果
            # （只断言"键存在"抓不到"键在、但文案被改错"）。
            if stable:
                entry["zh"] = next(iter(info["const"]))
            out[bucket][code] = entry
    return out


def main() -> int:
    data = _scan()
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT} 已过期 —— 请跑 python3 scripts/i18n/diagnostics.py", file=sys.stderr)
            return 1
        print(f"诊断码清单与源码一致（template {len(data['template'])} / validate {len(data['validate'])}）")
        return 0
    OUT.write_text(text)
    stable = sum(1 for b in data.values() for v in b.values() if v["stable"])
    print(f"template {len(data['template'])} / validate {len(data['validate'])}，可按键翻译 {stable} 条 → {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
