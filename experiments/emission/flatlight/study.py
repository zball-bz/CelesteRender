"""Reproduce the cross-chapter study. All output is local, under build/ and out/."""
import json

import numpy as np
from scipy.ndimage import binary_erosion, distance_transform_edt

from scene import BUILD, OUT, PRIMARY, H, W, CORE, VIEW, catalog, core, lighting, prepare
from bake import BLOOM, dispatch, display_buffer, resolve, save, srgb
from baseline import without_fill
from verify import check, materials, resolve_check, synthetic

CACHE = BUILD / "results"
ANGLES = 1024


def statistics(d, old, images):
    # The same edge population is used in *every* comparison. No screen border
    # counts as an exposed edge, and no luminous or covered tile qualifies.
    boundary = d.solid & ~binary_erosion(d.solid, border_value=1) & (d.emission.max(2) == 0)
    edge = boundary & (d.flags & 16 != 0) & (d.planes[0, ..., 3] == 255) & (old.max(2) > 8)
    # Also report the broader contour, including ice overlays, moving props
    # and surfaces that were already dark in the previous renderer.
    all_art = boundary & ~d.actor & (d.art.max(2) > 8)
    top = edge & ~np.roll(d.solid, 1, axis=0)
    top[0, :] = False
    result = {"edges": int(edge.sum()), "top": int(top.sum()), "artEdges": int(all_art.sum())}
    for key, image in images.items():
        peak = image.max(2)[edge]
        gap = np.abs(image.astype(int)-np.roll(image, 1, axis=0)).max(2)[top]
        result[key] = {
            "dark": int((peak <= 8).sum()),
            "median": float(np.median(peak)) if peak.size else None,
            "weakTop": int((gap <= 8).sum()),
            "artDark": int((image.max(2)[all_art] <= 8).sum()),
            "contrast": float(np.median(gap)) if gap.size else None,
        }
    return edge, result


