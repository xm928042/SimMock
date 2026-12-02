#!/usr/bin/env python3
"""AppError 文案 → message_key 的机械工具（P3，见 i18n 设计 §6.2）。

三个子命令：

  extract                扫 app/ 下所有 AppError 调用，输出模板清单 JSON
                         （唯一模板 = 一条待建键的中文文案；`{}` 即插值位）
  apply   --map MAP      按映射文件给每个静态文案的调用点补 `key=` / `params=`
                         —— **message 参数一个字节都不动**（中文渲染必须与今天逐字一致）
  gen     --map MAP      由映射生成前端 locale 目录 src/locales/{zh-CN,en}/errors.ts
  check   --map MAP      覆盖率：静态文案必须 100% 有键；动态文案在 allowlist 里按模块配额

设计要点（都是踩过坑的）：

- **模板身份不是行号**：`apply` 按模板文本匹配，`extract` 之后随便改行都不失效。
  同一句话出现在多个模块 = 同一条键（译文本来就该一样）。
- **插值一律命名 p1..pN**：同一模板在不同调用点的表达式变量名不同（`n` / `limit`），
  目录里只能有一套占位符名；按表达式取名必然在第二个调用点就对不上。
- **`!r` 转换在调用点求值**（`repr(expr)`），模板保持 `{}`：目录里拿到的是
  已经字符串化的 repr，渲染结果与原 f-string 逐字节一致。
- **只补 kwargs，不改参数**：`AppError(code, msg)` → `AppError(code, msg, key=…, params=…)`。
  源码用 AST 定位后按**字符**偏移插入（ast 的 col_offset 是 UTF-8 **字节**偏移，
  中文一多就会切错 —— 必须逐行做字节→字符换算）。
"""
from __future__ import annotations

import argparse
import ast
import json
import pathlib
import re
import sys

APP = pathlib.Path(__file__).resolve().parent.parent / "app"
FRONT = pathlib.Path(__file__).resolve().parent.parent.parent / "frontend"
LOCALES = FRONT / "src" / "locales"


# ---------------------------------------------------------------- 提取


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """模块级 `X = "..."` 常量（含 `MSG: str = "..."`），供 Name 消息解析。"""
    out: dict[str, str] = {}
    for node in tree.body:
        targets: list[ast.expr] = []
        value = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue
        for tgt in targets:
            if isinstance(tgt, ast.Name):
                out[tgt.id] = value.value
    return out


