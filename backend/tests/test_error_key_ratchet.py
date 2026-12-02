"""无键 AppError 棘轮（设计 §10「错误键覆盖」的落地版，此前只有静态一条）。

为什么需要这个文件：`test_error_keys.py` 钉的是「未建键**静态**文案 0 处」，
但 32 处**动态**文案（`str(e)` / 变量 / f-string）没有任何棘轮。设计 §10 把
这一类写成「AST 统计无键 AppError 数量 ≤ 阈值 → scripts/error-key-coverage.py」，
该脚本一直不存在，于是这 32 处既不会被发现、也不会被阻止增长。

2026-10-29 审计实测过它的代价：`routers/bank.py:1561` 的
`value_size_message(...)` 是固定中文，英文界面稳定显示中文
（`变量「big」的值超长：…`）；`routers/bank.py:960` 的 SQL 上游占位提示同理。
两条都在高频保存/试运行路径上，且相邻键（`errors.capture.*`）早已存在 ——
不是"没键可复用"，是漏挂。

判据为什么不是"总数 ≤ 32"：删一个旧的、加一个新的，总数不变就绕过了。
所以按 **module + message 表达式原文（ast.unparse 归一化，不受换行/格式影响）**
记基线，集合只能缩小、不能变大；同文件同表达式的重复项用序号消歧。

跑法：pytest tests/test_error_key_ratchet.py --noconftest（不依赖 MySQL）
"""
from __future__ import annotations

import ast
import importlib.util
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "i18n" / "keyless_baseline.json"


def _load_tool():
    spec = importlib.util.spec_from_file_location("i18n_errors", ROOT / "scripts/i18n_errors.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _current() -> list[str]:
    """当前所有无键 AppError 调用点的稳定标识。

    ⚠️ 解析失败必须**炸**，不能跳过。`iter_sites()` 对语法错误的文件只往 stderr
    print 一行 `PARSE FAIL` 然后 `continue` —— 那个文件里的所有无键点会从结果里
    静默消失，而"条目消失"在下面的判据里恰恰是好事的方向（棘轮只查新增）。
    于是"把某文件的缩进改坏"就能让它的全部无键点免责。变异验证实测过这条：
    给 bank.py 注入一行缩进错的 raise，无键数从 32 掉到 27，守卫**照样全绿**。
    """
    mod = _load_tool()
    out: list[str] = []
    for s in mod.iter_sites():
        if s["has_key"]:
            continue
        expr = ast.unparse(s["msg"]) if s["msg"] is not None else "<无 message 参数>"
        out.append(f"{s['rel']}::{expr}")
    # 同 module+expr 可能多处（如 25 个 str(e)）：用出现次数消歧，保证标识唯一
    seen: dict[str, int] = {}
    ids: list[str] = []
    for item in out:
        seen[item] = seen.get(item, 0) + 1
        ids.append(f"{item}#{seen[item]}")
    return sorted(ids)


def _all_app_files_parse() -> list[str]:
    """返回解析失败的文件列表（空 = 全部可解析）。"""
    bad: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        try:
            ast.parse(path.read_text(encoding="utf8"))
        except SyntaxError as e:
            bad.append(f"{path.relative_to(ROOT)}: {e}")
    return bad


def test_baseline_file_exists() -> None:
    assert BASELINE.exists(), (
        f"{BASELINE} 缺失。新建基线的办法：跑 "
        "python3 -c \"import json,pathlib;from tests.test_error_key_ratchet import _current;"
        "pathlib.Path('scripts/i18n/keyless_baseline.json').write_text("
        "json.dumps({'keyless': _current()}, ensure_ascii=False, indent=2))\""
    )


def test_every_app_file_parses() -> None:
    """前置条件：任何一个 app/**/*.py 解析失败，下面的棘轮就不可信（见 _current）。"""
    bad = _all_app_files_parse()
    assert not bad, (
        f"{len(bad)} 个后端文件语法错误，键覆盖统计会静默漏掉它们：\n  " + "\n  ".join(bad)
    )


def test_keyless_set_does_not_grow() -> None:
    base = set(json.loads(BASELINE.read_text(encoding="utf8"))["keyless"])
    cur = set(_current())
    added = sorted(cur - base)
    assert not added, (
        f"新增 {len(added)} 处无键 AppError（英文界面会掉中文，除非它是设计 §13 "
        "allowlist 里的服务端文本）。逐条给它加 key= 与 params，或确认属于 allowlist "
        "后连同理由写进 docs/i18n/allowlist.md 并更新本基线：\n  "
        + "\n  ".join(added)
    )


def test_baseline_has_no_stale_entries() -> None:
    """基线条目消失 = 有人建了键（好事），或**文件被改坏了**（坏事，见 _current）。

    所以这里不能只 skip：条目消失要让维护者删基线，同时"消失的条数"必须与
    "解析失败的文件数"对得上 —— 对不上就说明是静默漏统计，不是真建了键。
    """
    base = json.loads(BASELINE.read_text(encoding="utf8"))["keyless"]
    cur = set(_current())
    gone = sorted(set(base) - cur)
    if not gone:
        return
    broken = _all_app_files_parse()
    detail = "\n  ".join(gone)
    if broken:
        pytest.fail(
            f"基线有 {len(gone)} 条不存在，**且**有 {len(broken)} 个文件解析失败 —— "
            "先修语法再判断这些条目是不是真建了键（解析失败会让整个文件的无键点"
            "从统计里消失）：\n  解析失败：\n    "
            + "\n    ".join(broken)
            + f"\n  消失的条目：\n    {detail}"
        )
    pytest.skip(
        f"基线有 {len(gone)} 条已不存在（说明那几处已建键）：从 keyless_baseline.json "
        f"删掉它们\n  {detail}"
    )
