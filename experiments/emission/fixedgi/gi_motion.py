"""Measure material replay against the previous 64px-guard replay. Local data only."""

import csv
import json
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import numpy as np

from gi_runtime import BUILD, OUT
from lab import PRIOR, cap, frame, run

CLIPS = {"city": 0, "city2": 0, "ridge": 1, "gust": 1, "lake": 2, "under": 2, "thermal": 0, "impact": 0}
CACHE = BUILD / "sequence"
OLD = PRIOR / "clips"
COUNT = 892


def inputs(key):
    meta = cap.load_json(OLD / (key + ".json"))
    n = meta["length"]
    if meta["end"] - meta["start"] != n or len(meta["checks"]) != n:
        raise ValueError("Invalid motion index")
    prior = np.memmap(OLD / (key + ".rgb"), "u1", "r", shape=(n, 5, 180, 320, 3))
    return meta, prior[:, 0]


def frames(key):
    meta, old = inputs(key)
    new = np.memmap(CACHE / (key + ".rgb"), "u1", "r", shape=old.shape)
    return meta, old, new


def distribution(hist):
    total = int(hist.sum())

    def percentile(q):
        return int(np.searchsorted(hist.cumsum(), total * q))

    return {
        "pixels": total,
        "mean": round(float(hist @ np.arange(len(hist)) / max(total, 1)), 5),
        "p95": percentile(0.95),
        "p99": percentile(0.99),
        "p999": percentile(0.999),
        "peak": percentile(1),
        "above8": int(hist[9:].sum()),
    }


def delta(image, old, f, previous):
    residual = image.astype("i2") - old
    a = np.abs(residual).max(2)
    step = np.empty(0, "i2")
    if previous is not None and (f.room, f.mode) == previous[:2]:
        dx, dy = np.subtract(f.origin, previous[2])
        if abs(dx) < 320 and abs(dy) < 180:
            now = np.s_[max(0, -dy) : 180 - max(0, dy), max(0, -dx) : 320 - max(0, dx)]
            then = np.s_[max(0, dy) : 180 - max(0, -dy), max(0, dx) : 320 - max(0, -dx)]
            stable = (f.materials.art[now] == previous[3][then]).all(2)
            stable &= ~f.materials.actor[now] & ~previous[4][then]
            step = np.abs(residual[now] - previous[5][then]).max(2)[stable]
    state = (f.room, f.mode, f.origin, f.materials.art, f.materials.actor, residual)
    return np.bincount(a.ravel(), minlength=256), np.bincount(step, minlength=512), state


def clip(key):
    CACHE.mkdir(exist_ok=True, parents=True)
    started = perf_counter()
    meta, old = inputs(key)
    n = len(old)
    dst = CACHE / (key + ".rgb")
    temp = dst.with_suffix(".pending")
    target = np.memmap(temp, "u1", "w+", shape=old.shape)
    spatial = np.zeros(256, "i8")
    temporal = np.zeros(512, "i8")
    details, previous = [], None
    for start in range(0, n, 24):
        end = min(start + 24, n)
        batch = [frame(CLIPS[key], meta["name"], meta["start"] + i, 64) for i in range(start, end)]
        # Independent submissions in the opposite order. Check raw floats,
        # including both directional fluxes and the refractive response.
        backwards = {f.name: (v, h) for f, _, v, h, _ in run(batch[::-1], ["material"], compact=True)}
        for j, (f, _, v, h, timing) in enumerate(run(batch, ["material"], 1, compact=True), start):
            check = meta["checks"][j]
            if (
                f.update != check["update"]
                or tuple(f.origin) != tuple(check["origin"])
                or f.room != check["room"]
            ):
                raise ValueError("Capture order mismatch: " + f.name)
            pv, ph = backwards.pop(f.name)
            if not np.array_equal(v, pv) or not np.array_equal(h, ph):
                raise ValueError("Order-dependent GI: " + f.name)
            rgb = f.display(v, h)
            target[j] = rgb
            a, b, previous = delta(rgb, old[j], f, previous)
            spatial += a
            temporal += b
            details.append(
                dict(
                    clip=key,
                    frame=meta["start"] + j,
                    update=f.update,
                    room=f.room,
                    mode=f.mode,
                    records=len(f.taps),
                    **{row["part"]: float(row["ms"]) for row in timing},
                    **distribution(a),
                    temporal_p99=distribution(b)["p99"],
                )
            )
        print(key, end, n, round(perf_counter() - started, 1), flush=True)
    target.flush()
    del target
    temp.replace(dst)
    np.savez(CACHE / (key + ".npz"), spatial=spatial, temporal=temporal)
    (CACHE / (key + ".json")).write_text(json.dumps(details), encoding="utf8")


def summary():
    total = [np.zeros(256, "i8"), np.zeros(512, "i8")]
    report, all_rows = {}, []
    for key in CLIPS:
        details = cap.load_json(CACHE / (key + ".json"))
        all_rows.extend(details)
        with np.load(CACHE / (key + ".npz")) as data:
            hist = [data["spatial"], data["temporal"]]
        for a, b in zip(total, hist):
            a += b
        report[key] = {
            "frames": len(details),
            "display": distribution(hist[0]),
            "difference": distribution(hist[1]),
        }
    assert len(all_rows) == COUNT
    ms = np.array([row["full"] for row in all_rows])
    report["all"] = {
        "frames": len(all_rows),
        "display": distribution(total[0]),
        "difference": distribution(total[1]),
        "gpu_ms": np.percentile(ms, [50, 95, 99, 100]).round(4).tolist(),
        "worst": max(all_rows, key=lambda r: r["full"]),
        "order_checks": len(all_rows),
    }
    with (OUT / "motion.csv").open("w", newline="", encoding="utf8") as file:
        table = csv.DictWriter(file, fieldnames=list(all_rows[0]))
        table.writeheader()
        table.writerows(all_rows)
    (OUT / "motion.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(report["all"])


def peak():
    """Remeasure the original slowest frame, without selecting a new maximum."""
    path = OUT / "motion.json"
    report = cap.load_json(path)
    sample = report["all"]["worst"]
    key, n = sample["clip"], sample["frame"]
    meta, _, data = frames(key)
    f = frame(CLIPS[key], meta["name"], n, 64)
    for _, _, view, fields, rows in run([f], ["material"], 61, compact=True):
        np.testing.assert_array_equal(f.display(view, fields), data[n - meta["start"]])
        values = [float(r["ms"]) for r in rows if r["part"] == "full"]
        assert len(values) == 61
        result = {"samples": values, "ms": np.percentile(values, [50, 95, 99, 100]).round(5).tolist()}
        report["all"]["peak_test"] = result
        print(key, n, sample["full"], result["ms"])
    path.write_text(json.dumps(report, indent=2), encoding="utf8")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        for k in sys.argv[1:]:
            if k == "summary":
                summary()
            elif k == "peak":
                peak()
            else:
                clip(k)
    else:
        # The input readers use separate module registries per family.
        for group in (("city", "city2"), ("ridge", "gust"), ("lake", "under"), ("thermal", "impact")):
            subprocess.run([sys.executable, "-B", Path(__file__), *group], check=True)
        summary()
        peak()
