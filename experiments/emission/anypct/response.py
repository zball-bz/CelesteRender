"""Stage 3: compile reusable, state-aware materials to the 2-D transport ABI.

Everything here operates on game-layer evidence and world coordinates. No
room-name overrides, final colour measurements or exposure feedback.
"""
import numpy as np
from scipy.ndimage import binary_propagation, sobel

from collect import H, PAD, W
from registry import EMITTERS, LIGHTS, OBJECTS, PROFILES, STAGE, TYPES, actor
from lighting import FAR_KEYS, emission_weight, linear

# Bloom is not radiant power. Only use it as a position/activation signal
# for these specific luminous fixtures, if they have no vertex source.
FIXTURES = {"Lamp", "ZipMover"}
IGNORED_ANIM = {"Booster": {"pop", ""}, "Bonfire": {"idle", "smoking"}}
WEIGHTS = np.array([0.22, 0.57, 0.21], "f4")
LINEAR = linear(np.arange(256))


def visible_weights(owner, rgba):
    """Palette/coverage tests only for an already identified, active sprite."""
    r, g, b, a = rgba.astype("f4").T
    peak = np.maximum(r, np.maximum(g, b))
    rule = EMITTERS.get(owner, {}).get("mask")
    if owner == "Booster":
        weight = np.clip((peak - 148) / 91, 0, 1)
    elif rule in ("jewel", "icon", "screen", "fire"):
        minimum = {"jewel": 150, "icon": 135, "screen": 216, "fire": 120}[rule]
        weight = np.clip((peak - minimum) / (255 - minimum), 0, 1)
    elif rule == "dream":
        weight = (r > 160) & (b > 157) & (g < 200)
    elif rule == "red":
        weight = (r > 175) & (g < 122)
    elif rule == "yellow":
        weight = (r >= 210) & (g > 160) & (b < 160)
    elif rule == "cyan":
        weight = (b >= 172) & (g > 145)
    else:
        return emission_weight(owner, rgba)
    return weight.astype("f4") * (a / 255)


def emitter(record, variant):
    """Separate painted hot cores from their broader, less saturated light."""
    owner = record["owner"]
    color = record["rgba"]
    raw = np.array([(color >> shift) & 255 for shift in (0, 8, 16)], "f4") / 255
    if owner == "Torch" and raw[2] > raw[0]:
        owner = "BlueTorch"
    spec = PROFILES.get(owner)
    if spec is None:
        return None, raw
    tint = np.asarray(spec.color, "f4")
    if owner == "Booster":
        if variant == "green":
            tint = np.array([0.22, 0.96, 0.68], "f4")
        elif variant != "red":
            tint = raw  # No identifying sprite in the recording.
    if owner in ("Bonfire", "Torch", "BlueTorch", "TemplePortalTorch", "Bumper"):
        # Don't multiply two independently authored saturated colours.
        tint = 0.8 * tint + 0.2 * raw
    else:
        tint = tint * (0.25 + 0.75 * raw)
    if owner in ("Refill", "Booster", "Key", "Strawberry", "TouchSwitch", "FlyFeather"):
        tint = 0.55 * tint + 0.45 * tint.mean()
    return spec, tint


def deposit(f, x, y, radius, power, solid, carrier):
    """Normalize on the exposed source footprint; never remove the carrier.

    A held lamp projects out of its owner's silhouette. It does not start
    several pixels inside a strong absorber, and the owner still casts a
    shadow on every other path. Don't bridge disconnected air pockets.
    """
    if carrier is not None:
        radius = max(radius, 8.0)
    px, py = x + PAD, y + PAD
    x0, x1 = max(0, int(px - radius)), min(solid.shape[1], int(px + radius + 1))
    y0, y1 = max(0, int(py - radius)), min(solid.shape[0], int(py + radius + 1))
    if x0 >= x1 or y0 >= y1:
        return "halo"
    crop = np.s_[y0:y1, x0:x1]
    dy, dx = np.ogrid[y0:y1, x0:x1]
    dist = (dx + 0.5 - px)**2 + (dy + 0.5 - py)**2
    available = (dist < radius * radius) & ~solid[crop]
    if not available.any():
        return "solid"
    if solid[crop].any():
        seed = np.zeros_like(available)
        seed.flat[np.argmin(np.where(available, dist, np.inf))] = True
        available = binary_propagation(seed, mask=available)
    if carrier is not None:
        outside = available & ~carrier[crop]
        if outside.any():
            available = outside
    weight = np.where(available, 1 - dist / radius**2, 0)
    f.body[crop] += (weight * (2*np.pi / weight.sum()))[..., None] * power
    return None


