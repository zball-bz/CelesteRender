"""Semantic, linear-HDR light field builder. No screen luma, bloom or final GI inputs."""

import math
from dataclasses import dataclass

import numpy as np
from scipy.ndimage import binary_dilation

HEIGHT, WIDTH = 180, 320
Y, X = np.indices((HEIGHT, WIDTH))
GROUPS = {
    "flame": ("暖焰", "#ffb465"),
    "cyan": ("蓝焰", "#6feaff"),
    "fixture": ("灯具", "#ffcf78"),
    "signal": ("机械灯", "#ff657a"),
    "pickups": ("道具", "#91f1af"),
    "creature": ("生物", "#bd9aff"),
    "magma": ("熔岩", "#ff763f"),
    "bolt": ("闪电", "#81f4dd"),
    "mineral": ("晶脉", "#70dce7"),
    "beam": ("光束", "#bde7ff"),
    "player": ("玩家随身灯", "#e6e8ff"),
    "decor": ("远景自亮", "#fc698a"),
}
IDS = {key: i + 1 for i, key in enumerate(GROUPS)}


@dataclass(frozen=True)
class Profile:
    group: str
    color: tuple
    radiant: float  # visible surface multiplier
    power: float  # 2D transport strength in world pixels
    reach: float
    radius: float


PROFILES = {
    "Torch": Profile("flame", (1, 0.42, 0.095), 2.1, 67, 94, 5),
    "BlueTorch": Profile("cyan", (0.13, 0.78, 1), 2.2, 70, 94, 5),
    "ResortLantern": Profile("fixture", (1, 0.48, 0.11), 2.4, 56, 85, 5),
    "HangingLamp": Profile("fixture", (1, 0.8, 0.26), 2.3, 48, 78, 3),
    "ZipMover": Profile("signal", (1, 0.055, 0.11), 2, 16, 40, 2.5),
    "Checkpoint": Profile("fixture", (1, 0.80, 0.50), 0, 15, 42, 4),
    "Refill": Profile("pickups", (0.36, 1, 0.28), 1.45, 28, 56, 4),
    "DoubleRefill": Profile("pickups", (1, 0.18, 0.72), 1.45, 28, 56, 4),
    "Booster": Profile("pickups", (1, 0.16, 0.08), 1.25, 20, 52, 5),
    "Strawberry": Profile("pickups", (1, 0.05, 0.085), 1.22, 12, 34, 3),
    "Seeker": Profile("creature", (0.47, 0.29, 1), 1.5, 52, 80, 5),
    "BirdNPC": Profile("creature", (0.63, 0.82, 1), 0, 7, 30, 3),
    "Player": Profile("player", (1, 0.88, 0.81), 0, 37, 74, 5),
    "FireBarrier": Profile("magma", (1, 0.145, 0.017), 1.9, 0.89, 72, 5),
    "RisingLava": Profile("magma", (1, 0.12, 0.015), 1.9, 0.89, 72, 5),
    "LightningRenderer": Profile("bolt", (0.29, 0.98, 0.88), 1.55, 0.36, 46, 5),
    "LightBeam": Profile("beam", (0.54, 0.87, 1), 1.2, 0.021, 45, 10),
    "Fg": Profile("mineral", (0.16, 0.89, 1), 1.22, 0.56, 41, 4),
    "TempleGems": Profile("decor", (1, 0.08, 0.19), 0.81, 0, 0, 0),
    "HotCracks": Profile("decor", (1, 0.22, 0.03), 1.9, 0, 0, 0),
}

# These authored keys are scoped to the actual far layer, not to the final image.
# No world light: parallax decorations should not illuminate the nearby play plane.
FAR_KEYS = {
    "Celeste/5-MirrorTemple": (
        "TempleGems",
        {
            (187, 41, 77): 1.0,
            (183, 39, 73): 0.95,
            (142, 21, 41): 0.45,
            (146, 23, 45): 0.47,
            (181, 85, 98): 0.97,
        },
    ),
    "Celeste/9-Core": ("HotCracks", {(255, 140, 15): 1.0, (238, 118, 31): 0.88}),
}


