"""Interleaved native controls, iGPU candidates and additional optical stress cases."""

import argparse
import json
from collections import defaultdict

import numpy as np

from gi_runtime import OUT, run
from igpu.cases import extra
from material import MaterialFrame
from stress import native

PROFILES = ("material", "packed", "balanced", "economy", "igpu-exact", "igpu", "igpu-low")


def percentiles(values):
    return dict(zip(("p50", "p95", "p99", "max"), np.percentile(values, [50, 95, 99, 100]).tolist()))


def error(a, b):
    delta = a - b
    diff = float(np.sum(delta * delta, dtype="f8"))
    energy = float(np.sum(a * a, dtype="f8"))
    return {
        "max": float(np.max(np.abs(delta))),
        "rms": float(np.sqrt(diff / a.size)),
        "relative_l2": float(np.sqrt(diff / energy)) if energy else (0.0 if not diff else None),
    }


def compare(a, b, v, h):
    same = np.array_equal(a.view("u4"), v.view("u4")) and np.array_equal(b.view("u4"), h.view("u4"))
    errors = {
        "screen_rgb": error(a[..., :3], v[..., :3]),
        "screen_alpha": error(a[..., 3], v[..., 3]),
        "direct": error(b[:5], h[:5]),
        "returns": error(b[5:10], h[5:10]),
        "interface": error(b[10], h[10]),
    }
    return same, max(value["max"] for value in errors.values()), errors


def batch(suite, pad, guard):
    if suite == "native":
        return list(native(pad, guard))
    if suite == "extra":
        return list(extra(pad, guard))
    dense = "pixels-" + str((320 + 2 * pad) * (180 + 2 * pad))
    cases = [f for f in native(pad, guard) if f.name in {dense, "checker", "slots", "stripes", "maze"}]
    return cases + [f for f in extra(pad, guard) if f.name in {"random", "mixed", "glass"}]


def measure(suite, profiles, pad, guard, repeats, path):
    frames = [MaterialFrame("warmup", pad, guard), *batch(suite, pad, guard)]
    report = dict(suite=suite, pad=pad, guard=guard, repeats=repeats, profiles=profiles,
                  reference=profiles[0], cases={}, summary={})
    totals = {m: defaultdict(list) for m in profiles}
    mismatches = []
    for f, method, view, fields, rows in run(frames, profiles, repeats, show_device=True):
        if f.name == "warmup":
            continue
        if method == profiles[0]:
            a, b = view, fields
        same, peak, errors = compare(a, b, view, fields)
        # The stock packed shader differs on random optical mixtures on RADV.
        # Keep its raw differences in the report and require bitwise equality
        # on the original stress suite and on every igpu-exact test.
        strict = method == "igpu-exact" or (method == "packed" and suite == "native")
        if strict and profiles[0] == "material" and not same:
            mismatches.append((f.name, method, peak))
        parts = defaultdict(list)
        for row in rows:
            ms = float(row["ms"])
            parts[row["part"]].append(ms)
            totals[method][row["part"]].append(ms)
        if len(parts["full"]) != repeats or any(len(v) != repeats for v in parts.values()):
            raise RuntimeError("Incomplete timestamp series")
        ms = percentiles(parts["full"])
        report["cases"].setdefault(f.name, {})[method] = {
            "ms": ms, "matches_reference": same, "max_abs_linear": peak, "errors": errors, "samples": rows,
        }
        print(f'{f.name:16} {method:12} {ms["p50"]:7.3f} / {ms["p95"]:7.3f} / {ms["p99"]:7.3f} ms  '
              f'exact={same} max={peak:.6g}', flush=True)
    for method in profiles:
        cases = report["cases"]
        worst = max(cases, key=lambda key: cases[key][method]["ms"]["p95"])
        summary = {
            "count": len(totals[method]["full"]),
            "parts": {k: percentiles(v) for k, v in totals[method].items()},
            "worst_case": worst,
            "worst_p95": cases[worst][method]["ms"]["p95"],
            "max_abs_linear": max(c[method]["max_abs_linear"] for c in cases.values()),
        }
        report["summary"][method] = summary
        print(method, summary["parts"]["full"], worst, summary["worst_p95"])
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(report, allow_nan=False, indent=2), encoding="utf8")
    print(path)
    if mismatches:
        raise AssertionError(f"Unexpected bitwise differences from material: {mismatches}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["native", "extra", "hot"], default="native")
    parser.add_argument("--profiles", nargs="+", choices=(*PROFILES, "igpu-eco"), default=PROFILES)
    parser.add_argument("--pad", type=int, default=64)
    parser.add_argument("--guard", type=int, default=40)
    parser.add_argument("--repeats", type=int, default=31)
    parser.add_argument("--label", help="Output suffix, e.g. run1")
    args = parser.parse_args()
    if not 0 <= args.guard <= args.pad <= 96 or args.guard % 4:
        parser.error("Require 0 <= guard <= pad <= 96 and guard divisible by 4")
    if not 1 <= args.repeats <= 300:
        parser.error("repeats must be in 1..300")
    suffix = ""
    if args.label:
        if not args.label.replace("-", "").isalnum():
            parser.error("Label must contain letters, numbers or hyphens")
        suffix = "-" + args.label
    dest = OUT / "igpu" / f"{args.suite}-p{args.pad}-g{args.guard}{suffix}.json"
    measure(args.suite, args.profiles, args.pad, args.guard, args.repeats, dest)
