"""把录制的 webm / 截图构建成 README 用 GIF 与静态图，并生成 manifest。

只消费 `scripts/showcase/.work` 的录制产物；不启动服务、不改产品代码。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from showcase_spec import (
    ASSET_ROOT,
    GIF_MAX_BYTES,
    GIF_SCENES,
    LANGUAGES,
    SHOT_MAX_BYTES,
    SHOTS,
    TOTAL_MAX_BYTES,
)

# 体积超标时的降档顺序：先降帧率，再降分辨率。
TIERS = ((10, "1200x750"), (8, "1050x656"), (8, "960x600"), (6, "800x500"), (5, "720x450"))
TOTAL_TIER = (5, "720x450")

CJK_FONT_CANDIDATES = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    # Linux（Debian/Ubuntu 的 fonts-noto-cjk 与 fonts-wqy-zenhei）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
LATIN_FONT_CANDIDATES = (
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

CJK_START = 0x2E80


def find_ffmpeg() -> Path:
    """优先用 Playwright 自带的 ffmpeg（只有 VP8 解码 + PNG 编码，无 scale 滤镜）。"""
    root = Path.home() / "Library/Caches/ms-playwright"
    matches = sorted(root.glob("ffmpeg-*/ffmpeg-mac"))
    if matches:
        return matches[-1]
    # Linux / CI 上 Playwright 不落这个目录，回退到 PATH 里的 ffmpeg。
    found = shutil.which("ffmpeg")
    if found:
        return Path(found)
    raise FileNotFoundError(
        f"ffmpeg not found: install Playwright Chromium or put ffmpeg on PATH ({root})"
    )


def extract_frames(webm: Path, out_dir: Path, fps: int = 10, size: str = "1200x750") -> list[Path]:
    if not webm.is_file():
        raise FileNotFoundError(webm)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    command = [
        str(find_ffmpeg()),
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(webm),
        "-r",
        str(fps),
        "-s",
        size,
        "-y",
        str(out_dir / "frame-%04d.png"),
    ]
    subprocess.run(command, check=True)
    frames = sorted(out_dir.glob("frame-*.png"))
    if not frames:
        raise RuntimeError(f"ffmpeg produced no frames for {webm}")
    return frames


def load_font(lang: str, size: int = 30) -> ImageFont.FreeTypeFont:
    candidates = LATIN_FONT_CANDIDATES if lang == "en" else CJK_FONT_CANDIDATES
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return ImageFont.truetype(str(path), size, index=0)
    raise FileNotFoundError(f"no usable font for {lang}: {candidates}")


def _tokens(text: str) -> list[str]:
    """把文本切成可断行单元：CJK 逐字、ASCII 逐词，空格单独成 token。"""
    tokens: list[str] = []
    buffer = ""
    for char in text:
        if char.isspace():
            if buffer:
                tokens.append(buffer)
                buffer = ""
            tokens.append(char)
        elif ord(char) >= CJK_START:
            if buffer:
                tokens.append(buffer)
                buffer = ""
            tokens.append(char)
        else:
            buffer += char
    if buffer:
        tokens.append(buffer)
    return tokens


def wrap_caption(text: str, draw: ImageDraw.ImageDraw, font, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            lines.append(current.strip())
        current = ""

    for token in _tokens(text):
        if token.isspace():
            if current:
                current += " "
            continue
        candidate = current + token
        if current and draw.textlength(candidate, font=font) > max_width:
            flush()
            candidate = token
        current = candidate
        # 单个 token 超宽（长 URL / 无空格长词）时按字符硬切。
        while draw.textlength(current, font=font) > max_width:
            cut = len(current) - 1
            while cut > 1 and draw.textlength(current[:cut], font=font) > max_width:
                cut -= 1
            if current[:cut].strip():
                lines.append(current[:cut].strip())
            current = current[cut:]
    flush()
    # 避免英文最后一行只剩一个孤词：把上一行末词带下来。
    if len(lines) >= 2 and len(lines[-1].split()) == 1 and len(lines[-2].split()) > 1:
        words = lines[-2].split(" ")
        candidate = words[-1] + " " + lines[-1]
        if draw.textlength(candidate, font=font) <= max_width:
            lines[-1] = candidate
            lines[-2] = " ".join(words[:-1])
    return lines


def draw_caption(frame: Image.Image, text: str, font) -> Image.Image:
    image = frame.convert("RGBA")
    draw = ImageDraw.Draw(image, "RGBA")
    margin = max(24, image.width // 40)
    lines = wrap_caption(text, draw, font, int(image.width * 0.8))
    if not lines:
        return image.convert("RGB")
    line_height = font.size + 8
    padding = 16
    text_width = max(draw.textlength(line, font=font) for line in lines)
    width = int(text_width) + padding * 2
    height = line_height * len(lines) + padding * 2
    left = margin
    bottom = image.height - margin
    top = bottom - height
    draw.rounded_rectangle(
        [left, top, left + width, bottom],
        radius=12,
        fill=(15, 23, 42, 190),
    )
    y = top + padding
    for line in lines:
        draw.text((left + padding, y), line, font=font, fill=(255, 255, 255, 255))
        y += line_height
    return image.convert("RGB")


PALETTE_SAMPLE = (96, 60)
CHANGE_SAMPLE = (200, 125)
CHANGE_PIXEL = 12
CHANGE_THRESHOLD = 0.0005
CONTENT_EDGE_RATIO = 0.07

def frame_has_content(path: Path, threshold: float = CONTENT_EDGE_RATIO) -> bool:
    """空屏/加载态只有背景色和个别圆点，边缘密度远低于真实 UI。"""
    with Image.open(path) as image:
        gray = image.convert("L").resize(CHANGE_SAMPLE)
        edges = gray.filter(ImageFilter.FIND_EDGES)
        ratio = sum(edges.histogram()[25:]) / (CHANGE_SAMPLE[0] * CHANGE_SAMPLE[1])
        return ratio >= threshold


def pick_start_index(frames: list[Path]) -> int:
    """跳过开头连续的空屏/加载帧，避免 GIF 首帧是白屏。"""
    start = 0
    while start < len(frames) - 1 and not frame_has_content(frames[start]):
        start += 1
    return start


def select_frames(frames: list[Path], threshold: float = CHANGE_THRESHOLD) -> list[int]:
    """跳过与上一保留帧几乎相同的帧：静止等待不占体积，动作段仍保留高频帧。"""
    kept: list[int] = []
    previous: Image.Image | None = None
    for index, path in enumerate(frames):
        with Image.open(path) as image:
            thumb = image.convert("RGB").resize(CHANGE_SAMPLE)
        if previous is not None:
            red, green, blue = ImageChops.difference(previous, thumb).split()
            peak = ImageChops.lighter(ImageChops.lighter(red, green), blue)
            changed = peak.point(lambda value: 255 if value > CHANGE_PIXEL else 0).histogram()[255]
            if changed / (CHANGE_SAMPLE[0] * CHANGE_SAMPLE[1]) < threshold:
                continue
        previous = thumb
        kept.append(index)
    # 动画的最后一帧常与上一保留帧差异很小，必须强制留下，否则 GIF 停在过渡态。
    if len(frames) > 1 and (not kept or kept[-1] != len(frames) - 1):
        kept.append(len(frames) - 1)
    return kept


def _global_palette(frames: list[Path]) -> Image.Image:
    """把所有帧缩略图拼成一张长图再量化，避免只用首帧时丢掉后续帧的颜色。"""
    samples = []
    for path in frames:
        with Image.open(path) as image:
            samples.append(image.convert("RGB").resize(PALETTE_SAMPLE))
    sheet = Image.new("RGB", (PALETTE_SAMPLE[0] * len(samples), PALETTE_SAMPLE[1]))
    for index, sample in enumerate(samples):
        sheet.paste(sample, (index * PALETTE_SAMPLE[0], 0))
    return sheet.quantize(colors=256)


def _to_palette(path: Path, base: Image.Image) -> Image.Image:
    with Image.open(path) as image:
        return image.convert("RGB").quantize(palette=base)


def build_gif(
    frames: list[Path],
    out_path: Path,
    duration_ms: int = 100,
    durations: list[int] | None = None,
) -> dict:
    if not frames:
        raise ValueError("no frames to build gif")
    # 全局调色板避免逐帧调色板造成闪烁。
    base = _global_palette(frames)
    palette_frames = [_to_palette(path, base) for path in frames]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    palette_frames[0].save(
        out_path,
        save_all=True,
        append_images=palette_frames[1:],
        duration=durations or duration_ms,
        loop=0,
        optimize=True,
    )
    return {"frames": len(palette_frames), "size": out_path.stat().st_size}


def check_limits(paths: list[Path]) -> dict:
    total = 0
    sizes: dict[str, int] = {}
    for path in paths:
        size = path.stat().st_size
        total += size
        sizes[str(path)] = size
        if path.suffix == ".gif" and size > GIF_MAX_BYTES:
            raise ValueError(f"{path} is {size} bytes, exceeds GIF limit {GIF_MAX_BYTES}")
        if path.suffix == ".png" and size > SHOT_MAX_BYTES:
            raise ValueError(f"{path} is {size} bytes, exceeds shot limit {SHOT_MAX_BYTES}")
    if total > TOTAL_MAX_BYTES:
        raise ValueError(f"assets total {total} bytes, exceeds {TOTAL_MAX_BYTES}")
    return {"total": total, "files": len(paths), "sizes": sizes}


def caption_of(entry: dict, lang: str) -> str:
    return entry.get(f"caption_{lang}") or entry.get("caption") or ""


def render_scene(
    work_dir: Path,
    out_root: Path,
    lang: str,
    scene: dict,
    fps: int,
    size: str,
) -> tuple[Path, dict]:
    webm = work_dir / "videos" / lang / f"{scene['key']}.webm"
    frames_dir = work_dir / "frames" / f"{lang}-{scene['key']}-{fps}-{size}"
    frames = extract_frames(webm, frames_dir, fps=fps, size=size)
    frames = frames[: int(scene["duration_s"] * fps)]
    frames = frames[pick_start_index(frames):]
    kept = select_frames(frames)
    caption = caption_of(scene, lang)
    font = load_font(lang)
    painted: list[Path] = []
    for index in kept:
        frame = frames[index]
        with Image.open(frame) as image:
            output = draw_caption(image, caption, font)
        target = frame.with_name(frame.stem + "-cap.png")
        output.save(target)
        painted.append(target)
    durations = []
    for position, index in enumerate(kept):
        if position + 1 < len(kept):
            gap = int((kept[position + 1] - index) * 1000 / fps)
            durations.append(min(1200, max(120, gap)))
        else:
            durations.append(1600)
    out_path = work_dir / "build" / f"{lang}-{scene['key']}-{fps}-{size}.gif"
    info = build_gif(painted, out_path, durations=durations)
    info["path"] = out_path
    info["tier"] = f"{fps}@{size}"
    print(
        f"scene {lang}/{scene['key']} {info['tier']}: "
        f"{info['size'] / 1024 / 1024:.2f} MB, {info['frames']} frames"
    )
    return out_path, info


def render_still(
    work_dir: Path,
    out_root: Path,
    lang: str,
    scene: dict,
    fps: int = 10,
    size: str = "1200x750",
) -> Path:
    webm = work_dir / "videos" / lang / f"{scene['key']}.webm"
    frames_dir = work_dir / "frames" / f"{lang}-{scene['key']}-still"
    frames = extract_frames(webm, frames_dir, fps=fps, size=size)
    frames = frames[: max(1, int(scene["duration_s"] * fps))]
    middle = frames[len(frames) // 2]
    with Image.open(middle) as image:
        output = draw_caption(image, caption_of(scene, lang), load_font(lang))
    out_path = work_dir / "build" / f"{lang}-{scene['key']}-still.png"
    output.save(out_path, optimize=True)
    if out_path.stat().st_size > SHOT_MAX_BYTES:
        output.save(out_path, optimize=True, compress_level=9)
    return out_path


def promote_scene(source: Path, out_root: Path, lang: str, key: str) -> Path:
    """把选定的素材提升为最终文件，并清掉同名的另一种扩展名。"""
    target = out_root / lang / f"{key}{source.suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    for suffix in (".gif", ".png"):
        stale = out_root / lang / f"{key}{suffix}"
        if stale != target and stale.exists():
            stale.unlink()
    return target


def build_language(work_dir: Path, out_root: Path, lang: str, budget: int) -> dict:
    languages_scenes = []
    degraded = 0
    for scene in GIF_SCENES[lang]:
        entry = None
        last_error = None
        for fps, size in TIERS:
            candidate, info = render_scene(work_dir, out_root, lang, scene, fps, size)
            if info["size"] > GIF_MAX_BYTES:
                last_error = info["size"]
                continue
            target = promote_scene(candidate, out_root, lang, scene["key"])
            entry = {
                "key": scene["key"],
                "path": f"{lang}/{target.name}",
                "size": target.stat().st_size,
                "frames": info["frames"],
                "degraded": False,
                "caption": caption_of(scene, lang),
                "tier": info["tier"],
            }
            # 先满足总预算再停；最低档仍超预算时接受最低档（已 ≤4MB）。
            if info["size"] <= budget:
                break
        if entry is None:
            degraded += 1
            if degraded > 1:
                raise ValueError(
                    f"{lang}: more than one degraded scene ({scene['key']}, {last_error} bytes)"
                )
            still = render_still(work_dir, out_root, lang, scene)
            target = promote_scene(still, out_root, lang, scene["key"])
            entry = {
                "key": scene["key"],
                "path": f"{lang}/{target.name}",
                "size": target.stat().st_size,
                "frames": 1,
                "degraded": True,
                "caption": caption_of(scene, lang),
                "tier": "still@1200x750",
            }
        languages_scenes.append(entry)
    return {"scenes": languages_scenes}


def copy_shots(work_dir: Path, out_root: Path, lang: str) -> dict:
    shots_dir = out_root / lang / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots_entries = []
    for shot in SHOTS[lang]:
        source = work_dir / "shots" / lang / f"shot-{shot['key']}.png"
        target = shots_dir / f"shot-{shot['key']}.png"
        shutil.copyfile(source, target)
        if target.stat().st_size > SHOT_MAX_BYTES:
            with Image.open(target) as image:
                image.save(target, optimize=True, compress_level=9)
        entry = {
            "key": shot["key"],
            "path": f"{lang}/shots/{target.name}",
            "size": target.stat().st_size,
            "caption": caption_of(shot, lang),
        }
        if shot["key"] == "ai":
            meta_path = work_dir / "shots" / lang / "ai.json"
            source_name = "unknown"
            if meta_path.is_file():
                source_name = json.loads(meta_path.read_text("utf-8")).get("source", "unknown")
            entry["ai_source"] = source_name
        shots_entries.append(entry)
    return {"shots": shots_entries}


def write_manifest(out_root: Path, manifest: dict) -> Path:
    path = out_root / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _scene_path(out_root: Path, entry: dict) -> Path:
    return out_root / entry["path"]


def enforce_total(work_dir: Path, out_root: Path, manifest: dict) -> None:
    """总计超过 25MB 时，按 GIF 从大到小降到最低档，直到达标。

    只处理 manifest 里 landed 的 GIF；degraded 场景（PNG）不参与。
    """
    label = f"{TOTAL_TIER[0]}@{TOTAL_TIER[1]}"
    for _ in range(16):
        write_manifest(out_root, manifest)
        files = [path for path in sorted(out_root.rglob("*")) if path.is_file()]
        total = sum(path.stat().st_size for path in files)
        if total <= TOTAL_MAX_BYTES:
            check_limits(files)
            return
        candidates = []
        for lang in LANGUAGES:
            for entry in manifest["languages"][lang]["scenes"]:
                if entry.get("degraded"):
                    continue
                path = _scene_path(out_root, entry)
                if path.suffix == ".gif" and path.is_file():
                    candidates.append((path.stat().st_size, lang, entry))
        candidates.sort(key=lambda item: item[0], reverse=True)
        rebuilt = False
        for _, lang, entry in candidates:
            if entry.get("tier") == label:
                continue
            scene = next(s for s in GIF_SCENES[lang] if s["key"] == entry["key"])
            candidate, info = render_scene(work_dir, out_root, lang, scene, *TOTAL_TIER)
            if info["size"] > GIF_MAX_BYTES:
                raise ValueError(f"{lang}/{entry['key']} still exceeds GIF limit at {label}")
            target = promote_scene(candidate, out_root, lang, entry["key"])
            entry.update(
                {
                    "size": target.stat().st_size,
                    "frames": info["frames"],
                    "tier": label,
                }
            )
            rebuilt = True
            break
        if not rebuilt:
            raise ValueError(f"assets total {total} bytes, no lower tier left")
    raise ValueError("assets still exceed total limit after 16 rebuilds")


def build_all(work_dir: Path, out_root: Path) -> dict:
    missing = [key for key in LANGUAGES if not (work_dir / "videos" / key).is_dir()]
    if missing:
        raise FileNotFoundError(f"missing recorded videos for: {', '.join(missing)}")
    manifest = {"generated_by": "scripts/showcase/build_assets.py", "languages": {}}
    for lang in LANGUAGES:
        manifest["languages"][lang] = copy_shots(work_dir, out_root, lang)
    scene_count = len(LANGUAGES) * len(GIF_SCENES[LANGUAGES[0]])
    shots_total = sum(
        entry["size"] for lang in LANGUAGES for entry in manifest["languages"][lang]["shots"]
    )
    budget = max(
        512 * 1024,
        (TOTAL_MAX_BYTES - shots_total - 64 * 1024) // scene_count,
    )
    print(f"# per-gif budget: {budget / 1024 / 1024:.2f} MB")
    for lang in LANGUAGES:
        print(f"# {lang}")
        manifest["languages"][lang].update(
            build_language(work_dir, out_root, lang, budget)
        )
    enforce_total(work_dir, out_root, manifest)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build README showcase assets")
    parser.add_argument("--work", default="scripts/showcase/.work")
    parser.add_argument("--out", default=str(ASSET_ROOT))
    args = parser.parse_args(argv)

    manifest = build_all(Path(args.work), Path(args.out))
    files = [path for path in sorted(Path(args.out).rglob("*")) if path.is_file()]
    total = sum(path.stat().st_size for path in files)
    gifs = [path for path in files if path.suffix == ".gif"]
    print(f"built {len(gifs)} gifs, {len(files) - len(gifs) - 1} shots, total {total / 1024 / 1024:.2f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
