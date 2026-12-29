"""Build direction tables in world pixels. No room or image input."""

import math
from functools import lru_cache

import numpy as np


@lru_cache(None)
def periods(order, limit):
    # Opposite parity avoids rays passing exactly through a lattice corner.
    candidates = [
        (math.atan2(p, q), p, q)
        for q in range(1, limit + 1)
        for p in range(q)
        if (p + q) % 2 and math.gcd(p, q) == 1 and p + q <= 31
    ]
    candidates.sort()
    nodes = []
    for i in range(order):
        theta = (i + 0.5) * math.pi / (4 * order)
        best = min(candidates, key=lambda point: abs(theta - point[0]))
        candidates.remove(best)
        nodes.append(best)
    nodes.sort()
    angles = np.array([v[0] for v in nodes])
    edges = np.r_[0, 0.5 * (angles[1:] + angles[:-1]), math.pi / 4]
    weights = np.diff(edges) / (2 * np.pi)
    return [(p, q, weight) for (_, p, q), weight in zip(nodes, weights)]


def steps(q, p):
    """Each endpoint is also the first pixel of the next period."""
    x = y = 0
    for _ in range(q + p):
        xx = (2 * x + 1) * p
        yy = (2 * y + 1) * q
        assert xx != yy
        axis = int(xx > yy)
        at = ((x + 0.5) / q if not axis else (y + 0.5) / p) * math.hypot(q, p)
        if axis:
            y += 1
        else:
            x += 1
        yield x, y, axis, at
    assert (x, y) == (q, p)


def orient(v, b):
    x, y = v
    if b & 1:
        x = -x
    if b & 2:
        y = -y
    return (y, x) if b & 4 else (x, y)


def table(order, limit):
    # 32*16 bytes per ray slot. First two records hold the direction
    # and period metadata. Others hold the centre-to-interface offsets.
    out = np.zeros((8 * order, 34, 4), "<f4")
    for d, (p, q, w) in enumerate(periods(order, limit)):
        for b in range(8):
            at = d * 8 + b
            x, y = orient((q, p), b)
            length = math.hypot(q, p)
            out[at, 0] = (x / length, y / length, length, w)
            out[at, 1].view("i4")[:] = [x, y, q + p, 0]
            for j, (i, k, a, t) in enumerate(steps(q, p)):
                dx, dy = orient((i, k), b)
                nx, ny = orient((1 - a, a), b)
                side = 0 if nx > 0 else 1 if nx < 0 else 2 if ny > 0 else 3
                out[at, 2 + j].view("i4")[:3] = (dx, dy, side)
                out[at, 2 + j, 3] = t
    assert abs(out[:, 0, 3].sum() - 1) < 1e-5
    return out


if __name__ == "__main__":
    for n, q in [(4, 7), (6, 10), (8, 13), (12, 17)]:
        print(n, [(p, q) for p, q, _ in periods(n, q)])
        table(n, q)
