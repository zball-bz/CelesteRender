"""Check the layered 8A replay, closed-wall cases, and the single-file display."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

import runtime as rt
import web

H, W = rt.HEIGHT, rt.WIDTH
Y, X = np.indices((H, W))


def picture(root, tag, kind):
    with Image.open(root / "previews" / tag / (kind + ".png")) as img:
        assert img.size == (W, H) and img.mode == "RGBA"
        return np.array(img, dtype="i2")


def check_ports(scene, count):
    table = scene[5:].view("<u4").reshape(2, -1)
    gate = scene[4, ..., 0] != 0
    labels = np.zeros(H * W, int)
    assert table[0, 0] == count
    for i in range(count):
        start = int(table[0, 2 * i + 1])
        rep = int(table[0, 2 * i + 2])
        n, base = start >> 16, start & 65535
        members = table[1, base : base + n].astype(int)
        assert 1 <= n <= 64 and rep in members and not labels[members].any()
        labels[members] = i + 1
    assert np.array_equal(labels.reshape(H, W) != 0, gate)
    assert not np.any(gate & ((scene[2, ..., 1] & 1) != 0))


def reference_aperture(a, env, projection, depth_profile=None):
    # Independent spot check: direct, normalized radial summation at open texels.
    mask = a[4, ..., 0] > 0
    assert not np.any(projection[~mask])
    q = env[env[:, 11] == 2].astype(float)
    assert len(q) > 0
    y, x = np.nonzero(mask)
    points = np.linspace(0, len(x) - 1, 64, dtype=int)
    delta = q[None, :, :2] - np.stack([x[points], y[points]], axis=1)[:, None, :]
    r2 = np.square(delta - np.round(delta / [W, H]) * [W, H]).sum(2)

    def K(z):
        return np.where(r2 < 9 * z * z, z * z / (0.9 * np.pi * (r2 + z * z) ** 2), 0)

    height = q[:, 2] if depth_profile is None else np.maximum(1., abs(depth_profile[7] - q[:, 12]))
    expected = (0.45 * K(height) + 0.55 * K(28.0)) @ q[:, 4:7]
    got = projection[y[points], x[points]]
    peak = float(np.max(np.abs(expected - got)))
    assert peak < 0.00015, peak
    return peak


def source_checks(root, db, frames, sources):
    uv_data = {}
    stats = {
        "rooms": len({f["room"] for f in frames}),
        "stations": len({tuple(f["origin"]) for s in db["scenes"] for f in s["frames"][:1]}),
        "frames": len(frames),
        "hot": 0,
        "cold": 0,
        "layer_mismatch": 0,
        "matched_raw": 0,
        "projection_peak": 0.0,
    }
    for f in frames:
        tag = f["tag"]
        d = rt.read_frame(root, tag)
        a = d["scene"]
        check_ports(a, f["ports"])
        for index, profile in enumerate(db["materials"]["planes"], 1):
            assert np.all(a[4, ..., 3][a[4, ..., 1] == index] == profile["height"])
        bg = np.zeros_like(d["back"])
        for info, plane in zip(f["phase"], d["layers"]):
            du, dv = info["shift"]
            unrolled = np.roll(plane, (-dv, -du), axis=(0, 1))
            key = info["key"]
            digest = hashlib.sha256(unrolled).hexdigest()
            assert digest == info["uvHash"]
            assert digest == uv_data.setdefault(key, digest)
            mask = plane[..., 3] > 0
            bg[mask] = plane[mask]
        stats["layer_mismatch"] += int(np.any(bg != d["back"], axis=2).sum())
        assert np.array_equal(bg, d["back"])
        if sources:
            name, n = tag.rsplit("-", 1)
            source = sources / name / f"{int(n):02d}"
            for name, raw in [("albedo", "art"), ("background", "back"), ("composite", "gi")]:
                assert (source / (name + ".raw")).read_bytes() == d[raw].tobytes()
            stats["matched_raw"] += 1
        cold = f["mode"] == "Cold"
        stats["cold" if cold else "hot"] += 1
        if cold:
            assert not len(d["block"]), tag
            assert all(p["key"].endswith("_c") for p in f["phase"])
        s = d["block"]
        for b in f["blocks"]:
            own = s[s[:, 10] == b["owner"]]
            assert len(own) == b["samples"]
            if not b["shown"] or b["ice"]:
                assert not len(own) and b["flux"] == 0
            if not b["shown"]:
                assert not np.any(a[4, ..., 2] == b["owner"])
            for tap in own:
                u, v = map(int, tap[:2])
                dx, dy = map(int, tap[8:10])
                assert a[2, v, u, 1] & 1 == 0 and a[4, v - dy, u - dx, 2] == b["owner"]
        assert not np.any(d["emission"][:, a[2, ..., 1] & 2 != 0])
        with np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as b:
            stats["projection_peak"] = max(
                stats["projection_peak"],
                reference_aperture(a, d["environment"], b["aperture"], d.get("depthProfile")),
            )
            for key in f["active"]:
                data = b[key]
                assert data.shape == (4, H, W, 3) and np.isfinite(data).all() and data.min() >= 0
                assert np.all(data[3] <= data[1] + 0.00001)
                assert not np.any(data[:, a[2, ..., 1] & 48 == 0])
    stats["layer_identities"] = len(uv_data)
    assert len(uv_data) == 6
    hot = next(s for s in db["scenes"] if s["key"] == "cycle-hot")["frames"]
    states = {f["pose"]: f["blocks"][0] for f in hot}
    assert {"Waiting", "Loaded", "Bouncing", "Broken", "Reassembling", "Flash", "Recovered"} <= set(states)
    assert states["Reassembling"]["collidable"] and not states["Reassembling"]["shown"]
    assert states["Loaded"]["gain"] > 1 and states["Bouncing"]["gain"] >= 1.59
    assert states["Flash"]["flash"] > 0 and states["Broken"]["flux"] == 0
    stats["hot_phases"] = {k: round(b["flux"], 3) for k, b in states.items()}
    return stats


def motion(root, db):
    run = next(s["frames"] for s in db["scenes"] if s["key"] == "run")

    def field(f):
        with np.load(root / "basis" / (f["tag"] + ".npz"), allow_pickle=False) as b:
            return b["aperture"].astype("f4")

    start = field(run[0])
    comparable = changed = 0
    max_error = 0.0
    for f in run[1:]:
        dx, dy = np.subtract(f["origin"], run[0]["origin"])
        assert dx or dy
        v = ((X + dx) >= 0) & ((X + dx) < W) & ((Y + dy) >= 0) & ((Y + dy) < H)
        before = np.roll(start, (-dy, -dx), axis=(0, 1))
        now = field(f)
        keep = v & (before.max(2) > 0) & (now.max(2) > 0)
        diff = np.abs(now[keep] - before[keep])
        comparable += int(keep.sum())
        changed += int(np.count_nonzero(diff.max(1) > 1e-4))
        max_error = max(max_error, float(diff.max()))
    assert comparable > 0 and changed == 0
    return {
        "camera_dx": int(run[-1]["origin"][0] - run[0]["origin"][0]),
        "open_samples": comparable,
        "max_linear_error": max_error,
        "over_1e_minus_4": changed,
    }


def metrics(root):
    tag = "furnace-0"
    d = rt.read_frame(root, tag)
    c = d["scene"][2]
    role = d["scene"][4]
    block = role[..., 2] > 0
    fg = (c[..., 1] & 16 != 0) & ~block
    top = fg & (Y < 48) & (X >= 99)
    left = (c[..., 1] & 32 != 0) & (role[..., 1] == 0) & (X < 48)
    # Exact distance to the verified sprite silhouette, not its bounding rectangle.
    box = np.argwhere(block)
    near = np.zeros_like(fg)
    for y, x in box:
        yy, xx = slice(max(0, y - 16), y + 17), slice(max(0, x - 16), x + 17)
        near[yy, xx] |= (Y[yy, xx] - y) ** 2 + (X[yy, xx] - x) ** 2 < 16**2
    near &= role[..., 1] > 0
    hot = picture(root, tag, "background")
    delta = hot - picture(root, tag, "self")
    local = picture(root, tag, "coupled") - hot
    with np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as b:
        q = b["environment"].astype("f4")[:, fg, 0].mean(1)
    assert delta[top, 0].mean() > 6 and delta[left, 0].mean() < 1 and local[near, 0].mean() > 5
    assert q[1] > q[2] and q[3] > 0
    return {
        "top_red": float(delta[top, 0].mean()),
        "left_red": float(delta[left, 0].mean()),
        "block_near_red": float(local[near, 0].mean()),
        "region_pixels": list(map(int, (top.sum(), left.sum(), near.sum()))),
        "direct": float(q[0]),
        "material_bounce": float(q[1]),
        "painted_bounce": float(q[2]),
        "return_to_front": float(q[3]),
        "bounce_ratio": float(q[1] / q[0]),
        "rho_gain": float(q[1] / q[2]),
    }


def build_checks(root, frames):
    result = {}
    for f in frames:
        trials = []
        for k, v in rt.PRESETS.items():
            trials.append({"label": k, "mode": "lit", "controls": v})
        trials.extend({"label": m, "mode": m, "controls": {}} for m in rt.MODES[1:])
        if f["tag"] in ("furnace-0", "cycle-hot-2", "frozen-0"):
            trials.append(
                {
                    "label": "manual",
                    "mode": "lit",
                    "controls": {
                        "environment": 0.85,
                        "block": 2.5,
                        "bloom": 0.63,
                        "bounce": 2.2,
                        "visible": 0.45,
                        "rho": 0.0,
                    },
                }
            )
        result[f["tag"]] = {"sha": hashlib.sha256(web.pack(root, f)).hexdigest(), "jobs": trials}
    return result


def compare_images(root, d, tasks, native):
    jobs = []
    if native:
        for tag, item in tasks.items():
            arrays = rt.read_frame(root, tag)
            for test in item["jobs"]:
                jobs.append(rt.stage(d, tag, arrays, test["label"], test["controls"], test["mode"]))
        rt.run(d, jobs, True, *native)
    count = saved = channels = nonzero = peak = maximum = 0
    for tag, item in tasks.items():
        for test in item["jobs"]:
            key = test["label"]
            js = np.fromfile(d / f"{tag}-{key}.js", dtype="u1").reshape(rt.FRAME)
            baseline = root / "previews" / tag / (key + ".png")
            gpu = None
            if native:
                gpu = np.fromfile(d / f"{tag}-{key}.rgba", dtype="u1").reshape(rt.FRAME)
            if baseline.exists():
                saved += 1
                stored = picture(root, tag, key)
                if gpu is not None:
                    maximum = max(maximum, int(np.abs(stored - gpu).max()))
                else:
                    gpu = stored
            if gpu is None:
                continue
            diff = np.abs(js.astype("i2") - gpu)
            assert diff.max() <= 1, (tag, key, int(diff.max()))
            count += 1
            peak = max(peak, int(diff.max()))
            channels += int(diff.size)
            nonzero += int(np.count_nonzero(diff))
    assert saved > 0 and maximum <= 1
    return {
        "native": bool(native),
        "views": count,
        "archived_views": saved,
        "native_vs_archive": maximum,
        "channels": channels,
        "nonzero": nonzero,
        "peak": peak,
    }


def rebake(root, d, frames, exe, shaders):
    maximum = linear = 0.0
    count = 0
    for f in frames:
        if not f["tag"].endswith("-0"):
            continue
        tag = f["tag"]
        arrays = rt.read_frame(root, tag)
        jobs = [rt.stage(d, tag, arrays, k, {j: int(k == j) for j in rt.BASIS}) for k in f["active"]]
        jobs.append(rt.stage(d, tag, arrays, "mix", {j: 1 for j in rt.BASIS}))
        rt.run(d, jobs, False, exe, shaders, quiet=True)
        individual = rt.fields(d, tag, arrays)
        with np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as reference:
            for name, value in individual.items():
                if name == "fillCover" and name not in reference:
                    assert not value.any(), "A v1 scene cannot acquire new contact shadows"
                    continue
                maximum = max(maximum, float(np.max(abs(value.astype("f4") - reference[name]))))
        # A single dispatch with all types must match their sum for a fixed geometry.
        # Projection A stores the binary aperture, not radiance. It must be
        # invariant across bases rather than summing to the number of bases.
        combined = rt.raw(d, tag, "mix")
        summed = np.zeros_like(combined[..., :3])
        for name in f["active"]:
            separate = rt.raw(d, tag, name)
            assert np.array_equal(separate[..., 3], combined[..., 3])
            summed += separate[..., :3]
        linear = max(linear, float(np.abs(summed - combined[..., :3]).max()))
        for job in jobs:
            (d / (tag + "-" + job.split()[1] + ".f32")).unlink()
        count += 1
    assert maximum <= 0.01 and linear < 0.0002, (maximum, linear)
    return {"keyframes": count, "basis_peak": maximum, "superposition_peak": linear}


def fire_cases(folder):
    """Use the same rendered owner path as the probe, not final-image colour detection."""
    from prepare import M, fireballs

    ball = {"key": "ball", "kind": "FireBall", "ice": False, "pos": [100, 90]}
    circle = (X - 100) ** 2 + (Y - 90) ** 2 <= 9**2
    empty = np.zeros((H, W), bool)
    raw = np.zeros(rt.FRAME, dtype="u1")
    profile = dict(M["fireball"], extent=6.75, power=74.0)

    def sample(colour, actor=empty, solid=empty, ice=False, material=profile):
        raw[circle] = [*colour, 255]
        raw.tofile(folder / "ball.raw")
        art = raw.copy()
        art[12, 21] = [*colour, 255]
        art[actor | solid] = [22, 33, 44, 255]
        e, taps = fireballs(folder, [dict(ball, ice=ice)], art, actor, solid, (0, 0), material)
        assert not np.any(e[~circle | actor | solid])
        return e, np.asarray(taps)

    red, orange = (255, 53, 15), (255, 168, 8)
    e, taps = sample(red)
    other, same = sample(orange)
    assert np.array_equal(taps, same) and not np.array_equal(e, other)
    assert len(taps) == 13 and np.isclose(taps[:, 4].sum(), profile["power"] * profile["radiance"][0])
    only_visible, unlit = sample(red, material=dict(profile, power=0))
    assert np.array_equal(only_visible, e) and not unlit.size
    # Covering a flame sprite with the player changes its visible E, not the
    # flux budget. An actual wall, on the other hand, clips the emitting disc.
    masked, behind_actor = sample(orange, actor=circle)
    assert not masked.any() and np.array_equal(behind_actor, same)
    _, clipped = sample(red, solid=X >= 100)
    assert 0 < clipped[:, 4].sum() < taps[:, 4].sum() and (clipped[:, 0] < 100).all()
    for hidden, dark in [sample(red, solid=circle), sample(red, ice=True)]:
        assert not hidden.any() and not dark.size
    return {"taps": len(taps), "flux": float(taps[:, 4].sum()), "clipped": float(clipped[:, 4].sum())}


def player_cases(d, exe, shaders):
    """Distinguish XY propagation, lost injection, angular cover and front lighting."""
    from prepare import M, ports, set_player_shadow

    body = (X >= 104) & (X < 112) & (abs(Y - 90) <= 8)
    scene = np.zeros((7, *rt.FRAME), dtype="u1")
    scene[0] = [120, 108, 96, 255]
    scene[1] = [128, 128, 128, 190]
    scene[2] = [0, 32, 255, 0]
    scene[2, body] = [0, 2, 0, 0]
    scene[3, ..., :3] = [94, 82, 68]
    scene[4, ~body, 1] = 3
    scene[4, ~body, 3] = 8
    # Two air texels in a single port. Its representative is the first (uncovered)
    # one. The second lies under the actor, so the integrated power must drop.
    gate = (Y == 90) & ((X == 103) | (X == 104))
    scene[4, gate, 0] = 255
    scene[5:], count = ports(gate, (1, 0))
    assert count == 1
    scene[4, 90, 99] = 0
    taps = {
        "lamp": [88, 90, 84, 5, 42, 9, 2, 0, 0, 0, 0, 0],
        "rear": [80, 90, 8, 0, 60, 40, 20, 0, 0, 0, 0, 1],
        "port": [105, 90, 8, 0, 60, 40, 20, 0, 0, 0, 0, 2],
    }
    jobs = []
    for mode in ("rays", "off", "aperture", "contact", "front"):
        set_player_shadow(scene, mode)
        scene.tofile(d / (mode + ".scene"))
        for name, tap in taps.items():
            np.asarray(tap, dtype="<f4").tofile(d / f"{mode}-{name}.taps")
            jobs.append(f"{mode} {name} 1")
    # A wall between the player and the receiver prevents a projected player
    # shadow appearing on the wrong side. The rear plane itself remains lit.
    set_player_shadow(scene, "front")
    scene[2, :, 116] = [21, 17, 0, 42]
    scene[4, :, 116] = 0
    scene.tofile(d / "divider.scene")
    np.asarray(taps["rear"], dtype="<f4").tofile(d / "divider-rear.taps")
    jobs.append("divider rear 1")
    rt.run(d, jobs, False, exe, shaders)

    def at(mode, source, x, y=90, plane=0, channel=0):
        return float(rt.raw(d, mode, source)[plane, y, x, channel])

    unblocked = at("off", "lamp", 124)
    blocked = at("rays", "lamp", 124)
    assert unblocked > 0 and 0 < blocked < .01 * unblocked
    assert at("off", "lamp", 98) == at("contact", "lamp", 98)
    assert at("off", "port", 99) == at("rays", "port", 99)
    assert 0 < at("aperture", "port", 99) < at("rays", "port", 99)
    assert at("aperture", "lamp", 112, plane=2, channel=3) == 0
    cover = at("contact", "lamp", 112, plane=2, channel=3)
    assert 0 < cover < 1 and cover > at("contact", "lamp", 124, plane=2, channel=3)
    assert at("contact", "rear", 124) == at("off", "rear", 124)
    share = round(255 * M["frontShare"]) / 255
    assert np.isclose(at("front", "rear", 124), (1 - share) * at("off", "rear", 124))
    assert at("front", "rear", 98) == at("off", "rear", 98)
    assert at("divider", "rear", 124) == at("off", "rear", 124)
    assert at("divider", "rear", 124, plane=2, channel=3) == 0
    return {"eight_pixel_T": blocked / unblocked, "contact_cover": cover}


def wall_cases(d, exe, shaders):
    from prepare import ports

    jobs = []

    def case(name, width=1, depth=2.0, vertical=False, reverse=False, closed=False, zero_rho=False):
        scene = np.zeros((7, *rt.FRAME), dtype="u1")
        scene[0] = [152, 136, 128, 255]
        scene[1] = [128, 128, 128, 165]
        scene[2] = [18, 32, 255, 60]
        scene[3] = [0, 0, 0, 0] if zero_rho else [125, 88, 43, 0]
        axis = Y if vertical else X
        wall = (axis >= 102) & (axis < 102 + width)
        scene[2, wall] = [21, 17, 0, round(depth * 20)]
        lit = axis >= 102 + width if reverse else axis < 102
        opening = lit & (axis >= 68) & (axis < 139)
        if closed:
            opening[:] = False
        scene[4, opening, 0] = 255
        scene[4, lit, 1] = 3
        scene[4, lit, 3] = 8
        grid, count = ports(opening, [2, 7])
        scene[5:] = grid
        check_ports(scene, count)
        xy = (126, 90) if reverse else (87, 90)
        if vertical:
            xy = xy[::-1]
        environment = np.array([[*xy, 8, 0, 8, 4, 2, 0, 0, 0, 0, j] for j in [1, 2]], dtype="<f4")
        scene.tofile(d / (name + ".scene"))
        environment.tofile(d / (name + "-walls.taps"))
        jobs.append(f"{name} walls 2")

    case("right")
    case("left", reverse=True)
    case("top", vertical=True, reverse=True)
    case("bottom", vertical=True)
    case("thick", width=16)
    case("deep", width=16, depth=9)
    case("closed", closed=True)
    case("absorb", zero_rho=True)
    rt.run(d, jobs, False, exe, shaders)

    def field(name):
        return rt.raw(d, name, "walls")

    dark = []
    for name in ["left", "right", "top", "bottom", "thick", "deep"]:
        v = field(name)
        if name in ("top", "bottom"):
            v = v.swapaxes(1, 2)
        width = 16 if name in ("thick", "deep") else 1
        blocked = v[:3, :, :102] if name in ("top", "left") else v[:3, :, 102 + width :]
        dark.append(float(np.abs(blocked).max()))
        assert v[0, ..., :3].max() > 0 and v[2, ..., :3].max() > 0 and v[9, ..., :3].max() > 0
    assert max(dark) == 0.0, dark
    deep = field("deep")
    thick = field("thick")
    assert np.array_equal(deep[3:7], thick[3:7])
    assert deep[0, 90, 108, 0] > thick[0, 90, 108, 0]
    closed = field("closed")
    assert closed[0, :, :102].max() > 0 and closed[0, :, 102:].max() == 0 and closed[7].max() == 0
    absorb = field("absorb")
    assert absorb[2].max() == 0 and absorb[10].max() > 0
    assert np.array_equal(absorb[0], field("right")[0])
    # Two disconnected openings share the same 8x8 bin. They must never merge.
    gate = np.zeros((H, W), bool)
    gate[10:16, 9:15] = True
    gate[10:16, 12] = False
    assert ports(gate, (0, 0))[1] == 2
    return {
        "wall_orientations": 4,
        "max_behind_wall": max(dark),
        "closed_injection": 0,
        "dark_absorber_bounce": 0,
        "split_aperture": True,
        "independent_skin": True,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=rt.ROOT)
    p.add_argument("--sources", type=Path)
    p.add_argument("--exe", type=Path, default=rt.EXECUTABLE)
    p.add_argument("--shaders", type=Path, default=rt.BUILD)
    p.add_argument("--vulkan", action="store_true")
    p.add_argument("--report", type=Path)
    a = p.parse_args()
    if not __debug__:
        p.error("Verification needs assertions; run without -O")
    root = a.root.resolve()
    db = rt.load_catalog(root)
    frames = [f for s in db["scenes"] for f in s["frames"]]
    report = source_checks(root, db, frames, a.sources)
    report.update(motion=motion(root, db), measurements=metrics(root))
    with tempfile.TemporaryDirectory(prefix="Core8A-check-") as folder:
        scratch = Path(folder)
        tasks = build_checks(root, frames)
        (scratch / "checks.json").write_text(json.dumps(tasks), encoding="utf8")
        browser = subprocess.check_output(["node", rt.HERE / "view_check.cjs", root, scratch], text=True)
        report["display"] = json.loads(browser)
        if a.vulkan:
            import verify_depth

            native = (a.exe.resolve(), a.shaders.resolve())
            report["fireball"] = fire_cases(scratch)
            report["player"] = player_cases(scratch, *native)
            report["depth25"] = verify_depth.run(scratch, *native)
            report["walls"] = wall_cases(scratch, *native)
            report["replay"] = rebake(root, scratch, frames, *native)
        report["comparison"] = compare_images(
            root, scratch, tasks, (a.exe.resolve(), a.shaders.resolve()) if a.vulkan else None
        )
    text = json.dumps(report, indent=2)
    if a.report:
        a.report.write_text(text + "\n", encoding="utf8")
    print(text)


if __name__ == "__main__":
    main()
