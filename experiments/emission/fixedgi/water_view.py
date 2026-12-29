"""Optical display of a refractive material, after the transport solve.

The captured interface geometry is rasterized into one small row per curve.
Both propagation signs then use fixed-size prefix scans/gathers. No player
light cache, depth march per pixel, or beam traversal per pool.
"""

from types import SimpleNamespace

import numpy as np
from scipy.ndimage import gaussian_filter1d

COATING_YIELD = 0.82
W, H = 320, 180
Y, X = np.indices((H, W), dtype="i4")


def run_length(labels):
    """Number of consecutive identical cells ending here in each column."""
    row = np.arange(labels.shape[0], dtype="i4")[:, None]
    start = np.zeros_like(labels, "i4")
    start[1:] = np.where(labels[1:] != labels[:-1], row[1:], 0)
    return row + 1 - np.maximum.accumulate(start, axis=0)


def curves(s, sign):
    pad = (s.material.shape[1] - W) // 2
    count = len(s.info["bodies"]) + 1
    height = np.full((count, W + 2 * pad), -sign * 1.0e4, "f4")
    active = np.zeros_like(height, bool)
    for b in s.interfaces:
        if b.sign == sign:
            height[b.index] = b.y
            active[b.index] = b.active
    span = np.s_[:, pad : pad + W]
    slope = np.gradient(gaussian_filter1d(height, 1.25, axis=1), axis=1)
    return height[span], active[span], slope[span]


def interface_samples(s):
    """Visible wet/dry crossings, including the halo and underside tension."""
    pad = (s.material.shape[1] - W) // 2
    x = np.arange(W + 2 * pad)
    for b in s.interfaces:
        h = np.ceil(b.y - 0.5).astype("i4") - int(b.sign < 0)
        row = (h + pad).clip(0, H + 2 * pad - 1)
        air = (row - b.sign).clip(0, H + 2 * pad - 1)
        active = b.active & (row == h + pad) & (air == row - b.sign)
        active &= (s.material[row, x] == b.index) & (s.material[air, x] == 0)
        active &= (s.grid[air, x, 1] & 1) == 0
        yield b, h, np.gradient(gaussian_filter1d(b.y, 1.25)), active


def write_interface(s, prefix):
    """Capture adapter: two heights per connected refractor and column."""
    from material import InterfaceField

    field = InterfaceField(s.material)
    for b, h, slope, active in interface_samples(s):
        field.add(b.index, b.sign, h, slope, active)
    field.write(prefix)


def layer(m, s, sign):
    h, active, slope = curves(s, sign)
    x = np.arange(W)
    owner = s.owner
    labels = np.arange(len(h))[:, None]
    y0 = np.ceil(h - 0.5).astype("i4") - int(sign < 0)
    dry = (y0 - sign).clip(0, H - 1)
    first = y0.clip(0, H - 1)
    slot = active & (first == y0) & (dry == y0 - sign)
    slot &= (owner[first, x] == labels) & (owner[dry, x] == 0) & ~s.solid[dry, x]
    # Preserve the captured one-pixel crest even if it lies on the dry side.
    for off in range(-2, 3):
        yy = y0 + off
        ok = active & (yy >= 0) & (yy < H) & (np.abs(yy + 0.5 - h) < 2.0)
        b, col = np.nonzero(ok)
        m.slope[yy[b, col], col] = slope[b, col]

    sid = owner, X
    d = sign * (Y + 0.5 - h[sid])
    nearer = (owner != 0) & (d >= -0.01) & (d < m.depth)
    m.depth[nearer] = d[nearer].clip(min=0.0)
    # Contiguous wet and dry spans. A bank, floor, actor or another pool
    # cannot become a transparent shortcut for a reflected sample.
    water = owner[::sign]
    toward = run_length(water)[::sign]
    away = run_length(water[::-1])[::-sign]
    clear = (owner == 0) & ~s.solid
    span = run_length(clear[::sign])[::sign][dry, x]
    depth = (Y - y0[sid]) * sign
    joined = (depth >= 0) & (depth < toward)
    shift = np.rint(np.clip(1.12 * d * slope[sid] * sign, -5, 5)).astype("i4")
    sx = (X + shift).clip(0, W - 1)
    edge = owner, sx
    unbroken = np.cumsum(~slot, axis=1)
    step = np.floor(1.20 * d + 0.5).astype("i4")
    sy = y0[edge] - sign * (1 + step)
    target = sy.clip(0, H - 1)
    safe = nearer & joined & slot[sid] & slot[edge] & (unbroken[sid] == unbroken[edge])
    safe &= (target == sy) & (X + shift == sx) & (owner[target, sx] == 0)
    safe &= (step <= span[edge]) & (depth < 36) & s.water & ~s.actor & ~s.fall
    fade = np.maximum(0.0, 1.0 - d / 36.0) ** 2
    fade *= np.clip(0.5 * (span[edge] + 1.0 - step), 0.0, 1.0)
    fade *= np.clip((toward + away - 1) / 14.0, 0.20, 1.0) ** 2
    margin = np.minimum.reduce((target + 1, H - target, sx + 1, W - sx))
    fade *= np.clip(margin / 6.0, 0.0, 1.0) ** 2
    m.mx[safe], m.my[safe] = sx[safe], target[safe]
    m.reflection[nearer] = 0.0
    m.reflection[safe] = fade[safe]


def display(c, s, d, v, field):
    g = (field.shape[2] - W) // 2
    vertical = field[:, g : g + H, g : g + W]
    if len(vertical) == 2:  # Independent legacy controls have no excitation detector.
        vertical = np.pad(vertical, ((0, 3), (0, 0), (0, 0)))
    incident = v[..., :3].sum(0)
    zeros = lambda: np.zeros((H, W), "f4")
    m = SimpleNamespace(
        incident=incident,
        waterlight=c.signal(incident),
        slope=zeros(),
        depth=np.full((H, W), 1.0e4, "f4"),
        reflection=zeros(),
        mx=X.copy(),
        my=Y.copy(),
        # The legacy display expects a shaft mask. Never feed it the
        # game's decorative diagonal ray mesh: light comes from GI.
        ray=zeros(),
        flux=zeros(),
        stripes=zeros(),
    )
    for sign in (1, -1):
        layer(m, s, sign)
    m.depth[~s.water] = 0.0
    m.flux = vertical[3]
    m.stripes = np.clip(vertical[3] - vertical[4], -0.5, 1.8)
    base = c.body_world(s, d, v, c.DEFAULT)
    # Fluorescent volume response is fed by the live fourth component
    # of the same incident field, never a source-specific irradiance map.
    # Coating conversion efficiency (no contribution to transport).
    excitation = COATING_YIELD * vertical[2]
    response = np.repeat(excitation[..., None], 3, axis=2)
    image, _, _ = c.shade_water(s, d, base, m, response[None], {**c.DEFAULTS, "rays": 0.0, "power": 1.0})
    if not np.isfinite(image).all() or image.min() < -1.0e-5:
        raise ValueError("Invalid optical display")
    return s.compose(c.knee(image, k=0.61))
