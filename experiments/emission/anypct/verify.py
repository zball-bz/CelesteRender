"""Verify a published review against the local survey, including lossless ID planes."""
import argparse
import base64
import hashlib
import io
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from PIL import Image

from audit import AREAS, BUILD, OUT, HERE, RUNS, dump, load
from bake import Adapter, atlas, manifest, run_hdr
from collect import H, W, packets, unpack


def read_script(path, name):
    data = path.read_text(encoding="utf8")
    if not data.startswith(name + "(") or not data.endswith(");\n"):
        raise ValueError(f"Bad local script: {path}")
    return json.loads(data[len(name) + 1:-3])


def read_picture(root, shot):
    dest = root / f'{shot["index"]}.js'
    raw = dest.read_bytes()
    start = f'reviewPacket({int(root.name)},{shot["index"]},'.encode()
    if (len(raw) != shot["bytes"] or hashlib.sha256(raw).hexdigest() != shot["sha"]
            or not raw.startswith(start) or not raw.endswith(b'");\n')):
        raise ValueError(f"Stale or torn frame: {dest}")
    header, encoded = raw[len(start):-4].rsplit(b',"', 1)
    picture = Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)))
    return json.loads(header), np.asarray(picture)


def check_ranges(visit, meta, frames):
    """A logged interval and a picture of that interval are distinct evidence."""
    if visit["chapter"] == "UI":
        return
    for k, runs in meta["ranges"].items():
        group, key = k.split(":", 1)
        seen = (visit["objects"][key] if group == "object" else visit["states"][key]
                if group == "anim" else visit["lights"][k])
        if (runs[0][0], runs[-1][1], sum(run[4] for run in runs)) != tuple(seen[:3]):
            raise ValueError(f"Incomplete observation {visit['id']} {k}")
        for first, last, i, j, count in runs:
            if count < 1 or first > last or not -1 <= i <= j < len(frames):
                raise ValueError(f"Invalid interval {visit['id']} {k}")
            contained = [s["index"] for s in frames if first <= s["last"] <= last]
            if contained != ([] if i < 0 else list(range(i, j+1))):
                raise ValueError(f"Missing or invented sample {visit['id']} {k}")
            for idx in contained:
                s = frames[idx]
                match = (key in s["objects"] if group == "object" else key in s["states"] if group == "anim"
                         else any(light["kind"] == group and light["owner"] == key for light in s["sources"]))
                if not match:
                    raise ValueError(f"Wrong activation window {visit['id']} {k} {idx}")
    for key, i in visit["lightExample"].items():
        if not any(start <= i <= stop for _, _, start, stop, _ in meta["ranges"][key]):
            raise ValueError(f"Representative sample lacks its light: {visit['id']} {key}")


def check_page(args):
    visit, v, folder = args
    pid = visit["id"]
    root = OUT / "data" / v / str(pid)
    shots = load(BUILD / "bakes" / v / f"{pid}.json")
    meta = read_script(root / "timeline.js", "reviewTimeline")
    frames = packets(pid)
    if not (pid == meta["id"] and len(shots) == len(frames) == len(meta["shots"]) == visit["samples"]):
        raise ValueError(f"Incomplete sample list: {pid}")
    check_ranges(visit, meta, frames)
    c = Counter()
    with (folder / "frames.bin").open("rb") as stream:
        for j, (s, rec, local) in enumerate(zip(shots, frames, meta["shots"])):
            if (s["index"] != j or local["index"] != j or local["serial"] != rec["serial"]
                    or local["step"] != rec["step"] or local["frame"] != rec["last"]
                    or local["time"] != rec["time"] or local["metrics"] != s["metrics"]):
                raise ValueError(f"Wrong temporal binding {pid}:{j}")
            if j and rec["step"] - frames[j-1]["step"] > (8 if rec["hasWorld"] else 24):
                raise ValueError(f"Excessive sampling gap {pid}:{j}")
            data = unpack(stream, rec)
            details, im = read_picture(root, s)
            if (not np.array_equal(data[0, :, :, :3], im[:H, :W]) or details["draws"] != rec["draws"]
                    or details["lights"] != rec["sources"] or details["instances"] != rec["instances"]):
                raise ValueError(f"Reference mismatch {pid}:{j}")
            c["samples"] += 1
            c["bytes"] += s["bytes"]
            if not rec["hasWorld"]:
                if im.shape != (H, W, 3) or s["metrics"]:
                    raise ValueError("A non-world packet may only have a reference")
                continue
            planes = im.reshape(4, H, 4, W, 3).transpose(0, 2, 1, 3, 4)
            world = data[3:6].view("<u4").reshape(3, H, W)
            saved = planes[3, :3, ..., :2]
            if not np.array_equal(saved[..., 0] + saved[..., 1].astype("u2") * 256, world):
                raise ValueError(f"ID mismatch {pid}:{j}")
            if not np.array_equal(data[2, ..., :3], planes[0, 3]):
                raise ValueError(f"Background mismatch {pid}:{j}")
            c["world"] += 1
            c["pixels"] += H * W
            c["removedEmptyStamps"] += rec.get("emptyStamps", 0)
            c["idPixels"] += int(np.count_nonzero(world[0]))
            c["idOverTransparent"] += int(np.count_nonzero((world[0] != 0) & (data[1, ..., 3] == 0)))
            c["wet"] += int(s["metrics"]["wet"] > 0)
            c["interfacePower"] += int(s["metrics"]["flux"] > 0)
            c["nonemptyBounce"] += int(s["metrics"]["bounce"] > 0)
    if visit["worldSamples"] != c["world"]:
        raise ValueError(f"Missing diagnostic image {pid}")
    return c


