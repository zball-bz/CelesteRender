"""Fixed work tests. Native cases require no game capture. --imported adds
the old command format and the previous renderer for a matched comparison.
"""

import argparse
import json
from dataclasses import replace

import numpy as np

from gi_runtime import OUT, run
from material import MaterialFrame

COUNTS = (0, 1, 16, 64, 256, 1024, 4096)


def native(pad=64, guard=64):
    w, h = 320 + 2 * pad, 180 + 2 * pad
    for count in sorted({0, 1, 16, 256, 4096, 16384, 57600, w * h}):
        f = MaterialFrame("pixels-" + str(count), pad, guard)
        ids = (np.arange(count) * 1531 + 317) % (h * w)
        f.body[ids // w, ids % w] = (0.22, 0.31, 0.51)
        assert np.count_nonzero(f.body[..., 0]) == count
        yield f
    y, x = np.indices((h, w))
    shapes = {
        "clear": np.zeros_like(x, bool),
        "rock": np.ones_like(x, bool),
        "checker": (x + y) % 2 == 0,
        "slots": (x % 3 != 0),
        "stripes": (x % 4 < 2),
        "maze": np.random.default_rng(1017).random(x.shape) > 0.54,
    }
    for name, wall in shapes.items():
        f = MaterialFrame(name, pad, guard)
        f.transmission[wall] = 0.0
        f.opening[~wall] = 1.0
        f.world[0, :3] = (1.0, 0.67, 0.4)
        f.emission[wall] = (1.21, 4.82, 5.75)
        f.albedo[wall] = (0.25, 0.45, 0.45)
        f.skin.fill(11.5)
        yield f


def imported():
    from lab import frame

    seed = frame(0, "city", 0, 64)
    head = np.frombuffer(seed.head, "u1").reshape(4, 180, 320, 4).copy()
    head[2] = 0
    base = replace(
        seed,
        name="empty",
        origin=(0, 0),
        grid=np.zeros_like(seed.grid),
        reflect=np.zeros_like(seed.grid),
        params=np.zeros_like(seed.params),
        head=head.tobytes(),
    )

    def populate(n, pattern="field"):
        i = np.arange(n)
        q = np.zeros((n, 12), "<f4")
        p = (1573 * i + 43) % (320 * 180)
        q[:, 0] = p % 320
        q[:, 1] = p // 320
        if pattern == "cluster":
            q[:, :2] = [136.25, 79.5]
        q[:, 2:4] = [76.0, 4.5]
        q[:, 4:7] = np.array([2.0, 0.47, 0.2]) * 32 / max(n, 1)
        if pattern == "field":
            q[i % 4 == 2, 8] = 1
            q[i % 4 == 3, 9] = -1
        return replace(base, name=pattern + "-" + str(n), taps=q)

    return [populate(n) for n in COUNTS] + [populate(1, "cluster"), populate(4096, "cluster")]


def experiment(cases, repeats, legacy=False):
    engine = run
    if legacy:
        from lab import cap

        engine = cap.run
    results = {}
    method = "fast" if legacy else "material"
    # Start under load even for the zero-emitter case. Discard this first
    # measurement in addition to the per-case warmup in the executable.
    batch = [replace(cases[0], name="warmup")] + cases if legacy else [MaterialFrame("warmup")] + cases
    for f, _, view, field, rows in engine(batch, [method], repeats, True):
        if f.name == "warmup":
            continue
        raw = {
            k: [float(a["ms"]) for a in rows if a["part"] == k] for k in sorted({v["part"] for v in rows})
        }
        values = {k: np.percentile(v, [10, 50, 90, 99, 100]).round(6).tolist() for k, v in raw.items()}
        assert len(raw["full"]) == repeats
        peak = float(view[0, ..., :3].max())
        if f.name == "pixels-0":
            assert peak == 0.0
        if f.name.startswith("pixels-") and f.name != "pixels-0":
            assert peak > 0.0
        results[f.name] = {"ms": values, "raw": raw, "peak": peak}
        if f.name == "cluster-1":
            single = view.copy()
        if f.name == "cluster-4096":
            delta = float(np.linalg.norm(view - single) / np.linalg.norm(single))
            results[f.name]["relativeError"] = delta
            assert delta < 0.005, delta
        print(method, f.name, values["full"][1:], flush=True)
    return results


def compare(pad, guard, repeats):
    """Interleave the same cases on a single GPU, with no captures or game install."""
    profiles = ["material", "packed", "balanced", "economy"]
    batch = [MaterialFrame("warmup", pad, guard), *native(pad, guard)]
    results = {}
    for f, method, view, fields, rows in run(batch, profiles, repeats, show_device=True):
        if f.name == "warmup":
            continue
        if method == "material":
            baseline = view, fields
        samples = [float(row["ms"]) for row in rows if row["part"] == "full"]
        if len(samples) != repeats:
            raise RuntimeError("Incomplete timing samples")
        median, p95, p99, maximum = np.percentile(samples, [50, 95, 99, 100]).tolist()
        same = all(np.array_equal(a.view("u4"), b.view("u4")) for a, b in zip(baseline, (view, fields)))
        peak = max(float(np.max(np.abs(a - b))) for a, b in zip(baseline, (view, fields)))
        results.setdefault(f.name, {})[method] = {
            "ms": {"p50": median, "p95": p95, "p99": p99, "max": maximum},
            "matches_material": same,
            "max_abs_linear": peak,
            "samples": rows,
        }
        print(
            f"{f.name:17} {method:9} {median:7.3f} / {p95:7.3f} / {p99:7.3f} ms  exact={same} max={peak:.6g}",
            flush=True,
        )
    return {"pad": pad, "guard": guard, "repeats": repeats, "cases": results}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--imported", action="store_true")
    p.add_argument("--compare", action="store_true", help="Native A/B: material, packed, balanced, economy")
    p.add_argument("--pad", type=int, default=64, help="Geometry and source margin (--compare)")
    p.add_argument("--guard", type=int, default=64, help="Receiver and return margin (--compare)")
    p.add_argument("--repeats", type=int, default=25)
    args = p.parse_args()
    if not 1 <= args.repeats <= 300:
        p.error("repeats must be 1..300")
    OUT.mkdir(exist_ok=True, parents=True)
    if args.compare:
        if args.imported:
            p.error("--compare is asset-free; use --imported separately")
        if not 0 <= args.guard <= args.pad <= 96 or args.guard % 4:
            p.error("Require 0 <= guard <= pad <= 96 and guard divisible by 4")
        results = compare(args.pad, args.guard, args.repeats)
        path = OUT / f"profiles-p{args.pad}-g{args.guard}.json"
        path.write_text(json.dumps(results, indent=2))
        print(path)
        raise SystemExit(0)
    if (args.pad, args.guard) != (64, 64):
        p.error("Use --compare to vary margins")
    values = {"native": experiment(list(native()), args.repeats)}
    if args.imported:
        commands = imported()
        values["commands"] = experiment(commands, args.repeats)
        values["old"] = experiment(commands[:5], args.repeats, True)
    (OUT / "stress.json").write_text(json.dumps(values, indent=2))
