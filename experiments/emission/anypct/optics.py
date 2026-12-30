"""Any% review adapter for the existing native MaterialFrame + Vulkan HDR camera.

The input is the actual unlit playfield. Neither the reference backbuffer nor
the stock lighting/grade is an input to transport. This is not a final grade.
"""
import sys
from types import SimpleNamespace

import numpy as np
from scipy.ndimage import distance_transform_cdt, sobel

from audit import HERE
from collect import H, PAD, W, tile_grid
from registry import LIGHTS, PROFILES, RULES, TYPES, actor
from lighting import emission_weight
from response import Response, box_rect, lamp_fields
from surfaces import field

sys.path.insert(1, str(HERE.parent / "fixedgi"))
from material import InterfaceField, MaterialFrame
from water_view import camera_layers, interface_samples

VIEW = np.s_[PAD:PAD + H, PAD:PAD + W]
Y, X = np.indices((H, W), "i4")
HEIGHT = H + 2 * PAD
WIDTH = W + 2 * PAD
COLUMNS = np.arange(WIDTH) - PAD
WORLD_Y = np.arange(HEIGHT)[:, None] + 0.5 - PAD


def interfaces(bodies, solid):
    """Use the same wet/dry convention as the 6A camera, including undersides."""
    labels = np.zeros((HEIGHT, WIDTH), "u1")
    curves = []
    if len(bodies) > 255:
        raise ValueError("Too many optical regions")
    for index, b in enumerate(bodies, 1):
        within = (COLUMNS + 0.5 >= b["x"]) & (COLUMNS + 0.5 < b["x"] + b["w"])
        top = np.full(WIDTH, b["y"], "f4")
        bottom = top + b["h"]
        for curve in b["curves"]:
            values = curve["points"]
            if not values:
                continue
            sign = int(curve["sign"])
            height = top if sign == 1 else bottom
            pos = COLUMNS - curve["x"]
            # Extend the endpoint for derivatives only, not for propagation.
            height[:] = np.asarray(values, "f4")[pos.clip(0, len(values) - 1)]
            active = within & (pos >= 0) & (pos < len(values))
            curves.append(SimpleNamespace(index=index, sign=sign, y=height, active=active))
        labels[within & (WORLD_Y >= top) & (WORLD_Y < bottom) & ~solid] = index
    grid = np.zeros((*labels.shape, 2), "u1")
    grid[..., 1] = solid
    s = SimpleNamespace(material=labels, interfaces=curves, grid=grid, info={"bodies": bodies})
    optical = InterfaceField(labels)
    crest = np.zeros((H, W), bool)
    for b, first, slope, active in interface_samples(s):
        optical.add(b.index, b.sign, first, slope, active)
        x = np.nonzero(active[PAD:PAD + W])[0]
        y = first[PAD + x]
        valid = (y >= 0) & (y < H)
        crest[y[valid], x[valid]] = True
    return s, optical, crest


class Camera:
    VIEW = VIEW

    @staticmethod
    def coords(s):
        # No stock displacement, camera zoom or HUD in the optical view.
        return Y, X

    @staticmethod
    def cover(s, d):
        return d.dye


class Frame(MaterialFrame):
    def write_camera(self, prefix):
        self.camera.tofile(prefix.with_suffix(".camera"))


