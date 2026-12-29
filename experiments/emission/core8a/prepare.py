"""Build 8A geometry and emitters from separate, raw game render passes."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import depth25
from scipy.ndimage import (
    binary_fill_holes,
    distance_transform_edt,
    gaussian_filter,
    label,
    sobel,
)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import lighting
import surfaces

REPO = HERE.parents[2]
OUT = REPO / "out/core8a"
BUILD = REPO / "build/core8a"
M = json.loads((HERE / "materials.json").read_text(encoding="utf8"))
H, W = 180, 320
Y, X = np.indices((H, W))
LABELS = {
    "furnace": "熔岩断层",
    "frozen": "断层 · 冷态",
    "east": "双弹块",
    "eastice": "双弹块 · 冷态",
    "shaft": "火墙竖井",
    "bridge": "熔岩桥",
    "vault": "弹块井",
    "run": "长廊 · 移镜",
    "cycle-hot": "弹块周期",
    "cycle-cold": "冰块周期",
}
# Keep all distinct states. Avoid duplicate post-respawn or stationary views.
TAKES = {
    "furnace": [0, 1, 2],
    "frozen": [0, 1],
    "cycle-hot": list(range(10)),
    "cycle-cold": list(range(8)),
    "east": [0],
    "eastice": [0],
    "bridge": [0, 1],
    "shaft": [0],
    "vault": [0],
    "run": list(range(6)),
}
BASIS = ("environment", "block", "local")
# High two control bits apply only to actor texels. Zero preserves every v1 cache.
PLAYER_SHADOWS = {"rays": 0, "off": 1, "aperture": 2, "contact": 3, "front": 3,
                  "depth": 3, "depth-off": 1}


def read(d, name):
    return json.loads((d / (name + ".json")).read_text(encoding="utf-8-sig"))


def image(d, name):
    return np.fromfile(d / (name + ".raw"), "u1").reshape(H, W, 4)


def palette(rgba, colors):
    # Never look for these colours on the combined output; XYZ is a material key
    # only in the named, isolated layer.
    result = np.zeros(rgba.shape[:2], dtype="f4")
    rgb = rgba[..., :3].astype("u4")
    code = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
    for k, v in colors.items():
        result[code == int(k, 16)] = v
    return result * (rgba[..., 3] / 255.0)


def tinted(rgba, amount):
    c = lighting.linear(rgba[..., :3])
    return c * (amount / np.maximum(0.001, c.max(axis=2)))[..., None]


def material(rgba, rough, wrap=False):
    """Finite-difference relief in the owner's own coordinate system."""
    coverage = rgba[..., 3] > 127
    v = rgba[..., :3].astype("f4") @ np.array([0.21, 0.72, 0.07], dtype="f4") / 255
    edge = "wrap" if wrap else "nearest"
    local = gaussian_filter(v, 1.6, mode=edge)
    distance = (
        distance_transform_edt(np.pad(coverage, 8, mode="wrap"))[8:-8, 8:-8]
        if wrap
        else distance_transform_edt(coverage)
    )
    if coverage.all():
        distance.fill(8)
    h = coverage * np.clip(
        0.25 + 0.42 * np.clip(distance / 3, 0, 1) + np.clip(v - local, -0.14, 0.14) * 1.2, 0, 1
    )
    z = gaussian_filter(h, 0.5, mode=edge) * 3.1
    x = -sobel(z, axis=1, mode=edge) / 8
    y = -sobel(z, axis=0, mode=edge) / 8
    k = 127 / np.sqrt(x * x + y * y + 1)
    return np.rint(
        np.stack([128 + k * x, 128 + k * y, h * 255, np.full_like(h, rough * 255)], axis=-1)
    ).astype("u1")


def wrap_shift(array, delta):
    dx, dy = map(int, delta)
    return np.roll(array, (dy, dx), (0, 1))