def emission_weight(kind, rgba):
    """Evaluate colour keys only inside a verified, visible owner. Protect outlines and brackets."""
    r, g, b, a = np.moveaxis(rgba.astype("f4"), -1, 0)
    peak = np.maximum(np.maximum(r, g), b)
    if kind in ("Torch", "BlueTorch"):
        w = np.where(peak > 245, 1.0, np.where(peak > 218, 0.42, 0.0))
    elif kind == "ResortLantern":
        # White-yellow, gold and warm animation cels use different blue values.
        w = (r > 215) & (g > 160)
    elif kind == "HangingLamp":
        w = (r > 225) & (g > 195)
    elif kind == "ZipMover":
        w = (r > 205) & ((g < 102) | (g > 238))
    elif kind == "Strawberry":
        w = (r > 245) & (g < 155)
    elif kind in ("Refill", "DoubleRefill"):
        w = np.clip((peak - 144) / 111, 0, 1)
    elif kind == "Booster":
        w = np.clip((r - 215) / 40, 0, 1) * np.clip(g / 140, 0, 1)
    elif kind == "Seeker":
        w = (r >= 140) & (g > 150) & (b > 160)
    elif kind in ("FireBarrier", "RisingLava"):
        w = (r / 255) ** 2 * (0.56 + 0.44 * np.clip(g / 132, 0, 1))
    elif kind == "LightningRenderer":
        w = (peak > 215) & (a > 200)
    elif kind == "LightBeam":
        w = np.clip(a / 165, 0, 1)
    elif kind == "Fg":
        # A hand-authored palette key restricted to the Reflection crystal family.
        w = np.where(
            (g == 236) & (r == 209) & (b == 210),
            0.92,
            np.where((g == 209) & (r == 115) & (b == 212), 0.44, 0.0),
        )
    else:
        w = np.zeros_like(a)
    # 8-bit mask samples are transport-independent. HDR comes from the profile.
    return np.rint(np.asarray(w, dtype="f4") * 255) / 255


def linear(rgb):
    v = np.asarray(rgb, dtype="f4") / 255.0
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


