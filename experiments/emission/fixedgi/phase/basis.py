"""Dual cubature for finite strips carrying five *integrated* phase moments."""

import numpy as np


def cubature(taps):
    # Use a full aperture for every angular node. Split one node in three
    # into two half strips for the spatial residual. This avoids interleaving
    # disjoint quarter-pixels at different angles (visible spokes at depth).
    angles = 3 * taps // 4
    z = (np.arange(angles) + 0.5) * (2 / angles) - 1
    angular = np.linalg.pinv(np.stack([np.ones(angles), z, (3 * z * z - 1) / 2]))
    spatial = np.linalg.pinv(np.stack([np.ones(taps // 4), z[1::3]]))
    rows = []
    for i, (p, a) in enumerate(zip((z + 1) / 2, angular)):
        if i % 3 == 1:
            # Equal and opposite corrections preserve total power and all
            # angular moments. Half-strip centroids are at x = +/- 1/2.
            b = spatial[i // 3]
            rows.append([*(a / 2), *(-b), p, 0, 0.5])
            rows.append([*(a / 2), *b, p, 0.5, 1])
        else:
            rows.append([*a, 0, 0, p, 0, 1])
    table = np.asarray(rows, "<f4")
    x = table[:, 6] + table[:, 7] - 1
    z = 2 * table[:, 5] - 1
    test = np.stack([np.ones(taps), z, (3 * z * z - 1) / 2, x, x * z])
    np.testing.assert_allclose(test @ table[:, :5], np.eye(5), atol=3e-7)
    return table


def constants(taps):
    shape = cubature(taps)
    rows = []
    for tap in shape:
        for half in np.split(tap, 2):
            rows.append("vec4(" + ",".join(f"{float(value):.10e}" for value in half) + ")")
    return (
        f"const int TAPS = {len(shape)};\n"
        "const vec4 cubature[2*TAPS] = vec4[](\n" + ",\n".join(rows) + ");\n"
    )
