"""守卫：所有会落库计划的路径都必须先执行 apply_mode 规范化。

本测试按调用关系而不是硬编码行号枚举落库路径：

1. AST 扫描出所有真正写 ``task.plan_json`` / ``task.proposed_plan_json``
   的函数（含 ``AIWorkflowTask(plan_json=...)`` 构造）；
2. 对每个写入函数，扫描全仓库的调用点，反查调用者；
3. 除 ``replace_plan``（自身在写前规范化）与显式 out-of-scope 的
   ``_apply_step_patch``（Task 3 做 fail-closed）外，每个调用点所在函数
   必须在调用前执行 ``plan = normalize_apply_modes(...)``。

新增落库入口却没有规范化时，``test_every_plan_write_call_path_normalizes``
会红；新增计划写入函数时，``test_plan_writer_set_is_fully_reviewed`` 会红，
必须显式评审并接入同一判据。
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
NORMALIZER = "normalize_apply_modes"

# 计划字段写入。``= None`` 是清理提案，不是落库，排除。
PLAN_FIELDS = {"plan_json", "proposed_plan_json"}

# 当前唯一允许的计划写入函数集合。新增/删除都会让守卫失败，逼迫显式评审。
EXPECTED_WRITER_KEYS = {
    "app/services/ai_assistant/v2/workflow.py::create_task",
    "app/services/ai_assistant/v2/workflow.py::replace_plan",
    "app/services/ai_assistant/v2/workflow.py::apply_plan_preserving_completed",
    "app/services/ai_assistant/v2/workflow.py::_apply_step_patch",
    "app/services/ai_assistant/v2/workflow.py::create_outline_task",
    "app/services/ai_assistant/v2/workflow.py::update_outline_task",
    "app/services/ai_assistant/v2/workflow.py::materialize_outline_plan",
    "app/services/ai_assistant/v2/replan.py::_apply_single",
    "app/services/ai_assistant/v2/replan.py::_store_proposal",
}

# replace_plan 是共享落库入口：调用方把计划交给它，由它在写前自行规范化。
SELF_GUARDED_WRITERS = {
    "app/services/ai_assistant/v2/workflow.py::replace_plan",
}

# 明确不在规范化范围内：
# - _apply_step_patch: 只改单步 input，不重算 apply_mode；
# - create_outline_task / update_outline_task: 两段式第一段只写 steps=[] 大纲 JSON，
#   可执行步骤仅在 materialize_outline_plan 落库（其调用方已做 normalize_apply_modes）。
OUT_OF_SCOPE_WRITERS = {
    "app/services/ai_assistant/v2/workflow.py::_apply_step_patch",
    "app/services/ai_assistant/v2/workflow.py::create_outline_task",
    "app/services/ai_assistant/v2/workflow.py::update_outline_task",
}

# 已知落库入口对应的调用边。动态扫描必须能发现它们，避免守卫因重命名/删除而空转。
EXPECTED_ENTRY_CALLERS = {
    "create_task": {
        "app/routers/ai_assistant.py::_execute_v2_plan",
    },
    "materialize_outline_plan": {
        "app/routers/ai_assistant.py::_execute_outline_confirm",
    },
    "replace_plan": {
        "app/routers/ai_assistant.py::edit_v2_task_plan",
        "app/routers/ai_assistant.py::answer_v2_task_clarifications",
    },
    "_apply_single": {
        "app/services/ai_assistant/v2/replan.py::run_replan",
    },
    "_store_proposal": {
        "app/services/ai_assistant/v2/replan.py::_apply_single",
        "app/services/ai_assistant/v2/replan.py::_apply_proposal",
        "app/services/ai_assistant/v2/replan.py::answer_replan_clarifications",
    },
    "apply_plan_preserving_completed": {
        "app/services/ai_assistant/v2/replan.py::confirm_replan",
        "app/services/ai_assistant/v2/workflow.py::resolve_manual_checkpoint",
    },
}


@dataclass(frozen=True)
class CallSite:
    name: str
    base: str | None
    lineno: int


@dataclass(frozen=True)
class FunctionInfo:
    module: str
    path: Path
    name: str
    lineno: int
    calls: tuple[CallSite, ...]
    normalized_plan_lines: tuple[int, ...]
    plan_write_lines: tuple[int, ...]

    @property
    def key(self) -> str:
        relative = self.path.relative_to(APP_ROOT.parent).as_posix()
        return f"{relative}::{self.name}"


@dataclass(frozen=True)
class ModuleInfo:
    path: Path
    module: str
    functions: tuple[FunctionInfo, ...]
    writer_aliases: dict[str, str]
    module_aliases: dict[str, str]


def _call_target(node: ast.expr) -> tuple[str, str | None] | None:
    if isinstance(node, ast.Name):
        return node.id, None
    if isinstance(node, ast.Attribute):
        base = node.value.id if isinstance(node.value, ast.Name) else None
        return node.attr, base
    return None


def _is_none_literal(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_plan_write_assignment(node: ast.Assign | ast.AnnAssign) -> bool:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    if _is_none_literal(node.value):
        return False
    return any(
        isinstance(target, ast.Attribute) and target.attr in PLAN_FIELDS
        for target in targets
    )


class _FunctionCollector(ast.NodeVisitor):
    """收集单个函数自己的调用/赋值，不进入嵌套函数体。"""

    def __init__(self) -> None:
        self.calls: list[CallSite] = []
        self.normalized_plan_lines: list[int] = []
        self.plan_write_lines: list[int] = []

    def visit_Call(self, node: ast.Call) -> None:
        target = _call_target(node.func)
        if target is not None:
            name, base = target
            self.calls.append(CallSite(name=name, base=base, lineno=node.lineno))
            if name == "AIWorkflowTask":
                for keyword in node.keywords:
                    if (
                        keyword.arg == "plan_json"
                        and not _is_none_literal(keyword.value)
                    ):
                        self.plan_write_lines.append(node.lineno)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        self._record_assignment(node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_assignment(node)
        self.generic_visit(node)

    def _record_assignment(self, node: ast.Assign | ast.AnnAssign) -> None:
        if _is_plan_write_assignment(node):
            self.plan_write_lines.append(node.lineno)
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "plan"
            and isinstance(node.value, ast.Call)
        ):
            target = _call_target(node.value.func)
            if target is not None and target[0] == NORMALIZER:
                self.normalized_plan_lines.append(node.lineno)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return


def _module_name(path: Path) -> str:
    relative = path.relative_to(APP_ROOT.parent).with_suffix("")
    return ".".join(relative.parts)


def _load_modules() -> tuple[ModuleInfo, ...]:
    modules: list[ModuleInfo] = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        module = _module_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        functions: list[FunctionInfo] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            collector = _FunctionCollector()
            for statement in node.body:
                collector.visit(statement)
            functions.append(FunctionInfo(
                module=module,
                path=path,
                name=node.name,
                lineno=node.lineno,
                calls=tuple(collector.calls),
                normalized_plan_lines=tuple(collector.normalized_plan_lines),
                plan_write_lines=tuple(collector.plan_write_lines),
            ))
        modules.append(ModuleInfo(
            path=path,
            module=module,
            functions=tuple(functions),
            writer_aliases={},
            module_aliases={},
        ))
    return tuple(modules)


def _writers(
    modules: tuple[ModuleInfo, ...],
) -> dict[str, FunctionInfo]:
    return {
        function.key: function
        for module in modules
        for function in module.functions
        if function.plan_write_lines
    }


def _bind_import_aliases(
    modules: tuple[ModuleInfo, ...], writers: dict[str, FunctionInfo],
) -> tuple[ModuleInfo, ...]:
    writer_module = {
        function.name: function.module for function in writers.values()
    }
    writer_modules = set(writer_module.values())
    bound: list[ModuleInfo] = []
    for module in modules:
        writer_aliases: dict[str, str] = {}
        module_aliases: dict[str, str] = {}
        tree = ast.parse(module.path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    if writer_module.get(alias.name) == node.module:
                        writer_aliases[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in writer_modules:
                        local = alias.asname or alias.name.rsplit(".", 1)[-1]
                        module_aliases[local] = alias.name
        bound.append(ModuleInfo(
            path=module.path,
            module=module.module,
            functions=module.functions,
            writer_aliases=writer_aliases,
            module_aliases=module_aliases,
        ))
    return tuple(bound)


def _resolve_writer_call(
    module: ModuleInfo, call: CallSite, writer_names: dict[str, str],
) -> str | None:
    if call.base is None:
        if call.name in module.writer_aliases:
            return module.writer_aliases[call.name]
        if call.name in writer_names and writer_names[call.name] == module.module:
            return call.name
        return None
    imported_module = module.module_aliases.get(call.base)
    if imported_module is None:
        return None
    if writer_names.get(call.name) == imported_module:
        return call.name
    return None


def _writer_callers(
    modules: tuple[ModuleInfo, ...], writers: dict[str, FunctionInfo],
) -> dict[str, set[str]]:
    writer_names = {
        function.name: function.module for function in writers.values()
    }
    callers: dict[str, set[str]] = {name: set() for name in writer_names}
    for module in modules:
        for function in module.functions:
            for call in function.calls:
                canonical = _resolve_writer_call(module, call, writer_names)
                if canonical is not None:
                    callers[canonical].add(function.key)
    return callers


def _has_normalized_plan_before(function: FunctionInfo, lineno: int) -> bool:
    """调用点之前是否存在 ``plan = normalize_apply_modes(...)``。

    盲区（静态守卫的能力边界）：只看行号顺序与目标变量名，不分析实参和
    数据流。例如 ``other = normalize_apply_modes(other, ...)`` 之后再传原始
    ``plan`` 给落库函数，这里会假绿；反向把结果存到别的变量名也会假红。
    真正的兜底是行为测试（/v2/plan、replan、confirm 各入口的端到端断言）。
    """
    return any(line < lineno for line in function.normalized_plan_lines)


def test_plan_writer_set_is_fully_reviewed() -> None:
    modules = _load_modules()
    writers = _writers(modules)
    assert set(writers) == EXPECTED_WRITER_KEYS, (
        "计划写入函数集合发生变化：新增/删除写 plan_json 的函数必须显式评审，"
        "并确认其落库前执行 normalize_apply_modes。\n"
        f"实际={sorted(writers)}\n期望={sorted(EXPECTED_WRITER_KEYS)}"
    )


def test_every_plan_write_call_path_normalizes() -> None:
    modules = _load_modules()
    modules = _bind_import_aliases(modules, _writers(modules))
    writers = _writers(modules)
    writer_names = {
        function.name: function.module for function in writers.values()
    }
    checked_callers: set[tuple[str, str]] = set()
    failures: list[str] = []
    for module in modules:
        for function in module.functions:
            for call in function.calls:
                canonical = _resolve_writer_call(module, call, writer_names)
                if canonical is None:
                    continue
                writer = next(
                    item for item in writers.values()
                    if item.name == canonical and item.module == writer_names[canonical]
                )
                if writer.key in OUT_OF_SCOPE_WRITERS:
                    continue
                if writer.key in SELF_GUARDED_WRITERS:
                    continue
                checked_callers.add((function.key, writer.key))
                if not _has_normalized_plan_before(function, call.lineno):
                    failures.append(
                        f"{function.key}:{call.lineno} 调用 {canonical}() 之前"
                        "没有 plan = normalize_apply_modes(...)"
                    )
    assert checked_callers, "未发现任何计划写入调用点，守卫锚点失效"
    assert not failures, "存在未规范化的计划落库路径：\n" + "\n".join(failures)


def test_self_guarded_writer_normalizes_before_write() -> None:
    modules = _load_modules()
    modules = _bind_import_aliases(modules, _writers(modules))
    writers = _writers(modules)
    for key in SELF_GUARDED_WRITERS:
        writer = writers[key]
        first_write = min(writer.plan_write_lines)
        assert any(
            line < first_write for line in writer.normalized_plan_lines
        ), (
            f"{key} 在首次写 plan（line {first_write}）前没有执行"
            " plan = normalize_apply_modes(...)"
        )
        gates = [
            call.lineno for call in writer.calls if call.name == "require_action"
        ]
        assert gates, f"{key} 缺少 require_action 动作门禁，守卫锚点失效"
        assert any(
            line < min(gates) for line in writer.normalized_plan_lines
        ), f"{key} 必须在动作门禁 require_action 之前规范化 apply_mode"


def test_known_plan_persistence_entries_are_covered() -> None:
    modules = _load_modules()
    modules = _bind_import_aliases(modules, _writers(modules))
    writers = _writers(modules)
    callers = _writer_callers(modules, writers)
    missing = {
        name: sorted(required - callers.get(name, set()))
        for name, required in EXPECTED_ENTRY_CALLERS.items()
        if required - callers.get(name, set())
    }
    assert not missing, f"已知落库入口未被调用图覆盖：{missing}"
