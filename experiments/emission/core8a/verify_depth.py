"""Analytic checks against the actual Vulkan depth path, independent of game artwork."""
import copy
from pathlib import Path

import numpy as np

import depth25
import runtime as rt


def run(folder, exe, shaders):
    from prepare import M, fire_taps, set_player_shadow

    X, Y = np.meshgrid(np.arange(rt.WIDTH), np.arange(rt.HEIGHT))
    settings = copy.deepcopy(M["depth25"])
    settings["actor"] = dict(center=0, thickness=2, sigma=.6)
    settings["reflector"] = dict(z=10, reflectance=.8, share=.5, slope=[0, 0], spread=1.)
    # Widen the direct footprint so the test 72 px away exercises both
    # nonzero direct and reflected paths with the same emitter.
    settings.update(terrain=[-1, 0, 1], block=[-1, 0, 1], medium=[-1, 1],
                    sheetRadius=80, sheetSoftness=26)
    jobs = []

    def body(x):
        return (abs(X - x) <= 4) & (abs(Y - 90) <= 4)

    def case(tag, lamp=80, zl=8, zr=-8, mask=None, solid=None, copper=0, media=None,
             actor=True, attached=False, rear=False, disk=False, thin=False, dark=False,
             directional=False, legacy=False, tile=False):
        cfg = copy.deepcopy(settings)
        if thin:
            cfg["actor"].update(thickness=.25, sigma=80)
        if dark:
            cfg["reflector"]["reflectance"] = 0
        if directional:
            cfg["reflector"].update(slope=[0, -.5], spread=.26)
            cfg["directionalFill"] = .85
        sc = np.zeros((7, *rt.FRAME), dtype="u1")
        sc[0] = [128, 128, 128, 255]
        sc[1] = [128, 128, 128, 196]
        sc[2] = [0, 32, 255, 0]
        sc[3, ..., :3] = 100
        if not tile:
            sc[4] = [0, 3, 0, -zr]
            cfg["parallaxReceivers"] = [zr - 20, zr - 8, zr]
        if mask is not None:
            sc[2, mask] = [0, 2, 0, 0]
            sc[4, mask] = 0
        if solid is not None:
            sc[2, solid] = [21, 17, copper, 40]
            sc[4, solid] = 0
        if media is not None:
            sc[2, media, 1] |= 8
        set_player_shadow(sc, "depth" if actor else "depth-off")
        data = {k: np.empty((0, 13), dtype="<f4") for k in rt.BASIS}
        data.update(scene=sc, depth=depth25.geometry(sc, cfg), depthProfile=depth25.profile(cfg))
        if rear:
            data["environment"] = np.array([[lamp, 90, -zl, 0, 45, 10, 1, 0, 0, 0, 0, 1, zl]], "<f4")
        elif disk:
            profile = dict(M["fireball"], reach=155, extent=6.75, power=45, radiance=[1, .2, .1])
            taps = fire_taps(np.array([lamp, 90]), np.ones(X.shape, bool), profile)
            data["local"] = np.array([[*tap, zl] for tap in taps], "<f4")
        else:
            data["local"] = np.array([[lamp, 90, 155, 5, 45, 10, 1, int(attached), 0, 0, 0, 0, zl]], "<f4")
        if legacy:
            del data["depth"], data["depthProfile"]
            for family in rt.BASIS:
                data[family] = data[family][:, :12]
        jobs.append(rt.stage(folder, "z-" + tag, data, "check", {}))

    case("prefix", legacy=True)
    # The same projected XY trace has radically different visibility at different Z.
    for label, height in (("through", 8), ("clear", 2), ("behind", -2)):
        case(label, zl=height, mask=body(105))
        case(label + "-open", zl=height, mask=body(105), actor=False)
    case("attached", mask=body(105), attached=True)
    case("vertical", lamp=130, media=body(130))
    case("vertical-open", lamp=130)
    case("zero", lamp=130, zl=-8)
    case("below-tile", lamp=130, zl=-12, tile=True)
    case("angled", mask=body(105), directional=True)
    case("angled-shift", lamp=81, mask=body(106), directional=True)
    case("wall", solid=abs(X - 105) <= 1)
    case("tinted", solid=abs(X - 105) <= 1, copper=64)
    case("low", zl=2, solid=abs(X - 105) <= 1)
    case("separate", solid=(X == 103) | (X == 107), copper=128)

    # P=(154,90,-8), S=(82,90,-8), F=10. The unfolded ray crosses z=0 at
    # x=138 on the receiver leg, x=98 on the light leg. A slab at x=118
    # overlaps the XY line but not either physical leg at the player's depth.
    for name, mask in (("base", None), ("return", body(138)), ("out", body(98)),
                       ("both", body(98) | body(138)), ("gap", body(118))):
        case("mirror-" + name, lamp=82, zl=-8, mask=mask, rear=True)
    case("mirror-black", lamp=82, zl=-8, rear=True, dark=True)
    for dist in [6, 12, 24]:
        for kind in ("point", "disk"):
            for on in (0, 1):
                case(f"{kind}-{dist}-{on}", lamp=80, zl=12, zr=-dist, mask=body(104), actor=on,
                     thin=True, disk=kind == "disk")
    case("suffix", legacy=True)
    rt.run(folder, jobs, False, exe, shaders, quiet=True)

    def field(tag, plane=0):
        file = Path(folder) / f"z-{tag}-check.f32"
        return np.memmap(file, mode="r", dtype="<f4", shape=(12, *rt.FRAME))[plane, :, :, 0]

    def at(tag, x=130, plane=0):
        return float(field(tag, plane)[90, x])

    def ratio(tag):
        return at(tag) / at(tag + "-open")

    expected = np.exp(-.6 * np.hypot(50, 16) * 2 / 16)
    assert np.isclose(ratio("through"), expected, atol=1.e-5)
    assert ratio("clear") == ratio("behind") == 1
    assert at("attached") == at("through-open")
    assert np.isclose(ratio("vertical"), np.exp(-.14 * 2), atol=1.e-6)
    assert np.isfinite(rt.raw(folder, "z-zero", "check")).all()
    # A light below a BG tile must not produce a negative flat-field cosine.
    assert at("below-tile", 130, 1) > 0
    assert np.isfinite(rt.raw(folder, "z-below-tile", "check")).all()
    assert np.array_equal(rt.raw(folder, "z-prefix", "check"), rt.raw(folder, "z-suffix", "check"))
    cover = rt.raw(folder, "z-angled", "check")[2, ..., 3]
    moved = rt.raw(folder, "z-angled-shift", "check")[2, ..., 3]
    assert cover[96, 105] > cover[84, 105] > 0
    assert np.array_equal(cover[:, :-1], moved[:, 1:])
    assert at("wall") == 0 and at("low") == at("clear-open")
    assert np.isclose(at("tinted") / at("through-open"), 64 / 255)
    assert np.isclose(at("separate") / at("through-open"), (128 / 255) ** 2)

    def mirror(k):
        # No walls: every reflected contribution is from the virtual surface.
        assert at("mirror-" + k, 154, 2) == at("mirror-" + k, 154, 9)
        return at("mirror-" + k, 154, 2)

    for k in ("return", "out", "gap", "both", "black"):
        assert at("mirror-" + k, 154) == at("mirror-base", 154) > 0
    t = np.exp(-.6 * np.hypot(72, 36) * 2 / 36)
    assert mirror("black") == 0 and mirror("gap") == mirror("base") > 0
    assert np.isclose(mirror("out") / mirror("base"), t, atol=1.e-5)
    assert np.isclose(mirror("return") / mirror("base"), t, atol=1.e-5)
    assert np.isclose(mirror("both") / mirror("base"), t * t, atol=1.e-5)

    shadows = []
    for dist in [6, 12, 24]:
        def obscured(kind):
            a = field(f"{kind}-{dist}-0")[:, 109:209]
            b = field(f"{kind}-{dist}-1")[:, 109:209]
            return 1 - np.divide(b, a, out=np.ones_like(b), where=a > 0)

        point, disk = obscured("point"), obscured("disk")
        expected_x = 80 + (104 - 80) * (1 + dist / 12)
        xx = np.arange(109, 209)
        center = float(np.average(xx, weights=point[90]))
        assert abs(center - expected_x) < .1, (dist, center, expected_x)
        column = int(expected_x) - 109
        edge = int(np.count_nonzero((disk[:, column] > .05) & (disk[:, column] < .95)))
        assert edge > np.count_nonzero((point[:, column] > .05) & (point[:, column] < .95))
        shadows.append(dict(receiverZ=-dist, expectedX=expected_x, measuredX=center, penumbraPixels=edge))
    assert shadows[-1]["penumbraPixels"] > shadows[0]["penumbraPixels"]
    return dict(cases=len(jobs), through=ratio("through"), vertical=ratio("vertical"),
                coverAbove=float(cover[84, 105]), coverBelow=float(cover[96, 105]),
                mirrorOneLeg=mirror("out") / mirror("base"),
                mirrorTwoLegs=mirror("both") / mirror("base"), projections=shadows)
