"""Headless material batch interface, independent of Celeste and earlier labs."""

import csv
import os
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build/fixed-gi"
OUT = ROOT / "out/fixed-gi"
EXE = BUILD / "obj/Release" / ("fixed-bench.exe" if os.name == "nt" else "fixed-bench")
W, H = 320, 180
P = W * H
MAX = 96
G = (W + 2 * MAX) * (H + 2 * MAX)


def run(frames, methods=("material",), repeats=0, compact=False, *, show_device=False, pace_60=False):
    """Yield (input, method, two screen planes, guarded fields, timestamps)."""
    if not frames or not methods or len({f.name for f in frames}) != len(frames):
        raise ValueError("Require a nonempty batch and unique frame names")
    if len(set(methods)) != len(methods):
        raise ValueError("Duplicate method")
    for name in [f.name for f in frames] + list(methods):
        if not re.fullmatch("[a-z0-9-]+", name):
            raise ValueError("Invalid job id " + str(name))
    plan = [str(int(repeats)) + " " + " ".join(methods)]
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        p = Path(tmp)
        for f in frames:
            prefix = p / f.name
            if hasattr(f, "write_material"):
                f.write_material(prefix)
                count = 0
            else:
                prefix.with_suffix(".scene").write_bytes(f.pack())
                f.taps.astype("<f4").tofile(prefix.with_suffix(".taps"))
                count = len(f.taps)
            if hasattr(f, "write_interface"):
                f.write_interface(prefix)
            x, y = map(int, f.origin)
            plan.append(f"{f.name} {f.model} {x} {y} {f.pad} {f.guard} {count}")
        (p / "jobs.txt").write_text("\n".join(plan) + "\n", encoding="ascii")
        cmd = [EXE, p] + (["--motion"] if compact else [])
        if pace_60:
            cmd.append("--pace-60")
        proc = subprocess.run(cmd, cwd=BUILD, capture_output=True, check=False)
        if proc.returncode:
            log = (proc.stdout + proc.stderr).decode("utf8", errors="replace")
            raise RuntimeError(f"{log[-2000:]} (exit {proc.returncode})")
        if show_device:
            for line in (proc.stdout + proc.stderr).decode("utf8", errors="replace").splitlines():
                if "Vulkan Device" in line or "Vulkan Driver" in line:
                    print(line, flush=True)
        with (p / "timing.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        for f in frames:
            for m in methods:
                timing = [r for r in rows if r["key"] == f.name and r["method"] == m]
                raw = np.fromfile(p / f"{f.name}-{m}.bin", "<f4")
                if not np.isfinite(raw).all() or raw.min() < -0.0001:
                    raise ValueError(f"{f.name}/{m} invalid: {raw.min()} .. {raw.max()}")
                view = raw[: 8 * P].reshape(2, H, W, 4)
                rest = raw[8 * P :]
                shape = (H + 2 * f.guard, W + 2 * f.guard)
                fields = rest.reshape(-1, *shape) if compact else rest.reshape(11, *shape, 4)
                yield f, m, view, fields, timing
