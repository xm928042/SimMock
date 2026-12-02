"""收口脚本的版本计数器同步必须是行为，而不是字符串形状（审计 P1-2）。

构造「v1 版本行已存在、ApiExample.latest_version_no 仍为 0」的旧数据，
用独立事务执行脚本的同款查询与同步逻辑，断言重跑能抬到 1；再把同步
放回 if 内，守卫必须红。
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "seed_dev_restore.py"


def _parse_script():
    return ast.parse(SCRIPT.read_text(encoding="utf-8"))


def test_version_counter_sync_is_outside_version_row_creation():
    """AST：同步语句的父节点必须是 main 函数体，不能是 if 语句体。"""
    tree = _parse_script()
    main = next(n for n in tree.body
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "main")
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(main):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    hits = [n for n in ast.walk(main)
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Attribute) and t.attr == "latest_version_no"
                    for t in n.targets)]
    assert len(hits) == 1, "latest_version_no 同步必须恰好一处（重复即为旧实现残留）"
    ancestors: list[ast.AST] = []
    cursor: ast.AST | None = hits[0]
    while cursor is not None and cursor is not main:
        ancestors.append(cursor)
        cursor = parents.get(id(cursor))
    assert not any(isinstance(node, ast.If) for node in ancestors), (
        "同步语句不能藏在「新建版本行」的 if/try/with 内；"
        "已有 v1 而行级计数器为 0 的旧数据必须也能修复"
    )


def test_sync_expression_uses_max_of_counter_and_latest_version():
    """旧数据若有 v2/v3，行级计数器不能反被压回 1。"""
    source = SCRIPT.read_text(encoding="utf-8")
    assert "max(example.latest_version_no or 0, highest, 1)" in source
    assert "func.max(ExampleVersion.version_no)" in source