def new_basis(d):
    # Primary references are full 1024-angle runs. Cache only the two shaded
    # RGB planes, never pass the tone-mapped display back into transport.
    jobs = [("full", *d.job(angles=ANGLES)), ("half", *d.job(angles=ANGLES//2)),
            ("pass", *d.job(angles=ANGLES, shadow=False)),
            ("one", *d.job(angles=ANGLES, bounces=1))]
    if len(d.lamps):
        jobs.extend([("local", *d.job("local", ANGLES)), ("added", *d.job("added", ANGLES))])
    if d.legacy is not d.lamps and not np.array_equal(d.legacy, d.lamps):
        jobs.append(("old", *d.job("old", ANGLES)))
    basis = {k: v[:2, ..., :3].copy() for k, v in dispatch(jobs)}
    if "local" not in basis:
        basis["local"] = np.zeros_like(basis["full"])
        basis["added"] = basis["full"]
    # Independent GPU displays verify the final (including the optional lens)
    # against NumPy rather than against another invocation of the same shader.
    views = [(k, *jobs[0][1:], display_buffer(d, b)) for k, b in (("plain", 0.), ("bloom", BLOOM))]
    images = dict(dispatch(views, display=True))
    return basis, images


def equal_power(d, local, added):
    # A *control*, never an input to the proposed illumination. Match the
    # amount of new reflected + direct RGB over all visible diffuse receivers.
    albedo = lighting.linear(d.planes[4, ..., :3]).astype("f8")
    total = added.astype("f8").sum((0, 1, 2))
    k = total/np.maximum(1e-9, albedo.sum((0, 1)))
    flat = albedo*k
    check(np.allclose(flat.sum((0, 1)), total, rtol=1e-6), "Unequal control")
    return resolve(d, local[0]+flat, local[1])


def source_map(d):
    grid = d.grid[VIEW]
    surface = d.solid
    art = d.art.max(2)
    m = np.zeros((H, W, 3), "u1")
    m[:] = (11, 14, 24)
    m[surface] = np.rint(art[surface, None]*.32 + np.array([31., 31., 41.])).astype("u1")
    m[grid[..., 0] > 0] = [59, 160, 221]
    volume = (~surface) & (grid[..., 3] != 0)
    m[volume] = [254, 165, 58]
    m[surface & (grid[..., 3] != 0)] = [59, 232, 204]
    for x, y in np.concatenate([d.lamps, d.extra])[:, :2]:
        u, v = int(round(float(x))), int(round(float(y)))
        if 0 <= u < W and 0 <= v < H:
            m[v, u] = (255, 246, 145)
    m[d.actor] = (245, 95, 172)
    return m


def analyze(d):
    old, off, err = without_fill(d)
    v, native = new_basis(d)
    D, B = v["full"]
    check(float((B-v["one"][1]).min()) >= -1.e-5, "Negative higher-order return")
    residual = float(np.abs(v["local"]+v["added"]-v["full"]).max())
    check(residual <= 3e-4, f"Nonlinear transport {d.tag}: {residual}")
    plain, glow = native["plain"], native["bloom"]
    cpu = resolve(d, D, B)
    cpu_bloom = resolve(d, D, B, BLOOM)
    error = max(int(np.abs(x.astype(int)-y).max()) for x, y in ((plain, cpu), (glow, cpu_bloom)))
    check(error <= 1, "Resolve mismatch")
    for image in (plain, glow):
        check(np.array_equal(image[d.actor], d.art[d.actor]), "Protected pixels differ")
    lower = resolve(d, *v["half"])
    sampling = np.abs(lower.astype(int)-plain).max(2)
    unblocked = resolve(d, *v["pass"])
    delta = np.abs(plain.astype(int)-unblocked).max(2)
    near = (distance_transform_edt(~d.actor) <= 18) & ~d.actor
    uniform = equal_power(d, v["local"], v["added"])
    source = source_map(d)
    local = resolve(d, *v["local"])
    edge, s = statistics(d, old, {
        "previous": off, "local": local, "uniform": uniform, "noCurve": srgb(d.emission+D+B),
        "direct": resolve(d, D, 0.), "first": resolve(d, *v["one"]),
        "new": plain, "bloom": glow,
    })
    s.update({
        "chapter": d.chapter, "room": d.room,
        "controlMaxError": err, "resolveMaxError": error, "basisMaxError": residual,
        "angleError99": float(np.percentile(sampling, 99)), "angleErrorMax": int(sampling.max()),
        "angleErrorMean": round(float(sampling.mean()), 4),
        "actor": int(d.actor.sum()), "shadowTestArea": int(near.sum()),
        "shadowDelta8": int((delta[near] >= 8).sum()), "shadowMaximum": int(delta[near].max(initial=0)),
        "aperture": int(((d.grid[VIEW][..., 0] > 0) & ~d.actor).sum()),
        "materialEmitters": int(((d.grid[VIEW][..., 3] > 0) & ~d.actor).sum()),
        "localTaps": len(d.lamps), "newTaps": len(d.extra),
        "directSum": round(float(D.sum(dtype="f8")), 4),
        "returnSum": round(float(B.sum(dtype="f8")), 4),
        "higherOrder": round(float((B-v["one"][1]).sum(dtype="f8")), 4),
        "scenePeak": round(float((D+B+d.emission).max()), 4),
    })
    if "old" in v:
        _, control = statistics(d, old, {"originalTaps": resolve(d, *v["old"])})
        s["originalTaps"] = control["originalTaps"]
    # The viewer uses only the additive bases. Full GPU images are the oracle
    # for its byte-level regression, not an approximation to the controls.
    flags = np.stack([d.actor, edge], axis=0).astype("u1")
    np.savez(CACHE / (d.tag+".npz"), art=d.art, off=off, uniform=uniform, unblocked=unblocked,
             sources=source, flags=flags, light=np.stack([d.emission, *v["local"], *v["added"]]),
             plain=plain, bloom=glow, local=local)
    save(OUT / "frames" / (d.tag+".png"), plain)
    save(OUT / "bloom" / (d.tag+".png"), glow)
    return s


def repeats(result):
    # Frame 0 and all other recorded states are evaluated on matched masks.
    # Non-cover frames use the same 1024 angles and the same gains.
    summary = {}
    for key in PRIMARY:
        name = key.rsplit("-", 1)[0]
        numbers = core.TAKES[name] if name in CORE else [
            int(tag.rsplit("-", 1)[1]) for tag in catalog() if tag.rsplit("-", 1)[0] == name]
        tags = [name+"-"+str(i) for i in numbers]
        frames = {tag: prepare(tag) for tag in tags if tag != key}
        jobs = [(tag, *d.job(angles=ANGLES), display_buffer(d)) for tag, d in frames.items()]
        stats = {key: result[key]}
        if jobs:
            for tag, lit in dispatch(jobs, display=True):
                d = frames[tag]
                check(np.array_equal(lit[d.actor], d.art[d.actor]), "Actor changed: " + tag)
                old, no, _ = without_fill(d)
                _, stats[tag] = statistics(d, old, {"new": lit, "previous": no})
        summary[name] = {
            "frames": len(stats), "edges": sum(s["edges"] for s in stats.values()),
            "artEdges": sum(s["artEdges"] for s in stats.values()),
            "top": sum(s["top"] for s in stats.values()),
            **{k: {metric: sum(s[k][metric] for s in stats.values()) for metric in ("dark", "weakTop", "artDark")}
               for k in ("previous", "new")},
        }
        print(name, summary[name], flush=True)
    return summary


def main():
    CACHE.mkdir(exist_ok=True, parents=True)
    OUT.mkdir(exist_ok=True, parents=True)
    checks = {**synthetic(), **materials(), **resolve_check()}
    results = {}
    for tag in PRIMARY:
        s = results[tag] = analyze(prepare(tag))
        print(tag, s["previous"]["dark"], "->", s["new"]["dark"], "/", s["edges"],
              "angle99", s["angleError99"], "shadow", s["shadowDelta8"], flush=True)
    report = {"angles": ANGLES, "ambient": 0, "bounces": 3, "bloomOptional": BLOOM,
              "fixtures": checks, "covers": results, "allFrames": repeats(results)}
    (OUT / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf8")


if __name__ == "__main__":
    main()
