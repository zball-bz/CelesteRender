"""Deterministic Vulkan beam regressions. No captures, textures, or old light fields."""

import numpy as np

from gi_runtime import run
from material import InterfaceField, MaterialFrame


def sheet(name, *, slope=0.0, bottom=False, exiting=False, grazing=False, curve=True, floor=None):
    """A uniform incident line, normal or 72 degrees from the normal."""
    f = MaterialFrame(name, 64, 40)
    p = f.pad
    direction = -1 if bottom else 1
    y = np.indices(f.transmission.shape)[0] - p
    under = bottom != exiting
    volume = y < 90 if under else y >= 90
    f.world[4] = 0.00035
    f.world[5] = [1.0, 0.0, 0.0, 0.0]
    a = np.deg2rad(72 if grazing else 0)
    f.set_sky(
        (0.0, 0.0, 0.0), direction=(np.sin(a), -direction * np.cos(a)), lobe=(1.0, 0.5, 0.25), exponent=256
    )
    f.opening[p + (95 if bottom else 84), :] = 1000.0
    f.interfaces = InterfaceField(volume.astype("u1"))
    if curve:
        f.interfaces.add(1, -1 if under else 1, 89 if under else 90, slope)
    if floor is not None:
        f.transmission[p + 112, :] = 0.0
        f.albedo[p + 112, :] = floor
    return f


def check():
    cases = [
        sheet("flat"),
        sheet("fused", curve=False),
        sheet("left", slope=0.65),
        sheet("right", slope=-0.65),
        sheet("bottom", slope=0.65, bottom=True),
        sheet("leaving", exiting=True),
        sheet("critical", exiting=True, grazing=True),
        sheet("entering", grazing=True),
        sheet("black-floor", slope=0.65, floor=0.0),
        sheet("white-floor", slope=0.65, floor=0.65),
        MaterialFrame("dark", 64, 40),
    ]
    results = {}
    for f, method, view, fields, _ in run(cases, ["beam-flat", "beam"], show_device=True):
        # Inspect the intermediate incident field, not an aesthetic display transform.
        if method == "beam-flat":
            control = fields
        elif f.name == "dark":
            assert not view.any() and not fields.any()
        else:
            if f.name in ("flat", "leaving", "fused"):
                np.testing.assert_array_equal(fields, control)
            if f.name in ("left", "right", "bottom"):
                assert np.max(abs(fields[5:10] - control[5:10])) > 0.01
                np.testing.assert_array_equal(fields[:5], control[:5])
            assert np.array_equal(fields[10, ..., 0], fields[10, ..., 1])
            results[f.name] = fields[:, 40:-40, 40:-40, 0].copy()

    def flux(name, plane, row):
        return float(results[name][plane, row, 110:210].mean())

    # Measured side flux; accept a small loss over the short path and FP16 rounding.
    for name in ("flat", "left", "right", "entering", "critical", "leaving"):
        incident = flux(name, 4, 89)
        reflection = flux(name, 8, 88)
        transmission = flux(name, 9, 93)
        ratio = (reflection + transmission) / incident
        assert 0.985 < ratio < 1.005, (name, ratio)
        if name == "flat":
            assert abs(reflection / incident - 1.0 / 49.0) < 0.002
        if name == "critical":
            assert transmission < 1.0e-5 and reflection > 0.98 * incident
        if name == "entering":
            assert transmission > 0.5 * incident
        print(f"{name:12} R={reflection / incident:.5f} T={transmission / incident:.5f}")

    # The same straight ray must not be transmitted twice (immediate / deferred).
    assert abs(flux("fused", 4, 93) - flux("flat", 9, 93)) < 0.002
    assert flux("fused", 9, 93) == 0.0
    assert flux("left", 6, 96) > 5 * flux("left", 7, 96)
    np.testing.assert_allclose(flux("left", 6, 96), flux("right", 7, 96), atol=0.001)
    np.testing.assert_allclose(flux("bottom", 8, 86), flux("left", 9, 93), atol=0.002)
    # Refraction must feed a subsequent diffuse hit. A sealed row must not leak.
    for key in ("black-floor", "white-floor"):
        assert not results[key][:10, 113:].any()
    assert flux("white-floor", 8, 108) > flux("black-floor", 8, 108) + 0.05

    # Sides of a pool are handled by the x-axis permutation, not a top-only scan.
    f = MaterialFrame("side", 64, 40)
    f.world[4] = 0.00035
    f.opening[:, f.pad + 155] = 1000.0
    f.set_sky((0.0, 0.0, 0.0), direction=(-1.0, 0.0), lobe=(1.0, 0.5, 0.25), exponent=256)
    f.interfaces = InterfaceField((np.indices(f.opening.shape)[1] >= f.pad + 160).astype("u1"))
    _, _, _, h, _ = next(run([f], ["beam"]))
    assert h[2, 130, 205, 0] > 0.9
    assert 0.015 < h[6, 130, 198, 0] / h[2, 130, 199, 0] < 0.025
    print("Beam checks passed")


if __name__ == "__main__":
    check()