def layers(folder, core, reference, origin):
    """Reconstruct the actual draw order, then resolve visible and room-anchored phases.
    Closer parallax coverage, not the player's alpha, hides an emitter on another plane.
    """
    rendered = np.zeros((H, W, 4), "u1")
    ordered = {}
    for item in core["backdrops"]:
        assert item["width"] == W and item["height"] == H and item["LoopX"] and item["LoopY"]
        rgba = image(folder, item["key"])
        if np.any((rgba[..., 3] != 0) & (rgba[..., 3] != 255)):
            raise ValueError("This three-layer study requires binary parallax coverage")
        opaque = rgba[..., 3] == 255
        rendered[opaque] = rgba[opaque]
        ordered[item["texture"].lower()] = (item, rgba)
    assert np.array_equal(rendered, reference), "Parallax readbacks did not reconstruct the real background"
    # Reference phase fixed to the room, not the current viewport. It is used
    # only for world lighting. Visible self-emission stays on the drawn texels.
    bx, by, _, bh = core["bounds"]
    anchor = np.array([bx, by + bh - H])
    # During a mode change choose the actually drawn set. The session event
    # and the visibility refresh of stylegrounds need not be on the same tick.
    cold = all(f"bgs/09/bg{i}_c" in ordered for i in range(3))
    actual = []
    locked = []
    offsets = []
    for i in range(3):
        key = "bgs/09/bg" + str(i) + ("_c" if cold else "")
        item, rgba = ordered[key]
        shift = np.asarray(item["shift"], int)
        uv = wrap_shift(rgba, -shift)
        fixed = np.floor(
            np.asarray(item["pos"], "f4")
            - np.floor(anchor.astype("f4") + np.asarray(item["offset"], "f4"))
            * np.asarray(item["scroll"], "f4")
        ).astype(int)
        world = wrap_shift(uv, anchor - origin + fixed)
        actual.append(rgba)
        locked.append(world)
        offsets.append(
            {
                "key": key,
                "shift": shift.tolist(),
                "fixed": fixed.tolist(),
                "uvHash": hashlib.sha256(uv).hexdigest(),
            }
        )
    return np.stack(actual), np.stack(locked), offsets