def fixtures(rec, ids, masks):
    """Resolve attachment from state, keeping measured inputs unmodified."""
    live = {s["id"] for s in rec["sources"] if s["kind"] == "vertex"}
    instances = {s["id"]: s for s in rec["instances"]}
    sources = rec["sources"].copy()
    # A spinning booster moves its sprite but not the entity/light. Its
    # anchor can leave the 64px capture halo. The sprite is still observed;
    # never treat this inferred anchor as a measured VertexLight.
    for item in instances.values():
        if (item["kind"] == "Booster" and item["anim"] == "spin" and item["sprites"]
                and item["id"] not in live):
            sources.append(dict(id=item["id"], kind="sprite", owner="Booster", x=item["x"], y=item["y"],
                                alpha=1, rgba=0xffffffff, start=16, end=32))
    for s in sources:
        owner, uid = s["owner"], s["id"]
        if s["kind"] == "bloom" and (owner not in FIXTURES or uid in live):
            continue
        item = instances.get(uid)
        if item and item["anim"] in IGNORED_ANIM.get(owner, ()):
            continue
        x, y = s["x"], s["y"]
        binding = s["kind"]
        if owner == "Booster" and item and item["anim"] == "spin":
            t = rec["time"]
            if not t["x"] or not t["y"] or not item["sprites"]:
                continue
            x = float(t["x"]) - rec["x"]
            y = float(t["y"]) - rec["y"] - 8.5
            # Check around the rendered centre, not around the old outline.
            region = ids[max(0, int(y)-13):max(0, int(y)+14), max(0, int(x)-13):max(0, int(x)+14)]
            if not masks[owner][region].any():
                continue
            binding = "inferred" if s["kind"] == "sprite" else "follow"
        elif owner == "ZipMover" and item:
            y = item["y"]  # the traffic light emits through the top face
        yield s, x, y, binding


def lamp_fields(f, rec, art, ids, response, solid, carrier):
    """One Q per live source; E stays on its painted pixels only."""
    glow = np.zeros((H, W, 3), "f4")
    masks = response.sources
    skipped, active = [], []
    for s, x, y, binding in fixtures(rec, ids, masks):
        owner, uid = s["owner"], s["id"]
        # A sprite can share its class with other cels at a different
        # activation state. Restrict the mask to this lamp's local area.
        size = 24 if owner in ("FinalBoss", "AngryOshiro", "TemplePortalTorch") else 13
        patch = np.s_[max(0, int(y)-size):max(0, int(y)+size+1),
                      max(0, int(x)-size):max(0, int(x)+size+1)]
        mask = masks[owner][ids[patch]] if owner in masks else np.zeros((0, 0), bool)
        variant = response.boosters.get(uid) if owner == "Booster" else None
        spec, color = emitter(s, variant)
        if spec and spec.radiant > 0 and mask.any():
            painted = art[patch][mask]
            k = visible_weights(owner, painted)
            hue = linear(painted[:, :3])
            hue /= np.maximum(1e-5, hue.max(axis=1, keepdims=True))
            e = hue * (k * spec.radiant * min(s["alpha"], 1.0))[:, None]
            glow[patch][mask] = np.maximum(glow[patch][mask], e)
        if spec:
            radius = spec.radius
            ratio = s["end"] / max(1, spec.reach) if owner in EMITTERS and s["kind"] == "vertex" else 1
            strength = spec.power * np.sqrt(np.clip(ratio, 0.4, 1.6))
        else:
            radius = np.clip(s["start"] / 6, 2, 6)
            strength = s["end"] * 0.5
        power = color * (strength * LIGHTS["lampScale"] * s["alpha"])
        on_body = actor(owner) or binding in ("follow", "inferred")
        reason = deposit(f, x, y, radius, power, solid, carrier if on_body else None)
        if reason:
            skipped.append([uid, reason])
        else:
            active.append(dict(id=uid, owner=owner, x=x, y=y, via=binding, variant=variant,
                               rgb=[round(float(w), 4) for w in power]))
    f.excitation[:] = f.body @ WEIGHTS
    return glow, skipped, active


def box_rect(b, pad=0):
    x, y = b["x"] + pad, b["y"] + pad
    return np.s_[max(0, y):max(0, y + b["h"]), max(0, x):max(0, x + b["w"])]


