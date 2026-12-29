"""Material and aperture inputs for the XY reference. Never sample the old lighting."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
_search = sys.path.copy()
sys.path.insert(0, str(HERE.parent / "core8a"))
import prepare as core
import runtime
import assemble
import lighting
import surfaces
sys.path[:] = _search

REPO = HERE.parents[2]
BUILD = REPO / "build/flatlight"
OUT = REPO / "out/flatlight"
INPUT = REPO / "out/emission-lab/inputs"
RAW = REPO / "build/emission-lab/sources"
H, W, PAD, GUARD = 180, 320, 64, 40
VIEW = np.s_[PAD:PAD+H, PAD:PAD+W]
PRIMARY = ("city-0", "machine-0", "ridge-0", "temple-0", "torches-0", "lake-0",
           "reflection-0", "furnace-0", "frozen-0", "cycle-hot-2")
OUTDOORS = {"city": "night", "machine": "night", "clip-city": "night",
            "ridge": "sunset", "reflection": "dawn"}
CORE = {"furnace", "frozen", "cycle-hot", "cycle-cold", "run", "bridge", "east", "eastice", "shaft"}
CLIPS = {"clip-thermal": 180, "clip-impact": 258}
CITY_CLIP = {"clip-city": 360}
PROFILE = json.loads((HERE / "sources.json").read_text(encoding="utf8"))


def rgb8(v):
    return np.rint(np.clip(v, 0., 1.) * 255).astype("u1")


def composite(art, back):
    rgb = art[..., :3] + back[..., :3] * (1. - art[..., 3:4].astype("f4") / 255.)
    return np.rint(rgb.clip(0., 255.)).astype("u1")


def rows(lights):
    return np.asarray(lights, dtype="<f4").reshape(-1, 12)


@dataclass
class Scene:
    tag: str
    chapter: str
    room: str
    planes: np.ndarray  # original, material, flags, reflection/owner, diffuse
    grid: np.ndarray    # unoccluded openings and emitters (actor applied at dispatch)
    params: np.ndarray
    emission: np.ndarray
    lamps: np.ndarray
    extra: np.ndarray
    legacy: np.ndarray  # reference taps for the crystal ablation
    outer_rho: np.ndarray | None = None

    @property
    def art(self):
        return self.planes[0, ..., :3]

    @property
    def flags(self):
        return self.planes[2, ..., 1]

    @property
    def actor(self):
        return (self.flags & 2) != 0

    @property
    def solid(self):
        return (self.flags & 1) != 0

    def job(self, mode="all", angles=256, shadow=True, bounces=3):
        grid = self.grid.copy()
        visible = grid[VIEW]
        if shadow:
            visible[self.actor, 0] = 0
            visible[self.actor, 3] = 0
        else:
            visible[self.actor, 1] &= 253
        params = self.params.copy()
        lamps = self.lamps
        if mode in ("old", "local"):
            params[:] = 0
            if mode == "old":
                lamps = self.legacy
        elif mode == "black":
            params[:] = 0
            lamps = rows([])
        else:
            if mode == "added":
                lamps = self.extra
            else:
                lamps = np.concatenate([lamps, self.extra])
            if mode == "dome":
                params[1, :3] = 0
            elif mode == "sky":
                lamps = rows([])
                params[2:, :3] = 0
            elif mode == "wall":
                params[2, :3] = 0
            elif mode not in ("all", "added"):
                raise ValueError(mode)
        if not 16 <= angles <= 1024 or angles % 8:
            raise ValueError("Use a multiple of eight in [16, 1024]")
        if bounces not in (1, 2, 3):
            raise ValueError("Choose one, two or three diffuse returns")
        if len(lamps) > 4096 or not np.isfinite(lamps).all() or np.any(lamps[:, 2:4] <= 0):
            raise ValueError("Invalid lamp support")
        params.view("<u4")[2, 3] = angles
        params.view("<u4")[3, 3] = bounces
        reflectors = self.outer_rho.copy() if self.outer_rho is not None else np.zeros_like(grid)
        reflectors[VIEW] = self.planes[3]
        data = (self.planes[[0, 1, 2, 4]], grid, reflectors, params)
        return b"".join(v.tobytes() for v in data), lamps


def optical_grid(folder):
    meta = json.loads((folder / "scene.json").read_text(encoding="utf8"))
    x, y = meta["offset"]
    layers = np.fromfile(folder / "layers.raw", "u1").reshape(*meta["domain"][::-1], 4)
    if min(x, y, layers.shape[1]-x-W, layers.shape[0]-y-H) < PAD:
        raise ValueError("Capture needs a 64 px visibility halo")
    geo = layers[y-PAD:y+H+PAD, x-PAD:x+W+PAD] > 127
    grid = np.zeros(geo.shape, dtype="u1")
    grid[..., 1] = geo[..., 0] + 2 * geo[..., 3] + 8 * geo[..., 2]
    # Use world material IDs on both sides of the screen edge. A collision-only
    # guard incorrectly turns an X-brace into an opaque black wall during pans.
    w, h = meta["domain"]
    tiles = np.fromfile(folder / "fg-tiles.raw", "<i4").reshape(h//8, w//8, 5)
    ids = np.repeat(np.repeat(tiles[..., 0], 8, axis=0), 8, axis=1)
    ids = ids[y-PAD:y+H+PAD, x-PAD:x+W+PAD]
    solid = geo[..., 0]
    rho = np.zeros_like(grid)
    rho[solid, :3] = rgb8(np.array(PROFILE["rho"]["other"]))
    for code in np.unique(ids[solid]):
        key = "F"+chr(int(code))
        if key not in surfaces.TYPES:
            continue
        select = solid & (ids == code)
        color = PROFILE["rho"].get(key, PROFILE["rho"]["other"])
        if key == "Fk":
            color = core.M["basalt"]["rho"]
        rho[select, :3] = rgb8(np.array(color))
        tau = PROFILE["latticeTransmission"] if key == "F4" else surfaces.TYPES[key]["trans"]
        grid[select, 2] = round(255*tau)
    return grid, ~(geo[..., 0] | geo[..., 1]), rho


def reflectance(ctrl):
    # Reflectance is a material property, not sRGB albedo already shaded by a pixel artist.
    rho = np.zeros_like(ctrl)
    solid = (ctrl[..., 1] & 1) != 0
    rho[solid, :3] = rgb8(np.array(PROFILE["rho"]["other"]))
    for key, rgb in PROFILE["rho"].items():
        if key != "other":
            rho[solid & (ctrl[..., 0] == surfaces.IDS[key]), :3] = rgb8(np.array(rgb))
    return rho


def pendants(art, ctrl, E):
    # An art-direction experiment, not native VertexLights. Match the two core
    # pixels, stem and both wings on the non-tile temple decoration, never on a sprite.
    rgb = art[..., :3]
    tip = (rgb == [127, 148, 201]).all(2)
    wing = (rgb == [83, 103, 153]).all(2)
    lights = []
    spec = PROFILE["pendant"]
    for y, x in np.argwhere(tip):
        if not (2 <= x < W-2 and 2 <= y < H-2 and tip[y+1, x] and wing[y+2, x]
                and wing[y-2, x-2] and wing[y-2, x+2]):
            continue
        if np.any(ctrl[y:y+3, x, 1] & 51):
            continue
        E[y:y+2, x] = np.array(spec["hue"]) * spec["visible"]
        lights.append([x, y+.25, spec["reach"], spec["radius"],
                       *(np.array(spec["hue"]) * spec["power"]), 0, 0, 0, 0, 0])
    return rows(lights)


def ice_cores(blocks, owner, solid):
    # The luminous diamond and the ice rim share one budget. Only a real
    # cold block, never snow or an ordinary white platform, can own it.
    result = []
    for block in blocks:
        if not block["shown"] or not block["ice"]:
            continue
        mask = owner == block["owner"]
        for tap in core.side_samples(mask, np.zeros((H, W), "f4"), solid, block["owner"], 1.):
            tap[4:7] = PROFILE["iceCore"]
            result.append(tap)
    return rows(result)


def calibrate(lamps):
    rgb = lamps[:, 4:7]
    rgb *= PROFILE["lampScale"]
    # Neutral halo, green body for refills. Avoid tinting an entire unlit
    # chamber saturated green when the refill is the only nearby lamp.
    green = (rgb[:, 1] > rgb[:, 0]) & (rgb[:, 1] > rgb[:, 2])
    rgb[green] = .35*rgb[green] + .65*rgb[green].mean(1, keepdims=True)


def fruit_lights(folder, origin, grid, lamps):
    # The isolated sprite can leave the viewport before its VertexLight does.
    # Replace (do not add to) its cropped quadrature. Its radius is in the
    # world, so power does not jump when the centre crosses the screen edge.
    spec = lighting.PROFILES["Strawberry"]
    owners, fruit = [], []
    for obj in core.read(folder, "lights"):
        if obj["kind"] != "Strawberry":
            continue
        owners.append(obj["id"])
        source = next((v for v in obj["lights"] if v["type"] == "vertex"), None)
        if not source or source["alpha"] <= 0:
            continue
        center = np.subtract(source["center"], origin) + PAD
        power = spec.power * min(2., source["alpha"])
        for x, y, watts, nx, ny in lighting.Field.disc((grid[..., 1] & 1) != 0, center, power):
            rgb = np.array(spec.color)*watts
            fruit.append([x-PAD, y-PAD, spec.reach, spec.radius, *rgb, 0, nx, ny, 0, 1])
    return np.concatenate([lamps[~np.isin(lamps[:, 10], owners)], rows(fruit)])


@lru_cache(maxsize=1)
def catalog():
    index = json.loads((INPUT / "index.json").read_text(encoding="utf8"))
    return {f["tag"]: (s["chapter"], f) for s in index["scenes"] for f in s["frames"]}


@lru_cache(maxsize=1)
def fields():
    return {p["id"]: surfaces.field(p) for p in surfaces.PROFILES}


def core_scene(folder, tag, grid, params):
    # Rebuild from isolated passes, including moving fire and block fragments.
    # No projection, source height, depth extension or pre-lit Core field is used.
    frame, d = core.build_frame(folder, tag, fields(), player_shadow="rays")
    _, mat, ctrl, rho, ids = d["scene"][:5]
    rho[..., 3] = ids[..., 2]
    cold = frame["mode"] == "Cold"
    if cold:
        # The ice overlay broke the byte-exact tile match in the older capture.
        # It is reflective ice, not a black absorber and not a lamp.
        ice = (ctrl[..., 0] == surfaces.IDS["Fk"]) & (ctrl[..., 1] & 17 == 1)
        rho[ice, :3] = rgb8(np.array(core.M["block"]["coldRho"]))
    key = "cold" if cold else "hot"
    params[2, :3] = np.array(core.M["environment"][key]) * PROFILE["cracks"][key]
    visible = np.ones((H, W), bool)
    sheet = np.zeros((H, W), "f4")
    for rgba, profile in reversed(list(zip(d["layers"], core.M["planes"]))):
        opaque = rgba[..., 3] == 255
        sheet += core.palette(rgba, profile[key]) * visible * opaque
        visible &= ~opaque
    grid[VIEW][..., 3] = rgb8(sheet * (ids[..., 0] > 0) / 2.4)
    params[2, :3] *= 2.4
    lamps = np.concatenate([d["block"], d["local"]])
    calibrate(lamps)
    extra = ice_cores(frame["blocks"], ids[..., 2], (ctrl[..., 1] & 1) != 0)
    return (frame["room"], d["art"], d["back"], mat, ctrl, rho,
            d["emission"].astype("f4").sum(0), lamps, extra)


def prepare(tag):
    name, index = tag.rsplit("-", 1)
    base = core.BUILD / "study" if name in CORE else RAW
    if name in CLIPS:
        base = core.BUILD / "clips"
    if name in CITY_CLIP:
        base = BUILD / "clips"
    folder = base / name / f"{int(index):02d}"
    grid, opening, outer_rho = optical_grid(folder)
    cells = grid[VIEW]
    params = np.zeros((4, 4), dtype="<f4")
    extra = rows([])
    if name in CORE or name in CLIPS:
        chapter = "8A"
        room, art, back, mat, ctrl, rho, E, lamps, extra = core_scene(folder, tag, grid, params)
        legacy = lamps
    else:
        if name in CITY_CLIP:
            chapter = "1A"
            frame, data = assemble.build_frame(folder, fields(), {})
        else:
            chapter, frame = catalog()[tag]
            with np.load(INPUT / (tag + ".npz")) as f:
                data = {k: f[k] for k in f.files if k != "tags"}
        room = frame["room"]
        art, _, back, mat, ctrl = data["planes"]
        E = data["emission"].astype("f4")
        groups = {key: data["sources_"+key] for key in frame["groups"]}
        rho = reflectance(ctrl)
        base = [v for k, v in groups.items() if k != "mineral"]
        lamps = np.concatenate(base) if base else rows([])
        if chapter == "1A":
            lamps = fruit_lights(folder, frame["origin"], grid, lamps)
        calibrate(lamps)
        lamps[:, 10] = 0  # reserve the owner slot for hot blocks only
        legacy = np.concatenate([lamps, groups.get("mineral", rows([]))])
        if chapter == "5A":
            extra = pendants(art, ctrl, E)
            keys = lighting.FAR_KEYS["Celeste/5-MirrorTemple"][1]
            gems = np.zeros((H, W), "f4")
            for color, weight in keys.items():
                gems[(back[..., :3] == color).all(2)] = weight
            cells[..., 3] = rgb8(gems * opening[VIEW])
            params[2, :3] = PROFILE["gems"]
        if name == "lake":
            # Crystal light is emitted by a *face*, never from a sample on the
            # opposite side of a wall. Only the isolated Fg palette qualifies.
            crystal = (ctrl[..., 0] == surfaces.IDS["Fg"]) & (ctrl[..., 1] & 16 != 0)
            edge = lighting.emission_weight("Fg", art) * crystal
            gap = core.palette(back, {"fd6b1b": 1., "fe5727": .88}) * opening[VIEW]
            cells[..., 3] = rgb8(edge + gap)
            params[2, :3] = PROFILE["rift"]
            params[3, :3] = PROFILE["crystal"]
            E += lighting.linear(back[..., :3]) * (gap * (art[..., 3] == 0))[..., None]

    ctrl[..., 1] &= 63
    solid = (ctrl[..., 1] & 1) != 0
    actor = (ctrl[..., 1] & 2) != 0
    # F4 is the open X-braced lattice. Keep its collision/receiving surface,
    # but let a fraction of incident light through the gaps in one span.
    ctrl[solid & (ctrl[..., 0] == surfaces.IDS["F4"]), 2] = round(255 * PROFILE["latticeTransmission"])
    ctrl[solid & (ctrl[..., 3] == 0), 3] = 48
    for material, depth in PROFILE["skin"].items():
        ctrl[solid & (ctrl[..., 0] == surfaces.IDS[material]), 3] = round(20*depth)
    cells[..., 1:3] = ctrl[..., 1:3]
    original = composite(art, back)
    diffuse = original.copy()
    if name in OUTDOORS:
        sky = PROFILE[OUTDOORS[name]]
        params[0, :3], params[1, :3] = sky["dome"], sky["key"]
        vec = np.array(sky["toward"])
        params[:2, 3] = vec / np.linalg.norm(vec)
        grid[..., 0] = 255 * opening
        cells[solid, 0] = 0
        # A view through the opening is not a second reflective wall. Split
        # visible sky colour from foreground artwork even at partial alpha.
        far = opening[VIEW] & ~solid & ~actor
        e = lighting.linear(back[..., :3] * (1. - art[..., 3:4].astype("f4")/255.))
        E[far] += e[far]
        diffuse[far] = art[far, :3]
    diffuse[actor] = 0
    E[actor] = 0.
    planes = np.stack([art.copy(), mat, ctrl, rho, art.copy()])
    planes[0, ..., :3] = original
    planes[4, ..., :3] = diffuse
    if np.any(cells[solid, 0]) or np.any(E < 0) or not np.isfinite(E).all():
        raise ValueError("Invalid emitter material")
    return Scene(tag, chapter, room, planes, grid, params, E, lamps, extra, legacy, outer_rho)
