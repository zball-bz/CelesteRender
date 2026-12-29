"""Render local presets with a single Vulkan submission: direct, bounce, optical X, resolve Y."""

import argparse
import json
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

import bake

RESOLVE = bake.SCRATCH / "resolve.spv"
VIEWS = {"lit": 0, "surface": 1, "direct": 2, "bounce": 3, "glow": 4}
LIMITS = {"ambient": 1, "self": 3, "power": 4, "bounce": 5, "bloom": 1.5, "relief": 1}


def defaults(scene, frame=0):
    mix = {
        "ambient": scene["ambient"],
        "self": 1,
        "power": 1,
        "bounce": 1,
        "bloom": 0.32,
        "relief": 1,
        "lights": {},
    }
    return {
        "schema": "CR-Emission-1",
        "scene": scene["key"],
        "frame": frame,
        "mix": mix,
        "solo": "",
        "masks": {},
        "target": "",
        "view": "lit",
        "split": False,
        "cut": 0.5,
        "against": "ambient",
    }


def validate(db, p):
    def valid(v, high):
        return type(v) in (int, float) and 0 <= v <= high

    if p.get("schema") != "CR-Emission-1":
        raise ValueError("Not an emission preset")
    scene = next((s for s in db["scenes"] if s["key"] == p["scene"]), None)
    if not scene or type(p["frame"]) != int or not 0 <= p["frame"] < len(scene["frames"]):
        raise ValueError("Bad scene/frame")
    f = scene["frames"][p["frame"]]
    if not re.fullmatch("[a-z0-9-]+", f["tag"]) or p.get("solo", "") not in ["", *f["groups"]]:
        raise ValueError("Bad frame or solo setting")
    mix = p["mix"]
    if not all(valid(mix[k], v) for k, v in LIMITS.items()):
        raise ValueError("Invalid control")
    for key, s in mix["lights"].items():
        if (
            not any(g["key"] == key for g in db["groups"])
            or type(s["on"]) != bool
            or not valid(s["gain"], 4)
            or not re.fullmatch("#[a-fA-F0-9]{6}", s["filter"])
        ):
            raise ValueError("Invalid light")
    for key, pixels in p.get("masks", {}).items():
        original = db["masks"][key]["pixels"]
        if len(pixels) != len(original) or any(
            type(v) != int or not 0 <= v <= 255 or (not b and v) for b, v in zip(original, pixels)
        ):
            raise ValueError("Invalid emissive mask")
    return f


def stage(work, root, db, preset, view, job):
    frame = validate(db, preset)
    tag = frame["tag"]
    prefix = work / (tag + "-" + job)
    opt = preset["mix"]
    controls = opt["lights"]
    with np.load(root / "inputs" / (tag + ".npz"), allow_pickle=False) as data:
        planes = data["planes"]
        if not (work / (tag + ".scene")).exists():
            planes[[0, 3, 4]].tofile(work / (tag + ".scene"))
        E = data["emission"].astype("<f4")
        tags = data["tags"]
        owners = tags[..., 1].astype(int) + 256 * tags[..., 2].astype(int)
        taps = []
        ids = {o["key"]: o["id"] for o in db["groups"]}
        for group in frame["groups"]:
            ctrl = controls.get(group, {"on": True, "gain": 1, "filter": "#ffffff"})
            solo = preset.get("solo")
            on = (group == solo) if solo else ctrl["on"]
            v = np.array(list(bytes.fromhex(ctrl["filter"][1:])), dtype=float) / 255
            tint = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)
            mult = (ctrl["gain"] if on else 0) * tint
            E[tags[..., 0] == ids[group]] *= mult
            points = data["sources_" + group]
            if on and len(points):
                points[:, 4:7] *= mult
                taps.append(points)
        for record in frame["records"]:
            key = record.get("mask")
            if not key or key not in preset.get("masks", {}):
                continue
            mask = db["masks"][key]
            original = np.array(mask["pixels"], float)
            override = np.array(preset["masks"][key], float)
            x, y = record["xy"]
            cy, cx = np.nonzero(owners == record["id"])
            indices = (cy - y) * mask["width"] + cx - x
            E[cy, cx] *= (override[indices] / original[indices])[:, None]
        packed = np.zeros((180, 320, 4), dtype="<u4")
        background = planes[2].copy()
        background[..., 3] = tags[..., 0] > 0
        packed[..., 0] = background.view("<u4")[..., 0]
        packed[..., 1:] = E.view("<u4")
        with prefix.with_suffix(".display").open("wb") as output:
            output.write(struct.pack("<I6fI", 0, *(opt[k] for k in LIMITS), VIEWS[view]))
            packed.tofile(output)
        if taps:
            np.concatenate(taps).astype("<f4").tofile(prefix.with_suffix(".taps"))
        return f"{tag} {job} {sum(map(len, taps))}"


def run(work, jobs, exe, shader, resolve):
    (work / "jobs.txt").write_text("\n".join(jobs) + "\n", encoding="ascii")
    subprocess.run([exe, shader, work, work, resolve], cwd=work, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="A new 320 x 180 PNG")
    parser.add_argument("--root", type=Path, default=bake.OUTPUT)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--preset", type=Path, help="File from the offline material viewer")
    source.add_argument("--scene", default="torches")
    parser.add_argument("--frame", type=int, default=0)
    parser.add_argument(
        "--view", choices=list(VIEWS), default="lit", help="Full-frame diagnostic; ignores the split"
    )
    parser.add_argument("--exe", type=Path, default=bake.EXE)
    parser.add_argument("--shader", type=Path, default=bake.SPV)
    parser.add_argument("--resolve", type=Path, default=RESOLVE)
    a = parser.parse_args()
    if a.output.exists():
        parser.error("Use a fresh file name")
    db = json.loads((a.root / "inputs/index.json").read_text(encoding="utf8"))
    if a.preset:
        if a.preset.stat().st_size > 32768:
            parser.error("Oversize preset")
        preset = json.loads(a.preset.read_text(encoding="utf-8-sig"))
    else:
        scene = next((s for s in db["scenes"] if s["key"] == a.scene), None)
        if not scene:
            parser.error("Unknown scene")
        preset = defaults(scene, a.frame)
    with tempfile.TemporaryDirectory(prefix="CelesteRender-Frame-") as tmp:
        work = Path(tmp)
        task = stage(work, a.root, db, preset, a.view, "final")
        run(work, [task], a.exe.resolve(), a.shader.resolve(), a.resolve.resolve())
        raw = (work / (task.split()[0] + "-final.rgba")).read_bytes()
        with a.output.open("xb") as output:
            Image.frombytes("RGBA", (320, 180), raw).save(output, format="PNG")


if __name__ == "__main__":
    main()
