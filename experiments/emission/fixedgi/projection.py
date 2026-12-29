"""Compile the legacy soft-source convention into a material spectrum.

This projection is only for replaying older files. Native texels specify
their own emission and do not need an analytic source or a light list.
The exponential basis includes the Green function of free 2-D transport,
1/(2 pi r). Individual coefficients can be negative: they are not lights.
"""

import numpy as np

RATES = np.array([0.00267023, 0.01695686, 0.06641535, 0.220], "f8")


def projection():
    # The central cell is integrated, not sampled as a singular point.
    r = np.r_[
        0.01,
        0.125,
        0.25,
        0.45,
        0.65,
        np.linspace(1, 8, 25),
        np.linspace(8, 32, 28),
        np.linspace(32, 115, 35),
        np.linspace(116, 320, 20),
    ]
    w = (r + 1.0) ** 0.65
    basis = np.exp(-r[:, None] * RATES) / r[:, None]
    solve = np.linalg.pinv(basis * w[:, None]) * w
    table = np.zeros((len(r), 2, 4), "<f4")
    table[:, 0, 0] = r
    table[:, 1] = solve.T
    return table