def sheet_sources(stack, visual, origin, cold):
    """Coalesce only inside a layer, keeping total radiant measure and the weighted centre."""
    occupied = np.zeros((H, W), bool)
    coefficients = np.zeros((H, W), dtype="f4")
    index = np.zeros((H, W), dtype="u1")
    taps = []
    env = M["environment"]
    rgb = np.array(env["cold" if cold else "hot"]) * env["power"]
    for i in reversed(range(3)):
        rgba = stack[i]
        profile = M["planes"][i]
        active = (rgba[..., 3] == 255) & ~occupied
        index[active] = i + 1
        occupied |= active
        amount = palette(rgba, profile["cold" if cold else "hot"]) * active
        coefficients += amount
        y, x = np.nonzero(amount)
        if not len(y):
            continue
        # Periodic layers use exact UV phase. Primary projection is world-locked.
        dx, dy = (0, 0) if visual else origin
        cells = ((y + dy) // 2) * 4096 + (x + dx) // 2
        _, bins = np.unique(cells, return_inverse=True)
        w = amount[y, x]
        power = np.bincount(bins, weights=w)
        xx = np.bincount(bins, weights=w * x) / power
        yy = np.bincount(bins, weights=w * y) / power
        for u, v, magnitude in zip(xx, yy, power):
            taps.append([u, v, profile["height"], 0, *(rgb * magnitude), 0, 0, 0, 0, 1 if visual else 2])
    assert occupied.all()
    return index, coefficients, taps


def box_profile(block):
    if not block["shown"] or block["ice"]:
        return 0.0
    if block["state"] in ("WindingUp", "Bouncing", "BounceEnd"):
        return 1.0 + 0.6 * min(1.0, max(0.0, block["progress"]))
    return 1.0 + 0.55 * block["flash"]


def ports(gate, origin):
    """8x8 world bins, split into 4-connected apertures. A thin wall may
    split one bin into multiple sources. Geometry, not brightness, picks the
    representative texel so the transport stays linear in source power."""
    table = np.zeros((2, H * W), dtype="<u4")
    count = offset = 0
    for top in range(-(int(origin[1]) % 8), H, 8):
        for left in range(-(int(origin[0]) % 8), W, 8):
            rows = slice(max(top, 0), top + 8)
            cols = slice(max(left, 0), left + 8)
            opening = gate[rows, cols]
            if not opening.any():
                continue
            parts, n = label(opening)
            for j in range(1, n + 1):
                py, px = np.nonzero(parts == j)
                ids = (py + rows.start) * W + px + cols.start
                chosen = np.argmin((px - px.mean()) ** 2 + (py - py.mean()) ** 2)
                if count >= H * W // 4:
                    raise ValueError("Too many aperture components")
                table[0, count * 2 + 1] = offset | (len(ids) << 16)
                table[0, count * 2 + 2] = ids[chosen]
                table[1, offset : offset + len(ids)] = ids
                count += 1
                offset += len(ids)
    table[0, 0] = count
    assert offset == int(gate.sum())
    return table.view("u1").reshape(2, H, W, 4), count


def side_samples(body, heat, solid, owner, gain):
    """Emit outward from the first exposed texel of each projected side.
    The time-varying centre sprite never changes the power budget of the rim.
    """
    if gain <= 0 or not np.any(body):
        return []
    p = M["block"]
    taps = []
    profile = gaussian_filter(heat, 1.7)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        arr = body if dx else body.T
        rows = np.where(arr.any(axis=1))[0]
        cols = arr[rows].argmax(1) if dx + dy < 0 else arr.shape[1] - 1 - arr[rows, ::-1].argmax(1)
        x, y = (cols, rows) if dx else (rows, cols)
        weights = 0.53 + 2.5 * profile[y, x]
        # Normalize before removing blocked / off-screen samples: no power spikes
        # from concentrating a hidden rim's energy in the remaining openings.
        weights *= gain * p["powerPerPixel"] / weights.mean()
        for i, j, energy in zip(x + dx, y + dy, weights):
            if 0 <= i < W and 0 <= j < H and not solid[j, i]:
                taps.append(
                    [i, j, p["reach"], p["radius"], *(np.array(p["radiance"]) * energy), 0, dx, dy, owner, 0]
                )
    return taps


def disc_sites():
    """Thirteen equal-area sectors: a centre disc and rings of four and eight."""
    points = [(0., 0.)]
    for n, inner, outer, phase in [(4, 1, 5, 0), (8, 5, 13, .5)]:
        radius = np.sqrt((inner + outer) / 26.)
        for j in range(n):
            angle = (j + phase) * (2 * np.pi / n)
            points.append((radius * np.cos(angle), radius * np.sin(angle)))
    return np.asarray(points, dtype="f4")


FIRE_DISC = disc_sites()


def fire_taps(center, exposed, profile):
    """Clip a fixed-power disc to its own layer, *before* adding any light.

    A site's four bilinear neighbours estimate its visible fraction. Keep the
    centroid on a lit texel, never condition the total on a bright animation cel
    or renormalize a sliver of visible fire to the power of an entire ball.
    """
    if profile["power"] <= 0:
        return []
    sites = center + profile["extent"] * FIRE_DISC
    base = np.floor(sites).astype(int)
    frac = sites - base
    x, y = (base[:, None, :] + np.array([[0, 0], [1, 0], [0, 1], [1, 1]])).transpose(2, 0, 1)
    u, v = frac.T
    weights = np.column_stack(((1 - u) * (1 - v), u * (1 - v), (1 - u) * v, u * v))
    valid = (x >= 0) & (x < W) & (y >= 0) & (y < H)
    valid &= exposed[np.clip(y, 0, H - 1), np.clip(x, 0, W - 1)]
    weights *= valid
    power = np.array(profile["radiance"]) * (profile["power"] / len(sites))
    taps = []
    for i, fraction in enumerate(weights.sum(axis=1)):
        if fraction < 1e-6:
            continue
        px = x[i] @ weights[i] / fraction
        py = y[i] @ weights[i] / fraction
        # A centroid between diagonally visible pixels can land in a solid.
        if not exposed[round(py), round(px)]:
            k = np.argmax(weights[i])
            px, py = x[i, k], y[i, k]
        taps.append([px, py, profile["reach"], profile["radius"], *(power * fraction), 0, 0, 0, 0, 0])
    return taps


def fireballs(folder, effects, art, actor, solid, origin, profile):
    """One owner mask per FireBall, independent visible E and outgoing flux."""
    visible = np.zeros((H, W, 3), dtype="f4")
    taps = []
    for obj in effects:
        if obj["kind"] != "FireBall" or obj["ice"]:
            continue
        raw = image(folder, obj["key"])
        own = raw[..., 3] > 127
        match = own & (raw == art).all(2) & ~actor
        exposed = (match | (own & actor)) & ~solid
        if not (match | exposed).any():
            continue
        # Surface colour comes only from the individually rendered fireball.
        # Identical overlapping flame pixels represent one visible surface.
        pixels = raw[match, None]
        energy = tinted(pixels, palette(pixels, profile["surface"]))[:, 0]
        visible[match] = np.maximum(visible[match], energy)
        # The player attenuates rays, not the emitter's intrinsic watts.
        center = np.subtract(obj["pos"], origin)
        taps.extend(fire_taps(center, exposed, profile))
    return visible, taps


def set_player_shadow(scene, mode):
    """Change visibility, never actor artwork, geometry, taps or their flux."""
    flags = scene[2, ..., 1]
    actor = flags & 2 != 0
    flags[actor] = (flags[actor] & 63) | (PLAYER_SHADOWS[mode] << 6)
    # Optional artistic light placement. Plane 3 alpha is otherwise unused.
    # Never change the original RGB reflectance, or add any unshadowed power.
    share = M["frontShare"] if mode == "front" else 0
    if not 0 <= share <= 1:
        raise ValueError("frontShare must be in [0, 1]")
    scene[3, ..., 3] = (scene[4, ..., 1] > 0) * round(255 * share)


def build_frame(folder, tag, tex, *, player_shadow="rays"):
    meta = read(folder, "scene")
    core = read(folder, "core")
    origin = np.add(meta["origin"], meta["offset"])
    source = surfaces.typed(folder, meta)
    planes, _ = surfaces.pack(source, meta)
    surfaces.apply_fields(planes, origin, tex)
    art, gi, back, response, control = planes
    alpha = art[..., 3]
    actor = control[..., 1] & 2 != 0
    xx, yy = meta["offset"]
    geo = source["layers"][yy : yy + H, xx : xx + W]
    gate = (geo[..., :2] < 128).all(2)
    far, locked, phase = layers(folder, core, back, origin)
    cold = phase[0]["key"].endswith("_c")
    z, weights, seen = sheet_sources(far, True, origin, cold)
    _, _, anchored = sheet_sources(locked, False, origin, cold)

    rgb = art.copy()
    rho = np.zeros((H, W, 4), dtype="u1")
    transport = np.zeros_like(rho)
    rho[control[..., 1] & 16 != 0, :3] = surfaces.u8(np.array(M["basalt"]["rho"]))
    rho[control[..., 1] & 32 != 0, :3] = surfaces.u8(np.array(M["wall"]["rho"]))
    rear = (alpha == 0) & gate & ~actor
    # 0=game plane, 1..3=visible parallax material. This flag does not make a parallax
    # surface a solid; XY visibility and the Z aperture are separate properties.
    transport[rear, 1] = z[rear]
    rgb[rear] = back[rear]
    control[rear] = [0, 32, 255, 0]
    for i, profile in enumerate(M["planes"]):
        use = rear & (z == i + 1)
        if type(profile["height"]) is not int or not 1 <= profile["height"] <= 255:
            raise ValueError("Layer depth must be a positive byte in world pixels")
        transport[use, 3] = profile["height"]
        response[use] = material(far[i], profile["rough"], True)[use]
        rho[use, :3] = surfaces.u8(np.asarray(profile["coldRho" if cold else "rho"]))
    emission = np.zeros((3, H, W, 3), dtype="f4")
    emission[0] = tinted(back, np.minimum(4.2, weights * (1.75 if cold else 2.08)) * rear)
    actors = read(folder, "lights")
    # Build dynamic opacity before tracing the other lights.
    solids = []
    blocks = []
    identity = np.zeros((H, W), dtype="u1")
    for i, b in enumerate(sorted(core["blocks"], key=lambda item: item["anchor"]), 1):
        bx, by = np.subtract(b["pos"], origin)
        key = b["key"]
        gain = box_profile(b)
        record = {
            **b,
            "owner": i,
            "screen": [round(float(bx)), round(float(by))],
            "gain": gain,
            "pixels": 0,
            "flux": 0.0,
            "samples": 0,
        }
        blocks.append(record)
        if not b["shown"]:
            continue
        shell = image(folder, key + "-shell")
        center = image(folder, key + "-core")
        raw = image(folder, key)
        geom = binary_fill_holes((shell[..., 3] > 127) | (center[..., 3] > 127))
        if not geom.any():
            continue
        gate[geom] = False
        transport[geom, 1] = 0
        transport[geom, 3] = 0
        transport[geom, 2] = i
        # Never overwrite a foreground sprite or the player's original pixels.
        match = geom & np.all(raw == art, axis=2) & ~actor
        control[geom, 1] = (control[geom, 1] & 2) | 1
        control[geom, 2] = 0
        control[match] = [27 if not b["ice"] else 28, 17, 0, 42]
        record["pixels"] = int(match.sum())
        identity[match] = i
        mat = M["block"]
        rho[geom, :3] = surfaces.u8(np.asarray(mat["coldRho" if b["ice"] else "rho"]))
        surface = material(shell, 0.28 if b["ice"] else 0.54)
        response[match] = surface[match]
        if b["ice"]:
            emission[1] += tinted(center, palette(center, mat["cold"]) * match)
            continue
        heat = palette(shell, mat["shell"])
        core_mask = center[..., 3] > 127
        E = tinted(shell, heat * ~core_mask) + tinted(center, palette(center, mat["core"]))
        emission[1] += E * match[..., None] * gain
        solids.append((record, geom, heat, i, gain))
    solid = (control[..., 1] & 1) > 0
    rim = []
    for record, geom, heat, i, gain in solids:
        samples = side_samples(geom, heat, solid, i, gain)
        record["samples"] = len(samples)
        record["flux"] = float(sum(t[4] for t in samples))
        rim.extend(samples)

    # Capture raw, owner-matched emitters. Exclude the old, display-only HotCracks.
    local = lighting.Field(planes, origin).collect(actors, folder, meta, surfaces.IDS["Fg"], backdrop=False)
    if local.unknown:
        raise ValueError(f"Missing emitter policy: {local.unknown}")
    emission[2] = local.visible
    other = [s for samples in local.samples.values() for s in samples]
    # Reserve face.z for an emitting block's own ID. An unrelated light with
    # a coincident frame-local index must still illuminate the block.
    for sample in other:
        sample[10] = 0
    for owner in actors:
        if owner["mask"] and owner["kind"] in ("FireBarrier", "RisingLava", "SandwichLava"):
            gate[local.visible_mask(owner, folder)] = False
    fire, fire_samples = fireballs(folder, core["effects"], art, actor, solid, origin, M["fireball"])
    emission[2] += fire
    other.extend(fire_samples)
    if core["fragments"] and any(not p["ice"] for p in core["fragments"]):
        shards = image(folder, "fragments")
        active = (shards[..., 3] > 0) & (shards == art).all(2) & ~actor
        red, green, blue, _ = shards.astype("f4").transpose(2, 0, 1)
        hot = active & (red > green * 2) & (red > blue * 2) & (red > 20)
        emission[1] += tinted(shards, hot * red / 255)
        for piece in core["fragments"]:
            if piece["ice"] or piece["alpha"] < 1:
                continue
            x, y = np.subtract(piece["pos"], origin)
            if 0 <= round(x) < W and 0 <= round(y) < H and not solid[round(y), round(x)]:
                a = piece["alpha"] / 255
                power = (1.7 if piece["kind"] == "BreakDebris" else 1.0) * a * a
                rim.append([x, y, 21, 2, power, 0.16 * power, 0.017 * power, 0, 0, 0, 0, 0])
    transport[..., 0] = gate * 255
    # Backdrop transport uses the same three phases under sheets as the visible basis.
    # Author the strength separately from visible emission and from optical bloom.
    samples = {"environment": seen + anchored, "block": rim, "local": other}
    grid, port_count = ports(gate, origin)
    data = {
        "scene": np.stack([rgb, response, control, rho, transport, *grid]),
        "art": art,
        "back": back,
        "gi": gi,
        "layers": far,
        "emission": emission.astype("<f2"),
        "identity": identity,
    }
    for k, v in samples.items():
        data[k] = np.asarray(v, dtype="<f4").reshape(-1, 12)
    set_player_shadow(data["scene"], player_shadow)
    if player_shadow in ("depth", "depth-off"):
        depth25.add_depth(data, M["depth25"], local.samples, len(fire_samples))
    assert not np.any(emission[:, actor]) and not np.any(gate & solid)
    assert not np.any(actor & ((control[..., 1] & 48) != 0))
    assert not np.any((transport[..., 2] != 0) & ~solid)
    assert np.array_equal(art, source["albedo"])
    profile = {
        "tag": tag,
        "room": meta["room"],
        "mode": core["mode"],
        "playerShadow": player_shadow,
        "origin": origin.tolist(),
        "phase": phase,
        "pose": core["pose"],
        "time": core["time"],
        "blocks": blocks,
        "fireballs": {
            "hot": sum(o["kind"] == "FireBall" and not o["ice"] for o in core["effects"]),
            "pixels": int(np.any(fire > 0, axis=2).sum()),
            "samples": len(fire_samples),
            "redFlux": float(sum(t[4] for t in fire_samples)),
        },
        "fragments": len(core["fragments"]),
        "counts": {k: len(v) for k, v in samples.items()},
        "ports": port_count,
        "open": int(gate.sum()),
        "rear": int(rear.sum()),
        "lampPixels": int(np.count_nonzero(weights * rear)),
        "active": [k for k in BASIS if len(samples[k])],
    }
    return profile, data


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sources", type=Path, default=BUILD / "study")
    cli.add_argument("--root", type=Path, default=OUT)
    cli.add_argument("--player-shadow", choices=PLAYER_SHADOWS, default="rays")
    args = cli.parse_args()
    inputs = args.root / "inputs"
    inputs.mkdir(exist_ok=True, parents=True)
    catalog = {"format": "Core8A-1", "scenes": [], "materials": M}
    textures = {p["id"]: surfaces.field(p) for p in surfaces.PROFILES}
    for name, takes in TAKES.items():
        frames = []
        seen = set()
        for number in takes:
            tag = f"{name}-{number}"
            folder = args.sources / name / f"{number:02d}"
            if name.startswith("cycle-"):
                pose = read(folder, "core")["pose"]
                if pose in seen:
                    continue
                seen.add(pose)
            profile, arrays = build_frame(folder, tag, textures, player_shadow=args.player_shadow)
            frames.append(profile)
            np.savez_compressed(inputs / (tag + ".npz"), **arrays)
        catalog["scenes"].append({"key": name, "label": LABELS[name], "frames": frames})
        print(name, len(frames), frames[0]["room"], frames[0]["counts"], frames[0]["lampPixels"])
    (inputs / "index.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
