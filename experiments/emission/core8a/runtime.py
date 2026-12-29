"""Stage the layered replay, run the native Vulkan passes, and archive a linear basis."""

import argparse
import json
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

import depth25

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
ROOT = REPO / "out/core8a"
BUILD = REPO / "build/core8a"
EXECUTABLE = BUILD / "gpu/Release/core8a-bake.exe"
HEIGHT, WIDTH = 180, 320
N = WIDTH * HEIGHT
FRAME = (HEIGHT, WIDTH, 4)
BASIS = ("environment", "block", "local")
MODES = ("lit", "surface", "direct", "bounce", "glow", "aperture", "return")
DEFAULT = {
    "environment": 1.6,
    "block": 2.0,
    "local": 1.0,
    "visible": 1.0,
    "bounce": 1.25,
    "bloom": 0.18,
    "ambient": 0.40,
    "rho": 1.0,
}
PRESETS = {
    "final": {},
    "self": {"environment": 0.0, "block": 0.0, "bloom": 0.0},
    "background": {"block": 0.0, "bloom": 0.0},
    "xy": {"environment": 0.0, "bloom": 0.0},
    "coupled": {"bloom": 0.0},
    "legacy": {"rho": 0.0, "bloom": 0.0},
    "selfglow": {"environment": 0.0, "block": 0.0},
    "primary": {"bounce": 0.0, "bloom": 0.0},
    "off": {"visible": 0.0, "environment": 0.0, "block": 0.0, "local": 0.0, "ambient": 1.0, "bloom": 0.0},
}


def load_catalog(root):
    db = json.loads((root / "inputs/index.json").read_text(encoding="utf8"))
    if db["format"] != "Core8A-1":
        raise ValueError("Unexpected input data")
    return db


def read_frame(root, tag):
    if not re.fullmatch("[a-z0-9-]+", tag):
        raise ValueError("Invalid frame name")
    with np.load(root / "inputs" / (tag + ".npz"), allow_pickle=False) as z:
        out = {key: z[key] for key in z.files}
    if out["scene"].shape != (7, *FRAME) or out["scene"].dtype != np.uint8:
        raise ValueError("Invalid input planes")
    if ("depth" in out) != ("depthProfile" in out):
        raise ValueError("Incomplete depth data")
    if "depth" in out:
        depth25.validate(out)
    width = 13 if "depth" in out else 12
    for name in BASIS:
        a = out[name]
        if a.ndim != 2 or a.shape[1] != width or a.dtype != np.dtype("<f4") or not np.isfinite(a).all():
            raise ValueError("Invalid light buffer")
    return out


def settings(params):
    opt = {**DEFAULT, **params}
    if set(opt) != set(DEFAULT):
        raise ValueError("Unexpected parameter")
    for name, v in opt.items():
        upper = 1 if name in ("ambient", "rho") else 4
        if type(v) not in (float, int) or not 0 <= v <= upper:
            raise ValueError("Bad control: " + name)
    return opt


def stage(d, tag, data, job, params, view=None):
    opt = settings(params)
    layered = "depth" in data
    scene = d / (tag + ".scene")
    if not scene.exists():
        if layered:
            depth25.validate(data)
        with scene.open("wb") as stream:
            data["scene"].tofile(stream)
            if layered:
                data["depthProfile"].tofile(stream)
                data["depth"].tofile(stream)
    prefix = d / (tag + "-" + job)
    parts = []
    # Local point/edge sources go before the rear sheets, as required by the kernel.
    for name in ("local", "block", "environment"):
        if opt[name] > 0 and len(data[name]):
            v = data[name].copy()
            v[:, 4:7] *= opt[name]
            parts.append(v)
    count = sum(map(len, parts))
    if count:
        if count > 4096:
            raise ValueError("Too many sources")
        taps = np.concatenate(parts).astype("<f4", copy=False)
        if taps.shape != (count, 13 if layered else 12):
            raise ValueError("Tap format does not match scene geometry")
        # Keep the same three vec4 source records, followed by one Z per
        # active light in dispatch order. Disabled groups have no Z entries.
        with prefix.with_suffix(".taps").open("wb") as stream:
            np.ascontiguousarray(taps[:, :12]).tofile(stream)
            if layered:
                taps[:, 12].tofile(stream)
    if view is not None:
        E = data["emission"].astype("<f4").sum(axis=0)
        bg = data["back"].copy()
        bg[..., 3] = np.any(E > 0, axis=2)
        packed = np.zeros(FRAME, dtype="<u4")
        packed[..., 0] = bg.view("<u4")[..., 0]
        packed[..., 1:] = E.view("<u4")
        with prefix.with_suffix(".display").open("wb") as f:
            f.write(
                struct.pack(
                    "<I6fI",
                    0,
                    opt["ambient"],
                    opt["visible"],
                    1.0,
                    opt["bounce"],
                    opt["bloom"],
                    opt["rho"],
                    MODES.index(view),
                )
            )
            packed.tofile(f)
    return f"{tag} {job} {count}"


