"""Replay the same two optical solves through the classic and linear HDR cameras."""

import argparse
import json
import tempfile
from pathlib import Path
from time import perf_counter

import numpy as np

from beam_motion import (
    COUNT,
    GUARD,
    WEIGHTS,
    capture_batch,
    capture_index,
    distribution,
    error_summary,
    frame_record,
)
from gi_runtime import BUILD, DEFAULT_FOCUS, OUT, H, W, run_hdr
from lab import cap
from water_view import geometry, movable_water

CACHE = BUILD / "hdr6a"
RESULT = OUT / "hdr6a"
CAMERAS = ("classic", "hdr")
Y709 = np.array([0.2126, 0.7152, 0.0722], "f4")


def masks(f):
    """The scattering source mask and a separate visible-water measurement mask."""
    s, d = f.stage, f.materials
    actor, dye = s.actor | d.actor, cap.c.cover(s, d)
    y, x = cap.c.coords(s)
    depth = geometry(s).depth[y, x]
    visible = s.water & s.water[y, x] & (s.owner == s.owner[y, x])
    visible &= ~(actor | actor[y, x] | s.solid | s.surface | s.surface[y, x] | s.fall)
    visible &= ~s.front[y, x] & ~dye[y, x] & (s.narrow[y, x, 3] == 0)
    visible &= (depth >= 1.0) & (depth < 40.0)
    return movable_water(s, actor, dye), visible


def check_exchange(screen, owner, movable):
    delta = screen.exchange
    if delta[~movable].any():
        raise ValueError("Scattering exchange outside open water")
    if (delta @ WEIGHTS + 0.65 * screen.scattering).min() < -1e-6:
        raise ValueError("Scattering donor overspent")
    # Opposite transfers must balance in every pool and RGB channel, even
    # before any attenuation, compositing, tone curve or palette operation.
    worst = 0.0
    for pool in np.unique(owner[movable]):
        dx = delta[owner == pool]
        residual = float(np.abs(dx.sum(0, dtype="f8")).max())
        if residual > 1e-6 * max(1.0, np.abs(dx).sum(dtype="f8")):
            raise ValueError(f"Unbalanced scattering in pool {pool}: {residual}")
        worst = max(worst, residual)
    return worst


def normal_response(real, control):
    """Signed change of the RGB channel with the largest absolute difference."""
    delta = real.astype("i2") - control
    channel = np.argmax(np.abs(delta), axis=-1, keepdims=True)
    return np.take_along_axis(delta, channel, axis=-1)[..., 0]


def record(tmp, repeats, focus):
    clips = capture_index()
    shape = (COUNT, 2, H, W)
    rgb = np.empty((*shape, 3), "u1")
    response = np.empty(shape, "<i2")
    hist = np.zeros((2, 256), "i8")
    timings = {"hdr": [], "full": []}
    metadata = []
    residual = peak = 0.0
    started = perf_counter()
    cap.select(2)
    linear = cap.c.lighting.linear(np.arange(256, dtype="u1"))
    for shot in clips:
        for start in range(0, shot["length"], 32):
            batch = capture_batch(shot, start)
            jobs = run_hdr(batch, ("beam-flat", "beam"), repeats, focus=focus, show_device=not metadata)
            for f, method, v, h, rows, screen in jobs:
                if not np.array_equal(h[3], h[4]):
                    raise ValueError(f"Unexpected legacy stripe gain: {f.name}")
                if method == "beam-flat":
                    movable, roi = masks(f)
                residual = max(residual, check_exchange(screen, f.stage.owner, movable))
                # The two cameras share these exact v, h arrays. Grid normals
                # change only the light solve, never the art, reflection or UV.
                images = np.stack((f.display(v, h), cap.c.grade(screen.srgb)))
                if method == "beam-flat":
                    flat = images
                    continue
                for part, values in timings.items():
                    times = [float(r["ms"]) for r in rows if r["part"] == part]
                    if len(times) != repeats or min(times) <= 0:
                        raise ValueError(f"Incomplete {part} timestamps: {f.name}")
                    values.extend(times)
                i = len(metadata)
                rgb[i] = images
                response[i] = normal_response(images, flat)
                peak = max(peak, float(screen.linear.max()))
                rec = frame_record(f)
                rec["pixels"] = int(roi.sum())
                for j, name in enumerate(CAMERAS):
                    diff = np.abs(response[i, j][roi])
                    hist[j] += np.bincount(diff, minlength=256)
                    luma = linear[images[j]] @ Y709
                    rec[name] = {
                        "mean_y": float(luma.mean()),
                        "water_sum_y": float(luma[roi].sum(dtype="f8")),
                        "response": float(diff.mean()) if diff.size else None,
                        "highlights": int((images[j].max(-1) >= 250).sum()),
                    }
                metadata.append(rec)
            print(
                shot["capture"],
                len(metadata),
                "/",
                COUNT,
                round(perf_counter() - started, 1),
                "s",
                flush=True,
            )

    pixels = sum(r["pixels"] for r in metadata)
    if len(metadata) != COUNT or not pixels or peak <= 1.0 or np.any(hist.sum(1) != pixels):
        raise ValueError("Incomplete 6A HDR recording")
    report = {
        "clips": clips,
        "count": COUNT,
        "fps": 60,
        "guard": GUARD,
        "focus": focus,
        "water_pixels": pixels,
        "water_frames": sum(r["pixels"] > 0 for r in metadata),
        "peak_linear": peak,
        "max_pool_exchange_residual": residual,
        "repeats": repeats,
        "gpu_ms": {part: distribution(values) for part, values in timings.items()},
    }
    for j, name in enumerate(CAMERAS):
        ys = np.asarray([r[name]["mean_y"] for r in metadata])
        # Exclude the edit between two unrelated stretches of the TAS.
        step = np.abs(np.diff(ys))[[r["frame"] > 0 for r in metadata[1:]]]
        report[name] = {
            "water_normal_response": error_summary(hist[j]),
            "mean_y": float(ys.mean()),
            "water_mean_y": sum(r[name]["water_sum_y"] for r in metadata) / pixels,
            "frame_mean_y_abs_step": distribution(step),
            "percent_any_channel_ge250": 100 * sum(r[name]["highlights"] for r in metadata) / (COUNT * W * H),
        }
    np.save(tmp / "rgb.npy", rgb)
    np.save(tmp / "response.npy", response)
    (tmp / "motion.json").write_text(json.dumps(metadata, indent=2), encoding="utf8")
    (tmp / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report, indent=2))


def render(repeats, focus):
    CACHE.mkdir(exist_ok=True, parents=True)
    RESULT.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as staging:
        tmp = Path(staging)
        record(tmp, repeats, focus)
        for name in ("rgb.npy", "response.npy", "motion.json"):
            (tmp / name).replace(CACHE / name)
        (tmp / "metrics.json").replace(RESULT / "metrics.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--focus", type=float, default=DEFAULT_FOCUS)
    args = parser.parse_args()
    if args.repeats < 1 or not 0 <= args.focus <= 2.5:
        parser.error("need at least one timed solve and focus in [0, 2.5]")
    render(args.repeats, args.focus)
