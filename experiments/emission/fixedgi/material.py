"""Native 2-D optical G-buffer. The complete transport input contains no
lamp records, owner map, visible image or game-specific material flags.
Coordinates use the 320x180 world viewport plus a configurable guard.
"""

import numpy as np

from gi_runtime import MAX, G, H, P, W
from projection import RATES


class InterfaceField:
    """Geometry of any connected 2-D refractor, independent of emitter identity.

    Each region can have two interfaces per column, entered from above or
    below. Split disconnected spans into different regions. Zero is exterior.
    Height values are world pixels relative to the visible top, not the halo.
    """

    def __init__(self, labels, eta=0.75, slope=0.30 / 0.70, background=0.0095, loss=0.024):
        pad = (labels.shape[1] - W) // 2
        if not (0 <= pad <= MAX and labels.shape == (H + 2 * pad, W + 2 * pad)):
            raise ValueError("Bad interface canvas size")
        if labels.dtype.kind not in "ui" or labels.min() < 0 or labels.max() > 255:
            raise ValueError("Use optical region numbers 0..255")
        self.params = np.array([eta, slope, background, loss], "<f4")
        if not np.isfinite(self.params).all() or not 0 < eta <= 1 or min(background, loss) < 0:
            raise ValueError("Invalid refraction parameters")
        width = W + 2 * MAX
        self.labels = np.zeros((H + 2 * MAX, width), "<u4")
        self.cut = MAX - pad
        self.width = W + 2 * pad
        self.labels[self.cut : self.cut + H + 2 * pad, self.cut : self.cut + self.width] = labels
        self.edge = np.zeros((2, 256, width, 2), "<f2")

    def add(self, region, sign, first, gradient, active=True):
        if sign not in (-1, 1) or not 0 < region < 256:
            raise ValueError("Bad entry orientation or optical region")
        y, dh, live = [np.broadcast_to(q, (self.width,)) for q in (first, gradient, active)]
        live = live.astype(bool) & (y >= -MAX) & (y < H + MAX)
        if not np.isfinite(dh[live]).all() or np.any(abs(dh[live]) > 65504):
            raise ValueError("Invalid interface slope")
        target = self.edge[int(sign < 0), region, self.cut : self.cut + self.width]
        target[live, 0] = (y + MAX + 1)[live]
        target[live, 1] = dh[live]

    def write(self, prefix):
        with prefix.with_suffix(".interface").open("wb") as out:
            self.params.tofile(out)
            self.labels.tofile(out)
            self.edge.tofile(out)


