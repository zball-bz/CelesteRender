"""Native HDR camera regressions. No captured gameplay, decoder or grade table."""

import numpy as np

from beam_check import sheet
from gi_runtime import H, P, W, run_hdr
from material import MaterialFrame


def camera(f):
    # Exercise the packed camera ABI directly, with a one-to-one view.
    data = np.zeros((H, W, 12), "<u4")
    index = np.arange(P, dtype="<u4").reshape(H, W)
    data[..., 1] = index | (index << 16)
    f.write_camera = lambda prefix: data.tofile(prefix.with_suffix(".camera"))
    return data


def expected_code(rgb):
    peak = rgb.max(axis=-1, keepdims=True)
    exposed = rgb * (0.20 / (0.02 + peak)) ** 0.14
    p = exposed.max(axis=-1, keepdims=True)
    h = np.maximum(0.0, p - 0.61)
    v = exposed * (1.0 - h**2 / np.maximum(1e-12, p * (0.39 + h)))
    code = np.where(v <= 0.0031308, 12.92 * v, 1.055 * v ** (1 / 2.4) - 0.055)
    return np.rint(255 * code)


def check():
    # Emission-only HDR ramp and an opaque black opening in front of a
    # bright background. No value should enter a power function below zero.
    ramp = MaterialFrame("ramp", 64, 64)
    a = camera(ramp)
    levels = np.array([0.0, 0.001, 0.04, 0.18, 0.61, 1.0, 2.0, 4.0, 12.0])
    rgb = levels[:, None] * [1.0, 0.5, 0.125]
    a.view("<f4")[0, : len(rgb), 8:11] = rgb / 0.64
    a[1, 0, 0] = 64  # opening
    a[1, 0, 2:4] = (0xFF000000, 0x00FFFFFF)
    a.view("<f4")[2, 0, 8:11] = 4.0
    a[2, 0, 4] = 0xFF000000  # opaque foreground, not a shadow in the field
    a[3, 0, 4:6] = (0x80002020, 0x00202000)  # premultiplied over, then additive

    # Vary the incident line across both a pool boundary and a one-pixel
    # obstruction within one pool. Neither can be skipped by a longer tap.
    water = sheet("water", slope=0.45)
    power = water.opening[water.pad + 84]
    power[::5] *= 0.1
    b = camera(water)
    y, x = np.indices((H, W))
    wet = y >= 90
    actor = wet & (x == 160)
    b[wet, 0] = 1 | 128 | (1 << 8)
    b[wet & (x >= 80), 0] = 1 | 128 | (2 << 8)
    b[actor, 0] = 1 | 2 | (2 << 8)
    b.view("<f4")[wet, 6] = y[wet] - 89.5
    dark = MaterialFrame("black", 64, 40)
    camera(dark)

    _, _, v0, h0, _, off = next(run_hdr([water], focus=0))
    assert not off.exchange.any()
    for f, _, v, h, _, out in run_hdr([ramp, water, dark], focus=2.5, show_device=True):
        if f is ramp:
            np.testing.assert_allclose(out.linear[0, : len(rgb)], rgb, atol=1e-6)
            np.testing.assert_allclose(out.srgb[0, : len(rgb)], expected_code(rgb), atol=1)
            assert (np.diff(out.srgb[0, : len(rgb), 0].astype(int)) > 0).all()
            assert not out.linear[1, 0].any() and not out.srgb[1, 0].any()
            assert out.linear[2, 0].min() > 1 and not out.srgb[2, 0].any()
            combined = (np.array([32, 64, 32]) / 255 + 0.055) / 1.055
            np.testing.assert_allclose(out.srgb[3, 0], expected_code(combined**2.4), atol=1)
        elif f is water:
            np.testing.assert_array_equal(v, v0)
            np.testing.assert_array_equal(h, h0)
            np.testing.assert_array_equal(out.scattering, off.scattering)
            assert not out.exchange[~wet | actor].any()
            np.testing.assert_allclose(out.linear - off.linear, out.exchange, atol=2e-6)
            for part in (x < 80, (x >= 80) & (x < 160), x > 160):
                values = out.exchange[wet & part]
                assert np.max(abs(values)) > 1e-5
                np.testing.assert_allclose(values.sum(0, dtype="f8"), 0.0, atol=2e-6)
            donor = out.exchange @ [0.21, 0.72, 0.07] + 0.65 * out.scattering
            assert donor.min() >= -1e-6
        else:
            assert not out.srgb.any() and not out.linear.any()
            assert not out.exchange.any() and not out.scattering.any()
    print("HDR: exposure, overlays, pool isolation, conservation and black-frame reset passed")


if __name__ == "__main__":
    check()
