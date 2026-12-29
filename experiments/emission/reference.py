"""Sparse, independent CPU oracle for the Vulkan direct path. No feedback from the image."""

import math
from itertools import pairwise

import numpy as np


def segment_transfer(p, delta, material, attached):
    """Split the full segment at sorted grid-plane crossings instead of stepping a GPU DDA."""
    x, y = p
    dx, dy = map(float, np.floor(128 * np.array(delta) + 0.5) / 128)
    length = math.hypot(dx, dy)
    if not length:
        return 1.0
    cuts = {0.0, 1.0}
    for k in (abs(dx), abs(dy)):
        for i in range(math.ceil(k)):
            if i + 0.5 < k:
                cuts.add((i + 0.5) / k)
    times = sorted(cuts)
    inside = bool(material[y, x, 1] & 1)
    skin, loss, gate, span = 0.0, 0.0, 1.0, 1.0
    for t0, t1 in pairwise(times):
        step = (t1 - t0) * length
        if step <= 1e-5:
            continue
        t = (t0 + t1) * 0.5
        i, j = math.floor(x + dx * t + 0.5), math.floor(y + dy * t + 0.5)
        _, flags, tau, _ = map(int, material[j, i])
        if inside and flags & 1:
            skin += step
            continue
        inside = False
        if flags & 1:
            span = min(span, tau / 255.0)
        else:
            gate *= span
            span = 1.0
        if flags & 2:
            if not attached:
                loss += step * 0.60
        elif flags & 4:
            loss += step * 0.015
        elif flags & 8:
            loss += step * 0.14
        if gate * span < 0.00005 or loss > 10:
            return 0.0
    z = 1.67834699 * skin / max(0.05, int(material[y, x, 3]) / 20)
    return gate * span * (1 + z) * math.exp(-z - loss)


def direct_at(x, y, planes, taps):
    rgb = planes[0, y, x, :3].astype(float) / 255
    A = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    nx, ny, height, r = map(int, planes[3, y, x])
    nx = (nx - 128) / 127
    ny = (ny - 128) / 127
    normal = np.array([nx, ny, math.sqrt(max(0.001, 1 - nx * nx - ny * ny))])
    normal /= np.linalg.norm(normal)
    rough = max(0.12, r / 255.0)
    material = planes[4]
    idx, flags, _, _ = map(int, material[y, x])
    out = np.zeros(3)
    for tap in taps.astype(float):
        px, py, reach, radius, red, green, blue, attached, fx, fy, _, _ = tap
        dx, dy = px - x, py - y
        d2 = dx * dx + dy * dy
        if d2 >= reach * reach:
            continue
        angular = 1 if fx == 0 and fy == 0 else -(dx * fx + dy * fy) / math.sqrt(max(1.0, d2))
        if angular <= 0:
            continue
        trans = segment_transfer((x, y), (dx, dy), material, bool(attached))
        if not trans:
            continue
        win = (1 - d2 / reach**2) ** 2
        I = np.array([red, green, blue]) * angular * trans * win / math.sqrt(d2 + radius**2)
        L = np.array([dx, dy, max(2, 6 + radius * 2.6 - 3.8 * height / 255)])
        L /= np.linalg.norm(L)
        h = L + [0, 0, 1]
        h /= np.linalg.norm(h)
        nl, nv, nh = max(normal @ L, 0), max(normal[2], 0.03), max(normal @ h, 0)
        D = rough**4 / max(math.pi * (nh * nh * (rough**4 - 1) + 1) ** 2, 0.00001)
        k = (rough + 1) ** 2 / 8
        G = (nv / (nv * (1 - k) + k)) * (nl / (nl * (1 - k) + k))
        F = (0.12 if idx == 3 else 0.039) + 0.95 * max(0, 1 - h[2]) ** 5
        spec = min(0.24, D * G * F / (4 * nv)) * min(1, max(0.025, 2.7 * math.sqrt(max(A))))
        out += I * (spec + A * (0.19 + 0.81 * nl))
    return out * (1 if flags & 16 else 0.72)


def compare(planes, taps, field):
    """Sample visible receivers and predicted shadow pixels for each source field."""
    active = (planes[4, ..., 1] & 48) != 0
    lit = field[0].max(2) > 0.0001
    samples = []
    for region, n in [(active & lit, 14), (active & ~lit, 7)]:
        coords = np.argwhere(region)
        if len(coords):
            samples.extend(coords[np.linspace(0, len(coords) - 1, min(len(coords), n), dtype=int)])
    peak = 0.0
    for y, x in samples:
        reference = direct_at(int(x), int(y), planes, taps)
        actual = field[0, y, x].astype(float)
        error = float(np.max(np.abs(reference - actual) / (1 + np.abs(reference))))
        if error > 0.001:
            raise AssertionError((int(x), int(y), actual.tolist(), reference.tolist()))
        peak = max(peak, error)
    return len(samples), peak
