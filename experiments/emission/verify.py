"""Check the standalone data + display, optionally replay the Vulkan compute passes."""

import argparse
import base64
import json
import re
import subprocess
import tempfile
import zlib
from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np
from PIL import Image

import bake
import display
import package_fields
import surfaces
from reference import compare
from wall_test import wall_cases

HERE = Path(__file__).resolve().parent


def check_masks(root, db):
    tex = root / "textures"
    for name, mask in db["masks"].items():
        with Image.open(tex / "emitters" / (name + ".png")) as png:
            assert png.mode == "L" and png.size == (mask["width"], mask["height"])
            assert list(png.tobytes()) == mask["pixels"]
    for p in db["materials"]:
        with Image.open(tex / surfaces.texture_file(p)) as png:
            assert png.mode == "RGBA" and png.size == (32, 32)
            pixels = np.array(png)
            assert np.min(pixels[..., 3]) == 255 and np.ptp(pixels[..., 0]) > 0
            assert np.max(np.abs(pixels[..., 2].astype(float) - p["trans"] * 255)) <= 0.5


def aligned(old, old_pos, now, new_pos):
    dx, dy = np.subtract(new_pos, old_pos)
    yy, xx = np.indices((180, 320))
    xx += dx
    yy += dy
    common = (0 <= xx) & (xx < 320) & (0 <= yy) & (yy < 180)
    previous = old[:, yy.clip(0, 179), xx.clip(0, 319)]
    common &= ((previous[4, ..., 1] & 48) > 0) & ((now[4, ..., 1] & 48) > 0)
    common &= (previous[4, ..., 0] == now[4, ..., 0]) & np.all(previous[0] == now[0], axis=2)
    assert np.array_equal(previous[3][common], now[3][common])
    assert np.array_equal(previous[4][common, 2:], now[4][common, 2:])
    return int(common.sum())


