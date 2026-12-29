"""Headless material batch interface, independent of Celeste and earlier labs."""

import csv
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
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
DEFAULT_FOCUS = 1.5
PHASE_METHODS = ("phase", "phase-flat", "phase-lite", "phase-fine")
OPTICAL_METHODS = ("beam", "beam-flat", "beam-live", *PHASE_METHODS)


def default_focus(methods):
    # Phase caustics are measured in transport. Keep comparisons on one
    # unenhanced camera while preserving the Beam-only display default.
    return 0.0 if any(m in PHASE_METHODS for m in methods) else DEFAULT_FOCUS


def run(frames, methods=("material",), repeats=0, compact=False, *, show_device=False, pace_60=False):
    """Yield (input, method, two screen planes, guarded fields, timestamps)."""
    for f, m, v, h, timing, _ in _batch(frames, methods, repeats, compact, show_device, pace_60, None):
        yield f, m, v, h, timing


@dataclass
class CameraOutput:
    linear: np.ndarray
    srgb: np.ndarray
    exchange: np.ndarray
    scattering: np.ndarray

    @classmethod
    def read(cls, path):
        data = np.fromfile(path, "<f4").reshape(H, W, 8)
        if not np.isfinite(data).all() or np.any(data[..., :3] < 0) or np.any(data[..., 7] < 0):
            raise ValueError(f"{path.name}: invalid HDR output")
        # The fourth word stores the packed, ungraded 8-bit colour.
        return cls(data[..., :3], data.view("u1")[..., 12:15], data[..., 4:7], data[..., 7])


def run_hdr(frames, methods=("beam",), repeats=0, *, focus=None, show_device=False, interface_only=False):
    """Return compact transport plus the camera from the same GPU submission.

    The default retains all five compact fields. With interface_only=True
    the fields array contains just the last two (interface power) planes.
    Receiver views and the camera are unchanged.
    """
    if focus is None:
        focus = default_focus(methods)
    if not 0 <= focus <= 2.5:
        raise ValueError("HDR focus must be in [0, 2.5]")
    if not all(hasattr(f, "write_camera") for f in frames):
        raise ValueError("HDR needs camera layers")
    if not all(m in OPTICAL_METHODS for m in methods):
        raise ValueError("HDR needs a Beam or Phase optical field")
    yield from _batch(frames, methods, repeats, True, show_device, False, float(focus), interface_only)


def _batch(frames, methods, repeats, compact, show_device, pace_60, focus, interface_only=False):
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
            if focus is not None:
                f.write_camera(prefix)
            x, y = map(int, f.origin)
            plan.append(f"{f.name} {f.model} {x} {y} {f.pad} {f.guard} {count}")
        (p / "jobs.txt").write_text("\n".join(plan) + "\n", encoding="ascii")
        cmd = [EXE, p] + (["--motion"] if compact else [])
        if pace_60:
            cmd.append("--pace-60")
        if focus is not None:
            cmd.extend(["--hdr", str(focus)])
        if interface_only:
            cmd.append("--interface-only")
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
                if interface_only and len(fields) != 2:
                    raise ValueError(f"{f.name}/{m}: invalid interface readback")
                screen = CameraOutput.read(p / f"{f.name}-{m}.bin.hdr") if focus is not None else None
                yield f, m, view, fields, timing, screen