class Adapter:
    def __init__(self, registry):
        assets = registry["assets"]
        self.keys = [""] + [a["key"] for a in assets]
        self.owners = np.array([""] + [a["owner"] for a in assets], dtype=object)
        self.actor = np.array([actor(o) for o in self.owners])
        self.tile = np.array([k if k in registry["tiles"] else "" for k in self.keys])
        self.front_code = np.array([ord(k[1]) if k.startswith("F") else 0 for k in self.tile], "u1")
        self.unknown = np.array([True] + [registry["materials"][k]["status"] in
                                         ("missing", "target", "unknown") for k in self.keys[1:]])
        self.actors = self.owners == "Player"
        self.falls = np.isin(self.owners, ("WaterFall", "BigWaterfall"))
        self.fields = np.zeros((len(TYPES) + 1, 32, 32, 4), "u1")
        self.fields[0] = (128, 191, 0, 255)
        self.relief = np.zeros(len(TYPES) + 1, "f4")
        self.surface = np.zeros(len(assets) + 1, "u1")
        self.trans = np.zeros(256, "f4")
        self.rho = np.full((256, 3), LIGHTS["rho"]["other"], "f4")
        self.skin = np.full(256, 2.4, "f4")
        self.tile_mid = np.zeros((2, 256), "<u2")
        self.grid_surface = np.zeros((2, 256), "u1")
        for k, mat in registry["materials"].items():
            if mat["kind"] != "tile":
                continue
            code = ord(k[1])
            self.tile_mid[int(k[0] == "B"), code] = mat["id"]
            if k[0] == "F":
                self.trans[code] = mat["transmission"] or 0
                self.rho[code] = mat["rho"]
                self.skin[code] = LIGHTS["skin"].get(k, (mat["hrt"] or {}).get("depth", 2.4))
        for k, p in TYPES.items():
            self.grid_surface[int(k[0] == "B"), ord(k[1])] = p["id"]
            self.fields[p["id"]] = field(p)  # reuse the existing 32×32 periodic HRT, not a screen-space texture
            self.relief[p["id"]] = p["relief"]
            self.surface[self.tile == k] = p["id"]
        self.response = Response(registry, self.fields)
        self.surface = np.maximum(self.surface, self.response.base)
        self.beam = self.owners == "LightBeam"
        self.crystal = self.tile == "Fg"
        self.alt = self.tile == "FG"
        self.summit = self.tile == "Fi"

    def normals(self, f, ids, fg, bg, boxes, snow):
        # Normals are needed only at visible authored receivers. The parent
        # tile silhouette, not a passing actor's outline, determines the bevel.
        surface = self.surface[ids]
        surface[snow] = TYPES["F3"]["id"]
        # Use the underlying grid to complete derivatives across a passing
        # sprite, but do not transfer its relief to that sprite.
        substrate = np.where(fg[VIEW] != 0, self.grid_surface[0, fg[VIEW]], self.grid_surface[1, bg[VIEW]])
        substrate[surface != 0] = surface[surface != 0]
        d = np.zeros((H, W), "f4")
        for grid, front in ((fg, True), (bg, False)):
            use = (grid[VIEW] > 0) & ((fg[VIEW] > 0) == front)
            if use.any():
                dist = distance_transform_cdt(grid != 0, metric="taxicab")[VIEW]
                d[use] = np.where(dist[use] < 0, 4, dist[use])
        d[(surface != 0) & (d == 0)] = 3
        u, v = (X + f.origin[0]) % 32, (Y + f.origin[1]) % 32
        for b in boxes:
            # A moving tile is a carrier, not a window on a world-space
            # texture. Use the box's local coordinates even at the crop edge.
            area = box_rect(b)
            owned = (self.owners[ids[area]] == b["owner"]) & (surface[area] != 0)
            if not owned.any():
                continue
            # Carry the macro bevel too. Sampling the distance transform of
            # the wall BEHIND a falling block makes its shape change in flight.
            material = np.unique(surface[area][owned])
            if len(material) == 1:
                hidden = surface[area] == 0
                substrate[area][hidden] = material[0]
                owned |= hidden
            x = X[area][owned] - b["x"]
            y = Y[area][owned] - b["y"]
            u[area][owned] = x % 32
            v[area][owned] = y % 32
            d[area][owned] = np.minimum.reduce((x + 1, y + 1, b["w"] - x, b["h"] - y))
        z = np.clip((d - 0.45) / 3.4, 0, 1)
        tex = self.fields[substrate, v, u]
        height = np.clip(self.relief[substrate] * (0.14 + 0.64 * z * z * (3 - 2 * z))
                         + 0.4 * (tex[..., 0].astype("f4") - 128) / 255, 0, 1)
        nx, ny = (-sobel(height, axis=i, mode="nearest") * (3.8 / 8) for i in (1, 0))
        scale = 127 / np.sqrt(1 + nx * nx + ny * ny)
        scale[surface == 0] = 0
        f.normal[..., 0] = np.rint(128 + nx * scale)
        f.normal[..., 1] = np.rint(128 + ny * scale)
        f.normal[..., 2] = np.rint(255 * height)
        f.normal[..., 3] = tex[..., 1]
        f.normal[surface == 0] = (128, 128, 0, 191)

    def intrinsic(self, f, world, art, glow):
        crystal, alt = self.crystal[world], self.alt[world]
        if crystal.any():
            color = np.asarray(PROFILES["Fg"].color, "f4") * PROFILES["Fg"].radiant
            glow[crystal] = emission_weight("Fg", art[crystal])[:, None] * color
        if alt.any():
            # The moving variant is tinted by the sprite animation. Its
            # bright facets cannot be found with the static 6A palette key.
            rgb = art[alt, :3].astype("f4")
            peak = np.clip((rgb[:, 1] - 128) / 108, 0, 1)
            glow[alt] = peak[:, None] * [0.46, 0.67, 0.91]
        mineral = (crystal | alt) & (f.transmission[VIEW] >= 0)
        f.emission[VIEW][mineral] += glow[mineral] * LIGHTS["crystal"]
        beam = self.beam[world]
        if beam.any():
            spec = PROFILES["LightBeam"]
            glow[beam] = emission_weight("LightBeam", art[beam])[:, None] * np.asarray(spec.color) * spec.radiant

    def make(self, page, rec, planes):
        f = Frame("s-" + str(rec["serial"]), PAD, 40, (rec["x"], rec["y"]))
        g = rec["geometry"]
        art = planes[6] if rec["haveMesh"] else planes[1]
        back = planes[2]
        world, sky_id, front = planes[3:6].view("<u4").reshape(3, H, W)
        ids = np.where((world > 0) | (art[..., 3] >= 16), world, sky_id)
        fg, bg = tile_grid(rec, "fg"), tile_grid(rec, "bg")
        moving, dream = self.response.geometry(rec, art, world, fg)
        solid = (fg != 0) | moving
        host = fg.copy()
        host[moving & (host == 0)] = 255  # non-tile collision proxy
        codes = self.front_code[world]
        use = moving[VIEW] & (codes != 0)
        host[VIEW][use] = codes[use]
        # The penetration scan must stop at a different material family.
        f.host[:] = host
        surface = np.zeros(fg.shape, bool)
        surface[VIEW] = self.actor[world]
        opening = ~(solid | (bg != 0) | surface | dream)
        f.transmission[solid] = self.trans[host[solid]]
        f.skin[:] = self.skin[host]
        f.albedo[solid] = self.rho[host[solid]]
        f.extinction[solid] = 0.11
        f.extinction[surface & ~solid] = 0.60
        f.opening[:] = opening
        f.directed[:] = f.opening
        # The Fi atlas mixes summit rock and its snow cap. Restrict the two
        # exact snow keys to that binding, never infer from white screen pixels.
        snow = self.summit[world] & (art[..., 2] == 255) & (art[..., 1] >= 194)
        cap = snow & solid[VIEW]
        f.albedo[VIEW][cap] = self.rho[ord("3")]
        f.transmission[VIEW][cap] = self.trans[ord("3")]
        self.normals(f, world, fg, bg, g["moving"], snow)
        optical, f.interfaces, crest = interfaces(g["bodies"], solid)
        wet = (optical.material != 0) & ~surface
        f.extinction[wet] = (0.021, 0.0095, 0.0063)
        f.albedo[wet] = np.array([0.0021, 0.0052, 0.0051]) / np.array([0.021, 0.0095, 0.0063])
        sky = LIGHTS[RULES["sky"][page["chapter"]]]
        gain = max(0.0, 1.0 - g["darkness"]) if not g["DarkRoom"] else 0.0
        f.set_sky(np.asarray(sky["dome"]) * gain, sky["toward"], np.asarray(sky["key"]) * gain)
        self.response.mediums(f, rec, world, surface, solid, dream, wet)
        self.response.rear_field(f, bg, solid, surface, wet, gain)
        self.response.backdrop(f, sky_id, back, gain)
        rear = f.emission[VIEW].copy()
        glow, skipped, active = lamp_fields(f, rec, art, world, self.response, solid, surface)
        self.response.details(f, art, back, world, glow, opening[VIEW], dream, rec)
        self.intrinsic(f, world, art, glow)
        optical.owner = optical.material[VIEW]
        optical.water = optical.owner != 0
        optical.solid = solid[VIEW]
        optical.actor = surface[VIEW]
        optical.fall = self.falls[world]
        optical.front = np.zeros((H, W), bool)
        optical.surface = crest
        optical.dry, optical.bg = art, back
        optical.source = opening
        optical.fore = optical.sheet = optical.narrow = np.zeros_like(art)
        optical.veil = optical.fore[..., :3]
        composite = art[..., :3] + back[..., :3].astype("f4") * (1 - art[..., 3:4].astype("f4") / 255)
        dry = np.clip(np.rint(composite), 0, 255).astype("u1")
        det = SimpleNamespace(art=dry, actor=optical.actor, dye=optical.front, emission=glow)
        f.camera = camera_layers(Camera, optical, det)
        # Bind diagnostic views to the same inputs sent to the GPU.
        f.diag = SimpleNamespace(e=glow, ids=ids, world=world, back=sky_id, front=front,
                                 skipped=skipped, active=active, rear=rear, dry=dry, wet=optical.water,
                                 terrain=np.where(fg[VIEW] > 0, self.tile_mid[0, fg[VIEW]], self.tile_mid[1, bg[VIEW]]),
                                 actor=self.actors[world], solid=solid[VIEW], moving=moving[VIEW],
                                 unknown=self.unknown[ids], crest=crest, skyGain=gain, alpha=art[..., 3])
        return f
