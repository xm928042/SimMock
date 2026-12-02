"""鉴权收口守卫：锁后刷新身份的唯一入口纪律。

Round 5 的教训是同类缺陷有多个面（token 守卫、四个项目守卫、V2 授权、
删除执行器、reconcile、导入设置）。收口后：

- 底层 ``lock_user_current`` 只允许 ``app/deps.py`` 引用；
  其它模块用 ``refresh_actor_current`` / ``lock_project_and_refresh_actor``。
- 新增的 ``can_write_project(...)`` / ``assert_member(...)`` 调用必须显式
  传 ``current=``（静态假值 ``None`` / ``False`` / ``0`` / ``bool(0)`` 都算
  缺省）；只读预判点必须登记在 ``ALLOWLIST`` 并写明理由——让「新增写入口
  忘了当前读」从静默默认变成一次显式选择。
- ``assert_member_strict(..., fence=...)`` 只允许删除路径的 ``apply_delete``
  传（同事务先 S 后 X，两个删除方并发会成环）。

识别形态：直接调用、``from app.deps import X as Y`` 别名、同一函数内
``fn = X`` / ``fn = getattr(deps, "X")`` 的变量间接、``getattr`` 字符串。
局限（诚实声明）：本守卫只看调用形状，不证明「调用前确实持有项目锁」；
``current=`` 只在常量 / ``bool(常量)`` 时可静态求值，其余表达式（含三元）
仍按「运行时未知」放行；``__dict__`` / ``functools.partial`` / 跨函数传参
等更远的间接不在覆盖内。

跑法：``pytest tests/test_auth_lock_guard.py -q``（纯逻辑，不需要 MySQL）。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"

GUARDED_CALLS = {"can_write_project", "assert_member"}
LOCK_CALL = "lock_user_current"
STRICT_CALL = "assert_member_strict"
WATCHED_CALLS = GUARDED_CALLS | {LOCK_CALL, STRICT_CALL}

#: 删除路径唯一允许传 ``fence=`` 的调用点：project 目标的删除随后在
#: confirm_and_delete_targets 里直接取 Project X，这里先取 S 会成环。
FENCE_ALLOWED: set[tuple[str, str]] = {
    ("routers/ai_assistant.py", "apply_delete"),
}

#: 只读预判点：不持 Project 锁、无「等待锁期间撤销」窗口；写入执行面
#: 由各自的第一道守卫（authorize_step / require_* / assert_member_strict）
#: 在锁后当前读复核。新增条目必须写理由，禁止只加键。
ALLOWLIST: dict[tuple[str, str], str] = {
    ("routers/ai_assistant.py", "_step_form"):
        "表单选项下发（读面）：目标项目数据源/名称只下发给可写者；执行面由 authorize_step 锁后复核",
    ("services/ai_assistant/runner.py", "_sql_action"):
        "动作卡片生成前置（读面）：写入由 apply 守卫锁后复核",
    ("services/ai_assistant/runner.py", "_form_sql_action"):
        "动作卡片生成前置（读面）：写入由 apply 守卫锁后复核",
    ("services/ai_assistant/runner.py", "_template_action"):
        "动作卡片生成前置（读面）：写入由 apply 守卫锁后复核",
    ("services/ai_assistant/runner.py", "_pre_steps_action"):
        "动作卡片生成前置（读面）：写入由 apply 守卫锁后复核",
    ("services/ai_assistant/v2/clarification_options.py", "resource_options"):
        "澄清选项候选（读面）：不写库",
    ("services/ai_assistant/v2/followup_targets.py", "build_followup_targets"):
        "规划跟进候选（只读预判）：不持项目锁、不写业务；执行由 authorize_step 锁后当前读复核",
    ("services/ai_assistant/v2/followup_targets.py", "build_followup_project"):
        "规划跟进项目候选（只读预判）：不持项目锁、不写业务；执行由 authorize_step 锁后当前读复核",
    ("services/ai_assistant/v2/followup_targets.py", "build_session_created_apis"):
        "规划跟进同会话新建接口清单（只读预判）：不持项目锁、不写业务；执行由 authorize_step 锁后当前读复核",
    ("services/ai_assistant/v2/try_send_prefill.py", "materialize_try_send_defaults"):
        "规划期只读读取目标接口与示例补全 api.try_send 缺省参数（不持锁不写业务）；执行由 authorize_step 锁后当前读复核",
    ("services/ai_assistant/v2/replan.py", "_db_preflight"):
        "重规划预检报告（读面）：只产出 blocked/warning 文案",
    ("services/ai_assistant/v2/tools.py", "build_registry.update_api"):
        "工具执行期第二道校验：第一道 authorize_step 已在锁后当前读；此处为普通读不重复取锁",
    ("services/ai_assistant/v2/tools.py", "build_registry.try_send_api"):
        "工具执行期第二道校验：第一道 authorize_step 已在锁后当前读；此处为普通读不重复取锁",
    ("services/ai_assistant/v2/tools.py", "build_registry.create_directory"):
        "工具执行期第二道校验：第一道 authorize_step 已在锁后当前读；此处为普通读不重复取锁",
    ("services/ai_assistant/v2/tools.py", "build_registry.update_directory"):
        "工具执行期第二道校验：第一道 authorize_step 已在锁后当前读；此处为普通读不重复取锁",
    ("services/ai_assistant/v2/tools.py", "build_registry.update_template"):
        "工具执行期第二道校验：第一道 authorize_step 已在锁后当前读；此处为普通读不重复取锁",
    ("services/ai_assistant/v2/tools.py", "build_registry.validate_bank_operation_create"):
        "工具校验期（读面）：只做校验预览，不写库",
    ("services/ai_assistant/v2/tools.py", "build_registry.validate_bank_operation_update"):
        "工具校验期（读面）：只做校验预览，不写库",
    ("routers/apis.py", "example_hits"):
        "GET 读接口：无项目锁、无等待窗口",
    ("routers/apis.py", "get_api"):
        "GET 读接口：无项目锁、无等待窗口",
    ("routers/examples.py", "list_examples"):
        "GET 读接口：无项目锁、无等待窗口",
    ("routers/examples.py", "get_example"):
        "GET 读接口：无项目锁、无等待窗口",
    ("routers/examples.py", "_get_project_example_or_404"):
        "定位辅助：调用方为读路径；写入口另有 assert_member_strict",
    ("routers/examples.py", "match_test"):
        "诊断接口（require_member 语义）：不改配置",
    ("services/ai_assistant/v2/discovery.py", "_load_visible_project"):
        "V2 发现阶段只读探测（不持项目锁、不写库）：记录可写项目集合仅供规划推荐，写操作由 authorize_step 锁后当前读复核",
}


@dataclass(frozen=True)
class _Finding:
    """一条命中；``exemption_key`` 非空表示可由 ALLOWLIST 豁免（只读预判）。"""

    lineno: int
    func_name: str
    message: str
    exemption_key: tuple[str, str] | None = None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _static_truth(expr: ast.expr | None) -> bool | None:
    """常量与 ``bool(常量)`` 的运行时真值；无法静态求值返回 None。"""
    if expr is None:
        return None
    if isinstance(expr, ast.Constant):
        return bool(expr.value)
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "bool"
        and len(expr.args) == 1
        and not expr.keywords
    ):
        return _static_truth(expr.args[0])
    return None


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    """``from app.deps import can_write_project as cw`` → ``{"cw": "can_write_project"}``。"""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.asname and alias.name in WATCHED_CALLS:
                    aliases[alias.asname] = alias.name
    return aliases


def _getattr_name(node: ast.AST) -> str | None:
    """``getattr(deps, "can_write_project")`` → ``"can_write_project"``。"""
    if not isinstance(node, ast.Call):
        return None
    fn = node.func
    if not (isinstance(fn, ast.Name) and fn.id == "getattr"):
        return None
    if len(node.args) < 2:
        return None
    attr = node.args[1]
    if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
        return attr.value
    return None


def _resolve_expr(
    expr: ast.expr, aliases: dict[str, str], variables: dict[str, str],
) -> str | None:
    if isinstance(expr, ast.Name):
        return (
            aliases.get(expr.id)
            or variables.get(expr.id)
            or (expr.id if expr.id in WATCHED_CALLS else None)
        )
    if isinstance(expr, ast.Attribute):
        return expr.attr if expr.attr in WATCHED_CALLS else None
    name = _getattr_name(expr)
    return name if name in WATCHED_CALLS else None


def _bound_variables(tree: ast.AST, aliases: dict[str, str]) -> dict[str, str]:
    """同一模块内 ``fn = can_write_project``（含链式 / AnnAssign）的别名。"""
    variables: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                value, targets = node.value, node.targets
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                value, targets = node.value, [node.target]
            else:
                continue
            name = _resolve_expr(value, aliases, variables)
            if name is None:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and variables.get(target.id) != name:
                    variables[target.id] = name
                    changed = True
    return variables


def _call_name(
    call: ast.Call, aliases: dict[str, str], variables: dict[str, str],
) -> str | None:
    fn = call.func
    if isinstance(fn, ast.Name):
        return aliases.get(fn.id) or variables.get(fn.id) or fn.id
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return _getattr_name(fn)


def _iter_calls(tree: ast.AST):
    """(lineno, 限定函数名, Call)；签名/装饰器留外层，lambda 体独立。"""

    def walk(node: ast.AST, stack: list[str]):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for field, value in ast.iter_fields(node):
                # 只有 body 使用新作用域；默认值、注解、装饰器等不在函数体内。
                scope = stack + [node.name] if field == "body" else stack
                values = value if isinstance(value, list) else [value]
                for child in values:
                    if isinstance(child, ast.AST):
                        yield from walk(child, scope)
            return
        if isinstance(node, ast.Lambda):
            yield from walk(node.args, stack)
            yield from walk(node.body, stack + ["<lambda>"])
            return
        if isinstance(node, ast.Call):
            yield node.lineno, ".".join(stack) or "<module>", node
        for child in ast.iter_child_nodes(node):
            yield from walk(child, stack)

    yield from walk(tree, [])


def _scan(rel_path: str, source: str) -> list[_Finding]:
    tree = ast.parse(source)
    aliases = _import_aliases(tree)
    variables = _bound_variables(tree, aliases)
    findings: list[_Finding] = []
    for lineno, func_name, call in _iter_calls(tree):
        name = _call_name(call, aliases, variables)
        if name == LOCK_CALL:
            if rel_path != "deps.py":
                findings.append(_Finding(
                    lineno, func_name,
                    f"{rel_path}:{lineno} {func_name}: 只允许 deps.py 引用 "
                    "lock_user_current，请改用 refresh_actor_current / "
                    "lock_project_and_refresh_actor",
                ))
            continue
        if name == STRICT_CALL:
            if (
                _keyword(call, "fence") is not None
                and (rel_path, func_name) not in FENCE_ALLOWED
            ):
                findings.append(_Finding(
                    lineno, func_name,
                    f"{rel_path}:{lineno} {func_name}: 只有删除路径的 "
                    "apply_delete 允许传 fence=（先 S 后 X 会成环）；"
                    "其他写入口必须让 assert_member_strict 自己取锁",
                ))
            continue
        if name not in GUARDED_CALLS:
            continue
        value = _keyword(call, "current")
        truth = _static_truth(value) if value is not None else False
        if truth is not False:
            continue
        key = (rel_path, func_name)
        findings.append(_Finding(
            lineno, func_name,
            f"{rel_path}:{lineno} {func_name}: {name} 缺 current= 或传了静态"
            "假值（None/False/0/bool(0)）；写路径必须当前读，只读预判请登记 "
            "ALLOWLIST 并写理由",
            key,
        ))
    return findings


def violations(rel_path: str, source: str) -> list[str]:
    """返回违规描述列表；``rel_path`` 相对 ``app/``（如 ``deps.py``）。"""
    return [
        finding.message
        for finding in _scan(rel_path, source)
        if finding.exemption_key is None
        or finding.exemption_key not in ALLOWLIST
    ]


def _used_keys(
    entries: dict[tuple[str, str], str], sources: dict[str, str],
) -> set[tuple[str, str]]:
    used: set[tuple[str, str]] = set()
    for rel_path, source in sources.items():
        for finding in _scan(rel_path, source):
            if finding.exemption_key in entries:
                used.add(finding.exemption_key)
    return used


def _stale_entries(
    entries: dict[tuple[str, str], str], sources: dict[str, str],
) -> list[tuple[str, str]]:
    """条目必须仍命中一个「本会被拦下」的调用点；改成 current= 后即失效。"""
    return sorted(set(entries) - _used_keys(entries, sources))


# ---------------------------------------------------------------------------
# 合成样本：守卫自身的双向行为（不是对实现的形状断言）
# ---------------------------------------------------------------------------


def test_catches_missing_current() -> None:
    src = "async def f(s, p, u):\n    return await can_write_project(s, p, u)\n"
    assert violations("routers/x.py", src)


def test_catches_literal_false() -> None:
    src = (
        "async def f(s, p, u):\n"
        "    return await can_write_project(s, p, u, current=False)\n"
    )
    assert violations("routers/x.py", src)


def test_catches_other_static_falsy_current() -> None:
    for expr in ("None", "0", "bool(0)", "(False)", '""'):
        src = (
            "async def f(s, p, u):\n"
            f"    return await can_write_project(s, p, u, current={expr})\n"
        )
        assert violations("routers/x.py", src), f"漏报 current={expr}"


def test_allows_true_and_expression() -> None:
    src = (
        "async def f(s, p, u, locked):\n"
        "    a = await can_write_project(s, p, u, current=True)\n"
        "    b = await can_write_project(s, p, u, current=locked)\n"
        "    c = await can_write_project(s, p, u, current=bool(1))\n"
        "    return a, b, c\n"
    )
    assert violations("routers/x.py", src) == []


def test_allowlisted_callsite_passes() -> None:
    src = "async def get_api(s, p, u):\n    await assert_member(s, p, u)\n"
    assert violations("routers/apis.py", src) == []


def test_catches_attribute_call() -> None:
    src = "async def f(s, p, u):\n    return await deps.can_write_project(s, p, u)\n"
    assert violations("routers/x.py", src)


def test_catches_external_lock_user_current() -> None:
    src = "async def f(s, u):\n    await lock_user_current(s, u)\n"
    assert violations("routers/x.py", src)
    assert violations("deps.py", src) == []


def test_catches_alias_import() -> None:
    src = (
        "from app.deps import can_write_project as cw\n"
        "from app.deps import lock_user_current as luc\n"
        "\n"
        "async def f(s, p, u):\n"
        "    await cw(s, p, u)\n"
        "    await luc(s, u)\n"
    )
    bad = violations("routers/x.py", src)
    assert len(bad) == 2, bad


def test_catches_getattr_call() -> None:
    src = (
        "async def f(s, p, u):\n"
        '    return await getattr(deps, "can_write_project")(s, p, u)\n'
    )
    assert violations("routers/x.py", src)


def test_catches_variable_indirection() -> None:
    src = (
        "async def f(s, p, u):\n"
        "    fn = can_write_project\n"
        "    alias = fn\n"
        '    other = getattr(deps, "can_write_project")\n'
        "    await fn(s, p, u)\n"
        "    await alias(s, p, u)\n"
        "    await other(s, p, u)\n"
    )
    assert len(violations("routers/x.py", src)) == 3


def test_allows_variable_indirection_with_current() -> None:
    src = (
        "async def f(s, p, u):\n"
        "    fn = can_write_project\n"
        "    return await fn(s, p, u, current=True)\n"
    )
    assert violations("routers/x.py", src) == []


def test_class_method_is_not_exempted_by_same_name_allowlist() -> None:
    src = (
        "class ApiRoutes:\n"
        "    async def get_api(self, s, p, u):\n"
        "        await assert_member(s, p, u)\n"
    )
    assert violations("routers/apis.py", src)


def test_fence_keyword_only_allowed_in_delete_path() -> None:
    delete_src = (
        "async def apply_delete(s, p, u, target_type):\n"
        "    await assert_member_strict(s, p, u, fence=target_type != 'project')\n"
    )
    assert violations("routers/ai_assistant.py", delete_src) == []
    other_src = (
        "async def other(s, p, u):\n"
        "    await assert_member_strict(s, p, u, fence=False)\n"
    )
    assert violations("routers/x.py", other_src)


def test_allowlist_entry_stale_once_call_passes_current() -> None:
    entries = {("routers/apis.py", "get_api"): "读接口"}
    fixed = (
        "async def get_api(s, p, u):\n"
        "    await assert_member(s, p, u, current=True)\n"
    )
    assert _stale_entries(entries, {"routers/apis.py": fixed}) == [
        ("routers/apis.py", "get_api")
    ]
    unfixed = "async def get_api(s, p, u):\n    await assert_member(s, p, u)\n"
    assert _stale_entries(entries, {"routers/apis.py": unfixed}) == []


# ---------------------------------------------------------------------------
# 真实代码：全量扫描必须零违规
# ---------------------------------------------------------------------------


def _app_sources() -> dict[str, str]:
    return {
        path.relative_to(APP_DIR).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(APP_DIR.rglob("*.py"))
    }


def test_all_callsites_declared() -> None:
    bad: list[str] = []
    for rel_path, source in _app_sources().items():
        bad.extend(violations(rel_path, source))
    assert not bad, "鉴权调用纪律违规：\n" + "\n".join(bad)


def test_allowlist_has_no_stale_entries() -> None:
    """白名单条目必须仍命中一个本会被拦下的调用点；改名或改成当前读都算失效。"""
    stale = _stale_entries(ALLOWLIST, _app_sources())
    assert not stale, f"ALLOWLIST 存在失效条目（已改名/删除/已改成当前读）：{stale}"
