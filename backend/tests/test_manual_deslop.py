from pathlib import Path
MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"


def _deslop_rules():
    """从 deslop skill 审计脚本取唯一口径（BAN + 括号嵌套正则），测试与门禁同源。"""
    import importlib.util

    script = (
        Path(__file__).resolve().parents[2]
        / ".opencode"
        / "skills"
        / "deslop"
        / "scripts"
        / "audit_deslop.py"
    )
    spec = importlib.util.spec_from_file_location("audit_deslop", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.BAN, mod.NESTED_PAREN_RE


def test_manual_free_of_banned_phrases():
    """手册禁讲义腔：禁用词（见 deslop banlist）零出现。"""
    ban, _ = _deslop_rules()
    text = MANUAL.read_text(encoding="utf-8")
    for w in ban:
        assert w not in text, f"手册出现禁用词：{w}"


def test_manual_free_of_nested_parens():
    """手册禁括号套括号（deslop 句式红线 1）。"""
    _, nested_re = _deslop_rules()
    bad = [
        (i, ln)
        for i, ln in enumerate(MANUAL.read_text(encoding="utf-8").splitlines(), 1)
        if nested_re.search(ln)
    ]
    assert not bad, f"手册括号嵌套：{bad[:5]}"


def test_anchor_aliases_resolve():
    """别名表里的每个旧 anchor 必须在手册中有对应 heading。"""
    import re
    text = MANUAL.read_text(encoding="utf-8")
    slugs = set(re.findall(r"[（(]([a-z-]+)[）)]", text))
    for old in ["ai-assist", "quickstart", "workbench"]:
        assert old in slugs, f"旧锚点 {old} 失联"


def test_auth_anchors_resolve():
    import re
    text = MANUAL.read_text(encoding="utf-8")
    slugs = set(re.findall(r"[（(]([a-z-]+)[）)]", text))
    for old in ["grants", "auth"]:
        assert old in slugs, f"旧锚点 {old} 失联"
