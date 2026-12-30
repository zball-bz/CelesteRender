"""Produce resumable, lossless, file://-loadable review packets for one survey."""
import argparse
import base64
import hashlib
import io
import json
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np
from PIL import Image

from audit import BUILD, HERE, OUT, RUNS, dump, load, signature
from collect import H, W, packets, unpack
from optics import Adapter, VIEW
from gi_runtime import EXE, run_hdr

# Display planes only. The two ID bytes are always lossless, never an RGB match.
PANELS = ["reference", "gi", "unlit", "back", "normal", "hrt", "emission", "power",
          "direct", "bounce", "refraction", "geometry", "worldId", "backId", "frontId", "tileId",
          "rear", "lamps", "surfaces", "albedo"]


def hashes():
    kernels = EXE.parents[2] / "kernels"
    paths = [HERE / name for name in ("bake.py", "optics.py", "collect.py", "registry.py", "rules.json",
                                      "materials.json", "response.py")]
    paths += [HERE.parent / name for name in ("surfaces.py", "surfaces.json", "lighting.py", "flatlight/sources.json")]
    paths += [HERE.parent / "fixedgi" / name for name in ("material.py", "water_view.py", "gi_runtime.py", "projection.py")]
    paths += [EXE, *sorted(kernels.rglob("*.spv")), *sorted(EXE.parent.glob("*.dll"))]
    if not any(p.suffix == ".spv" for p in paths):
        raise RuntimeError("Build the Vulkan fixed-gi kernels first")
    return {str(p.relative_to(HERE.parents[2]).as_posix()): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def u8(a):
    return np.rint(np.clip(a, 0, 1) * 255).astype("u1")


def display(a):
    """Fixed x/(1+x) shoulder + gamma 2 for diagnostics only."""
    x = np.maximum(0, a)
    return u8(np.sqrt(x / (1 + x)))


def rgb_id(ids, extra):
    if ids.max() > 65535:
        raise ValueError("Review IDs exceed two bytes")
    return np.stack((ids & 255, ids >> 8, extra), axis=-1).astype("u1")


def luma(rgb):
    return (rgb[..., :3].astype("f4") @ np.array([0.2126, 0.7152, 0.0722], "f4"))


def atlas(data, result):
    f, _, v, h, _, screen = result
    d, orig = f.diag, data[0, ..., :3]
    g = f.guard
    flux = h[3, g:g + H, g:g + W]
    if not np.isfinite(screen.linear).all() or not np.isfinite(flux).all():
        raise ValueError(f"Invalid transport {f.name}")
    # Direct already contains transmitted light; never add the optical tap twice.
    direct, bounce = v[:, ..., :3]
    n = f.normal
    xy = (n[..., :2].astype("f4") - 128) / 127
    z = np.sqrt(np.maximum(0, 1 - np.sum(xy * xy, axis=-1)))
    normal = np.dstack((n[..., :2], u8(0.5 + z * 0.5)))
    tau = np.where(d.solid, f.transmission[VIEW], np.exp(-f.extinction[VIEW].mean(-1)))
    hrt = np.dstack((n[..., 2:], u8(tau)))
    geometry = u8(np.dstack((1 - tau, f.opening[VIEW], d.wet)))
    # Source plane contains transport-only power; sky is a separate layer.
    q = f.body[VIEW] + f.emission[VIEW]
    pictures = [
        orig, screen.srgb, d.dry, data[2, ..., :3], normal, hrt, display(d.e), display(q),
        display(direct), display(bounce), display(flux[..., None] * [0.25, 1.6, 2.3]), geometry,
        rgb_id(d.world, d.alpha), rgb_id(d.back, d.moving * 255), rgb_id(d.front, d.crest * 255),
        rgb_id(d.terrain, d.solid * 255),
        display(d.rear), display(f.body[VIEW]), display(f.emission[VIEW] - d.rear), u8(f.albedo[VIEW]),
    ]
    old, new = luma(orig), luma(screen.srgb)
    # Flag candidates, not proof. Ignore HUD corner and pixels already dark
    # in either the unlit artwork or the measured reference.
    test = (old >= 24) & (luma(d.dry) >= 18)
    test[:24, :104] = False
    exposed = int(test.sum())
    lost = int(((new <= 6) & test).sum())
    have = d.ids != 0
    metrics = dict(old=round(float(old.mean()), 2), new=round(float(new.mean()), 2),
                   useful=exposed, lost=lost, player=int(d.actor.sum()), wet=int(d.wet.sum()),
                   open=int(np.count_nonzero(f.opening[VIEW])), skyGain=round(float(d.skyGain), 3),
                   emit=int(np.count_nonzero(d.e.any(-1))), power=int(np.count_nonzero(q.any(-1))),
                   direct=round(float(direct.mean()), 6), bounce=round(float(bounce.mean()), 6),
                   flux=round(float(flux.sum()), 6), peak=round(float(flux.max()), 6),
                   marked=int(have.sum()), unknown=int((have & d.unknown).sum()),
                   untagged=int(((d.world == 0) & (d.alpha >= 16)).sum()), skipped=d.skipped,
                   casts=d.active, rear=round(float(d.rear.mean()), 6),
                   highlights=int(np.count_nonzero(new >= 248)))
    if len(pictures) != len(PANELS) or len(pictures) % 4:
        raise ValueError("Panel layout mismatch")
    strip = np.stack(pictures).reshape(-1, 4, H, W, 3).transpose(0, 2, 1, 3, 4).reshape(-1, W * 4, 3)
    return strip, metrics


def picture(root, page, rec, planes, result):
    if result is None:
        strip, metrics = planes[0, ..., :3], {}
    else:
        strip, metrics = atlas(planes, result)
    buf = io.BytesIO()
    Image.fromarray(strip).save(buf, format="WEBP", lossless=True, method=0, exact=True)
    payload = buf.getvalue()
    if not np.array_equal(np.asarray(Image.open(io.BytesIO(payload))), strip):
        raise ValueError("Lossy review packet")
    g = rec["geometry"]
    details = dict(draws=rec["draws"], objects=rec["objects"], states=rec["states"],
                   instances=rec["instances"], lights=rec["sources"], offset=[rec["x"], rec["y"]])
    if g:
        details["scene"] = {k: v for k, v in g.items() if k not in ("fg", "bg", "bodies", "moving")}
        details["moving"] = g["moving"]
        details["water"] = [{**{k: b[k] for k in ("x", "y", "w", "h")},
                             "curves": [{k: c[k] for k in ("sign", "tension", "ripples")} for c in b["curves"]]}
                            for b in g["bodies"]]
    idx = rec["index"]
    dest = root / str(page["id"]) / f"{idx}.js"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    header = json.dumps(details, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    content = (f'reviewPacket({page["id"]},{idx},{header},"'.encode() +
               base64.b64encode(payload) + b'");\n')
    tmp.write_bytes(content)
    tmp.replace(dest)
    return dict(index=idx, serial=rec["serial"], frame=rec["last"], step=rec["step"], time=rec["time"],
                bytes=len(content), sha=hashlib.sha256(content).hexdigest(), metrics=metrics,
                grade=g["grade"] or "none" if g else None, session=g["flags"] if g else [],
                dream=g["dream"] if g else False, dark=g["DarkRoom"] if g else False)


@lru_cache(maxsize=1)
def inputs():
    return Adapter(load(OUT / "registry.json")), RUNS / load(OUT / "validation.json")["survey"]["name"]


def page_job(args):
    page, version, batch = args
    index = page["id"]
    cache = BUILD / "bakes" / version
    root = OUT / "data" / version
    marker = cache / f"{index}.json"
    if marker.exists():
        done = load(marker)
        files = [(root / str(index) / f"{s['index']}.js", s["bytes"]) for s in done]
        if len(files) == page["samples"] and all(
            p.is_file() and p.stat().st_size == n and hashlib.sha256(p.read_bytes()).hexdigest() == s["sha"]
            for (p, n), s in zip(files, done)
        ):
            return index, len(files), True
    adapter, folder = inputs()
    frames = packets(index)
    info = []
    with (folder / "frames.bin").open("rb") as stream:
        for start in range(0, len(frames), batch):
            chunk = frames[start:start + batch]
            planes = [unpack(stream, r) for r in chunk]
            jobs = [adapter.make(page, r, p) for r, p in zip(chunk, planes) if r["hasWorld"]]
            results = (run_hdr(jobs, ["phase"], repeats=0, focus=0.0, show_device=(index == 0 and start == 0))
                       if jobs else iter(()))
            for rec, data in zip(chunk, planes):
                result = next(results) if rec["hasWorld"] else None
                if result and result[0].name != f"s-{rec['serial']}":
                    raise ValueError("Out of order optical readback")
                info.append(picture(root, page, rec, data, result))
            if next(results, None) is not None:
                raise ValueError("Trailing optical readback")
            del jobs, planes, results
    if len(info) != page["samples"]:
        raise ValueError("Incomplete page")
    dump(marker, info, compact=True)
    return index, len(info), False


def manifest():
    source = load(OUT / "inventory.json")
    if source["digest"] != signature([load(OUT / "validation.json"), source["raw"],
                                      load(OUT / "registry.json"), source["pages"]]):
        raise ValueError("Stale survey or registry: rerun collect.py")
    code = hashes()
    version = signature([source["digest"], code])[:16]
    return source, version, dict(version=version, survey=source["digest"], code=code, method="phase",
                                 focus=0, guard=40, pad=64, panels=PANELS)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--batch", type=int, default=48)
    ap.add_argument("--pages", type=int, nargs="+", help="Smoke test or resume specific visit ids")
    args = ap.parse_args()
    if not 1 <= args.jobs <= 4 or not 1 <= args.batch <= 128:
        ap.error("Use 1–4 workers, 1–128 samples per GPU batch")
    source, version, config = manifest()
    pages = [p for p in source["pages"] if not args.pages or p["id"] in args.pages]
    if args.pages and len(pages) != len(set(args.pages)):
        ap.error("Unknown section id")
    start = time.monotonic()
    print(version, len(pages), "sections", flush=True)
    jobs = [(p, version, args.batch) for p in pages]
    count = total = reused = 0
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(page_job, job) for job in jobs]
        for future in futures:
            try:
                index, size, cached = future.result()
            except BaseException:
                for pending in futures:
                    pending.cancel()
                raise
            count += 1
            total += size
            reused += size if cached else 0
            if count % 10 == 0 or count == len(jobs):
                print(count, "/", len(jobs), "sections;", total, "samples;", reused, "cached;",
                      round(time.monotonic() - start, 1), "seconds", flush=True)
    if not args.pages:
        if total != load(OUT / "validation.json")["sampled"]:
            raise ValueError("Missing sample packets")
        dump(OUT / "bake.json", config)


if __name__ == "__main__":
    main()
