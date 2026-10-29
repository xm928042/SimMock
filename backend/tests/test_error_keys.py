"""错误键棘轮：AppError 的静态文案必须带 key，且 params 与占位符一一对应。

为什么是棘轮（而不是"跑一次检查"）：P3 迁移是一个文件一个文件改的，
只要没有守卫，下一个新写的 `raise AppError(CODE, "新文案")` 就会悄悄回到
"只有中文、英文界面显示中文"的老路。本文件把"未建键静态 0 处"钉在测试里。

跑法：pytest tests/test_error_keys.py --noconftest（不依赖 MySQL）
"""
from __future__ import annotations

import ast
import importlib.util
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