class Response:
    """Per-binding lookup tables shared by the inspector and transport."""

    def __init__(self, catalog, fields):
        self.tags = [""] + [m["key"] for m in STAGE["coatings"] + STAGE["objects"]]
        n = len(catalog["assets"]) + 1
        self.optical = np.zeros(n, "u1")
        self.roughness = np.full(n, -1, "i2")
        self.relief = np.zeros(n, "f4")
        self.aperture = np.ones(n, "f4")
        self.radiance = np.zeros(n, "f4")
        self.base = np.zeros(n, "u1")
        self.sources = {}
        self.boosters = {int(k): v for k, v in catalog.get("boosterVariants", {}).items()}
        for a in catalog["assets"]:
            i, path, owner = a["id"], a["path"], a["owner"]
            material = catalog["materials"][a["key"]]
            if material.get("plate"):
                self.aperture[i] = material["plate"]["pass"]
                self.radiance[i] = material["plate"]["gain"]
            rule = material.get("optical")
            if rule:
                self.optical[i] = self.tags.index(rule["key"])
                if "rough" in rule:
                    self.roughness[i] = round(255 * rule["rough"])
                if "surface" in rule:
                    self.base[i] = TYPES[rule["surface"]]["id"]
                elif rule["key"] not in ("glass", "dreamBlock", "cirrus", "cloud"):
                    self.relief[i] = 0.20 + 0.12 * (1 - rule["rough"])
            if owner in PROFILES and PROFILES[owner].radiant and a["layer"] == "world":
                valid = not any(part in path.lower() for part in ("outline", "holder", "smoking", "util/pixel"))
                if owner == "Torch":
                    valid = not path.endswith("00")  # both litTorch and activated blue torch
                if owner == "ZipMover":
                    valid = "/light" in path
                if owner == "TouchSwitch":
                    valid = "/icon" in path
                self.sources.setdefault(owner, np.zeros(n, bool))[i] = valid
        self.rear = np.zeros((256, 32, 32, 3), "f4")
        # Backdrop colours are known only inside the viewport. Extend the
        # edge contribution into the real halo and taper to the base sky.
        y, x = np.ogrid[-PAD:H + PAD, -PAD:W + PAD]
        distance = np.maximum(np.maximum(-x, x - W + 1), np.maximum(-y, y - H + 1))
        self.guard = (1 - distance.clip(0, PAD) / PAD).astype("f4")
        y, x = np.indices((32, 32))
        for k, profile in STAGE["rear"].items():
            tex = fields[TYPES[k]["id"]][..., 0].astype("f4") / 255
            # Rear radiance is spread by the 2D solver, not added to the
            # camera. Wood joints, carved recesses and pool grout differ.
            motif = profile["pattern"]
            if motif == "board":
                w = 0.68 + 1.24 * (y % 8 == 0) + 0.34 * (1 - tex)
            elif motif in ("pool", "mortar", "inset"):
                w = 0.35 + 1.35 * (1 - tex)
            else:
                w = 0.7 + 0.55 * tex
            self.rear[ord(k[1])] = w[..., None] * np.array(profile["diffuse"], "f4")

    def geometry(self, rec, art, ids, fg):
        boxes = rec["geometry"]["moving"]
        moving = np.zeros(fg.shape, bool)
        dream = np.zeros_like(moving)
        for b in boxes:
            if b["owner"] == "DreamBlock":
                view = box_rect(b)
                mask = self.optical[ids[view]] == self.tags.index("dreamBlock")
                # DreamDash possession is not equivalent to Session.Dreaming.
                # Only classify the two stock interior colours *inside*
                # this entity; never use whole-frame darkness as evidence.
                rgb = art[view][mask, :3]
                enabled = (rgb == 0).all(-1).sum()
                dormant = (rgb == [31,46,45]).all(-1).sum()
                if enabled > dormant or (enabled == dormant == 0 and rec["geometry"]["dream"]):
                    dream[box_rect(b, PAD)] = True
                    continue
            moving[box_rect(b, PAD)] = True
        return moving, dream & ~(moving | (fg != 0))

    def mediums(self, f, rec, ids, carrier, solid, dream, wet):
        for b in rec["geometry"]["moving"]:
            recipe = OBJECTS.get(b["owner"])
            if not recipe or "skin" not in recipe:
                continue
            area = box_rect(b, PAD)
            eligible = f.host[area] == 255
            f.albedo[area][eligible] = recipe["rho"]
            f.skin[area][eligible] = recipe["skin"]
        volume = dream & ~carrier & ~wet
        f.extinction[volume] = OBJECTS["DreamBlock"]["ext"]
        f.albedo[volume] = OBJECTS["DreamBlock"]["rho"]
        tags = self.optical[ids]
        free = ~(solid | carrier | wet | dream)[f.visible]
        for info in STAGE["objects"]:
            if "ext" not in info or info["key"] == "dreamBlock":
                continue
            mask = free & (tags == self.tags.index(info["key"]))
            if mask.any():
                f.extinction[f.visible][mask] = info["ext"]
                f.albedo[f.visible][mask] = info["rho"]
        roughness = self.roughness[ids]
        use = roughness >= 0
        f.normal[..., 3][use] = roughness[use]
        # The measured silhouette, not the brightness of a painted highlight,
        # supplies the short bevel for non-tile receivers.
        height = self.relief[ids]
        bevel = height > 0
        if bevel.any():
            nx, ny = (-0.48 * sobel(height, axis=k, mode="nearest") for k in (1, 0))
            scale = 127 / np.sqrt(1 + nx[bevel]**2 + ny[bevel]**2)
            f.normal[bevel, 0] = np.rint(128 + scale * nx[bevel])
            f.normal[bevel, 1] = np.rint(128 + scale * ny[bevel])
            f.normal[bevel, 2] = np.rint(255 * height[bevel])

    def backdrop(self, f, ids, back, gain):
        # The captured pre-composite backdrop is a source only where geometry
        # is open. A sky texture must not light a sealed room through its walls.
        if gain <= 0:
            return
        amount = self.radiance[ids]
        if not amount.any():
            return
        cut = np.pad(1 - self.aperture[ids], PAD, mode="edge") * self.guard
        light = LINEAR[back[..., :3]] * (gain * amount[..., None])
        light = np.pad(light, ((PAD, PAD), (PAD, PAD), (0, 0)), mode="edge")
        f.emission += light * (f.opening * self.guard)[..., None]
        f.opening *= 1 - cut
        f.directed[:] = f.opening

    def rear_field(self, f, bg, solid, carrier, wet, gain):
        # Geometric sky stays closed behind a wall. This is material-specific
        # backplane illumination, never a constant offset on the receiving art.
        if gain <= 0 or not np.any(bg):
            return
        y = (np.arange(bg.shape[0]) - PAD + f.origin[1]) % 32
        x = (np.arange(bg.shape[1]) - PAD + f.origin[0]) % 32
        zone = (bg != 0) & ~(solid | carrier)
        if not zone.any():
            return
        yy, xx = np.nonzero(zone)
        rgb = self.rear[bg[zone], y[yy], x[xx]]
        rgb *= np.where(wet[zone], .63, 1.)[:,None] * gain
        f.emission[zone] += rgb

    def details(self, f, art, back, ids, glow, opened, dream, rec):
        tags = self.optical[ids]
        # Role-specific masks are stable under camera movement; tags only
        # select the responsible material, never the final graded colour.
        kinds = set(np.unique(tags))
        for index in kinds:
            if not index:
                continue
            tag = self.tags[index]
            sel = tags == index
            if tag == "dreamBlock":
                sel &= dream[f.visible]
            rgb = art[sel, :3]
            r, g, b = rgb.astype("f4").T / 255
            e = None
            q = 0.
            if tag == "glass":
                w = np.clip((b-r)*3.1,0,1) * np.clip(2.1*b,0,1)
                e = w[:,None] * [0.24,0.43,0.76]
                q = 3.4
            elif tag == "chandelier":
                e = ((r > .66) & (g > .58))[:,None] * np.array([1.45,.79,.32])
                q = 4.2
            elif tag == "boardGap":
                e = np.broadcast_to([.005,.004,.009], (len(r),3))
                q = 30.
            elif tag == "templeInlay":
                w = np.clip((np.maximum(r,b)-.115)*4,0,1)
                e = w[:,None]*[.098,.036,.17]
                q = 2.
            elif tag == "shard":
                # Static frame coating only. Dynamic reflection RT remains
                # an explicit unresolved layer, not a fake local mirror.
                e = np.clip((b-.11)*3,0,1)[:,None] * [.042,.027,.081]
            elif tag == "dreamBlock":
                w = np.clip((np.maximum(r,b)-.29)*1.55,0,1)
                e = linear(rgb) * w[:,None] * 1.1
                q = 3.4
            elif tag == "cirrus":
                e = linear(rgb) * .48
            if e is not None:
                glow[sel] += e
                if q:
                    f.emission[f.visible][sel] += q * e
        far = FAR_KEYS.get(rec["geometry"]["sid"])
        if far and opened.any():
            kind, colors = far
            spec = PROFILES[kind]
            for rgb, intensity in colors.items():
                match = opened & np.all(back[..., :3] == rgb, axis=-1)
                glow[match] += ((1 - art[match, 3:4] / 255) * np.array(spec.color) * intensity * spec.radiant)