def verify_frames(root, db, cache, sources):
    frames = [f for s in db["scenes"] for f in s["frames"]]
    page = (root / "EmissionLab.html").read_text(encoding="utf8")
    for f in ["viewer.css", "viewer.js", "resolve.js"]:
        assert (HERE / f).read_text(encoding="utf8") in page
    embedded = json.loads(re.search(r'<script type="application/json" id="index">([^<]+)</script>', page)[1])
    for s in embedded["scenes"]:
        png = base64.b64decode(s.pop("image").split(",", 1)[1], validate=True)
        assert png == (root / "previews" / s["key"] / "lit.png").read_bytes()
    assert embedded == db
    blobs = dict(
        re.findall(r'<script id="blob-([a-z0-9-]+)" type="application/octet-stream">([^<]+)</script>', page)
    )
    assert len(blobs) == len(frames)
    stats = {
        "rooms": len(db["scenes"]),
        "frames": len(frames),
        "materials": len(db["materials"]),
        "mask_variants": len(db["masks"]),
        "mask_instances": sum(v["uses"] for v in db["masks"].values()),
        "deduplicated": sum(f["deduplicated"] for f in frames),
        "old_bloom_without_sources": sum(f["bloom"] for f in frames if not f["groups"]),
        "groups_rendered": 0,
        "aligned_material_pixels": 0,
        "oracle_samples": 0,
        "oracle_peak_scaled": 0.0,
        "raw_frames": 0,
    }
    for s in db["scenes"]:
        prev = None
        first = {}
        for n, f in enumerate(s["frames"]):
            tag = f["tag"]
            package_fields.pack_frame(cache, root, f)
            assert zlib.decompress(base64.b64decode(blobs[tag], validate=True)) == zlib.decompress(
                (cache / (tag + ".deflate")).read_bytes()
            )
            with (
                np.load(root / "inputs" / (tag + ".npz"), allow_pickle=False) as data,
                np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as results,
            ):
                planes = data["planes"]
                if sources:
                    d = sources / s["key"] / f"{n:02d}"
                    for layer, name in enumerate(("albedo", "composite", "background")):
                        assert planes[layer].tobytes() == (d / (name + ".raw")).read_bytes()
                    stats["raw_frames"] += 1
                assert sha256(planes[0].tobytes()).hexdigest() == f["albedo"]
                if prev is not None:
                    stats["aligned_material_pixels"] += aligned(
                        prev, s["frames"][0]["origin"], planes, f["origin"]
                    )
                else:
                    prev = planes
                active = (planes[4, ..., 1] & 48) != 0
                player = (planes[4, ..., 1] & 2) != 0
                assert not np.any(active & player)
                tags = data["tags"]
                ids = tags[..., 1].astype(int) + 256 * tags[..., 2].astype(int)
                glow = data["emission"]
                assert np.isfinite(glow).all() and glow.min() >= 0
                assert np.array_equal(np.any(glow > 0, axis=2), tags[..., 0] > 0) and not np.any(
                    tags[..., 0][player]
                )
                assert f["surfaces"] == int((ids > 0).sum()) == sum(o["pixels"] for o in f["records"])
                for o in f["records"]:
                    assert int((ids == o["id"]).sum()) == o["pixels"]
                assert set(results.files) == set(f["groups"])
                for k in f["groups"]:
                    taps = data["sources_" + k]
                    basis = results[k]
                    assert np.isfinite(basis).all() and np.min(basis) >= 0 and not np.any(basis[:, ~active])
                    if len(taps):
                        stats["groups_rendered"] += 1
                        assert all(
                            0 <= x < 320 and 0 <= y < 180 and not (planes[4, y, x, 1] & 1)
                            for x, y in np.rint(taps[:, :2]).astype(int)
                        )
                        points, peak = compare(planes, taps, basis)
                        stats["oracle_samples"] += points
                        stats["oracle_peak_scaled"] = max(stats["oracle_peak_scaled"], peak)
                    else:
                        assert not np.any(basis)
                    # Animated flames, molten surfaces and electrical arcs are allowed
                    # to change their visible area, but not their authored flux.
                    if k in ("flame", "cyan", "bolt", "magma", "signal"):
                        if k in first:
                            assert np.array_equal(taps, first[k]), (tag, k)
                        else:
                            first[k] = taps
    stats["rules"] = dict(Counter(o["rule"] for f in frames for o in f["records"]))
    check_masks(root, db)
    (cache / "catalog.json").write_text(json.dumps(db), encoding="utf8")
    report = subprocess.check_output(["node", HERE / "check_display.cjs", cache], text=True)
    stats["display"] = json.loads(report)
    assert stats["display"]["maskApplications"] == stats["mask_instances"]
    assert stats["display"]["frames"] == len(frames)
    return stats


def replay(root, db, temp, exe, shader):
    frames = [f for s in db["scenes"] for f in s["frames"]]
    jobs = [job for f in frames for job in bake.stage(temp, f, root / "inputs")]
    mixed = []
    for s in db["scenes"]:
        f = s["frames"][0]
        names = [f["tag"] + "-" + k for k in f["groups"] if (temp / (f["tag"] + "-" + k + ".taps")).exists()]
        if len(names) < 2:
            continue
        data = b"".join((temp / (n + ".taps")).read_bytes() for n in names)
        (temp / (f["tag"] + "-mixed.taps")).write_bytes(data)
        jobs.append(f"{f['tag']} mixed {len(data) // 48}")
        mixed.append((f["tag"], names))
    bake.dispatch(temp, jobs, exe, shader)

    def result(name):
        return np.fromfile(temp / (name + ".f32"), dtype="<f4").reshape(bake.SHAPE)[:3, ..., :3]

    peak = 0.0
    for f in frames:
        with np.load(root / "basis" / (f["tag"] + ".npz"), allow_pickle=False) as baseline:
            for k in f["groups"]:
                name = f["tag"] + "-" + k
                if not (temp / (name + ".taps")).exists():
                    continue
                current = result(name).astype("<f2")
                drift = np.abs(current.astype("f4") - baseline[k].astype("f4"))
                peak = max(peak, float(np.max(drift)))
    superposition = 0.0
    for name, names in mixed:
        summed = sum(result(n).astype(float) for n in names)
        error = float(np.max(np.abs(summed - result(name + "-mixed"))))
        superposition = max(superposition, error)
    assert peak <= 0.003 and superposition <= 0.00005, (peak, superposition)
    return {
        "jobs": len(jobs),
        "replay_peak": peak,
        "superposition_rooms": len(mixed),
        "superposition_peak": superposition,
        "walls": wall_cases(exe, shader),
    }


