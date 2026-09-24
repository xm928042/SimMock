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


def _manual_heading_slugs():
    """手册 heading 的 slug 集合（唯一口径，与 scripts/audit_manual.py 同源正则）。

    只扫 `##`/`###` 标题行尾 `（slug）`，不扫正文/注释/代码——旧锚点注释
    `<!-- 旧锚点（grants）... -->` 不得计入。
    """
    import re
    text = MANUAL.read_text(encoding="utf-8")
    return {slug for _, slug in re.findall(r"^#{2,3} (.+?)（([a-z-]+)）\s*$", text, re.M)}


def _anchor_aliases():
    """解析 ManualDrawer.vue 的 ANCHOR_ALIASES（旧锚点 → 现 slug）。"""
    import re
    src = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "components"
        / "workbench"
        / "ManualDrawer.vue"
    ).read_text(encoding="utf-8")
    m = re.search(r"ANCHOR_ALIASES[^=]*=\s*\{([^}]*)\}", src)
    assert m, "ManualDrawer.vue 中找不到 ANCHOR_ALIASES"
    return dict(re.findall(r"['\"]([^'\"]+)['\"]\s*:\s*['\"]([^'\"]+)['\"]", m.group(1)))


def test_anchor_aliases_resolve():
    """别名表里的每个旧 anchor 必须在手册中有对应 heading。"""
    slugs = _manual_heading_slugs()
    for old in ["ai-assist", "quickstart", "workbench"]:
        assert old in slugs, f"旧锚点 {old} 失联"
    for old, target in sorted(_anchor_aliases().items()):
        assert target in slugs, f"别名 {old} → {target} 在手册中无对应 heading"


def test_auth_anchors_resolve():
    slugs = _manual_heading_slugs()
    aliases = _anchor_aliases()
    assert "auth" in slugs, "旧锚点 auth 失联"
    assert aliases.get("grants") == "auth", "旧锚点 grants 别名未指向 auth"
