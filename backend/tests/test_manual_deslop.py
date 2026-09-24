from pathlib import Path
MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"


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
