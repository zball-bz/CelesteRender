"""Numerical regressions for the phase-space path. No game or capture required."""

from types import SimpleNamespace

import numpy as np

from beam_check import sheet
from gi_runtime import G, H, MAX, P, W, run, run_hdr
from hdr_check import camera
from material import InterfaceField, MaterialFrame

RADIUS = 14
FOCUS = 24
SURFACE = 64
CENTER = 160


def lens(name, exponent=256, *, thickness=None, eta=0.75, curved=True):
    """A pixelated Snell lens focusing a vertical beam at a prescribed depth."""
    f = MaterialFrame(name, 64, 40)
    f.world[4] = 0.00035
    f.world[5] = [1, 0, 0, 0]
    f.set_sky((0, 0, 0), direction=(0, -1), lobe=(1, 0.5, 0.25), exponent=exponent)
    f.opening[f.pad + SURFACE - 2] = 1000
    y = np.indices(f.opening.shape)[0] - f.pad
    inside = y >= SURFACE
    if thickness is not None:
        inside &= y < SURFACE + thickness
    f.interfaces = InterfaceField(inside.astype("u1"), eta)
    x = np.arange(f.opening.shape[1]) + 0.5 - CENTER - f.pad
    slope = np.zeros_like(x)
    if curved:
        # Normal parallel to (outgoing - eta * incoming).
        mask = abs(x) < RADIUS
        slope[mask] = x[mask] / (FOCUS - eta * np.hypot(x[mask], FOCUS))
    f.interfaces.add(1, 1, SURFACE, slope)
    if thickness is not None:
        f.interfaces.add(1, -1, SURFACE + thickness - 1, 0)
    return f


def reference(f, count=4096, *, slit=None):
    """Independent continuum integral; no hierarchy, transport LUT or five-moment fit.

    Integrate an infinite illuminated sheet over projected incident direction.
    At fixed p each 1px entrance projects to a translated 1px interval, so
    its overlap with the two adjacent detector columns is analytic. Integrate
    the two focal rows in depth by Gauss quadrature. At this aperture and
    concentration, sources beyond +/-40 cannot reach the detector appreciably.
    """
    x = np.arange(-40, 40)
    slope = f.interfaces.edge[0, 1, 96 + CENTER + x, 1].astype("f8")[:, None]
    eta = f.interfaces.params[0]
    norm = np.hypot(1.0, slope)
    p = (np.arange(count) + 0.5) * (2 / count) - 1
    c = np.sqrt(1 - p * p)
    rate = f.world[4, 0]
    one = np.exp(-rate / c)
    incident = f.world[3, 3] * c ** f.world[3, 2] * 1000 * (1 - one) * one * (2 / count)
    ci = np.clip((c - p * slope) / norm, 0, 1)
    ct = np.sqrt(1 - eta**2 * (1 - ci * ci))
    rs = (eta * ci - ct) / (eta * ci + ct)
    rp = (ci - eta * ct) / (ci + eta * ct)
    transmission = 1 - 0.5 * (rs * rs + rp * rp)
    bend = (ct - eta * ci) / norm
    vx, vy = eta * p - slope * bend, eta * c + bend
    lo, hi = 0.0, 1.0
    if slit is not None:
        # The ray has to clear both faces of a one-pixel-thick mask.
        depth, left, right = slit
        entry = x[:, None] + depth * vx / vy
        exit_pos = entry + vx / vy
        lo = np.clip(left - np.minimum(entry, exit_pos), 0.0, 1.0)
        hi = np.clip(right - np.maximum(entry, exit_pos), lo, 1.0)
    flux = np.zeros(30)
    for offset, weight in zip(*np.polynomial.legendre.leggauss(6)):
        depth = FOCUS + offset
        shifted = depth * vx / vy + x[:, None] + len(flux) // 2
        column = np.floor(shifted).astype(int)
        # Factor 1/2 from face detector normalization and 1/2 for two rows.
        energy = 0.25 * weight * np.exp(-rate * depth / vy) * transmission * incident
        cut = np.clip(1 - (shifted - column), lo, hi)
        for dx, fraction in ((0, cut - lo), (1, hi - cut)):
            k = column + dx
            valid = (k >= 0) & (k < len(flux))
            flux += np.bincount(k[valid], weights=(energy * fraction)[valid], minlength=len(flux))
    return flux