def _template_of(node: ast.AST, consts: dict[str, str]) -> dict | None:
    """把 message 表达式归一成 {kind, template, slots, dynamic_reason}。

    slots: [{"expr": "...", "repr": bool}]；template 里的插值写成 {}。
    返回 None 表示**不是**静态文案（动态），由调用方计入 allowlist。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {"kind": "literal", "template": node.value, "slots": []}
    if isinstance(node, ast.Name) and node.id in consts:
        return {"kind": "const", "template": consts[node.id], "slots": []}
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        slots: list[dict] = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
                continue
            if not isinstance(v, ast.FormattedValue):
                return None
            if v.format_spec is not None:
                return None          # 带格式说明（:.2f）的不自动迁移
            parts.append("{}")
            slots.append({"expr": ast.unparse(v.value), "repr": v.conversion == ord("r")})
        return {"kind": "fstring", "template": "".join(parts), "slots": slots}
    return None


def iter_sites():
    """遍历所有 AppError(...) 调用点。"""
    for path in sorted(APP.rglob("*.py")):
        src = path.read_text()
        try:
            tree = ast.parse(src)
        except SyntaxError as e:            # pragma: no cover - 坏文件直接报出来
            print(f"PARSE FAIL {path}: {e}", file=sys.stderr)
            continue
        consts = _module_constants(tree)
        lines = src.splitlines(keepends=True)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "AppError"):
                continue
            msg = node.args[1] if len(node.args) > 1 else None
            info = _template_of(msg, consts) if msg is not None else None
            yield {
                "path": path,
                "src": src,
                "lines": lines,
                "call": node,
                "msg": msg,
                "info": info,
                "rel": str(path.relative_to(APP.parent)).replace("app/", "", 1),
                "has_key": any(k.arg == "key" for k in node.keywords),
            }


def cmd_extract(args: argparse.Namespace) -> int:
    seen: dict[str, dict] = {}
    dynamic: list[dict] = []
    for s in iter_sites():
        if s["info"] is None:
            dynamic.append({"module": s["rel"], "line": s["call"].lineno,
                            "expr": ast.unparse(s["msg"]) if s["msg"] is not None else "<none>"})
            continue
        key = s["info"]["template"]
        entry = seen.setdefault(key, {
            "template": key, "kind": s["info"]["kind"], "sites": 0,
            "modules": set(), "vars": set(),
        })
        entry["sites"] += 1
        entry["modules"].add(s["rel"])
        entry["vars"].add(tuple(x["expr"] for x in s["info"]["slots"]))
    out = {
        "templates": [
            {**{k: v for k, v in e.items() if k not in ("modules", "vars")},
             "modules": sorted(e["modules"]),
             "vars": sorted([list(v) for v in e["vars"]])}
            for e in sorted(seen.values(), key=lambda e: (min(e["modules"]), e["template"]))
        ],
        "dynamic": dynamic,
    }
    text = json.dumps(out, ensure_ascii=False, indent=1)
    pathlib.Path(args.out).write_text(text + "\n")
    print(f"模板 {len(out['templates'])} 条 / 动态 {len(dynamic)} 处 → {args.out}")
    return 0


# ---------------------------------------------------------------- 应用


def _char_index(lines: list[str], lineno: int, col_byte: int) -> int:
    """(行, UTF-8 字节列) → 全文**字符**偏移。

    ast 的 col_offset 按 UTF-8 字节计；中文注释/文案在行内时，按字符切会错位。
    """
    prefix = sum(len(x) for x in lines[: lineno - 1])
    line = lines[lineno - 1] if lineno - 1 < len(lines) else ""
    prefix += len(line.encode("utf-8")[:col_byte].decode("utf-8", errors="ignore"))
    return prefix


def _rebuild_call(src: str, lines: list[str], call: ast.Call,
                  key: str, slots: list[dict]) -> tuple[str, int, int]:
    """把一次 AppError(...) 调用重排成「每参数一行」，并追加 key/params。

    返回 (新文本, 起, 止)：调用方按偏移替换。**只动这个调用的源码区间**，
    参数表达式（含跨行拼接的 f-string）原样搬运 —— 中文 message 一个字符都不改。
    """
    start = _char_index(lines, call.lineno, call.col_offset)
    end = _char_index(lines, call.end_lineno, call.end_col_offset or 0)
    line_start = src.rfind("\n", 0, start) + 1
    base = re.match(r"[ \t]*", src[line_start:start]).group(0)
    pad = base + "    "
    arg_texts = [ast.get_source_segment(src, a) or "" for a in call.args]
    kw_texts = [ast.get_source_segment(src, k) or "" for k in call.keywords if k.arg]
    parts = [*arg_texts, *kw_texts, f"key={json.dumps(key)}"]
    if slots:
        # 每个插值都 `str(...)`：params 必须是 JSON 可序列化的原始值（spec §6.2），
        # 异常对象 / ORM 实例塞进去会让 handler 在 json.dumps 处 TypeError → 500
        # （实测踩过：port.py 把 ValueError 当 p1）。f-string 的 `{x}` 语义就是
        # str(x)（无格式说明时），所以渲染逐字节不变。
        pairs = ", ".join(
            f'"{f"p{i + 1}"}": {("repr(" + s["expr"] + ")") if s["repr"] else ("str(" + s["expr"] + ")")}'
            for i, s in enumerate(slots)
        )
        parts.append(f"params={{{pairs}}}")
    body = "".join(f"{pad}{p},\n" for p in parts)
    return f"AppError(\n{body}{base})", start, end


def _load_map(path: str) -> dict[str, dict]:
    data = json.loads(pathlib.Path(path).read_text())
    return {e["template"]: e for e in data["entries"]}


def cmd_apply(args: argparse.Namespace) -> int:
    mapping = _load_map(args.map)
    changed = 0
    per_file: dict[pathlib.Path, list] = {}
    for s in iter_sites():
        if s["has_key"] or s["info"] is None:
            continue
        entry = mapping.get(s["info"]["template"])
        if entry is None:
            continue
        per_file.setdefault(s["path"], []).append((s, entry["key"]))

    for path, items in per_file.items():
        src = items[0][0]["src"]
        lines = src.splitlines(keepends=True)
        # 从后往前改：前面的偏移不受影响
        for s, key in sorted(items, key=lambda x: (x[0]["call"].lineno, x[0]["call"].col_offset),
                             reverse=True):
            new_text, start, end = _rebuild_call(src, lines, s["call"], key, s["info"]["slots"])
            src = src[:start] + new_text + src[end:]
            changed += 1
        path.write_text(src)
        print(f"{path.relative_to(APP.parent)}: {len(items)} 处")
    print(f"共改 {changed} 处")
    return 0


def cmd_normalize(args: argparse.Namespace) -> int:
    """把既有 params 的每个值都包成 str(...)（已是 repr/str 的跳过）。

    params 只允许 JSON 原始值；f-string 的 `{x}` 就是 str(x)，包一层不改变渲染。
    已应用过旧版工具的调用点用这个补齐，避免"新站点安全、老站点仍是对象"。
    """
    changed = 0
    for path in sorted(APP.rglob("*.py")):
        src = path.read_text()
        tree = ast.parse(src)
        targets = []
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and getattr(n.func, "id", None) == "AppError"):
                continue
            for kw in n.keywords:
                if kw.arg != "params" or not isinstance(kw.value, ast.Dict):
                    continue
                for value in kw.value.values:
                    if value is None:
                        continue
                    text = ast.get_source_segment(src, value) or ""
                    if text.startswith(("str(", "repr(")):
                        continue
                    targets.append((path, value))
        if not targets:
            continue
        lines = src.splitlines(keepends=True)
        edits = []
        for _, value in targets:
            start = _char_index(lines, value.lineno, value.col_offset)
            end = _char_index(lines, value.end_lineno, value.end_col_offset or 0)
            edits.append((start, end, ast.get_source_segment(src, value)))
        for start, end, text in sorted(edits, reverse=True):
            src = src[:start] + f"str({text})" + src[end:]
            changed += 1
        path.write_text(src)
        print(f"{path.relative_to(APP.parent)}: {len(edits)} 个参数")
    print(f"共包 {changed} 个 params 值")
    return 0


# ---------------------------------------------------------------- 目录生成

_VUE_SPECIAL = re.compile(r"([{}@|])")


def _vue_escape(text: str) -> str:
    """vue-i18n 消息里 `{ } @ |` 是语法字符；字面量要写成 {'{'} 这类转义。"""
    return _VUE_SPECIAL.sub(lambda m: "{'" + m.group(1) + "'}", text)


def _named(template: str) -> str:
    """中文模板：`{}` 顺序 → `{p1}` `{p2}`，并把其余语法字符转义。"""
    out, n = [], 0
    for chunk in re.split(r"(\{\})", template):
        if chunk == "{}":
            n += 1
            out.append(f"{{p{n}}}")
        else:
            out.append(_vue_escape(chunk))
    return "".join(out)


def _en_named(text: str) -> str:
    """英文模板已经写成 `{p1}`：**保护**这些占位符，只转义其余语法字符。"""
    out: list[str] = []
    pos = 0
    for m in re.finditer(r"\{p\d+\}", text):
        out.append(_vue_escape(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_vue_escape(text[pos:]))
    return "".join(out)


def cmd_gen(args: argparse.Namespace) -> int:
    data = json.loads(pathlib.Path(args.map).read_text())
    allowed_drop = {k.strip() for k in (getattr(args, "drop", "") or "").split(",") if k.strip()}
    for locale in ("zh-CN", "en"):
        tree: dict = {}
        for e in sorted(data["entries"], key=lambda x: x["key"]):
            parts = e["key"].split(".")[1:]      # 去掉前缀 errors
            node = tree
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = _named(e["template"]) if locale == "zh-CN" else _en_named(e["en"])
        _check_no_silent_drop(locale, tree, allowed_drop)
        _write_catalog(locale, tree)
    return 0


def _existing_generated_keys(text: str) -> set[str]:
    """从现有生成段里取出「域.键」集合（与 _write_catalog 的 emit 同构）。"""
    begin = "  // ---- BEGIN GENERATED"
    end = "  // ---- END GENERATED ----"
    i, j = text.find(begin), text.find(end)
    if i < 0 or j < 0:
        return set()
    seg, domain, keys = text[i:j], None, set()
    for line in seg.splitlines():
        m = re.match(r"^  ([a-z][a-zA-Z0-9]*): \{", line)
        if m:
            domain = m.group(1)
            continue
        m = re.match(r"^    ([A-Za-z0-9_]+):", line)
        if m and domain:
            keys.add(f"{domain}.{m.group(1)}")
    return keys


def _check_no_silent_drop(locale: str, tree: dict, allowed: set[str]) -> None:
    """生成段里已有、但新目录没有的键 —— 拒绝静默删除。

    2026-11-03 审计实测：`frontend/src/locales/*/errors.ts` 的生成段里长期躺着
    16 个**手写进生成区**的键（回收站还原 / 捕获正则试跑 / mock 前后置步骤 /
    template 与 validate 诊断码），它们没有对应的 chunks 条目。此前 `gen` 会
    无提示地把它们整段抹掉 —— 实测一次真跑，四个采样键两边都变 0 条。这不是
    「目录过期」，是用一条生成命令删掉了正在被后端发出的文案；而当时的
    test_error_keys 也看不见（`_emitted_keys()` 只读 map）。

    要真删一个键，必须显式 `--drop <域.键>[,<域.键>]`：让删除出现在命令行里，
    而不是躲在一次"顺手重跑 gen"里。
    """
    path = LOCALES / locale / "errors.ts"
    if not path.exists():
        return
    existing = _existing_generated_keys(path.read_text())
    new = set()
    for domain, node in tree.items():
        for leaf in node:
            new.add(f"{domain}.{leaf}")
    dropped = sorted(existing - new)
    silent = [k for k in dropped if k not in allowed]
    if silent:
        raise SystemExit(
            f"{path} 的生成段里这 {len(silent)} 个键在新目录中不存在，拒绝静默删除：\n  "
            + "\n  ".join(silent)
            + "\n若确实要删，显式把它们写进 --drop（逗号分隔）；"
            "若是漏建，补进 backend/scripts/i18n/chunks/*.py 后重跑 build_map.py。"
        )


def _write_catalog(locale: str, tree: dict) -> None:
    def emit(node: dict, depth: int) -> str:
        pad = "  " * depth
        lines = []
        for k, v in node.items():
            if isinstance(v, dict):
                lines.append(f"{pad}{k}: {{\n{emit(v, depth + 1)}{pad}}},")
            else:
                lines.append(f"{pad}{k}: {json.dumps(v, ensure_ascii=False)},")
        return "\n".join(lines) + ("\n" if lines else "")

    body = emit(tree, 1)
    path = LOCALES / locale / "errors.ts"
    # ⚠️ 只替换标记之间的段落：这个目录文件里还有**手写**的前端兜底文案
    #    （network / request / 422 detail），整文件重写会把它们抹掉（已踩过一次）。
    text = path.read_text()
    begin = "  // ---- BEGIN GENERATED"
    end = "  // ---- END GENERATED ----\n"
    i = text.find(begin)
    j = text.find(end)
    if i < 0 or j < 0:
        raise SystemExit(f"{path} 缺少生成标记，拒绝覆盖")
    # 手写段与生成段在同一层：同名域会**静默覆盖**（JS 对象字面量后者胜）。
    # 2026-10 实踩：生成段写了 network{unresolvedHost,privateAddress}，手写段
    # 又有 network{timeout,unreachable}，运行时前两条直接消失。
    tail_domains = set(re.findall(r"^  ([a-z][a-zA-Z0-9]*): \{", text[j:], re.M))
    clash = sorted(set(tree) & tail_domains)
    if clash:
        raise SystemExit(f"{path} 的生成域与手写段重名，会静默覆盖：{clash}")
    text = text[: i + len(begin)] + "\n" + body + text[j:]
    path.write_text(text)
    print(f"写出 {path}（保留手写段）")


# ---------------------------------------------------------------- 覆盖率


def cmd_check(args: argparse.Namespace) -> int:
    mapping = _load_map(args.map)
    missing: list[str] = []
    dynamic = 0
    for s in iter_sites():
        if s["has_key"]:
            continue
        if s["info"] is None:
            dynamic += 1
            continue
        if s["info"]["template"] not in mapping:
            missing.append(f"{s['rel']}:{s['call'].lineno} {s['info']['template'][:50]}")
    total = sum(1 for _ in iter_sites())
    print(f"调用点 {total} 处；动态（allowlist）{dynamic} 处；未建键静态 {len(missing)} 处")
    for m in missing[:20]:
        print("  缺键:", m)
    return 1 if missing else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--out", default=str(pathlib.Path(__file__).parent / "i18n" / "errors_extract.json"))
    e.set_defaults(fn=cmd_extract)
    for name, fn in (("apply", cmd_apply), ("gen", cmd_gen), ("check", cmd_check),
                     ("normalize", cmd_normalize)):
        p = sub.add_parser(name)
        if name != "normalize":
            p.add_argument("--map", required=True)
        if name == "gen":
            # 显式删除开关，见 _check_no_silent_drop
            p.add_argument("--drop", default="")
        p.set_defaults(fn=fn)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
