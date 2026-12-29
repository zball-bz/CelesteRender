"""6A optical replay. Feed identical captures to all solvers; never relight from RGB."""

import argparse
import csv
import hashlib
import json
from time import perf_counter

import numpy as np

from gi_runtime import BUILD, OUT, ROOT, run
from lab import cap, frame

CLIPS = (("clip-lake", 163), ("clip-under", 375))
COUNT = sum(length for _, length in CLIPS)
CACHE = BUILD / "beam6a"
RESULT = OUT / "beam6a"
PROFILES = ("beam-flat", "beam", "beam-live", "material")
GUARD = 40
WEIGHTS = np.array([0.21, 0.72, 0.07], dtype="f4")


def capture_index():
    official = ROOT.parent / "CelesteTAS-official/6A.tas"
    route = official.read_text(encoding="utf-8-sig") if official.is_file() else None
    entries = []
    for clip, length in CLIPS:
        directory = ROOT / "build/water-6a/scenes" / clip
        script = (directory / "take.tas").read_text(encoding="utf-8-sig")
        if not script.strip() or (route is not None and not route.startswith(script)):
            raise ValueError(f"{clip}: TAS capture is not a prefix of the local 6A.tas")
        entries.append(
            {
                "capture": clip,
                "length": length,
                "checked_local_tas": route is not None,
                "script_sha256": hashlib.sha256(script.encode()).hexdigest(),
            }
        )
    return entries


def digest(v, h):
    check = hashlib.sha256()
    check.update(v)
    check.update(h)
    return check.digest()


def distribution(values):
    return dict(zip(("p50", "p95", "p99", "max"), np.percentile(values, [50, 95, 99, 100]).round(6).tolist()))


def timed(rows, repeats):
    gpu = np.zeros((repeats, 5))
    for row in rows:
        part = row["part"]
        if part == "full":
            index = 4
        elif part in ("material", "surface", "cones"):
            index = 0
        elif part.startswith("direct"):
            index = 1
        elif part.startswith("return"):
            index = 2
        elif part in ("line", "shade", "interface"):
            index = 3
        else:
            raise ValueError(part)
        gpu[int(row["iteration"]), index] += float(row["ms"])
    if np.min(gpu[:, 4]) <= 0 or not np.allclose(gpu[:, :4].sum(1), gpu[:, 4], atol=0.0005):
        raise ValueError("Incomplete GPU timestamps")
    return gpu


def difference(a, b):
    e = np.abs(a.astype("i2") - b).max(axis=-1)
    return np.bincount(e.ravel(), minlength=256)


def error_summary(hist):
    total = int(hist.sum())
    return {
        "mean": round(float(hist @ np.arange(256) / total), 5),
        "p99": int(hist.cumsum().searchsorted(total * 0.99)),
        "peak": int(hist.nonzero()[0][-1]),
        "over8_percent": round(float(100 * hist[9:].sum() / total), 5),
    }


