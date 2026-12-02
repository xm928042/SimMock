"""站内助手品牌自称与范围外回复协议守卫。

截图缺陷：助手把平台写成 MockPlatfrom，并在拒绝无关请求后继续罗列
「我能做什么」与手册能力。这里直接钉住发给模型的 system 消息，避免只靠
模型自觉或输出后字符串替换。
"""
import ast
import json
import re
import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_audit_path = ROOT / "scripts" / "simmock-naming-audit.py"
_audit_spec = importlib.util.spec_from_file_location("brand_scope_naming_audit", _audit_path)
audit = importlib.util.module_from_spec(_audit_spec)
sys.modules["brand_scope_naming_audit"] = audit
_audit_spec.loader.exec_module(audit)

from app.services.ai_assistant import prompt
from app.services.ai_assistant.permissions import UserAIPermissions
from app.services.ai_assistant.prompt import (
    PRODUCT_NAME,
    _SYSTEM_EN,
    _SYSTEM_ZH,
    build_messages,
)


@pytest.mark.parametrize(
    ("locale", "brand", "scope_word", "stop_word"),
    [
        ("zh-CN", "你是 SimMock 的站内助手", "范围外", "停止输出"),
        ("en-US", "in-app assistant for SimMock", "out-of-scope", "Stop immediately"),
    ],
)
def test_scope_rules_are_bilingual_and_binding(
    locale: str, brand: str, scope_word: str, stop_word: str,
) -> None:
    messages = build_messages(
        message="给我一个小黄片网站", locale=locale, context=None,
        sections=None, query_result=None,
    )
    system = messages[0]["content"]
    assert messages[0]["role"] == "system"
    assert brand in system
    assert scope_word in system
    assert stop_word in system
    assert "MockPlatfrom" not in system
    assert "MockPlatform" not in system


def test_scope_rule_forbids_unrelated_suggestions() -> None:
    for locale, forbid, suggestions in (
        ("zh-CN", "不追加", "建议"),
        ("en-US", "Do not add", "suggestions"),
    ):
        system = build_messages(
            message="给我一个小黄片网站", locale=locale, context=None,
            sections=None, query_result=None,
        )[0]["content"]
        assert forbid in system
        assert suggestions in system


def test_product_name_is_single_source() -> None:
    assert PRODUCT_NAME == "SimMock"
    assert PRODUCT_NAME in _SYSTEM_ZH
    assert PRODUCT_NAME in _SYSTEM_EN
    assert prompt.PRODUCT_NAME is PRODUCT_NAME


@pytest.mark.parametrize(
    ("text", "forbidden", "required"),
    [
        (
            _SYSTEM_ZH,
            "不能直接改数据",
            ("操作权限", "等待用户确认", "不得声称已执行"),
        ),
        (
            _SYSTEM_EN,
            "cannot change data",
            ("operation permission", "wait for the user", "never claim"),
        ),
    ],
)
def test_write_rule_matches_confirmed_execution(
    text: str, forbidden: str, required: tuple[str, ...],
) -> None:
    """能力问答必须与「权限开启 + 确认后执行」的产品行为同口径。

    旧规则「你只能回答与解释，不能直接改数据」会让模型在「我不能做的」里
    声称即使权限已开启也不代为执行，与下一步的删除确认卡矛盾。
    """
    assert forbidden not in text
    for term in required:
        assert term in text


@pytest.mark.parametrize(
    ("english", "expected"),
    [
        (False, "已开启的动作可在用户确认后执行"),
        (True, "Enabled actions may execute only after the user confirms"),
    ],
)
def test_permission_state_distinguishes_enabled_actions(
    english: bool, expected: str,
) -> None:
    state = prompt._permission_state(
        UserAIPermissions(True, True, True, True), english=english,
    )
    assert expected in state


LEGACY_ROLE_NAMES = (
    "MockPlatfrom", "MockPlatform", "Mock API 平台", "Mock 平台",
)