def check_lens():
    cases = [lens("lens"), lens("narrow", 1024)]
    expected = {f.name: reference(f) for f in cases}
    results = {}
    for f, name, _, field, _ in run(cases, ("phase-flat", "phase", "phase-lite", "phase-fine"), show_device=True):
        y, x = f.guard + SURFACE, f.guard + CENTER
        # The optical field *before* diffuse returns, camera exposure and grading.
        rows = field[4, y : y + 48, x - 15 : x + 15, 0]
        if name == "phase-flat":
            flat = rows
            assert np.ptp(rows[FOCUS]) < 0.003
            continue
        measured = rows[FOCUS - 1 : FOCUS + 1].mean(0)
        true = expected[f.name]
        gain = float(measured.sum() / true.sum())
        err = float(abs(measured - true).sum() / true.sum())
        peak = int(np.argmax(rows[:, 14:16].mean(1)))
        assert abs(peak + 0.5 - FOCUS) <= 1.5
        assert measured.max() > 7 * flat[FOCUS].mean()
        thresholds = (0.07, 0.20) if name == "phase-lite" else (0.025, 0.045)
        assert abs(gain - 1) < 0.015, (f.name, name, gain)
        assert err < thresholds[int(f.name == "narrow")], (f.name, name, err)
        np.testing.assert_allclose(rows, rows[:, ::-1], atol=1e-3)
        print(f"{f.name:8} {name:10} peak={peak + .5:.1f}px  integrated={gain:.5f}  L1={err:.4%}")
        results[f.name, name] = (true, measured)
    return results


def check_slit():
    # An off-axis aperture between the lens and its focus cuts only part
    # of a bundle. A centre-line visibility test cannot conserve its width.
    f = lens("slit")
    y, left, right = 9, -4, 1
    row = f.pad + SURFACE + y
    f.transmission[row, :] = 0
    f.transmission[row, f.pad + CENTER + left : f.pad + CENTER + right] = -1
    true = reference(f, slit=(y, left, right))
    for _, name, _, h, _ in run([f], ("phase", "phase-fine")):
        y0, x0 = f.guard + SURFACE + FOCUS, f.guard + CENTER
        measured = h[4, y0 - 1 : y0 + 1, x0 - 15 : x0 + 15, 0].mean(0)
        err = abs(measured - true).sum() / true.sum()
        gain = measured.sum() / true.sum()
        print(f"slit     {name:10} integrated={gain:.5f}  L1={err:.4%}")
        assert abs(gain - 1) < 0.04 and err < 0.10


def check_paths():
    cases = [
        sheet("normal"),
        sheet("left", slope=0.65),
        sheet("right", slope=-0.65),
        sheet("underside", slope=0.65, bottom=True),
        sheet("critical", grazing=True, exiting=True),
        sheet("black", floor=0.0),
        sheet("white", floor=0.65),
        lens("plain", curved=False),
        lens("slab", thickness=16, curved=False),
        lens("identity", eta=1, curved=False),
    ]
    side = MaterialFrame("side", 64, 40)
    side.world[4] = 0.00035
    side.opening[:, side.pad + 155] = 1000
    side.set_sky((0, 0, 0), direction=(-1, 0), lobe=(1, 0.5, 0.25), exponent=256)
    side.interfaces = InterfaceField((np.indices(side.opening.shape)[1] >= side.pad + 160).astype("u1"))
    cases.append(side)
    results = {}
    for f, _, _, fields, _ in run(cases, ["phase"]):
        np.testing.assert_array_equal(fields[10, ..., 0], fields[10, ..., 1])
        if f.name in ("black", "white"):
            assert not fields[:10, f.guard + 113 :].any(), "light behind a sealed wall"
        results[f.name] = fields[:, f.guard : f.guard + 180, f.guard + 100 : f.guard + 220, 0].mean(-1)
        if f.name == "side":
            assert fields[2, f.guard + 90, f.guard + 165, 0] > 0.9

    flat = results["normal"]
    assert abs(flat[3, 88] / flat[4, 89] - 1 / 49) < 0.002
    assert results["critical"][4, 93] < 1e-5
    assert results["critical"][3, 88] > 0.96 * results["critical"][4, 89]
    assert results["left"][1, 96] > 5 * results["left"][2, 96]
    np.testing.assert_allclose(results["left"][1, 96], results["right"][2, 96], atol=0.001)
    np.testing.assert_allclose(results["left"][4, 93], results["underside"][3, 86], atol=0.002)
    assert results["white"][8, 108] > results["black"][8, 108] + 0.5
    # Two transmissions, and reflection off the lower face of the slab.
    air = results["identity"][4, 90]
    assert abs(results["plain"][4, 90] / air - 48 / 49) < 0.003
    assert abs(results["slab"][4, 90] / air - (48 / 49) ** 2) < 0.01
    assert 0.015 < results["slab"][3, 68] / air < 0.025


