"""One angular grid for 2D air and water. x momentum squared is in ninths."""

import numpy as np

from projection import RATES


def reduced_spectrum():
    """Refit the four legacy poles, not RGB values from the finished scene.

    The two shared rates balance fit error for the original aperture and
    surface profiles. Fit the integral for a sheet and the value for a
    boundary. A localized source has an additional 1/r Green function.
    """
    d = np.arange(0.5, 384.5)[:, None]
    rates = np.array([0.00438, 0.046])
    a = np.exp(-d * RATES)
    b = np.exp(-d * rates)
    tables = {"sheet": (1 - a, 1 - b, 0.72), "boundary": (a, b, 0.84), "local": (a, b, 1.0)}
    glsl = ["const vec2 liveRates = vec2(" + ", ".join(map(str, rates)) + ");"]
    for name, (target, basis, exponent) in tables.items():
        weight = (1 + d) ** (-exponent / 2)
        coeff = np.linalg.lstsq(basis * weight, target * weight, rcond=None)[0]
        rows = ["vec4(" + ", ".join(map(str, row.round(9))) + ")" for row in coeff]
        glsl.append("const vec4 " + name + "Fit[2] = vec4[](" + ", ".join(rows) + ");")
    return "\n".join(glsl)


def constants():
    # At a face, dPhi = L cos(theta) dtheta ds. Integrate T against projected
    # angle, not theta. Tangential momentum p has the same measure on each side.
    pts, weights = np.polynomial.legendre.leggauss(48)
    edges = np.arcsin(np.sqrt(np.arange(10) / 9.0))
    theta = edges[:-1, None] + np.diff(edges)[:, None] * (pts + 1.0) / 2.0
    a = np.cos(theta)
    b = np.sqrt(1.0 - (0.75 * np.sin(theta)) ** 2)
    rs = (0.75 * a - b) / (0.75 * a + b)
    rp = (a - 0.75 * b) / (a + 0.75 * b)
    trans = ((1.0 - 0.5 * (rs * rs + rp * rp)) * a @ weights) / (a @ weights)

    # Each quadrant has 9 (air) or 16 (water) cells. A horizontal refraction
    # preserves the index, a vertical one shifts it by 7, reflection flips a sign.
    geom = np.zeros((32, 4))
    for start, m in [(0, 9), (16, 16)]:
        t = np.arange(m + 1) / m
        wy = np.diff(np.sqrt(t))
        wx = wy[::-1]
        cross = np.minimum(wx, wy)
        if m % 2:
            # Integral of min(sin, cos) in the one bin straddling 45 degrees.
            cross[m // 2] = 2.0 * (np.sqrt(t[m // 2 + 1]) - np.sqrt(0.5))
        length = np.diff(np.arcsin(np.sqrt(t))) / (wx + wy)
        geom[start : start + m] = np.stack((wx, wy, cross, length), axis=1)

    def fmt(xs):
        return ", ".join(str(round(float(x), 10)) for x in xs)

    vectors = ",\n".join("vec4(" + fmt(row) + ")" for row in geom)
    return (
        "const float transmission[16] = float[](" + fmt(np.pad(trans, (0, 7))) + ");\n"
        "const vec4 geometry[32] = vec4[](\n" + vectors + ");\n"
    )