def _joined_str_constants(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    return ""


def _role_prompt_sources() -> list[tuple[str, str, str]]:
    """用 AST 枚举角色声明；格式化片段拼接进文本，运行时文本另测。"""
    root = Path(__file__).resolve().parents[1] / "app" / "services"
    paths = [root / "ai_assist.py", *sorted((root / "ai_assistant").rglob("*.py"))]
    found: list[tuple[str, str, str]] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        module_constants = {
            target.id: node.value
            for node in tree.body if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        }
        for node in ast.walk(tree):
            candidates: list[tuple[str, ast.AST]] = []
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [x.id for x in targets if isinstance(x, ast.Name)]
                if any(re.search(r"SYSTEM|PROMPT", name, re.I) for name in names):
                    candidates.append((names[0], node.value))
            elif isinstance(node, ast.Return) and node.value is not None:
                candidates.append(("<return>", node.value))
            for name, value in candidates:
                text = _joined_str_constants(value)
                if isinstance(value, ast.JoinedStr):
                    for part in value.values:
                        if (isinstance(part, ast.FormattedValue)
                                and isinstance(part.value, ast.Name)
                                and part.value.id in module_constants):
                            text += module_constants[part.value.id].value
                if "你是" in text or "You are" in text:
                    found.append((str(path), name, text))
    return found


def _assert_simmock_role(text: str, label: str) -> None:
    assert "SimMock" in text, f"{label}: 角色声明缺少 SimMock: {text[:80]!r}"
    for legacy in LEGACY_ROLE_NAMES:
        assert legacy not in text, f"{label}: 残留旧自称 {legacy}"


def test_all_role_prompts_use_simmock() -> None:
    from app.services.ai_assist import (
        build_pre_steps_system_prompt,
        build_sql_system_prompt,
        build_system_prompt,
    )
    from app.services.ai_assistant.v2.planner import (
        _PLANNER_SYSTEM,
        _REPLAN_SYSTEM,
    )

    sources = _role_prompt_sources()
    # 本仓库目前有 5 个模型角色声明入口（站内助手中英文 + 3 条旧版生成链路）；
    # planner/replan 与全部运行时文本在下方单独穷举。拼接写法只改品牌片段，
    # 因此 AST 收集数下限用于发现「新增角色声明却不补测试」。
    assert len(sources) >= 4, f"角色提示词入口疑似漏扫: {len(sources)}"
    for path, name, text in sources:
        # 非字面量插值（PRODUCT_NAME、语言分支等）只校验旧名；品牌名由
        # 运行时文本与 golden prompt 逐字节相等来钉住。
        if "SimMock" not in text:
            interpolated = "你是 " in text or "You are" in text
            assert interpolated, f"{path}:{name}: 未解析角色声明"
        for legacy in LEGACY_ROLE_NAMES:
            assert legacy not in text, f"{path}:{name}: 残留旧自称 {legacy}"

    runtime = {
        "build_system_prompt": build_system_prompt(),
        "build_sql_system_prompt": build_sql_system_prompt(),
        "build_pre_steps_system_prompt": build_pre_steps_system_prompt(),
        "_PLANNER_SYSTEM": _PLANNER_SYSTEM,
        "_REPLAN_SYSTEM": _REPLAN_SYSTEM,
        "_SYSTEM_ZH": _SYSTEM_ZH,
        "_SYSTEM_EN": _SYSTEM_EN,
    }
    for label, text in runtime.items():
        _assert_simmock_role(text, label)
    # 品牌片段改成拼接后，SQL 提示词原有的「一句标题 + 一个空行」不得漂移成
    # 两个空行；这条提示词要求整个回复只有一个 JSON 对象，但 golden prompt
    # 只覆盖模板生成链路，不做 SQL 前缀逐字快照。
    sql_prompt = runtime["build_sql_system_prompt"]
    assert sql_prompt.startswith(
        "你是 SimMock「数据银行」的 SQL 助手。"
        "用户用自然语言描述想查的数据，你生成一条只读 SELECT 语句。\n\n"
        "## 回复协议"
    ), f"SQL prompt 标题与协议之间的空行数漂移: {sql_prompt[:120]!r}"

    golden_path = (
        Path(__file__).resolve().parents[1]
        / "benchmark" / "tests" / "golden_prompts.json"
    )
    for index, combo in enumerate(json.loads(golden_path.read_text(encoding="utf-8"))):
        got = build_system_prompt(
            intent=combo["intent"], ui_lang=combo["ui_lang"], mode=combo["mode"],
        )
        assert got == combo["prompt"], f"golden prompt {index} 与实现不一致"
        _assert_simmock_role(got, f"golden prompt {index}")


def test_legacy_brand_literals_are_path_exemptions_only() -> None:
    reports = audit.scan(ROOT)
    failures = [r for r in reports if r.status != "PASS"]
    assert not failures, [
        (r.path, r.hits[:3], r.reason) for r in failures[:8]
    ]
    residual: list[str] = []
    for report in reports:
        path = ROOT / report.path
        if not path.is_file() or path.suffix.lower() in audit.BINARY_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if audit.is_brand_hit(report.path, lineno, line):
                residual.append(f"{report.path}:{lineno}: {line[:80]}")
    assert not residual, "存在未豁免的旧品牌字面量: " + "; ".join(residual[:8])


def test_path_identifiers_survive_replacement() -> None:
    permission_test = ROOT / "backend/tests/test_ai_permission_v2_plan.py"
    perm_text = permission_test.read_text(encoding="utf-8")
    assert "frontend/src/components/assistant/AiAssistantDock.vue" in perm_text
    assert "/Users/" not in perm_text
    assert "/path/to/SimMock" in (ROOT / "DEPLOY.md").read_text(encoding="utf-8")


def test_no_personal_machine_paths_in_tracked_files() -> None:
    """禁止在受管文件里残留本机用户绝对路径（如 /Users/<name>/ 或 C:\\Users\\<name>\\）。"""
    import subprocess

    pat = re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|C:\\Users\\[A-Za-z0-9._-]+\\)")
    allow_synthetic = {
        "backend/tests/test_outbound_guard.py": ("/Users/" "x/.ssh/id_rsa",),
    }
    tracked = subprocess.check_output(
        ["git", "ls-files"], cwd=ROOT, text=True
    ).splitlines()
    hits: list[str] = []
    for rel in tracked:
        if rel == "frontend/package-lock.json":
            continue
        p = ROOT / rel
        if not p.is_file() or p.suffix.lower() in audit.BINARY_SUFFIXES:
            continue
        for lineno, line in enumerate(
            p.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            if not pat.search(line):
                continue
            if any(tok in line for tok in allow_synthetic.get(rel, ())):
                continue
            hits.append(f"{rel}:{lineno}: {line.strip()[:80]}")
    assert not hits, "发现本机用户绝对路径残留: " + "; ".join(hits[:8])