def check_poles():
    # Matching indices remove optical redirection but keep both crossings.
    # The signed distance response must continue through both interfaces:
    # collapsing the four components at either surface fails this profile.
    f = lens("signed", thickness=13, eta=1, curved=False)
    f.world[4] = [0.002, 0.017, 0.065, 0.22]
    f.world[5] = np.array([1.35, -0.7, 0.48, -0.13]) / f.world[4] * 0.00035
    p = (np.arange(4096) + 0.5) / 2048 - 1
    c = np.sqrt(1 - p * p)
    z = np.arange(58) + 0.5
    source = f.world[3, 3] * c ** f.world[3, 2] * 1000
    expected = np.zeros_like(z)
    for rate, weight in zip(f.world[4], f.world[5]):
        s = rate / c
        att = np.exp(-s)
        incoming = source * (1 - att) * att
        average = np.exp(-z[:, None] * s) * np.sinh(0.5 * s) / (0.5 * s)
        expected += weight * np.mean(incoming * average, axis=1)
    for _, name, _, field, _ in run([f], ("phase", "phase-fine")):
        y = f.guard + SURFACE
        flux = field[4, y : y + len(z), f.guard + 100 : f.guard + 220, 0].mean(1)
        err = abs(flux - expected).sum() / expected.sum()
        assert err < 0.002, (name, err)
        print(f"signed   {name:10} two crossings, depth profile L1={err:.4%}")


def check_distant():
    # A complete 128px path to a 1px source resonates with a repeated
    # 64px root slope. Change world alignment without moving the light.
    frames = []
    for offset in (0, 1, 2, 3, 9, 17, 33, 55):
        f = MaterialFrame(f"point{offset}", 64, 40, (64, 64 + offset))
        f.world[4] = 1e-5
        f.world[6] = [1, 0, 0, 0]
        f.transmission[63] = 0
        f.emission[63, 224] = 1
        labels = np.zeros_like(f.host)
        labels[192:] = 1
        f.interfaces = InterfaceField(labels, eta=1)
        frames.append(f)
    # Integrate over emitter, detector width and detector depth.
    u, w = np.polynomial.legendre.leggauss(12)
    x = np.arange(-6, 7)[:, None, None, None] + 0.5 * (u[:, None] - u)
    y = 128.5 + 0.5 * u[:, None, None]
    d = np.hypot(x, y)
    measure = w[:, None, None] * w[:, None] * w
    expected = (np.exp(-1e-5 * d) * y**2 / d**3 * measure).sum((1, 2, 3)) / 16
    errors = {"phase": [], "phase-fine": []}
    for _, name, _, compact, _ in run(frames, tuple(errors), compact=True):
        flux = compact[0, 168, 194:207]
        errors[name].append(float(abs(flux - expected).sum() / expected.sum()))
    assert max(errors["phase-fine"]) < 0.20, errors
    assert np.mean(errors["phase-fine"]) < 0.5 * np.mean(errors["phase"]), errors


def check_dry():
    dark = MaterialFrame("dark")
    dry = MaterialFrame("dry", 0, 0, (-19, 103))
    dry.body[95, 158] = [1, 0.6, 0.3]
    dry.albedo[100, :] = 0.65
    dry.transmission[100, :] = 0
    for f, m, v, h, _ in run([dry, dark], ("material", "phase")):
        if m == "material":
            control = h
        else:
            np.testing.assert_array_equal(control[:10], h[:10])
            assert not h[10].any()
            if f is dark:
                assert not v.any() and not h.any()


def check_scratch():
    # The 128px stock hierarchy and the phase tap intentionally alias one
    # buffer. Switching profiles between jobs must not change either field.
    f = lens("reuse")
    expected = {}
    for _, name, v, h, _ in run([f], ("phase", "quality")):
        expected[name] = (v, h)
    for _, name, v, h, _ in run([f], ("quality", "phase")):
        np.testing.assert_array_equal(v, expected[name][0])
        np.testing.assert_array_equal(h, expected[name][1])
    # Reproduce the original compact CPU layout against the full float
    # download, including both luminance channels and their orientation.
    for _, name, v, packed, _ in run([f], ("phase", "quality"), compact=True):
        raw, h = expected[name]
        np.testing.assert_array_equal(v, raw)
        for side, plane in enumerate((4, 3)):
            rgb = h[plane, ..., :3] + h[plane + 5, ..., :3]
            y = 0.21 * rgb[..., 0] + 0.72 * rgb[..., 1] + 0.07 * rgb[..., 2]
            np.testing.assert_array_equal(packed[side], y)
        np.testing.assert_array_equal(packed[2], h[0, ..., 3] + h[5, ..., 3])
        np.testing.assert_array_equal(packed[3:], h[10, ..., :2].transpose(2, 0, 1))

    f = MaterialFrame("excess", 0, 0)
    labels = np.zeros_like(f.host)
    labels[:50, :50] = np.indices((50, 50)).sum(0) % 2
    f.interfaces = InterfaceField(labels)
    try:
        next(run([f], ["phase"]))
    except RuntimeError as exc:
        if "edge capacity exceeded" not in str(exc):
            raise
    else:
        raise AssertionError("An oversized interface set was silently truncated")


