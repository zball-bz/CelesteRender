"""Tile-domain data, not a replacement for the game's sprites or colour texture."""

import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter, sobel

PROFILES = json.loads(Path(__file__).with_name("surfaces.json").read_text(encoding="utf8"))
TYPES = {p["key"]: p for p in PROFILES}
IDS = {k: p["id"] for k, p in TYPES.items()}
if list(IDS.values()) != list(range(1, len(PROFILES) + 1)):
    raise ValueError("Material IDs must follow the packed lookup table")


def typed(p, meta):
    dx, dy = meta["domain"]
    sx, sy = meta["screen"]
    arr = {}
    for name in [
        "albedo",
        "background",
        "composite",
        "bloom",
        "layers",
        "fg",
        "bg",
        "waterSurface",
        "fg-tiles",
        "bg-tiles",
    ]:
        dt = "u1"
        shape = (dy, dx, 4)
        if name in ("albedo", "background", "composite", "bloom"):
            shape = (sy, sx, 4)
        if name == "waterSurface":
            dt = "<f4"
            shape = (4, sx)
        if name.endswith("-tiles"):
            dt = "<i4"
            shape = (dy // 8, dx // 8, 5)
        f = p / (name + ".raw")
        data = np.fromfile(f, dtype=dt).reshape(shape)
        assert data.tobytes() == f.read_bytes() and np.isfinite(data).all(), name
        arr[name] = data
    return arr


def u8(f):
    return np.uint8(np.clip(np.rint(255 * f), 0, 255))


def material_maps(tex, tiles, prefix):
    # Calculate from the full isolated world tile grid, not the final lit frame.
    # A bevel is independent of camera crop. The very small-scale detail is
    # only a local relief prior, not a new color texture.
    vis = tex[..., 3] >= 128
    ids = np.repeat(np.repeat(tiles[..., 0], 8, axis=0), 8, axis=1)
    idx = np.zeros(vis.shape, dtype="u1")
    params = np.zeros(vis.shape + (5,), dtype="f4")
    for code in np.unique(ids[vis]):
        key = prefix + chr(int(code))
        if key not in TYPES:
            raise ValueError("Missing material " + key)
        mat = TYPES[key]
        sel = vis & (ids == code)
        idx[sel] = IDS[key]
        params[sel] = [mat[x] for x in ("rough", "trans", "relief", "micro", "depth")]
    rough, tau, r, micro, skin = np.moveaxis(params, 2, 0)
    lum = (tex[..., :3].astype("f4") @ np.array([0.2126, 0.7152, 0.0722], dtype="f4")) / 255
    # Keep relief stable in dark areas. Do not derive anything from lighting.
    gray = np.log1p(lum * 8) / np.log(9.0)

    def mean(field, mask, scale):
        return gaussian_filter(field * mask, scale, mode="nearest") / np.maximum(
            0.0001, gaussian_filter(mask, scale, mode="nearest")
        )

    detail = np.zeros_like(gray)
    for m in np.unique(idx[vis]):
        mask = (idx == m).astype("f4")
        value = mean(gray, mask, 1.4)
        detail += mask * np.clip((gray - value) * 2.7, -1, 1)
    d = distance_transform_edt(vis)
    z = np.clip((d - 0.45) / 3.4, 0, 1)
    bevel = z * z * (3 - 2 * z)
    height = np.clip((0.14 + 0.64 * bevel) * r + micro * detail, 0, 1) * vis
    # Encode slopes as a front-facing unit vector. y increases downwards.
    field = gaussian_filter(height, 0.44) * 3.8
    nx = -sobel(field, axis=1, mode="nearest") / 8
    ny = -sobel(field, axis=0, mode="nearest") / 8
    denom = np.sqrt(nx * nx + ny * ny + 1)
    surface = np.stack(
        (
            np.rint(128 + 127 * nx / denom).astype("u1"),
            np.rint(128 + 127 * ny / denom).astype("u1"),
            u8(height),
            u8(np.clip(rough - detail * 0.085, 0.12, 1)),
        ),
        axis=-1,
    )
    return idx, surface, u8(tau), np.uint8(np.rint(skin * 20))


def pack(a, meta):
    x0, y0 = meta["offset"]
    w, h = meta["screen"]
    crop = np.s_[y0 : y0 + h, x0 : x0 + w]
    geom = a["layers"][crop]
    solid = geom[..., 0] > 127
    actor = geom[..., 3] > 127
    water = np.zeros((h, w), bool)
    yy, xx = np.indices((h, w))
    for i, (l, t, r, b) in enumerate(meta["water"]):
        water |= (xx >= l) & (xx < r) & (yy >= t) & (yy < b) & (yy >= a["waterSurface"][i][None, :])
    ctrl = np.zeros((h, w, 4), dtype="u1")
    surf = np.zeros_like(ctrl)
    surf[:] = [128, 128, 0, 255]
    ctrl[..., 1] = solid.astype("u1") + 2 * actor + 4 * water + 8 * ((geom[..., 2] > 127) & ~water & ~actor)
    valid = np.zeros((h, w), bool)
    members = Counter()
    for layer in ["fg", "bg"]:
        tile = a[layer][crop]
        idx, srf, through, depth = [
            m[crop] for m in material_maps(a[layer], a[layer + "-tiles"], layer[0].upper())
        ]
        region = (solid if layer == "fg" else (~solid & (geom[..., 1] > 127))) & (tile[..., 3] >= 128)
        # Byte-exact albedo match protects actors, decals, particles, pickups,
        # hazards, moving blocks and semitransparent overlays from retexturing.
        match = region & (tile == a["albedo"]).all(axis=-1) & ~actor & (tile[..., 3] == 255)
        assert not np.any(valid & match)
        if layer == "fg":
            ctrl[region, 0] = idx[region]
            ctrl[region, 2] = through[region]
        ctrl[match, 0] = idx[match]
        ctrl[match, 1] |= 16 if layer == "fg" else 32
        ctrl[match, 3] = depth[match]
        surf[match] = srf[match]
        valid |= match
        members.update(idx[match].tolist())
    assert not (actor & valid).any()
    return np.stack([a["albedo"], a["composite"], a["background"], surf, ctrl]), members


def field(profile):
    """Periodic, world-locked HRT8. No incident light, occlusion or specular baked into height."""
    y, x = np.mgrid[:32, :32]
    group = profile["pattern"]
    seed = sum(ord(c) << (8 * i) for i, c in enumerate(profile["key"]))
    rng = np.random.default_rng(seed)

    def noise(s):
        a = gaussian_filter(rng.normal(size=x.shape), s, mode="wrap")
        return np.tanh(a / max(a.std(), 1e-6))

    def wave(phase):
        return np.sin(2 * math.pi * phase / 32)

    fine, coarse = noise(0.42), noise(2.0)
    if group == "powder":
        h = 0.23 * coarse + 0.13 * fine
        r = -0.07 * fine
    elif group == "metal":
        h = 0.34 * wave(7 * y + 1.8 * wave(x)) + 0.1 * fine
        r = 0.1 * wave(7 * y) + 0.04 * coarse
    elif group == "grain":
        h = 0.4 * wave(5 * y + 1.6 * wave(2 * x + y)) + 0.15 * coarse - 0.35 * (y % 8 == 0)
        r = -0.09 * h + 0.03 * fine
    elif group == "brick":
        mortar = (y % 8 == 0) | ((x + 8 * (y // 8)) % 16 == 0)
        h = 0.14 + 0.19 * coarse + 0.13 * fine - 0.74 * mortar
        r = 0.23 * mortar - 0.08 * coarse
    elif group == "ashlar":
        # Dressed blocks are broader than the existing brick pattern.
        stagger = (x + 8 * (y // 16)) % 16
        rebate = (stagger == 0) | (y % 16 == 0)
        bevel = (stagger == 1) | (stagger == 15) | np.isin(y % 16, (1, 15))
        h = 0.23 * coarse + 0.12 * fine - 0.53 * rebate - 0.14 * bevel
        r = 0.08 * fine + 0.11 * rebate
    elif group == "temple":
        # A shallow inset; the normal should not masquerade as carved lighting.
        edge = np.minimum(np.abs(x % 16 - 7.5), np.abs(y % 16 - 7.5))
        inset = np.maximum(np.abs(x % 16 - 7.5), np.abs(y % 16 - 7.5))
        h = 0.12 * coarse + 0.08 * fine - 0.48 * (inset == 7.5) + 0.24 * (inset == 5.5)
        h += 0.14 * ((edge == 2.5) & (inset < 5.5))
        r = 0.10 * coarse + 0.08 * (inset == 7.5)
    elif group == "ceramic":
        joint = ((x % 8) == 0) | ((y % 8) == 0)
        h = 0.035 * fine + 0.09 * coarse - 0.64 * joint
        r = 0.38 * joint + 0.04 * fine
    elif group == "summit":
        seam = wave(3*x + y + 1.5 * wave(x + 2*y))
        h = 0.28 * coarse + 0.11 * fine + 0.15 * seam - 0.24 * (seam < -0.91)
        r = -0.09 * h + 0.07 * fine
    elif group == "trim":
        rim = np.isin(y % 16, (0, 1, 14, 15))
        h = np.where(rim, 0.23 * coarse, 0.25 * wave(7*y + 1.9 * wave(x)) + 0.12 * coarse)
        h += 0.12 * fine - 0.34 * np.isin(y % 16, (2, 13))
        r = 0.19 * rim + 0.03 * coarse - 0.09 * h
    elif group == "straw":
        stalk = wave(9*x + 2*y + 2.8 * wave(y-x))
        h = 0.3 * stalk + 0.25 * coarse + 0.12 * fine
        r = 0.04 * fine - 0.07 * stalk
    elif group == "vein":
        facet = np.minimum(abs(wave(x + 2*y)), abs(wave(3*x - y + 1.7 * wave(x+y))))
        h = 0.57 * facet - 0.23 + 0.09 * coarse + 0.06 * fine
        r = -0.18 * h + 0.05 * fine
    elif group == "basalt":
        cracks = abs(wave(2 * x + y + 3 * wave(2 * y - x))) < 0.14
        h = 0.27 * coarse + 0.24 * fine - 0.41 * cracks
        r = -0.13 * coarse + 0.16 * cracks
    elif group == "crystal":
        h = 0.43 * abs(wave(3 * x - y)) + 0.3 * wave(x + 2 * y) - 0.24 + 0.1 * fine
        r = -0.13 * h + 0.04 * coarse
    elif group == "grass":
        h = 0.34 * fine + 0.36 * wave(9 * x + 3 * wave(y))
        r = 0.05 * fine
    else:
        h = 0.39 * coarse + 0.2 * fine + 0.16 * wave(x + 3 * y + 2 * coarse)
        r = -0.14 * coarse + 0.08 * fine
    rough = np.clip(profile["rough"] + r, 0.12, 1)
    through = np.full_like(rough, profile["trans"])
    return np.rint(
        np.stack([128 + np.clip(h, -1, 1) * 116, 255 * rough, 255 * through, np.full_like(h, 255)], axis=-1)
    ).astype("u1")


def texture_file(p):
    # Fg (world crystal) and FG (moving crystal) are distinct map codes.
    # Never overwrite the legacy Fg texture on case-insensitive filesystems.
    return p.get("asset", p["key"]) + "-HRT.png"


def apply_fields(planes, origin, textures):
    """Use the same slope addition as the material viewer. Leave the macro bevel intact."""
    response, control = planes[3:5]
    y, x = np.indices(control.shape[:2])
    for idx in np.unique(control[..., 0]):
        if not idx:
            continue
        active = (control[..., 0] == idx) & ((control[..., 1] & 48) > 0)
        if not active.any():
            continue
        hrt = textures[int(idx)].astype("f4")
        h = hrt[..., 0] - 128
        dy = (np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)) / 255
        dx = (np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)) / 255
        q = ((y[active] + origin[1]) % 32, (x[active] + origin[0]) % 32)
        s = response[active].astype("f4")
        a, b = (s[:, :2].T - 128) / 127
        z = np.sqrt(np.maximum(0.001, 1 - a * a - b * b))
        a = a / z - 0.76 * dx[q]
        b = b / z - 0.76 * dy[q]
        k = 127 / np.sqrt(1 + a * a + b * b)
        s[:, 0] = 128 + a * k
        s[:, 1] = 128 + b * k
        s[:, 2] += 0.4 * h[q]
        s[:, 3] = hrt[q][:, 1]
        response[active] = np.clip(np.rint(s), 0, 255).astype("u1")
        # Solid interfaces retain their T even where their artwork is covered by a decal.
        solid = (control[..., 0] == idx) & ((control[..., 1] & 1) > 0)
        control[solid, 2] = hrt[(y[solid] + origin[1]) % 32, (x[solid] + origin[0]) % 32, 2].astype("u1")