def rerender(pages, v, folder, registry):
    """Select one real frame per chapter and additional wet, dark and state-change cases."""
    adapter = Adapter(registry)
    chosen = {}
    for p in pages:
        if p["chapter"] not in AREAS:
            continue
        n = p["id"]
        shots = load(BUILD / "bakes" / v / f"{n}.json")
        chosen.setdefault(p["chapter"], (n, len(shots)//2))
        for s in shots:
            if s["metrics"]["wet"] and s["metrics"]["flux"] > 0:
                chosen.setdefault("wet-" + p["chapter"], (n, s["index"]))
            if s["dream"]:
                chosen.setdefault("dream", (n, s["index"]))
            if s["dark"]:
                chosen.setdefault("dark", (n, s["index"]))
            if "oshiro_clutter_cleared_2" in s["session"]:
                chosen.setdefault("clutter", (n, s["index"]))
    examples = dict.fromkeys(chosen.values())
    lookup = {p["id"]: p for p in pages}
    jobs = []
    with (folder / "frames.bin").open("rb") as stream:
        for n, j in examples:
            r = packets(n)[j]
            data = unpack(stream, r)
            f = adapter.make(lookup[n], r, data)
            examples[n, j] = data
            jobs.append(f)
    count = 0
    for (n, j), result in zip(examples, run_hdr(jobs, ["phase"], repeats=0, focus=0, show_device=True), strict=True):
        s = load(BUILD / "bakes" / v / f"{n}.json")[j]
        _, reference = read_picture(OUT / "data" / v / str(n), s)
        current, metrics = atlas(examples[n, j], result)
        if not np.array_equal(reference, current) or metrics != s["metrics"]:
            raise ValueError(f"Non-reproducible Vulkan output {n}:{j}")
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=2)
    parser.add_argument("--gpu", action="store_true", help="Repeat representative solves on the same GPU/driver")
    args = parser.parse_args()
    source, v, config = manifest()
    catalog = read_script(OUT / "catalog.js", "reviewCatalog")
    validation = load(OUT / "validation.json")
    folder = RUNS / validation["survey"]["name"]
    if config != load(OUT / "bake.json") or v != catalog["version"] or catalog["summary"] != load(OUT / "coverage.json"):
        raise ValueError("Mismatched index or Vulkan inputs")
    for name in ("index.html", "review.js", "review.css"):
        if (HERE / name).read_bytes() != (OUT / name).read_bytes():
            raise ValueError("Republish after editing " + name)
    for name, expected in source["raw"].items():
        with (folder / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                raise ValueError(f"Changed survey: {name}")
    pages = catalog["pages"]
    index = {p["id"]: p for p in pages}
    if len(index) != len(source["pages"]) or len(pages) != len(index):
        raise ValueError("Duplicate or missing visits")
    for i, issue in enumerate(catalog["issues"]):
        for hit in issue["occurrences"]:
            p = index[hit["id"]]
            if (i not in p["issues"] or not p["rawStart"] <= hit["first"] <= hit["last"] <= p["rawEnd"]
                    or (hit.get("example") is not None and not 0 <= hit["example"] < p["samples"])):
                raise ValueError("Broken cross-link: " + issue["key"])
    totals = Counter()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for result in pool.map(check_page, [(p, v, folder) for p in pages]):
            totals.update(result)
    if totals["samples"] != validation["sampled"] or totals["world"] != catalog["summary"]["all"]["samples"]:
        raise ValueError("Sample totals differ")
    if totals["idOverTransparent"] or totals["removedEmptyStamps"] != catalog["summary"]["all"]["emptyStamps"]:
        raise ValueError("A transparent world pixel retained a material binding")
    if args.gpu:
        totals["exactGpuReplays"] = rerender(pages, v, folder, catalog["registry"])
    dump(OUT / "checks.json", dict(version=v, sections=len(pages), **totals))
    print(v, totals)


if __name__ == "__main__":
    main()
