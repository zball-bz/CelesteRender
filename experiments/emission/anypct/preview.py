"""Turn the lossless review samples into a silent, input-paced A/B video."""
import argparse
import json
import os
import subprocess
import tempfile
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from audit import AREAS, BUILD, OUT, load
from verify import read_picture

SCALE = 4
WIDTH, HEIGHT = 320 * SCALE, 180 * SCALE
CANVAS = (2 * WIDTH, HEIGHT + 160)
TEXT, SECONDARY, GREEN = "#ecf3fa", "#a7b7c5", "#76e4bb"


@lru_cache(None)
def font(size, face="msyh"):
    directory = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    name = face + (".ttc" if face.startswith("msyh") else ".ttf")
    return ImageFont.truetype(str(directory / name), size)


def label(draw, x, y, text, size=30, color=TEXT, face="msyh", anchor="lm"):
    draw.text((x, y), text, fill=color, font=font(size, face), anchor=anchor)


def picture(root, version, page, shot, maximum):
    _, data = read_picture(root / str(page["id"]), shot)
    view = Image.new("RGB", CANVAS, "#12171d")
    draw = ImageDraw.Draw(view)
    t = shot["time"]
    stamp = t["fileTicks"] // 10000
    tag = page["chapter"]
    native = tag == "UI"
    if native:
        label(draw, 28, 37, "CELESTE    /    ANY%      ·      " + t["scene"], 32, GREEN, "consolab")
        label(draw, CANVAS[0]-28, 37, "原生菜单与过场", 28, SECONDARY, anchor="rm")
        place = "UI    /    " + t["scene"]
    else:
        label(draw, 28, 37, "原版画面", 32, TEXT, "msyhbd")
        label(draw, WIDTH+28, 37, "PS-RHRC    /    GI 诊断", 32, GREEN, "msyhbd")
        label(draw, WIDTH-28, 37, "CELESTE    /    ANY%", 28, SECONDARY, "consola", "rm")
        label(draw, CANVAS[0]-28, 37, "未叠加原版镜头与 HUD", 26, SECONDARY, anchor="rm")
        place = f'{tag}   {AREAS[tag]}      /      {page["room"]}'
        if page["occurrence"] > 1:
            place += f'   ·   第 {page["occurrence"]} 次进入'
    for i in range(1 if native else 2):
        arr = data[:180, i*320:(i+1)*320, :3]
        frame = Image.fromarray(arr).resize((WIDTH, HEIGHT), Image.Resampling.NEAREST)
        view.paste(frame, (WIDTH//2 if native else i*WIDTH, 76))
    label(draw, 28, 832, place, 30, TEXT, "msyhbd")
    label(draw, WIDTH, 832, f'TAS   {shot["frame"]:05d}       IGT   {stamp//60000:02d}:{stamp//1000%60:02d}.{stamp%1000:03d}',
          31, SECONDARY, "consola", "mm")
    label(draw, CANVAS[0]-28, 832, f"采样预览    ·    {version[:8]}", 26, SECONDARY, anchor="rm")
    draw.rectangle((0, CANVAS[1]-6, round(CANVAS[0]*shot["step"]/maximum), CANVAS[1]-1), fill=GREEN)
    return view


def schedule():
    version = load(OUT / "bake.json")["version"]
    check = load(OUT / "checks.json")
    if version != check["version"]:
        raise ValueError("Verify this bake before exporting")
    pages = load(OUT / "inventory.json")["pages"]
    result = []
    for page in pages:
        shots = load(BUILD / "bakes" / version / f'{page["id"]}.json')
        brief = {k: page[k] for k in ("id", "chapter", "room", "occurrence")}
        for s in shots:
            # A UI boundary and the first world sample can share an input.
            # Split that 1/60 s, never stretch the rest of the route.
            pts = 2 * (s["step"] - 1)
            if result and pts == result[-1][0]:
                pts += 1
            if result and pts <= result[-1][0]:
                raise ValueError("Nonmonotonic observation sequence")
            result.append((pts, brief, s))
    end = load(OUT / "validation.json")["survey"]["step"]
    if len(result) != check["samples"] or result[0][0] != 0 or result[-1][2]["step"] != end:
        raise ValueError("A complete verified survey is required")
    return version, result, end


def save_frame(args):
    directory, version, i, page, shot, end = args
    frame = picture(OUT / "data" / version, version, page, shot, end)
    frame.save(directory / f"{i}.png", compress_level=1)


def check_video(path, pts, end):
    data = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,duration",
        "-of", "json", path,
    ]))["streams"]
    video = [s for s in data if s["codec_type"] == "video"]
    if len(video) != 1 or any(s["codec_type"] == "audio" for s in data):
        raise ValueError("Expected one silent video")
    if (video[0]["width"], video[0]["height"]) != CANVAS or abs(float(video[0]["duration"]) - end/60) > .001:
        raise ValueError(f"Incorrect output dimensions or duration: {video}")
    times = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
        "-of", "csv=p=0", path,
    ], text=True)
    actual = sorted(round(float(t)*120) for t in times.splitlines())
    if actual != pts:
        raise ValueError(f"Output timestamps differ: {len(actual)} vs {len(pts)}")
    print(video[0], len(actual), "timestamps matched", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--limit", type=int, help="Short export for testing, in samples")
    args = parser.parse_args()
    target = args.output.resolve()
    if target.exists() or target.suffix.lower() != ".mp4" or not 1 <= args.jobs <= 16:
        parser.error("Use a new .mp4 name and 1–16 workers")
    version, frames, total = schedule()
    end = total
    if args.limit:
        if not 1 <= args.limit < len(frames):
            parser.error("Invalid sample limit")
        frames = frames[:args.limit]
        end = frames[-1][2]["step"]
    pts = [v[0] for v in frames]
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        directory = Path(tmp)
        inputs = [(directory, version, i, p, s, total) for i, (_, p, s) in enumerate(frames)]
        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            for i, _ in enumerate(pool.map(save_frame, inputs, chunksize=6), 1):
                if i % 1000 == 0 or i == len(frames):
                    print(f"{i}/{len(frames)} samples", flush=True)
        # The concat demuxer gives the last image one tick. Put an identical
        # packet at the end of its hold to make duration exact in every player.
        if pts[-1] < 2*end-1:
            pts.append(2*end-1)
        lines = ["ffconcat version 1.0"]
        for i, start in enumerate(pts):
            stop = pts[i+1] if i+1 < len(pts) else 2*end
            lines += [f"file {min(i, len(frames)-1)}.png", "option framerate 120", f"duration {(stop-start)/120:.9f}"]
        (directory / "frames.txt").write_text("\n".join(lines)+"\n", encoding="ascii")
        chapters = [(0, "开始 · Any%")]
        used = set()
        for t, p, _ in frames:
            c = p["chapter"]
            if c != "UI" and c not in used:
                chapters.append((t, c + " " + AREAS[c]))
                used.add(c)
        meta = [";FFMETADATA1", "title=Celeste Any% · 原版与 GI 采样对照"]
        for i, (t, name) in enumerate(chapters):
            stop = chapters[i+1][0] if i+1 < len(chapters) else 2*end
            meta.extend(["[CHAPTER]", "TIMEBASE=1/120", f"START={t}", f"END={stop}", "title="+name])
        (directory / "chapters.txt").write_text("\n".join(meta)+"\n", encoding="utf8")
        video = directory / "preview.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
            "-i", "frames.txt", "-f", "ffmetadata", "-i", "chapters.txt", "-map", "0:v", "-an",
            "-map_metadata", "1", "-map_chapters", "1", "-fps_mode", "vfr", "-enc_time_base:v", "1:120",
            "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-c:v", "libx264", "-crf", "15", "-preset", "medium", "-bf", "0", "-g", "60",
            "-threads", "16", "-video_track_timescale", "12000", "-movflags", "+faststart", video,
        ], cwd=directory, check=True)
        check_video(video, pts, end)
        video.rename(target)
    print(target, target.stat().st_size, "bytes", flush=True)


if __name__ == "__main__":
    main()
