"""Build a linear basis per independent source family. No game or model required."""

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = ROOT / "build/emission-lab"
OUTPUT = ROOT / "out/emission-lab"
EXE = SCRATCH / "gpu/Release/emission-bake.exe"
SPV = SCRATCH / "transport.spv"
SHAPE = (7, 180, 320, 4)


def stage(folder, frame, inputs):
    name = frame["tag"]
    if not re.fullmatch("[a-z0-9-]+", name):
        raise ValueError("Bad frame name")
    jobs = []
    with np.load(inputs / (name + ".npz"), allow_pickle=False) as data:
        planes = data["planes"]
        if planes.shape != (5, 180, 320, 4) or planes.dtype != np.uint8:
            raise ValueError("Unexpected scene format")
        planes[[0, 3, 4]].tofile(folder / (name + ".scene"))
        for group in frame["groups"]:
            if not re.fullmatch("[a-z0-9-]+", group):
                raise ValueError("Bad source group")
            taps = data["sources_" + group]
            if len(taps) == 0:
                continue
            if taps.dtype != np.dtype("<f4") or taps.shape != (len(taps), 12) or not np.isfinite(taps).all():
                raise ValueError("Unexpected source format")
            taps.tofile(folder / f"{name}-{group}.taps")
            jobs.append(f"{name} {group} {len(taps)}")
    return jobs


def dispatch(folder, jobs, exe=EXE, spv=SPV):
    (folder / "jobs.txt").write_text("\n".join(jobs) + "\n", encoding="ascii")
    subprocess.run([exe, spv, folder, folder], cwd=folder, check=True)


def render(root=OUTPUT, exe=EXE, spv=SPV):
    catalog = json.loads((root / "inputs/index.json").read_text(encoding="utf8"))
    basis = root / "basis"
    basis.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="CelesteRender-Emission-") as work:
        tmp = Path(work)
        frames = [log for s in catalog["scenes"] for log in s["frames"]]
        queue = [job for f in frames for job in stage(tmp, f, root / "inputs")]
        dispatch(tmp, queue, exe, spv)
        # No stale partial basis is fed to the viewer: publish only complete frame files.
        for f in frames:
            tag = f["tag"]
            result = {}
            for group in f["groups"]:
                raw = tmp / f"{tag}-{group}.f32"
                v = (
                    np.fromfile(raw, dtype="<f4").reshape(SHAPE)
                    if raw.exists()
                    else np.zeros(SHAPE, dtype="f4")
                )
                if not np.isfinite(v).all() or np.min(v) < 0 or np.max(v) > 65000:
                    raise ValueError(f"Invalid HDR field for {tag}/{group}")
                # The last four fields are the face-specific outgoing values.
                result[group] = v[:3, ..., :3].astype("<f2")
            pending = basis / (tag + ".pending")
            with pending.open("wb") as output:
                np.savez_compressed(output, **result)
            pending.replace(basis / (tag + ".npz"))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=OUTPUT)
    p.add_argument("--exe", type=Path, default=EXE)
    p.add_argument("--spv", type=Path, default=SPV)
    options = p.parse_args()
    render(options.root.resolve(), options.exe.resolve(), options.spv.resolve())
