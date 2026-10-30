"""把「手工签票」的测试从 c4_payload_digest 迁到 template_payload_digest。

审计 I-4 之后，C4/C5 的票据摘要里含**被覆盖的那一版**，服务端 verify 时会
带上当前库内旧值重算。测试里手工 `issue_token(c4_payload_digest(payload))`
签出来的票因此对不上——必须改用 `template_payload_digest(payload, ex)`。

只改**调用了 confirm_and_apply_template 的函数内部**的签票行：C6（建项目）
与 C7（删除）仍走旧口径；C8 的 SQL 票据（confirm_and_apply_sql_operation）
也不动，改错会让它们真的失配。

默认 dry-run，`--apply` 才落盘；每条改动打印出来供人工过目。

⚠️ 一次性脚本：2026-10-31 已在当时的工作区执行完毕（17 处 + 4 处函数内
导入）。重跑前请先 dry-run 核对；它的筛选是**文本级**的（函数体内出现
confirm_and_apply_template），不是 AST 调用关系——只在注释里提到该函数、
实际签的是 C6/C7 票的函数会被误改。零改动或需人工判断时脚本会非零退出，
不会假装成功。
"""
from __future__ import annotations

import pathlib
import re
import sys

#: 相对本脚本定位 backend/，从仓库根跑也不会静默跳过全部文件。
BACKEND = pathlib.Path(__file__).resolve().parents[1]
FILES = [
    "tests/test_ai_assistant_c4_apply.py",
    "tests/test_ai_assistant_c5_c8.py",
    "tests/test_ai_assistant_c6_c7_routes.py",
]

#: 函数边界：顶格的 def / async def
_DEF = re.compile(r"^(?:async )?def (\w+)\(", re.M)
#: 签票调用：允许 issue_token( 与 c4_payload_digest( 跨行（c6_c7_routes 就是两行写法）
_ISSUE = re.compile(r"issue_token\(\s*c4_payload_digest\((\w+)\)", re.S)
_EXAMPLE_ID = re.compile(r"example_id=(\w+)\.id")
#: 括号形式的 import 块（顶格 from ... import ( ... 顶格 )）
_IMPORT_BLOCK = re.compile(r"^(from [\w.]+ import \(\n)(.*?)^\)", re.M | re.S)


def _spans(text: str) -> list[tuple[str, int, int]]:
    hits = [(m.group(1), m.start()) for m in _DEF.finditer(text)]
    out = []
    for k, (name, i) in enumerate(hits):
        end = hits[k + 1][1] if k + 1 < len(hits) else len(text)
        out.append((name, i, end))
    return out


def _add_import(text: str) -> tuple[str, int]:
    """给每个「导入了 c4_payload_digest 但没导入 template_payload_digest」的块补一行。

    缩进跟着命中的那一行走：c6_c7_routes 有 4 处**函数内** 8 空格导入块，
    写死 4 空格会插出 IndentationError，且只补第一处会让其余三处 NameError
    （审计实测）。
    """
    added = 0

    def _fix(m: re.Match) -> str:
        nonlocal added
        body = m.group(2)
        if "c4_payload_digest," not in body or "template_payload_digest," in body:
            return m.group(0)
        new_body, n = re.subn(
            r"^([ \t]*)c4_payload_digest,\s*$",
            lambda mm: (f"{mm.group(1)}c4_payload_digest,\n"
                        f"{mm.group(1)}template_payload_digest,"),
            body, count=1, flags=re.M,
        )
        if n:
            added += 1
        return m.group(1) + new_body + ")"

    return _IMPORT_BLOCK.sub(_fix, text), added


def main(apply: bool) -> int:
    total = 0
    imports = 0
    pending: dict[pathlib.Path, str] = {}
    for rel in FILES:
        p = BACKEND / rel
        if not p.exists():
            print(f"跳过（不存在）：{rel}")
            continue
        text = p.read_text(encoding="utf-8")
        pieces, cursor = [], 0
        for name, start, end in _spans(text):
            if "confirm_and_apply_template" not in text[start:end]:
                continue
            body = text[start:end]
            ex_vars = sorted(set(_EXAMPLE_ID.findall(body)))
            if not ex_vars:
                continue
            if len(ex_vars) > 1:
                # 猜一个变量继续改，等于把「可能签错示例」的票写进测试里。
                print(f"  [需人工] {rel} {name}: 多个示例变量 {ex_vars}，已中止")
                return 2

            def _sub(m: re.Match, _ex=ex_vars, _name=name, _rel=rel) -> str:
                nonlocal total
                var = m.group(1)
                total += 1
                print(f"  {_rel} {_name}: {var} -> ({var}, {_ex[0]})")
                return f"issue_token(template_payload_digest({var}, {_ex[0]})"

            new_body = _ISSUE.sub(_sub, body)
            if new_body == body:
                continue
            pieces.append(text[cursor:start])
            pieces.append(new_body)
            cursor = end
        if pieces:
            pieces.append(text[cursor:])
            out = "".join(pieces)
            if "template_payload_digest(" in out:
                out, n = _add_import(out)
                imports += n
            pending[p] = out
            if apply:
                p.write_text(out, encoding="utf-8")
            else:
                print(f"  （dry-run 未写入 {rel}）")
    print(f"\n共 {total} 处签票，{imports} 处导入" + ("，已写入" if apply else "，dry-run"))
    if total == 0:
        # 0 处改动几乎总是「在错误的目录跑」或「代码已经迁过」，不是成功。
        print("没有可迁移的调用点：请确认在 backend/ 下运行、且树是迁移前的版本")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main("--apply" in sys.argv))