def check_demand():
    # Both halo and visible skin touches must keep their incident axes.
    # Use a non-tile-aligned width to exercise the scalar leaf fallback.
    f = MaterialFrame("demand", 52, 40, (-8, -36))
    y = np.indices(f.opening.shape)[0]
    f.interfaces = InterfaceField((y >= 134).astype("u1"))
    f.interfaces.add(1, 1, 82, 0.3)
    f.lobe((0, 1))[122, 20:-20] = [0.28, 0.41, 0.19]
    f.excitation[122, 20:-20] = 0.07
    f.transmission[151:172, 199:204] = 0
    f.transmission[136:, 32] = 0
    f.transmission[187, 34:-10] = 0.45
    f.albedo[f.transmission >= 0] = [0.5, 0.4, 0.6]
    f.normal[::3, :, 0] = 73
    f.normal[:, ::4, 1] = 205
    f.normal[70:130, 111:133, :2] = (129, 127)
    camera(f)[..., 2] = 0xFF808080
    dark = MaterialFrame("dark-mixed", 0, 0)
    camera(dark)[..., 2] = 0xFF808080
    tests = [f, dark]
    methods = ("phase", "phase-flat", "phase-lite", "phase-fine", "beam")
    raw = {}
    for item, method, v, h, _ in run(tests, methods):
        raw[item.name, method] = (v.copy(), h[10, ..., :2].transpose(2, 0, 1).copy())
        if item is f:
            assert h[10].max() > 0.01 and h[5, ..., :3].max() > 0.001
        else:
            assert not h.any()
    controls = {}
    for item, method, v, h, _, cam in run_hdr(tests, methods):
        view, optical = raw.pop((item.name, method))
        assert h.shape[0] == 5
        np.testing.assert_array_equal(view, v)
        np.testing.assert_array_equal(optical, h[-2:])
        controls[item.name, method] = (v, h[-2:], cam.linear, cam.srgb)
    for item, method, v, h, _, cam in run_hdr(tests[::-1], methods[::-1], interface_only=True):
        assert h.shape[0] == 2
        expected = controls.pop((item.name, method))
        for a, b in zip(expected, (v, h, cam.linear, cam.srgb)):
            np.testing.assert_array_equal(a, b, err_msg=f"{item.name} / {method}")
        if item is f:
            assert cam.linear.max() > 0.01


def check_projection_mask():
    # Captured commands are classified on the GPU. Start from dark
    # materials to make missing lobes and stale flags independently visible.
    scene = np.zeros(4 * P + 2 * G + 16, "<u4")
    scene[P : 2 * P] = 0x80808080
    scene[2 * P : 3 * P] = 0x10000000
    scene[-16:].view("<f4").reshape(4, 4)[1, 3] = -1.0  # vertical sky direction
    pad, surface = 64, 106
    labels = scene[4 * P : 4 * P + G].reshape(H + 2 * MAX, W + 2 * MAX)
    labels[MAX + surface :] = 4 << 8
    wet = np.zeros((H + 2 * pad, W + 2 * pad), "u1")
    wet[pad + surface :] = 1
    water = InterfaceField(wet)
    water.add(1, 1, surface, 0.25)
    cases = []
    faces = ((0, 0), (0, 1), (0, -1), (1, 0), (-1, 0), None)
    for k, face in enumerate(faces):
        taps = np.empty((0, 12), "<f4")
        if face is not None:
            taps = np.array([[151, 88, 80, 3, 0.8, 0.9, 1, 0, *face, 0, 0]], "<f4")
        cases.append(
            SimpleNamespace(
                name=f"command{k}", pad=pad, guard=40, model=2, origin=(-71, 22),
                pack=scene.tobytes, taps=taps, write_interface=water.write,
            )
        )
    for face, (_, _, _, fields, _) in zip(faces, run(cases, ("phase",))):
        if face is None:
            assert not fields.any(), "projected source leaked into next job"
        else:
            assert fields[0].max() > 0.1
            # Only the upward lobe faces directly away from the interface.
            assert (fields[10].max() > 0.01) == (face != (0, -1))


if __name__ == "__main__":
    check_lens()
    check_slit()
    check_paths()
    check_poles()
    check_distant()
    check_dry()
    check_scratch()
    check_demand()
    check_projection_mask()
    print("Phase checks passed")