class MaterialFrame:
    # The offline reader's raw D/B and incident-flux output format.
    model = 2

    def __init__(self, name="native", pad=64, guard=64, origin=(0, 0)):
        if not 0 <= guard <= pad <= MAX or guard % 4:
            raise ValueError("Require 0 <= guard <= pad <= 96; guard must be a multiple of four")
        self.name, self.pad, self.guard, self.origin = name, pad, guard, origin
        shape = (H + 2 * pad, W + 2 * pad)
        self.visible = np.s_[pad : pad + H, pad : pad + W]
        cells = np.zeros((*shape, 4, 4), "<f4")
        self.extinction = cells[..., 0, :3]
        self.transmission = cells[..., 0, 3]
        self.transmission.fill(-1.0)  # volume, not a hard interface
        self.albedo = cells[..., 1, :3]
        self.opening = cells[..., 1, 3]
        self.emission = cells[..., 2, :3]
        self.excitation = cells[..., 2, 3]
        self.body = cells[..., 3, :3]
        self.directed = cells[..., 3, 3]
        self.host = np.zeros(shape, "u1")
        self.skin = np.full(shape, 2.4, "<f4")
        self.normal = np.full((H, W, 4), 128, "u1")
        self._cells = cells
        self._lobes = {}
        self.interfaces = None
        # Rows match World in optics.glsl. A finite-range directional
        # profile, if enabled, requires a narrow (cos^64 or tighter) lobe.
        self.world = np.array(
            [
                [0, 0, 0, 0],
                [0, 0, 0, 0],
                [0, 0, 0, 0],
                [1, 0, 64, 20.13150832],
                RATES,
                [0.19348003, 0.44483471, 0.36168526, 0],
                [0.53197157, 0.43797196, 0.03005647, 0],
                [0.53197157, 0.43797196, 0.03005647, 0],
                [0, 0, 0, 0],
                [1.0, 2.0**-20, 1.0, 0.0],
            ],
            "<f4",
        )

    def set_sky(
        self,
        dome,
        direction=(1.0, 0.0),
        lobe=(0.0, 0.0, 0.0),
        exponent=8,
        gradient=(0.0, 0.0, 0.0),
        distant=(0.0, 0.0, 0.0),
        range_px=40.0,
    ):
        """Apply environment radiance at open texels, not a constant ambient term."""
        import math

        if exponent <= 0 or range_px <= 0 or np.linalg.norm(direction) == 0:
            raise ValueError("Invalid light distribution")
        v = np.asarray(direction) / np.linalg.norm(direction)
        normalization = (
            2
            * math.sqrt(math.pi)
            * math.exp(math.lgamma(1 + exponent / 2) - math.lgamma(0.5 + exponent / 2))
        )
        self.world[0, :3] = dome
        self.world[1, :3] = gradient
        self.world[2, :3] = lobe
        self.world[3] = [*v, exponent, normalization]
        self.world[8, :3] = distant
        self.world[9, 2] = 40.0 / range_px

    def write_interface(self, prefix):
        if self.interfaces is not None:
            self.interfaces.write(prefix)

    def lobe(self, normal):
        """Select a cardinal cosine lobe. Use body/emission for isotropic light."""
        idx = 1 + [(1, 0), (-1, 0), (0, 1), (0, -1)].index(tuple(normal))
        if idx not in self._lobes:
            self._lobes[idx] = np.zeros_like(self.emission)
        return self._lobes[idx]

    def write_material(self, prefix):
        if not np.isfinite(self.world).all() or not np.isfinite(self._cells).all():
            raise ValueError("Non-finite material value")
        if np.any(self.world[4] <= 0) or np.any(self.world[9, :3] <= 0):
            raise ValueError("Nonpositive attenuation or unit scale")
        if np.any(self.world[8]) and self.world[3, 2] < 64:
            raise ValueError("A finite-range lobe must have exponent >= 64")
        if abs(np.linalg.norm(self.world[3, :2]) - 1) > 0.00001:
            raise ValueError("Environment direction must be normalized")
        if self._cells.max() > 65504 or not np.isfinite(self.skin).all():
            raise ValueError("Unrepresentable material")
        if np.any(self.skin < 0) or np.any(self.skin > 12.75):
            raise ValueError("Skin depth outside the packed range")
        if np.any((self.transmission < 0) & (self.transmission != -1)) or np.any(self.transmission > 1):
            raise ValueError("Invalid material transmission")
        if (
            any(
                np.any(a < 0)
                for a in (
                    self.extinction,
                    self.albedo,
                    self.emission,
                    self.body,
                    self.opening,
                    self.directed,
                    self.excitation,
                )
            )
            or self.albedo.max() > 1
        ):
            raise ValueError("Negative optical data or gain above unity")
        canvas = np.zeros((H + 2 * MAX, W + 2 * MAX, 4, 4), "<f2")
        s = MAX - self.pad
        region = np.s_[s : canvas.shape[0] - s, s : canvas.shape[1] - s]
        dst = canvas[region]
        dst[:] = self._cells
        dst[..., 1, :3] *= (1.0 - np.maximum(0.0, self.transmission))[..., None]
        with prefix.with_suffix(".material").open("wb") as out:
            self.world.tofile(out)
            canvas.tofile(out)
        if self._lobes:
            atlas = np.zeros((5, 3, *canvas.shape[:2], 4), "<i4")
            unit = 2 * np.pi * self.world[9, 0] * self.world[9, 1]
            for face, layer in self._lobes.items():
                if np.any(layer < 0) or not np.isfinite(layer).all():
                    raise ValueError("Invalid lobe radiance")
                proj = np.moveaxis(layer, 2, 0)[..., None] * (self.world[7] / unit)
                if np.max(abs(proj)) >= 2.0**31:
                    raise ValueError("Lobe exceeds fixed-point range")
                atlas[face, :, region[0], region[1], :] = np.rint(proj).astype("<i4")
            np.moveaxis(atlas, -1, 0).copy(order="C").tofile(prefix.with_suffix(".angular"))
        # Surface normal/roughness is a detector input, not part of transport.
        view = np.zeros(4 * P + 2 * G + 16, "<u4")
        view[P : 2 * P].view("u1").reshape(H, W, 4)[:] = self.normal
        controls = view[2 * P : 3 * P].view("u1").reshape(H, W, 4)
        controls[..., 0] = self.host[self.visible]
        controls[..., 3] = np.rint(self.skin[self.visible] * 20).astype("u1")
        view.tofile(prefix.with_suffix(".scene"))
