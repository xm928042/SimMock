import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs/showcase/assets"


def _relative_assets(text: str) -> list[str]:
    paths = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)
    paths += re.findall(r'<img[^>]+src="([^"]+)"', text)
    # 普通链接（“更多界面”里的截图链接）也要验证存在；只查素材目录，
    # 不把 docs/ 下指向目录的既有链接误判成缺失文件
    paths += re.findall(r"\]\((docs/showcase/assets/[^)]+)\)", text)
    return [p for p in paths if not p.startswith(("http://", "https://"))]


def test_readme_assets_exist():
    for name in ("README.md", "README.en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for rel in _relative_assets(text):
            assert (ROOT / rel).is_file(), f"{name}: missing {rel}"


def test_language_links_and_english_readme():
    zh = (ROOT / "README.md").read_text(encoding="utf-8")
    en = (ROOT / "README.en.md").read_text(encoding="utf-8")
    assert "README.en.md" in zh
    assert "README.md" in en
    assert "docs/user-manual.en.md" in en
    for lang in ("zh", "en"):
        assert f"docs/showcase/assets/{lang}/hero.gif" in (zh if lang == "zh" else en)


def test_manifest_matches_disk_and_readmes():
    manifest = json.loads((ASSETS / "manifest.json").read_text(encoding="utf-8"))
    assert sorted(manifest["languages"]) == ["en", "zh"]
    for lang in ("zh", "en"):
        readme_name = "README.md" if lang == "zh" else "README.en.md"
        readme = (ROOT / readme_name).read_text(encoding="utf-8")
        data = manifest["languages"][lang]
        assert len(data["scenes"]) == 4, lang
        assert len(data["shots"]) == 6, lang
        for entry in data["scenes"] + data["shots"]:
            path = ASSETS / entry["path"]
            assert path.is_file(), f"{lang}: missing {entry['path']}"
            assert path.stat().st_size == entry["size"], f"{lang}: size drift {entry['path']}"
            assert entry["path"] in readme, f"{readme_name}: {entry['key']} not referenced"
        for entry in data["scenes"]:
            if entry["degraded"]:
                assert f"{lang}/{entry['key']}.gif" not in readme, (
                    f"{readme_name}: degraded scene must not reference .gif"
                )


def test_readme_relative_links_exist():
    for name in ("README.md", "README.en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for rel in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", text):
            if rel.startswith(("http://", "https://", "mailto:")):
                continue
            assert (ROOT / rel).exists(), f"{name}: missing {rel}"
