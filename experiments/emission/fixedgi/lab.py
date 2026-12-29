"""Replay the local capture families; the native runtime does not import this file."""

import sys
from dataclasses import replace

import numpy as np

import gi_runtime as engine
from gi_runtime import OUT, ROOT

PRIOR = ROOT / "build/sky-hrc"
sys.path.insert(0, str(PRIOR))
import capture as cap

sys.path.insert(0, str(PRIOR))
import study
from support import emit_core

OUT.mkdir(exist_ok=True, parents=True)


class WaterSample(cap.Sample):
    def write_camera(self, prefix):
        from water_view import camera_layers

        camera_layers(cap.c, self.stage, self.materials).tofile(prefix.with_suffix(".camera"))

    def write_interface(self, prefix):
        from water_view import write_interface

        write_interface(self.stage, prefix)

    def display(self, v, h):
        from water_view import display

        if h.ndim == 4:
            flux = [(h[1 + j, ..., :3] + h[6 + j, ..., :3]) @ cap.Y for j in (3, 2)]
            if len(h) == 11:
                flux += [h[0, ..., 3] + h[5, ..., 3], h[10, ..., 0], h[10, ..., 1]]
            h = np.stack(flux)
        return display(cap.c, self.stage, self.materials, v, h)


def frame(model, name, n=0, guard=64):
    if model != 2:
        return replace(emit_core(cap.scene(model, name, n)), guard=guard)
    # Only geometry, artwork and authored inputs. Do not construct Stage,
    # which reads the previous solution and a player-only cache.
    cap.select(2)
    s = cap.c.Sample(name, n)
    d = cap.adjust(s, s.lighting())
    packed, taps = d.job()
    grid, reflect, params = cap.maps(packed)
    return WaterSample(
        f"{name}-{n}",
        2,
        s.origin,
        d.room,
        d,
        s,
        packed[: 16 * cap.P],
        grid,
        reflect,
        params,
        taps,
        guard=guard,
        folder=s.p,
        update=int(s.info.get("update", n)),
        mode=str(s.info.get("mode", "")),
    )


def run(frames, methods, repeats=0, compact=False):
    controls = [m for m in methods if m in ("ref", "ref256", "fast", "fast0")]
    tests = [m for m in methods if m not in controls]
    # Keep the oracle out of the new executable. A material-only job neither
    # loads the earlier runner nor builds a scene-specific quadrature table.
    old = cap.run(frames, controls, repeats, compact) if controls else iter(())
    new = engine.run(frames, tests, repeats, compact) if tests else iter(())
    for f in frames:
        for method in methods:
            row = next(old if method in controls else new)
            if row[0] is not f or row[1] != method:
                raise ValueError("Unexpected result order")
            yield row


def stills(model, names=None, guard=64):
    for k in names or study.CASES[model]:
        yield frame(model, k, 2 if k == "cycle-hot" else 0, guard)


def timings(t):
    return {
        k: np.percentile([float(a["ms"]) for a in t if a["part"] == k], [10, 50, 90, 100]).tolist()
        for k in sorted({a["part"] for a in t})
    }


def compare(frames, methods, repeats):
    for f, m, v, h, t in run(frames, methods, repeats):
        sample = f
        if f.model == 2 and m in ("ref", "ref256", "fast", "fast0"):
            key, n = f.name.rsplit("-", 1)
            sample = replace(cap.scene(f.model, key, int(n)), guard=f.guard)
        rgb = sample.display(v, h)
        J = cap.subset(h, f.guard)
        if m == methods[0]:
            image = rgb
            ref = J.copy()
        vals = timings(t)
        print(
            f.name,
            len(f.taps),
            m,
            " ".join(f"{key}={entry[1]:.3f}" for key, entry in vals.items()),
            "diff",
            cap.errors(rgb, image).round(3),
            "J/F",
            round(cap.rel(J[0], ref[0]), 3),
            round(cap.rel(J[1:], ref[1:]), 3),
            flush=True,
        )


if __name__ == "__main__":
    model = int(sys.argv[1])
    values = list(stills(model, sys.argv[2].split(","), int(sys.argv[5]) if len(sys.argv) > 5 else 64))
    compare(values, sys.argv[3].split(","), int(sys.argv[4]) if len(sys.argv) > 4 else 0)