def check_resolve(root, db, work, exe, shader, resolve):
    # Use all frames, compare all four diagnostic planes on key frames, and
    # exercise per-family gain/filter, mask edits, solo and zero-illumination.
    jobs, expected = [], []

    def push(scene, n, preset, views):
        label = "sample" + str(len(expected))
        expected.append({"id": label, "key": scene["key"], "frame": n, "preset": preset, "views": views})
        for view in views:
            jobs.append(display.stage(work, root, db, preset, view, label + "-" + view))

    for scene in db["scenes"]:
        for n in range(len(scene["frames"])):
            push(scene, n, display.defaults(scene, n), list(display.VIEWS) if n == 0 else ["lit"])
        if scene["key"] == "lanterns":
            p = display.defaults(scene, 1)
            p["mix"]["lights"]["fixture"] = {"on": True, "gain": 1.8, "filter": "#83f4fa"}
            key = next(k for k in db["masks"] if k.startswith("ResortLantern-"))
            p["masks"][key] = [0 if i % 2 else v for i, v in enumerate(db["masks"][key]["pixels"])]
            p["mix"].update(bounce=2.5, relief=0.4, bloom=0.57)
            push(scene, 1, p, list(display.VIEWS))
        if scene["key"] == "torches":
            p = display.defaults(scene, 0)
            p["solo"] = "cyan"
            p["mix"].update(power=2.75, self=0.6, bloom=0.0)
            push(scene, 0, p, list(display.VIEWS))
            neutral = display.defaults(scene, 0)
            neutral["mix"].update(ambient=1.0, power=0.0, self=0.0)
            push(scene, 0, neutral, ["lit"])
    desired = work / "reference"
    desired.mkdir()
    cases = work / "cases.json"
    cases.write_text(json.dumps(expected), encoding="utf8")
    subprocess.run(["node", HERE / "inspect.cjs", work, desired, cases], check=True)
    display.run(work, jobs, exe, shader, resolve)
    total, changed, peak = 0, 0, 0
    for task in jobs:
        tag, label, _ = task.split()
        actual = np.fromfile(work / (tag + "-" + label + ".rgba"), "u1")
        ref = np.fromfile(desired / (label + ".rgba"), "u1")
        assert actual.size == 4 * 320 * 180 == ref.size
        diff = np.abs(actual.astype(int) - ref)
        assert diff.max() <= 1, (tag, label, diff.max())
        total += diff.size
        changed += int(np.count_nonzero(diff))
        peak = max(peak, int(diff.max()))
    return {"views": len(jobs), "channels": total, "nonzero": changed, "peak": peak}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=bake.OUTPUT)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--vulkan", action="store_true")
    parser.add_argument("--exe", type=Path, default=bake.EXE)
    parser.add_argument("--shader", type=Path, default=bake.SPV)
    parser.add_argument("--resolve", type=Path, default=display.RESOLVE)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Verification requires assertions: do not use -O.")
    db = json.loads((args.root / "inputs/index.json").read_text(encoding="utf8"))
    with tempfile.TemporaryDirectory(prefix="Emission-Verify-") as folder:
        temp = Path(folder)
        stats = verify_frames(args.root, db, temp, args.sources)
        if args.vulkan:
            stats["vulkan"] = replay(args.root, db, temp, args.exe.resolve(), args.shader.resolve())
            stats["vulkan"]["display"] = check_resolve(
                args.root, db, temp, args.exe.resolve(), args.shader.resolve(), args.resolve.resolve()
            )
    text = json.dumps(stats, indent=2)
    if args.report:
        args.report.write_text(text + "\n", encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
