"""Matched frame benchmarks. Only this comparison loads the old water basis."""

import argparse
import csv
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
from PIL import Image

from gi_motion import distribution
from gi_runtime import BUILD, OUT
from lab import cap, emit_core, run, stills, study, timings

PROFILES = ("material", "quality", "economy")
REPEATS = 13


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf8") as stream:
        file = csv.DictWriter(stream, fieldnames=list(rows[0]))
        file.writeheader()
        file.writerows(rows)


def oracle(model, frames, folder):
    # The previous display, solely to quantify the end-to-end visual change.
    # It is not used as a lighting/material input to the new runner.
    old = []
    for f in frames:
        name, n = f.name.rsplit("-", 1)
        g = replace(emit_core(cap.scene(model, name, int(n))), guard=f.guard)
        assert f.pack() == g.pack() and np.array_equal(f.taps, g.taps) and f.origin == g.origin
        old.append(g)
    folder.mkdir(parents=True, exist_ok=True)
    ticks = []
    for f, m, v, h, t in cap.run(old, ["fast", "ref"], REPEATS):
        ticks.extend(t)
        np.savez(folder / (f.name + "-" + m + ".npz"), v=v, h=h, display=f.display(v, h))
    write_csv(folder / f"baseline{model}.csv", ticks)


def measure(model, guard, reuse):
    cases = list(stills(model, None, guard))
    folder = BUILD / "controls" / str(guard)
    if not reuse:
        oracle(model, cases, folder)
    with (folder / f"baseline{model}.csv").open() as stream:
        ticks = list(csv.DictReader(stream))
    report = {}
    for f, m, v, h, t in run(cases, PROFILES, REPEATS):
        target = OUT / "stills" / f.name
        target.mkdir(parents=True, exist_ok=True)
        if f.name not in report:
            baseline = [row for row in ticks if row["key"] == f.name and row["method"] == "fast"]
            with np.load(folder / (f.name + "-ref.npz")) as data:
                reference = data["display"]
                old_incident = cap.subset(data["h"], guard).copy()
            with np.load(folder / (f.name + "-fast.npz")) as data:
                old = data["display"]
            Image.fromarray(reference).save(target / "reference.png")
            Image.fromarray(old).save(target / "previous.png")
            report[f.name] = {
                "chapter": study.chapter(f),
                "room": f.room,
                "records": len(f.taps),
                "previous": timings(baseline),
                "previous_error": cap.errors(old, reference).tolist(),
            }
        if len([q for q in t if q["part"] == "full"]) != REPEATS:
            raise ValueError("Incomplete timing samples")
        ticks.extend(t)
        rgb = f.display(v, h)
        Image.fromarray(rgb).save(target / (m + ".png"))
        incident = cap.subset(h, guard)
        diff = np.abs(rgb.astype("i2") - reference).max(2)
        hist = np.bincount(diff.ravel(), minlength=256)
        report[f.name][m] = {
            "gpu": timings(t),
            "error": distribution(hist),
            "hist": hist.tolist(),
            "previous": cap.errors(rgb, old).tolist(),
            "J": cap.rel(incident[0], old_incident[0]),
            "F": cap.rel(incident[1:], old_incident[1:]),
        }
        if m == "material":
            print(
                f.name, len(f.taps), round(timings(t)["full"][1], 3), distribution(hist)["p99"], flush=True
            )
    write_csv(BUILD / f"timing{model}.csv", ticks)
    (BUILD / f"scores{model}.json").write_text(json.dumps(report), encoding="utf8")


def summarize(rows, profile):
    def ms(source, key):
        if source == "old":
            return [a["previous"][key][1] for a in rows]
        return [a[source]["gpu"][key][1] for a in rows]

    current = ms(profile, "full")
    old = ms("old", "full")
    steps = rows[0][profile]["gpu"].keys()

    def stats(a):
        return np.percentile(a, [0, 50, 95, 100]).round(5).tolist()

    return {
        "count": len(current),
        "previous": stats(old),
        "full": stats(current),
        "new_faster": sum(x < y for x, y in zip(current, old)),
        "J": stats([r[profile]["J"] for r in rows]),
        "F": stats([r[profile]["F"] for r in rows]),
        "display": distribution(np.sum([r[profile]["hist"] for r in rows], axis=0)),
        "worstP99": max(r[profile]["error"]["p99"] for r in rows),
        "stages": {k: float(np.median(ms(profile, k))) for k in steps},
    }


def aggregate(guard):
    data = {}
    times = []
    for i in range(3):
        data.update(cap.load_json(BUILD / f"scores{i}.json"))
        with (BUILD / f"timing{i}.csv").open() as stream:
            times.extend(csv.DictReader(stream))
    report = {}
    for name in ["1A", "4A", "5A", "6A", "8A", "all"]:
        rows = [r for r in data.values() if name in ("all", r["chapter"])]
        report[name] = {p: summarize(rows, p) for p in PROFILES}
    write_csv(OUT / "timings.csv", times)
    (OUT / "frames.json").write_text(json.dumps(data, indent=1), encoding="utf8")
    info = {"guard": guard, "repeats": REPEATS, "warmup": 3, "summary": report}
    print("All rooms", report["all"]["material"])
    (OUT / "benchmark.json").write_text(json.dumps(info, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=int, choices=(0, 1, 2))
    parser.add_argument("--guard", type=int, choices=(40, 64), default=64)
    parser.add_argument(
        "--reuse-controls",
        action="store_true",
        help="Use existing results for unchanged 1024-direction and previous runs",
    )
    args = parser.parse_args()
    if args.model is None:
        for family in range(3):
            subprocess.run(
                [sys.executable, "-B", Path(__file__), *sys.argv[1:], "--model", str(family)], check=True
            )
        aggregate(args.guard)
    else:
        measure(args.model, args.guard, args.reuse_controls)
