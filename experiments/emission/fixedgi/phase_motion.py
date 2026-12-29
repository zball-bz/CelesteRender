"""Replay both local 6A TAS captures through PS-RHRC and the same linear HDR camera."""

import argparse
import csv
import json
import tempfile
from collections import defaultdict
from pathlib import Path
from time import perf_counter

import numpy as np

from beam_motion import (
    COUNT,
    GUARD,
    WEIGHTS,
    capture_batch,
    capture_index,
    difference,
    digest,
    distribution,
    error_summary,
    frame_record,
)
from gi_runtime import BUILD, H, OUT, W, run_hdr
from hdr_motion import masks
from lab import cap

CACHE = BUILD / "phase6a"
RESULT = OUT / "phase6a"
PROFILES = ("phase-flat", "phase", "phase-lite", "phase-fine", "beam")


def signature(v, h, camera):
    # RGB and linear views both alias strided channels of the HDR readback.
    return digest(v, h[-2:]), digest(camera.linear.copy(), camera.srgb.copy())


def record(tmp, repeats):
    clips = capture_index()
    rgb = np.empty((COUNT, 2, H, W, 3), dtype="u1")
    light = np.empty((COUNT, 2, H, W), dtype="f4")
    hist = {m: np.zeros(256, "i8") for m in PROFILES if m != "phase"}
    times = {m: defaultdict(list) for m in PROFILES}
    metadata = []
    start_time = perf_counter()
    cap.select(2)
    with (tmp / "timings.csv").open("w", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["capture", "frame", "method", "iteration", "part", "gpu_ms", "host_ms"])
        for shot in clips:
            for start in range(0, shot["length"], 32):
                batch = capture_batch(shot, start)
                # No optical enhancement in the display, including for the old solver.
                check = {
                    f.name: signature(v, h, camera)
                    for f, _, v, h, _, camera in run_hdr(batch[::-1], ("phase",), focus=0)
                }
                # Compare the camera-only reduction against a reversed,
                # five-field solve, not just another run of the same mask.
                jobs = run_hdr(batch, PROFILES, repeats, focus=0, show_device=not metadata, interface_only=True)
                for f, method, v, h, rows, camera in jobs:
                    i = len(metadata)
                    if camera.exchange.any() or not np.array_equal(h[0], h[1]):
                        raise ValueError(f"Unexpected display gain: {f.name}/{method}")
                    if method == "phase-flat":
                        item = frame_record(f)
                        _, roi = masks(f)
                        item["pixels"] = int(roi.sum())
                        rgb[i, 0] = cap.c.grade(camera.srgb)
                        flat = v[..., :3].sum(0)
                    elif method == "phase":
                        if check.pop(f.name) != signature(v, h, camera):
                            raise ValueError(f"History or batch-order dependence: {f.name}")
                        rgb[i, 1] = cap.c.grade(camera.srgb)
                        hist["phase-flat"] += difference(rgb[i, 1][roi], rgb[i, 0][roi])
                        light[i, 0] = (v[..., :3].sum(0) - flat) @ WEIGHTS
                        light[i, 1] = h[0, GUARD : GUARD + H, GUARD : GUARD + W]
                        item["peak_hdr"] = float(camera.linear.max())
                    else:
                        hist[method] += difference(cap.c.grade(camera.srgb)[roi], rgb[i, 1][roi])
                    total = []
                    for row in rows:
                        part, ms = row["part"], float(row["ms"])
                        times[method][part].append(ms)
                        if part == "full":
                            total.append(ms)
                        table.writerow([item["clip"], item["frame"], method, row["iteration"], part, ms, row["host"]])
                    if len(total) != repeats or min(total) <= 0:
                        raise ValueError(f"Incomplete GPU timing for {f.name}/{method}")
                    item[method] = float(np.median(total))
                    if method == PROFILES[-1]:
                        metadata.append(item)
                if check:
                    raise ValueError("Missing replay output")
                elapsed = round(perf_counter() - start_time, 1)
                print(shot["capture"], len(metadata), "/", COUNT, elapsed, "s", flush=True)
    pixels = sum(r["pixels"] for r in metadata)
    if len(metadata) != COUNT or not pixels or any(h.sum() != pixels for h in hist.values()):
        raise ValueError("Incomplete phase-space replay")
    stats = {
        "clips": clips,
        "count": COUNT,
        "fps": 60,
        "guard": GUARD,
        "repeats": repeats,
        "focus": 0,
        "reverse_checked": COUNT,
        "interface_only": True,
        "water_frames": sum(r["pixels"] > 0 for r in metadata),
        "water_pixels": pixels,
        "peak_hdr": max(r["peak_hdr"] for r in metadata),
        "water_difference_from_phase": {m: error_summary(h) for m, h in hist.items()},
        "gpu_ms": {m: {k: distribution(v) for k, v in parts.items()} for m, parts in times.items()},
    }
    np.save(tmp / "rgb.npy", rgb)
    np.save(tmp / "light.npy", light)
    (tmp / "motion.json").write_text(json.dumps(metadata, indent=2), encoding="utf8")
    (tmp / "metrics.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
    print(json.dumps({m: v["full"] for m, v in stats["gpu_ms"].items()}, indent=2))


def video(gpu):
    from beam_film import Compare, REPLAYS, encode

    stats = json.loads((RESULT / "metrics.json").read_text(encoding="utf8"))
    rows = json.loads((CACHE / "motion.json").read_text(encoding="utf8"))
    rgb = np.load(CACHE / "rgb.npy", mmap_mode="r")
    light = np.load(CACHE / "light.npy", mmap_mode="r")
    if len(rows) != COUNT or len(rgb) != COUNT or len(light) != COUNT:
        raise ValueError("Incomplete PS-RHRC replay cache")
    view = Compare(rows, {**stats, "gpu": gpu}, rgb, light)
    data = {
        "gpu": gpu,
        "slow_replays": REPLAYS,
        "clean": encode("6A-Phase.mp4", rgb[:, 1], COUNT, True, directory=RESULT),
        "compare": encode("6A-Phase-Compare.mp4", view.sequence(), len(view.program), False, directory=RESULT),
    }
    (RESULT / "video.json").write_text(json.dumps(data, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--gpu", default="Offscreen", help="Device label for the comparison video")
    parser.add_argument("--video", action="store_true", help="Also encode and verify both silent videos")
    parser.add_argument("--video-only", action="store_true", help="Reuse the last complete measurement")
    args = parser.parse_args()
    if not 1 <= args.repeats <= 12000:
        parser.error("need 1 to 12000 timed samples per method")
    if not args.video_only:
        CACHE.mkdir(exist_ok=True, parents=True)
        RESULT.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as staging:
            tmp = Path(staging)
            record(tmp, args.repeats)
            for name in ("motion.json", "rgb.npy", "light.npy"):
                (tmp / name).replace(CACHE / name)
            for name in ("timings.csv", "metrics.json"):
                (tmp / name).replace(RESULT / name)
    if args.video or args.video_only:
        video(args.gpu)