def run(d, jobs, display=False, exe=EXECUTABLE, shaders=BUILD, quiet=False):
    (d / "jobs.txt").write_text("\n".join(jobs) + "\n", encoding="ascii")
    args = [exe, shaders / "transport.spv", d, d]
    if display:
        args.append(shaders / "resolve.spv")
    if quiet:
        r = subprocess.run(args, cwd=d, capture_output=True, text=True, check=False)
        if r.returncode:
            raise RuntimeError(r.stdout + r.stderr)
    else:
        subprocess.run(args, cwd=d, check=True)


def raw(d, tag, job):
    # The tail contains transient connected-aperture scratch space, not an image.
    result = np.fromfile(d / (tag + "-" + job + ".f32"), dtype="<f4", count=11 * N * 4).reshape(11, *FRAME)
    if not np.isfinite(result).all() or np.min(result) < 0 or np.max(result) > 65504:
        raise ValueError("Invalid HDR data for " + tag + "-" + job)
    return result


def fields(d, tag, inputs):
    out = {}
    for name in BASIS:
        if len(inputs[name]):
            a = raw(d, tag, name)
            # Direct, one bounce, painted-albedo reference and the cross-layer part.
            out[name] = a[[0, 2, 10, 9], ..., :3].astype("<f2")
            if name == "environment":
                out["aperture"] = a[7, ..., :3].astype("<f2")
                # Coverage is geometric: one copy, not a sum across light families.
                out["fillCover"] = np.rint(a[2, ..., 3] * 255).astype("u1")
    return out


def bake_scenes(root, frames, exe, shaders):
    folder = root / "basis"
    folder.mkdir(exist_ok=True, parents=True)
    for start in range(0, len(frames), 5):
        batch = frames[start : start + 5]
        with tempfile.TemporaryDirectory(prefix="Core8A-fields-") as tmp:
            d = Path(tmp)
            cases = {f["tag"]: read_frame(root, f["tag"]) for f in batch}
            jobs = [
                stage(d, tag, item, k, {m: int(m == k) for m in BASIS})
                for tag, item in cases.items()
                for k in BASIS
                if len(item[k])
            ]
            run(d, jobs, False, exe, shaders)
            for tag, data in cases.items():
                arrays = fields(d, tag, data)
                scratch = folder / (tag + ".pending")
                with scratch.open("wb") as output:
                    np.savez_compressed(output, **arrays)
                scratch.replace(folder / (tag + ".npz"))


def render(root, frames, exe, shaders):
    with tempfile.TemporaryDirectory(prefix="Core8A-render-") as tmp:
        d = Path(tmp)
        jobs = []
        for f in frames:
            tag = f["tag"]
            data = read_frame(root, tag)
            for k, params in PRESETS.items():
                jobs.append(stage(d, tag, data, k, params, "lit"))
            for mode in MODES[1:]:
                jobs.append(stage(d, tag, data, mode, {}, mode))
        run(d, jobs, True, exe, shaders)
        for job in jobs:
            tag, key, _ = job.split()
            location = root / "previews" / tag
            location.mkdir(exist_ok=True, parents=True)
            pixels = (d / (tag + "-" + key + ".rgba")).read_bytes()
            Image.frombytes("RGBA", (320, 180), pixels).save(location / (key + ".png"))


def render_preset(root, preset, output, exe, shaders):
    if output.exists():
        raise FileExistsError(output)
    db = load_catalog(root)
    tag = preset["tag"]
    if preset.get("version") != "Core8A-1" or not any(
        f["tag"] == tag for scene in db["scenes"] for f in scene["frames"]
    ):
        raise ValueError("Unknown preset")
    with tempfile.TemporaryDirectory(prefix="Core8A-preset-") as tmp:
        d = Path(tmp)
        view = preset.get("mode", "lit")
        task = stage(d, tag, read_frame(root, tag), "preset", preset["controls"], view)
        run(d, [task], True, exe, shaders)
        with output.open("xb") as f:
            Image.frombytes("RGBA", (320, 180), (d / (tag + "-preset.rgba")).read_bytes()).save(
                f, format="PNG"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--exe", type=Path, default=EXECUTABLE)
    parser.add_argument("--shaders", type=Path, default=BUILD)
    parser.add_argument("--only", nargs="+", help="Frame tags to bake, e.g. furnace-0 shaft-0")
    parser.add_argument("--preset", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--preview-only", action="store_true")
    args = parser.parse_args()
    root, exe, shaders = args.root.resolve(), args.exe.resolve(), args.shaders.resolve()
    if args.preset:
        if not args.output:
            parser.error("Supply --output for a preset")
        render_preset(root, json.loads(args.preset.read_text(encoding="utf8")), args.output, exe, shaders)
    else:
        db = load_catalog(root)
        frames = [f for s in db["scenes"] for f in s["frames"] if not args.only or f["tag"] in args.only]
        if not frames or (args.only and len(frames) != len(set(args.only))):
            parser.error("Unknown tag")
        if not args.preview_only:
            bake_scenes(root, frames, exe, shaders)
        selected = [
            f
            for f in frames
            if args.only
            or f["tag"].endswith("-0")
            or f["pose"] in ("Loaded", "BounceEnd", "Broken", "Debris", "Flash")
        ]
        render(root, selected, exe, shaders)