def render(repeats):
    clips = capture_index()
    CACHE.mkdir(exist_ok=True, parents=True)
    RESULT.mkdir(exist_ok=True, parents=True)
    rgb = np.lib.format.open_memmap(CACHE / "rgb.tmp", mode="w+", dtype="u1", shape=(COUNT, 2, 180, 320, 3))
    optical = np.lib.format.open_memmap(
        CACHE / "light.tmp", mode="w+", dtype="f4", shape=(COUNT, 2, 180, 320)
    )
    hist = {key: np.zeros(256, "i8") for key in ("normal", "live")}
    timestamps = {method: [] for method in PROFILES}
    metadata = []
    started = perf_counter()
    with (CACHE / "timings.tmp").open("w", newline="") as out:
        table = csv.writer(out)
        table.writerow(
            ["clip", "frame", "update", "method", "repeat", "input", "direct", "returns", "detector", "full"]
        )
        for shot in clips:
            name, length = shot["capture"], shot["length"]
            shot["ray_pixels_excluded"] = 0
            for start in range(0, length, 32):
                batch = [frame(2, name, j, GUARD) for j in range(start, min(length, start + 32))]
                for f in batch:
                    # Check the captured base too: merely zeroing the decorative
                    # overlay would not help if its colour was baked into albedo.
                    s = f.stage
                    if s.water.any():
                        np.testing.assert_array_equal(s.dry[s.water], cap.c.image(s.p, "dry")[s.water])
                        shot["ray_pixels_excluded"] += int(np.count_nonzero(s.rays[..., 3][s.water]))
                    del s.rays  # fail on any attempted use in either display
                # A solve with no previous frame, reversed order and no controls.
                reference = {
                    f.name: digest(v, h) for f, _, v, h, _ in run(batch[::-1], ["beam"], compact=True)
                }
                for f, method, v, h, rows in run(batch, PROFILES, repeats, True, show_device=not metadata):
                    s = f.stage
                    idx = len(metadata)
                    if method == PROFILES[0]:
                        if s.frame == 0:
                            shot["first_update"] = f.update
                            shot["room"] = f.room
                        if (
                            f.update != shot["first_update"] + s.frame
                            or f.room != shot["room"]
                            or s.meta["sid"] != "Celeste/6-Reflection"
                            or s.meta["frame"] != s.frame
                        ):
                            raise ValueError(f"Capture discontinuity: {f.name}")
                        record = {
                            "clip": name,
                            "frame": s.frame,
                            "update": f.update,
                            "room": f.room,
                            "player": np.subtract(s.info["player"], s.origin).astype(float).tolist(),
                            "tension": sum(o["tensions"] for o in s.info["bodies"]),
                            "ripples": sum(o["ripples"] for o in s.info["bodies"]),
                        }
                    gpu = timed(rows, repeats)
                    timestamps[method].append(gpu)
                    for r, times in enumerate(gpu):
                        table.writerow([name, s.frame, f.update, method, r, *times.round(6)])
                    record[method] = float(np.round(np.median(gpu[:, 4]), 6))
                    if method == "beam-flat":
                        rgb[idx, 0] = f.display(v, h)
                        flat = v[..., :3].sum(0)
                    elif method == "beam":
                        if reference.pop(f.name) != digest(v, h):
                            raise ValueError(f"Order-dependent solver output: {f.name}")
                        rgb[idx, 1] = f.display(v, h)
                        delta = difference(rgb[idx, 1], rgb[idx, 0])
                        hist["normal"] += delta
                        # Surface/medium lighting only. No second render of the UV or actor art.
                        diff = (v[..., :3].sum(0) - flat) @ WEIGHTS
                        optical[idx, 0] = diff
                        optical[idx, 1] = h[3, GUARD : GUARD + 180, GUARD : GUARD + 320]
                        record.update(
                            {
                                "affected": int(delta[1:].sum()),
                                "over8": int(delta[9:].sum()),
                                "peak_luma_change": float(np.max(abs(diff))),
                            }
                        )
                    elif method == "beam-live":
                        hist["live"] += difference(f.display(v, h), rgb[idx, 1])
                    if method == PROFILES[-1]:
                        metadata.append(record)
                if reference:
                    raise ValueError("Missing output frames")
                print(name, len(metadata), "/", COUNT, round(perf_counter() - started, 1), "s", flush=True)

    if len(metadata) != COUNT:
        raise ValueError("Unexpected frame count")
    rgb.flush()
    optical.flush()
    del rgb, optical
    fields = ["input", "direct", "returns", "detector", "full"]
    result = {
        "clips": clips,
        "count": COUNT,
        "repeats": repeats,
        "fps": 60,
        "pad": 64,
        "guard": GUARD,
        "display_error": {key: error_summary(value) for key, value in hist.items()},
        "gpu_ms": {},
        "reverse_checked": COUNT,
    }
    for method, values in timestamps.items():
        all_times = np.concatenate(values)
        if all_times.shape != (COUNT * repeats, len(fields)):
            raise ValueError("Timing count mismatch")
        result["gpu_ms"][method] = {name: distribution(t) for name, t in zip(fields, all_times.T)}
    for name in ("rgb", "light"):
        (CACHE / (name + ".tmp")).replace(CACHE / (name + ".npy"))
    (CACHE / "timings.tmp").replace(RESULT / "timings.csv")
    (CACHE / "motion.json").write_text(json.dumps(metadata, indent=2), encoding="utf8")
    (RESULT / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("need at least one timing sample")
    render(args.repeats)
