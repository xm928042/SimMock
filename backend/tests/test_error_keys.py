"""错误键棘轮：AppError 的静态文案必须带 key，且 params 与占位符一一对应。

为什么是棘轮（而不是"跑一次检查"）：P3 迁移是一个文件一个文件改的，
只要没有守卫，下一个新写的 `raise AppError(CODE, "新文案")` 就会悄悄回到
"只有中文、英文界面显示中文"的老路。本文件把"未建键静态 0 处"钉在测试里。

跑法：pytest tests/test_error_keys.py --noconftest（不依赖 MySQL）
"""
from __future__ import annotations

import ast
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERRORS_MAP = ROOT / "scripts" / "i18n" / "errors_map.json"
KEY_RE = re.compile(r"^errors\.[a-z][a-zA-Z0-9]*\.[a-z][a-zA-Z0-9]*$")


def _load_tool():
    spec = importlib.util.spec_from_file_location("i18n_errors", ROOT / "scripts/i18n_errors.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sites():
    tool = _load_tool()
    return tool, list(tool.iter_sites())


def test_every_static_apperror_site_has_a_key():
    _tool, sites = _sites()
    missing = [
        f"{s['rel']}:{s['call'].lineno} {s['info']['template'][:60]}"
        for s in sites
        if s["info"] is not None and not s["has_key"]
    ]
    assert not missing, "有静态文案没建 key：\n" + "\n".join(missing)


def test_keys_are_two_levels_under_errors():
    """目录生成器按 `errors.<domain>.<reason>` 嵌套；多一段就换一层结构，前端查不到。"""
    tool, sites = _sites()
    bad = []
    for s in sites:
        keys = [k for k in s["call"].keywords if k.arg == "key"]
        for k in keys:
            if not (isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)):
                bad.append(f"{s['rel']}:{s['call'].lineno} key 不是字符串常量")
            elif not KEY_RE.match(k.value.value):
                bad.append(f"{s['rel']}:{s['call'].lineno} key={k.value.value!r}")
    assert not bad, "key 形状不合规：\n" + "\n".join(bad)


def test_params_names_match_placeholders_exactly():
    """params 少一个 → 英文模板里留下 `{p2}` 原文；多一个 → 死参数没人读。

    工具**能**保证自己写出的调用点是对的，但手写的补丁不会：这里按
    f-string 的 `{}` 个数反推 p1..pN，与 params 的键集合比。
    """
    _tool, sites = _sites()
    bad = []
    for s in sites:
        if s["info"] is None:
            continue  # 动态文案（allowlist），没有占位符信息
        holes = {f"p{i + 1}" for i in range(len(s["info"]["slots"]))}
        params = next((k for k in s["call"].keywords if k.arg == "params"), None)
        if params is None:
            if holes:
                bad.append(f"{s['rel']}:{s['call'].lineno} 缺 params（模板有 {len(holes)} 个占位）")
            continue
        if not isinstance(params.value, ast.Dict):
            bad.append(f"{s['rel']}:{s['call'].lineno} params 不是字面量字典")
            continue
        names = {
            k.value for k in params.value.keys
            if isinstance(k, ast.Constant) and isinstance(k.value, str)
        }
        if names != holes:
            bad.append(f"{s['rel']}:{s['call'].lineno} params={sorted(names)} 期望 {sorted(holes)}")
    assert not bad, "params 与占位符不匹配：\n" + "\n".join(bad)


def test_errors_map_is_up_to_date_with_chunks():
    """守卫复跑**真构建器**（--check），而不是在测试里抄一份合并逻辑。"""
    proc = subprocess.run(
        [sys.executable, "scripts/i18n/build_map.py", "--check"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_errors_map_keys_are_unique():
    import json
    entries = json.loads(ERRORS_MAP.read_text())["entries"]
    keys = [e["key"] for e in entries]
    assert len(keys) == len(set(keys)), "errors_map.json 有重复 key"


def test_diagnostics_inventory_is_up_to_date():
    """诊断码清单（TemplateRenderError / ValidateIssue）同样复跑真脚本。"""
    proc = subprocess.run(
        [sys.executable, "scripts/i18n/diagnostics.py", "--check"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


# ---------------------------------------------------------------------------
# 后端**实际发出**的键，前端必须都能翻译
#
# 上面的守卫全部以 `errors_map.json` 为输入，而那是 `iter_sites()` 的生成物。
# 手写的 JSONResponse（`app/errors.py` 的 500 兜底、`app/middleware/path_guard.py`）
# 不在 AST 扫描范围内，所以「键写进了响应体但前端目录里没有」这种错，
# 前面 6 条断言**结构上看不见** —— 2026-10-29 的对抗审计实测踩到：
# `errors.internal.unexpected` 英文界面掉中文，而 error-key-coverage 全绿。
#
# 本条的判据是**穷举源码里出现的所有 message_key 字面量**，与 errors_map.json
# 取并集，再逐个断言它在前端两侧目录里可解析。新增任何一种"绕过 AppError 的
# 错误响应"，只要带了 message_key 就会被这里看到。
# ---------------------------------------------------------------------------

_HANDWRITTEN_KEY_RE = re.compile(r"""["']message_key["']\s*:\s*["']([^"']+)["']""")


def _emitted_keys() -> set[str]:
    """源码里出现的全部 message_key：AST 生成的 + 手写 JSONResponse 的。"""
    keys = {e["key"] for e in json.loads(ERRORS_MAP.read_text())["entries"]}
    for path in sorted((ROOT / "app").rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        keys.update(_HANDWRITTEN_KEY_RE.findall(text))
    return keys


def _domain_block(blob: str, domain: str) -> str:
    """截取 `  <domain>: { ... },` 这一段（按花括号配平，不靠正则猜结尾）。

    为什么不能只按 leaf 名搜整文件：305 个键里有 11 组同名 leaf 跨域复用
    （15 个 `notFound`、3 个 `nameTaken`……）。按 leaf 搜的话，`errors.user.notFound`
    漏译会被 `errors.api.notFound` 的存在掩盖 —— 守卫看着全绿，英文界面照旧掉中文。
    """
    m = re.search(rf"^  {re.escape(domain)}: \{{", blob, re.M)
    if not m:
        return ""
    depth = 0
    for i in range(m.start(), len(blob)):
        if blob[i] == "{":
            depth += 1
        elif blob[i] == "}":
            depth -= 1
            if depth == 0:
                return blob[m.start():i + 1]
    return blob[m.start():]


def test_every_emitted_key_resolves_in_both_locales():
    frontend = ROOT.parent / "frontend" / "src" / "locales"
    missing: list[str] = []
    for key in sorted(_emitted_keys()):
        _, domain, leaf = key.split(".", 2)
        found_in = set()
        for lang in ("zh-CN", "en"):
            block = _domain_block((frontend / lang / "errors.ts").read_text(encoding="utf-8"), domain)
            if re.search(rf"^\s*{re.escape(leaf)}\s*:", block, re.M):
                found_in.add(lang)
        if found_in != {"zh-CN", "en"}:
            missing.append(f"{key}（缺 {'/'.join(sorted({'zh-CN', 'en'} - found_in))}）")
    assert not missing, (
        "后端会发出这些键，但前端目录里查不到 —— 英文界面会掉中文 message：\n  "
        + "\n  ".join(missing)
        + "\n修法：在 backend/scripts/i18n/chunks/*.py 里补一条，重跑 "
        "build_map.py 与 i18n_errors.py gen。"
    )