class Field:
    """Separate screen-visible emission from transport, normalized per analytical source."""

    def __init__(self, planes, origin):
        self.art = planes[0]
        self.background = planes[2]
        self.origin = np.asarray(origin)
        self.ctrl = planes[4]
        flags = self.ctrl[..., 1]
        self.solid = (flags & 1) != 0
        self.actor = (flags & 2) != 0
        self.visible = np.zeros((HEIGHT, WIDTH, 3), "f4")
        self.owner = np.zeros((HEIGHT, WIDTH), "u2")
        self.group = np.zeros((HEIGHT, WIDTH), "u1")
        self.excited = np.zeros((HEIGHT, WIDTH), "u1")
        self.samples = {name: [] for name in GROUPS}
        self.records = []
        self.deduplicated = 0
        self.unknown = set()

    def visible_mask(self, obj, folder):
        if not obj["mask"]:
            return np.zeros((HEIGHT, WIDTH), bool)
        isolated = np.fromfile(folder / obj["mask"], dtype="u1").reshape(self.art.shape)
        return (isolated[..., 3] > 0) & np.all(isolated == self.art, axis=2) & ~self.actor

    def surface(self, kind, idx, matched, strength):
        profile = PROFILES[kind]
        weights = emission_weight(kind, self.art) * matched * strength
        active = (weights > 0) & (self.owner == 0) & ~self.actor
        if not active.any():
            return active
        # The bright core keeps its drawn pixel colour. A red lens may cast red light
        # even when the hottest pixel in the sprite is painted white.
        albedo = self.art[active, :3].astype("f4")
        alpha = np.maximum(1, self.art[active, 3].astype("f4"))
        rgb = linear(albedo * (255 / alpha[:, None]))
        hue = rgb / np.maximum(0.001, rgb.max(axis=1, keepdims=True))
        self.visible[active] = hue * weights[active, None] * profile.radiant
        self.owner[active] = idx
        self.group[active] = IDS[profile.group]
        return active

    def backdrop(self, sid):
        if sid not in FAR_KEYS:
            return
        kind, keys = FAR_KEYS[sid]
        profile = PROFILES[kind]
        eligible = (self.art[..., 3] == 0) & ~self.actor & ~self.solid & (self.owner == 0)
        weights = np.zeros((HEIGHT, WIDTH), dtype="f4")
        for key, w in keys.items():
            weights[eligible & np.all(self.background[..., :3] == key, axis=2)] = w
        active = weights > 0
        rgb = linear(self.background[active, :3])
        self.visible[active] = (
            rgb / np.maximum(0.001, rgb.max(1, keepdims=True)) * profile.radiant * weights[active, None]
        )
        self.owner[active] = 65533
        self.group[active] = IDS[profile.group]
        self.record(kind, 65533, active, "surface-only", 0)

    def add(self, item, idx, x, y, watts, nx=0, ny=0, attached=False):
        if watts <= 0:
            return
        x0, y0 = round(x), round(y)
        if not (0 <= x0 < WIDTH and 0 <= y0 < HEIGHT) or self.solid[y0, x0]:
            return
        self.samples[item.group].append(
            [
                x,
                y,
                item.reach,
                item.radius,
                *[float(c * watts) for c in item.color],
                int(attached),
                nx,
                ny,
                idx,
                0,
            ]
        )
        self.excited[y0, x0] = IDS[item.group]

    @staticmethod
    def disc(solid, center, power):
        """Identical lamp footprint for screen-only and padded optical grids."""
        height, width = solid.shape
        x, y = center
        x0, y0 = round(x), round(y)
        if not (0 <= x0 < width and 0 <= y0 < height):
            return
        facing = (0, 0)
        if solid[y0, x0]:
            candidates = [
                (x0 + dx * d, y0 + dy * d, dx, dy)
                for d in range(1, 9)
                for dx, dy in ((0, -1), (-1, 0), (1, 0), (0, 1))
            ]
            found = [
                (u, v, nx, ny)
                for u, v, nx, ny in candidates
                if 0 <= u < width and 0 <= v < height and not solid[v, u]
            ]
            if not found:
                return
            x, y, nx, ny = found[0]
            facing = nx, ny
        # A small cross approximates the angular size of the disc. Reject points
        # across walls. Remaining weights are renormalized, not silently dropped.
        taps = [(x, y, 4)]
        if not any(facing):
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if all(
                    0 <= x0 + j * dx < width
                    and 0 <= y0 + j * dy < height
                    and not solid[y0 + j * dy, x0 + j * dx]
                    for j in (1, 2)
                ):
                    taps.append((x0 + dx * 2, y0 + dy * 2, 1))
        total = sum(t[-1] for t in taps)
        for u, v, w in taps:
            yield u, v, power * w / total, *facing

    def point(self, kind, idx, center, strength):
        """Fixed total flux per light; do not let the flame sprite's current area pump the room."""
        item = PROFILES[kind]
        for u, v, watts, nx, ny in self.disc(self.solid, center, strength * item.power):
            self.add(item, idx, u, v, watts, nx, ny, attached=kind == "Player")

    def patch(self, kind, idx, eligible, strength=1.0):
        """Integrate one world-space boundary, not one disc per interior pixel or collider."""
        profile = PROFILES[kind]
        step = 6 if kind != "LightBeam" else 10
        directions = [(0, 0)] if kind == "LightBeam" else [(1, 0), (-1, 0), (0, 1), (0, -1)]
        for dx, dy in directions:
            if dx or dy:
                inside = (X + dx >= 0) & (X + dx < WIDTH) & (Y + dy >= 0) & (Y + dy < HEIGHT)
                # A lava face flush with a wall must illuminate the contact, not
                # disappear because the cell just outside that face isn't air.
                crystal = kind == "Fg"
                occluded = (self.solid | eligible) if crystal else eligible
                exposed = np.roll(~occluded, (-dy, -dx), axis=(0, 1))
                mask = eligible & exposed & inside
                if not crystal:
                    mask &= ~self.solid
            else:
                mask = eligible & ~self.solid
            yy, xx = np.nonzero(mask)
            if kind == "Fg":
                xx += dx
                yy += dy
            keys = ((yy + self.origin[1]) // step) * 1024 + (xx + self.origin[0]) // step
            for key in np.unique(keys):
                hit = keys == key
                u, v = xx[hit], yy[hit]
                # The centre of mass can fall inside a wall; stay on a real air texel.
                pick = np.argmin((u - u.mean()) ** 2 + (v - v.mean()) ** 2)
                self.add(profile, idx, u[pick], v[pick], len(u) * profile.power * strength, dx, dy)

    def record(self, kind, idx, active, rule, before):
        profile = PROFILES[kind]
        new = self.samples[profile.group][before:]
        if not len(new) and not active.any():
            return
        power = sum(max(v[4:7]) for v in new)
        self.records.append(
            {
                "id": idx,
                "kind": kind,
                "group": profile.group,
                "rule": rule,
                "pixels": int(active.sum()),
                "taps": len(new),
                "power": float(power),
            }
        )

    def collect(self, objects, folder, meta, crystal_id, *, backdrop=True):
        boxes = np.zeros(self.solid.shape, bool)
        for o in objects:
            for light in o["lights"]:
                if light["type"] == "bolt":
                    x, y, w, h = light["box"]
                    x -= self.origin[0]
                    y -= self.origin[1]
                    boxes[max(y, 0) : max(y + h, 0), max(x, 0) : max(x + w, 0)] = True
        for o in objects:
            kind, idx = o["kind"], o["id"]
            by_type = {c["type"]: c for c in o["lights"]}
            if kind in ("Lightning", "IceBlock") or (kind == "LightningRenderer" and not boxes.any()):
                continue
            if kind == "Player" and not meta.get("attached"):
                continue
            if kind not in PROFILES:
                self.unknown.add(kind)
                continue
            # A co-located BloomPoint on the same owner is not a second light.
            if "vertex" in by_type and "bloom" in by_type:
                self.deduplicated += 1
            matched = self.visible_mask(o, folder)
            if (
                kind == "Torch"
                and "vertex" in by_type
                and by_type["vertex"]["color"][2] > by_type["vertex"]["color"][0]
            ):
                kind = "BlueTorch"
            if kind == "Refill" and matched.any():
                r, g, b = np.moveaxis(self.art[matched, :3], 1, 0)
                if np.count_nonzero((b > 135) & (r > 170) & (g < 150)) >= 4:
                    kind = "DoubleRefill"
            item = PROFILES[kind]
            before = len(self.samples[item.group])
            if kind == "LightningRenderer":
                # All rectangles describe ONE animated renderer. Use its actual edge for
                # visible E and its stable union for energy, regardless of tessellation.
                mask = matched & binary_dilation(boxes, iterations=6)
                active = self.surface(kind, idx, mask, 1)
                if matched.any():
                    self.patch(kind, idx, boxes)
                rule = "union"
            elif "lava" in by_type:
                active = self.surface(kind, idx, matched & ~self.solid, 1)
                for light in o["lights"]:
                    if light["type"] != "lava":
                        continue
                    x, y, w, h = np.rint(light["box"]).astype(int)
                    x -= self.origin[0]
                    y -= self.origin[1]
                    rect = (X >= x) & (Y >= y) & (X < x + w) & (Y < y + h)
                    if active.any():
                        self.patch(kind, idx, rect & ~self.solid)
                rule = "boundary"
            elif "beam" in by_type:
                beam = by_type["beam"]
                active = self.surface(kind, idx, matched, beam["alpha"])
                p = np.subtract(beam["center"], self.origin)
                c, s = math.cos(beam["angle"]), math.sin(beam["angle"])
                u = (X - p[0]) * c + (Y - p[1]) * s
                v = (Y - p[1]) * c - (X - p[0]) * s
                self.patch(
                    kind, idx, (abs(u) <= beam["width"] * 0.5) & (v >= 0) & (v < beam["length"]), beam["alpha"]
                )
                rule = "volume"
            else:
                point = by_type.get("vertex") or by_type.get("bloom")
                if not point:
                    continue
                strength = min(max(point["alpha"], 0), 2)
                pos = np.subtract(point["center"], self.origin)
                if kind == "Player":
                    strength *= min(1.0, max(0.0, max(meta["attached"][3:]) / 75.398224))
                if kind == "ZipMover":
                    matched &= (X - pos[0]) ** 2 + (Y - pos[1]) ** 2 <= 4.5**2
                active = self.surface(kind, idx, matched, strength)
                # A bloom-only emitter is never inferred from unverified scenery.
                if "vertex" in by_type or active.any():
                    self.point(kind, idx, pos, strength)
                rule = "attached" if kind == "Player" else "vertex" if "vertex" in by_type else "bloom-only"
            self.record(kind, idx, active, rule, before)

        # Deliberately authored, independent of the starry background or the water.
        material = (self.ctrl[..., 0] == crystal_id) & ((self.ctrl[..., 1] & 16) > 0)
        if material.any():
            active = self.surface("Fg", 65534, material, 1.0)
            self.patch("Fg", 65534, active)
            self.record("Fg", 65534, active, "palette", 0)
        if backdrop:
            self.backdrop(meta["sid"])
        assert not self.group[self.actor].any()
        return self
