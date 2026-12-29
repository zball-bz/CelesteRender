"""Deterministic native fixtures. No legacy importer, traces or assets."""

import numpy as np

from material import InterfaceField, MaterialFrame


def extra(pad=64, guard=40):
    y, x = np.indices((180 + 2 * pad, 320 + 2 * pad))
    f = MaterialFrame("point", pad, guard)
    f.body[f.visible][90, 160] = (1.0, 0.5, 0.25)
    yield f

    f = MaterialFrame("corner", pad, guard, (-135, 245))
    f.body[f.visible][74:93, 110:125] = (1.3, 0.7, 1.1)
    f.transmission[:, pad + 159] = 0
    f.transmission[pad + 60, pad + 159] = -1
    f.transmission[pad + 116, pad + 54 :] = 0
    f.albedo[:] = (0.4, 0.25, 0.1)
    yield f

    f = MaterialFrame("mixed", pad, guard, (-203, -53))
    f.set_sky((0.45, 0.4, 0.3), (0.9, -0.4), (0.45, 0.4, 0.3), 64, (0.1, 0.02, 0.02), (0.8, 0.35, 0.03))
    f.opening[4:46, :] = 0.9
    f.directed[16:61, :] = 0.75
    wall = (x % 41 < 4) & (y % 73 < 56)
    f.transmission[wall] = 0.0
    f.albedo[wall] = (0.35, 0.42, 0.27)
    f.emission[wall & (y % 17 == 0)] = (1.3, 2.3, 0.1)
    water = ~wall & (y > pad + 75)
    f.extinction[water] = (0.021, 0.0095, 0.0063)
    f.albedo[water] = (0.1, 0.45, 0.2)
    f.excitation[::9, ::17] = 1.25
    f.body[f.visible][32:39, 32:39] = (2.1, 0.2, 0.4)
    f.lobe((1, 0))[f.visible][70:73, 165:167] = (0.1, 4.3, 1.2)
    f.lobe((0, -1))[f.visible][145:148, 220:223] = (0.2, 0.9, 1.1)
    f.interfaces = InterfaceField((y >= 75 + pad).astype("u1"))
    f.interfaces.add(1, 1, 75, 0.12 * np.sin(np.arange(x.shape[1]) * 0.08))
    f.host[:] = ((x // 5 + y // 13) % 4).astype("u1")
    f.skin.fill(8)
    yield f

    f = MaterialFrame("outer", pad, guard)
    f.body[pad + 74 : pad + 107, : min(pad, 15)] = (2.3, 0.7, 1.2)
    f.body[: min(pad, 4), pad + 16 : pad + 271] = (1, 2, 1)
    yield f

    f = MaterialFrame("smoke", pad, guard, (51, 39))
    f.extinction[:] = (0.015, 0.008, 0.004)
    f.albedo[:] = (0.45, 0.36, 0.22)
    f.body[f.visible][67:92, 129:153] = (1.2, 0.6, 0.3)
    f.transmission[pad + 35 : pad + 145, pad + 200] = 0.35
    yield f

    f = MaterialFrame("glass", pad, guard, (1021, -96))
    f.set_sky((1.0, 0.9, 0.8))
    f.opening[: pad + 60] = 0.7
    row = pad + 63 + np.rint(np.sin((x[0] - pad) * 0.12) * 4).astype("i4")
    f.extinction[y >= row] = (0.021, 0.0095, 0.0063)
    f.interfaces = InterfaceField((y >= row).astype("u1"))
    f.interfaces.add(1, 1, row - pad, np.gradient(row.astype(float)))
    yield f

    f = MaterialFrame("random", pad, guard, (-71, -98))
    rng = np.random.default_rng(169)
    f.normal[:] = rng.integers(0, 256, f.normal.shape, dtype="u1")
    f.host[:] = rng.integers(0, 3, x.shape, dtype="u1")
    f.skin[:] = rng.random(x.shape) * 12
    f.transmission[rng.random(x.shape) > 0.4] = 0.0
    f.extinction[:] = rng.random(f.extinction.shape) * 0.04
    f.emission[:] = rng.random(f.emission.shape) * (rng.random(x.shape) > 0.75)[..., None]
    f.albedo[:] = rng.random(f.albedo.shape) * 0.7
    f.excitation[:] = rng.random(x.shape) * 0.6
    f.body[:] = rng.random(f.body.shape) * 0.04
    yield f
