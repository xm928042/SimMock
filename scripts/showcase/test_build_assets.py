from pathlib import Path

import pytest
from PIL import Image

from build_assets import build_gif, check_limits, wrap_caption


def test_build_gif_keeps_multiple_frames(tmp_path):
    frames = []
    for i in range(5):
        p = tmp_path / f"f{i}.png"
        Image.new("RGB", (120, 75), (i * 40, 80, 160)).save(p)
        frames.append(p)
    out = tmp_path / "out.gif"
    info = build_gif(frames, out, duration_ms=100)
    gif = Image.open(out)
    assert gif.n_frames == 5
    assert info["frames"] == 5


def test_caption_wrap_handles_cjk_and_ascii(tmp_path):
    from PIL import ImageDraw, ImageFont

    font_path = "/System/Library/Fonts/Hiragino Sans GB.ttc"
    if not Path(font_path).exists():
        pytest.skip("CJK font not available")
    font = ImageFont.truetype(font_path, 20, index=0)
    im = Image.new("RGB", (600, 100), "white")
    draw = ImageDraw.Draw(im)
    lines = wrap_caption("数据银行：SQL 取数，变量复用 Data bank variables", draw, font, 260)
    assert len(lines) >= 2
    assert all(len(line) > 0 for line in lines)


def test_check_limits_rejects_oversize_gif(tmp_path):
    p = tmp_path / "big.gif"
    p.write_bytes(b"0" * (4 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        check_limits([p])


def test_check_limits_rejects_oversize_shot(tmp_path):
    p = tmp_path / "big.png"
    p.write_bytes(b"0" * (500 * 1024 + 1))
    with pytest.raises(ValueError):
        check_limits([p])


def test_promote_scene_replaces_stale_extension(tmp_path):
    from build_assets import promote_scene

    out = tmp_path / "assets"
    (out / "zh").mkdir(parents=True)
    (out / "zh" / "hero.png").write_bytes(b"stale")
    source = tmp_path / "candidate.gif"
    source.write_bytes(b"fresh")
    target = promote_scene(source, out, "zh", "hero")
    assert target == out / "zh" / "hero.gif"
    assert target.read_bytes() == b"fresh"
    assert not (out / "zh" / "hero.png").exists()


def test_promote_scene_png_removes_stale_gif(tmp_path):
    from build_assets import promote_scene

    out = tmp_path / "assets"
    (out / "zh").mkdir(parents=True)
    (out / "zh" / "hero.gif").write_bytes(b"stale")
    source = tmp_path / "still.png"
    source.write_bytes(b"fresh")
    target = promote_scene(source, out, "zh", "hero")
    assert target.suffix == ".png"
    assert not (out / "zh" / "hero.gif").exists()


def test_degraded_scene_leaves_no_gif(tmp_path, monkeypatch):
    import build_assets

    out = tmp_path / "assets"
    scene = {"key": "hero", "duration_s": 1, "caption_zh": "x", "caption_en": "x"}
    monkeypatch.setattr(build_assets, "GIF_SCENES", {"zh": (scene,)})

    def fake_render(work_dir, out_root, lang, scene, fps, size):
        path = work_dir / "build" / f"{scene['key']}-{fps}-{size}.gif"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"g" * (5 * 1024 * 1024))
        return path, {
            "frames": 1,
            "size": path.stat().st_size,
            "path": path,
            "tier": f"{fps}@{size}",
        }

    def fake_still(work_dir, out_root, lang, scene, fps=10, size="1200x750"):
        path = work_dir / "build" / f"{scene['key']}-still.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"p" * 1024)
        return path

    monkeypatch.setattr(build_assets, "render_scene", fake_render)
    monkeypatch.setattr(build_assets, "render_still", fake_still)
    result = build_assets.build_language(tmp_path, out, "zh", budget=8 * 1024 * 1024)
    entry = result["scenes"][0]
    assert entry["degraded"] is True
    assert entry["path"] == "zh/hero.png"
    assert (out / "zh" / "hero.png").exists()
    assert not (out / "zh" / "hero.gif").exists()


def test_blank_leading_frames_are_skipped(tmp_path):
    from PIL import Image, ImageDraw

    from build_assets import pick_start_index

    frames = []
    for i in range(3):
        path = tmp_path / f"blank-{i}.png"
        Image.new("RGB", (200, 125), "white").save(path)
        frames.append(path)
    content = tmp_path / "content.png"
    image = Image.new("RGB", (200, 125), "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, 200, 20):
        draw.line([(x, 0), (x, 125)], fill=(30, 60, 90), width=4)
    image.save(content)
    frames.append(content)

    assert pick_start_index(frames) == 3


def test_find_ffmpeg_falls_back_to_path(tmp_path, monkeypatch):
    import build_assets

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    fake = tmp_path / "bin" / "ffmpeg"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        build_assets.shutil,
        "which",
        lambda name: str(fake) if name == "ffmpeg" else None,
    )

    assert build_assets.find_ffmpeg() == fake


def test_find_ffmpeg_errors_with_install_hint(tmp_path, monkeypatch):
    import build_assets

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(build_assets.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="ffmpeg not found"):
        build_assets.find_ffmpeg()
