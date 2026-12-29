"""Process two real-time 8A replays. Export every recorded game update exactly once."""

import argparse
import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np

import prepare
import runtime as gpu
from record import CLIPS

CACHE = gpu.BUILD / "reel"
MOVIES = ("Core8A-1080p60.mp4", "Core8A-Comparison.mp4")


def frame_id(prefix, n):
    return f"{prefix}-{n:03d}"


def collect(name, sources, player_shadow="rays"):
    folder = sources / name
    if not (folder / "done").is_file():
        raise ValueError(f"Missing completed capture: {name}")
    paths = sorted((p for p in folder.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
    logs = [prepare.read(d, "core") for d in paths]
    if len(paths) != CLIPS[name][2]:
        raise ValueError("Incomplete source: " + name)
    jumps = np.diff([c["update"] for c in logs])
    if not np.all(jumps == 1):
        raise ValueError(f"Nonconsecutive simulation updates at {np.nonzero(jumps != 1)[0]}")
    print(name, len(paths), "consecutive updates", flush=True)
    cache = CACHE / name
    cache.mkdir(exist_ok=True, parents=True)
    fields = {p["id"]: prepare.surfaces.field(p) for p in prepare.surfaces.PROFILES}
    records = []
    for n, (d, log) in enumerate(zip(paths, logs)):
        tag = frame_id(name, n)
        info, frame = prepare.build_frame(d, tag, fields, player_shadow=player_shadow)
        # No artwork is composited here. Each image is rendered by the six-pass GPU path.
        path = cache / (tag + ".npz")
        with path.open("wb") as f:
            keys = ("scene", "back", "emission", *gpu.BASIS)
            if "depth" in frame:
                keys += ("depth", "depthProfile")
            np.savez_compressed(f, **{k: frame[k] for k in keys})
        primary = min(info["blocks"], key=lambda b: b["anchor"][0])
        if primary["ice"] or not primary["shown"]:
            assert not primary["samples"] and primary["flux"] == 0
        records.append(
            {
                "tag": tag,
                "update": log["update"],
                "origin": info["origin"],
                "mode": info["mode"],
                "playerShadow": info["playerShadow"],
                "pose": primary["pose"],
                "ice": primary["ice"],
                "progress": primary["progress"],
                "visible": primary["shown"],
                "power": primary["flux"],
                "parts": info["fragments"],
            }
        )
        if (n + 1) % 45 == 0:
            print(name, "staged", n + 1, flush=True)
    (cache / "sequence.json").write_text(json.dumps(records, indent=2), encoding="utf8")


def bake(name):
    folder = CACHE / name
    records = prepare.read(folder, "sequence")
    path = folder / "frames"
    path.mkdir(exist_ok=True)
    for n in range(0, len(records), 20):
        jobs = []
        with tempfile.TemporaryDirectory(prefix="Core8A-film-") as tmp:
            d = Path(tmp)
            for log in records[n : n + 20]:
                tag = log["tag"]
                with np.load(folder / (tag + ".npz"), allow_pickle=False) as frame:
                    for key, opts in [("local", {"environment": 0.0, "block": 0.0}), ("full", {})]:
                        jobs.append(gpu.stage(d, tag, frame, key, opts, "lit"))
            gpu.run(d, jobs, True, quiet=True)
            for row in jobs:
                tag, job, _ = row.split()
                result = d / (tag + "-" + job + ".rgba")
                if result.stat().st_size != gpu.N * 4:
                    raise ValueError(tag)
                (path / result.name).write_bytes(result.read_bytes())
        print(name, "rendered", min(n + 20, len(records)), flush=True)


def labels(text, x, y, size, color="F0F1F4", when=None):
    base = f"drawtext=fontfile=msyhbd.ttc:text='{text}':x={x}:y={y}:fontsize={size}:fontcolor=0x{color}"
    return base + (f":enable='{when}'" if when else "")


def encode(destination, fonts):
    destination.mkdir(exist_ok=True, parents=True)
    paths = [(destination / m).resolve() for m in MOVIES]
    if any(p.exists() for p in paths):
        raise FileExistsError("Use a new movie directory")
    shots = [prepare.read(CACHE / k, "sequence") for k in CLIPS]
    cuts = []
    frames = []
    for name, logs in zip(CLIPS, shots):
        for item in logs:
            phase = ("热态" if item["mode"] == "Hot" else "冷态") if name == "clip-thermal" else "弹射与重组"
            desc = ("8A   /   b-04     " + phase) if name == "clip-thermal" else "8A   /   b-01     " + phase
            if not cuts or cuts[-1][0] != desc:
                cuts.append((desc, len(frames)))
            frames.append((name, item))
    # Four integer-upscaled samples per game pixel per side. Labels and bars
    # stay outside both 320x180 gameplay rectangles. Keep exposure and bloom identical.
    filters = [
        "[0:v]split=2[l][r]",
        "[l]crop=320:180:320:0,scale=1920:1080:flags=neighbor:out_color_matrix=bt709,format=yuv420p[full]",
    ]
    ab = [
        "[r]scale=2560:720:flags=neighbor:out_color_matrix=bt709",
        "format=yuv420p",
        "pad=2560:864:0:82:color=0x0e1117",
        "drawbox=x=30:y=25:w=6:h=32:color=0x9DA6B5:t=fill",
        "drawbox=x=1310:y=25:w=6:h=32:color=0xFFAA55:t=fill",
        labels("自亮与原有局部灯光", 54, 21, 35),
        labels("背景与弹块投光  +  跨层漫反射", 1336, 21, 35),
        labels("CelesteRender    /    Vulkan    ·    60 fps", "w-tw-34", 818, 24, "A8B1C1"),
    ]
    for i, (desc, start) in enumerate(cuts):
        last = cuts[i + 1][1] if i + 1 < len(cuts) else len(frames)
        ab.append(labels(desc, 32, 816, 26, "CDD6E1", f"between(n,{start},{last - 1})"))
    filters.append(",".join(ab) + "[ab]")

    def options(stream, path):
        return [
            "-map",
            stream,
            "-an",
            "-c:v",
            "libx264",
            "-threads",
            "6",
            "-preset",
            "medium",
            "-crf",
            "12",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-color_range",
            "tv",
            "-movflags",
            "+faststart",
            path,
        ]

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-n",
        "-f",
        "rawvideo",
        "-pixel_format",
        "rgba",
        "-video_size",
        "640x180",
        "-framerate",
        "60",
        "-i",
        "pipe:0",
        "-filter_complex",
        ";".join(filters),
        *options("[full]", paths[0]),
        *options("[ab]", paths[1]),
    ]
    with subprocess.Popen(cmd, cwd=fonts, stdin=subprocess.PIPE) as process:
        try:
            for name, log in frames:
                pair = []
                for key in ("local", "full"):
                    raw = CACHE / name / "frames" / (log["tag"] + "-" + key + ".rgba")
                    pair.append(np.fromfile(raw, "u1").reshape(gpu.FRAME))
                process.stdin.write(np.concatenate(pair, axis=1).tobytes())
        finally:
            process.stdin.close()
        if process.wait() != 0:
            raise RuntimeError("video encoding failed")
    report = {"frames": len(frames), "fps": 60, "duration": len(frames) / 60, "cuts": cuts, "shots": []}
    for name, seq in zip(CLIPS, shots):
        report["shots"].append(
            {
                "take": name,
                "count": len(seq),
                "first": seq[0]["update"],
                "last": seq[-1]["update"],
                "states": Counter(s["pose"] for s in seq),
                "modes": Counter(s["mode"] for s in seq),
            }
        )
    (destination / "timeline.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    print(report)


def check(destination):
    """Decode both movies and compare every game-pixel centre to the GPU buffers."""
    entries = []
    for name in CLIPS:
        sequence = prepare.read(CACHE / name, "sequence")
        if len(sequence) != CLIPS[name][2] or not np.all(np.diff([s["update"] for s in sequence]) == 1):
            raise ValueError(f"Incomplete frame sequence: {name}")
        if any(s["power"] for s in sequence if s["ice"] or not s["visible"]):
            raise ValueError("Inactive block still projects")
        entries.extend((name, item["tag"]) for item in sequence)
    stats = {}
    for filename, planes in zip(MOVIES, [("full",), ("local", "full")]):
        width = 320 * len(planes)
        path = destination / filename
        meta = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height,nb_frames,avg_frame_rate,duration,color_space:frame=pts_time",
                    "-of",
                    "json",
                    path,
                ]
            )
        )
        timestamps = np.array([float(f["pts_time"]) for f in meta["frames"]])
        if len(timestamps) != len(entries) or np.max(abs(timestamps - np.arange(len(entries)) / 60)) > 1.0e-6:
            raise ValueError("Movie did not preserve 60 Hz timestamps")
        # Convert 4:2:0 to RGB before sampling. Downscaling in YUV would
        # introduce another chroma resampling step unrelated to the encode.
        crop = "crop=2560:720:0:82," if len(planes) == 2 else ""
        filters = crop + f"format=rgb24,scale={width}:180:flags=neighbor"
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-threads",
            "4",
            "-i",
            path,
            "-vf",
            filters,
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        errors = []
        with subprocess.Popen(cmd, stdout=subprocess.PIPE) as decoder:
            for name, tag in entries:
                pixels = np.frombuffer(decoder.stdout.read(width * 180 * 3), "u1").reshape(180, width, 3)
                for j, key in enumerate(planes):
                    target = np.fromfile(CACHE / name / "frames" / f"{tag}-{key}.rgba", "u1").reshape(
                        gpu.FRAME
                    )
                    delta = np.abs(pixels[:, j * 320 : (j + 1) * 320].astype("i2") - target[..., :3])
                    errors.append((delta.mean(), np.square(delta.astype(float)).mean(), delta.max()))
            if decoder.stdout.read(1) or decoder.wait() != 0:
                raise RuntimeError(f"Decode failed: {path}")
        values = np.array(errors)
        stats[filename] = {
            "meta": meta["streams"][0],
            "decoded": len(entries),
            "mae": round(float(values[:, 0].mean()), 4),
            "peak": int(values[:, 2].max()),
            "psnr_native_centers": round(float(10 * np.log10(255**2 / values[:, 1].mean())), 2),
            "worst_frame_mae": round(float(values[:, 0].max()), 4),
        }
    (destination / "video-check.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("steps", nargs="+", choices=["collect", "render", "encode", "check"])
    parser.add_argument("--sources", type=Path, default=gpu.BUILD / "clips")
    parser.add_argument("--destination", type=Path, default=gpu.ROOT / "movies")
    parser.add_argument("--fonts", type=Path, default=Path("C:/Windows/Fonts"))
    parser.add_argument("--take", choices=list(CLIPS))
    parser.add_argument("--player-shadow", choices=prepare.PLAYER_SHADOWS, default="rays")
    args = parser.parse_args()
    for step in args.steps:
        if step == "check":
            check(args.destination)
            continue
        if step == "encode":
            encode(args.destination, args.fonts)
            continue
        for key in [args.take] if args.take else CLIPS:
            if step == "collect":
                collect(key, args.sources, args.player_shadow)
            else:
                bake(key)
