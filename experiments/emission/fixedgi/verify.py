"""Optical regression checks. No imported levels, screenshots or reference shaders."""

import json

import numpy as np

from gi_runtime import OUT, run
from material import InterfaceField, MaterialFrame


def specimen(name):
    f = MaterialFrame(name)
    window = f.visible
    if name in ("a", "both", "opaque", "partial", "clear", "slab", "mirror", "scatter", "shift"):
        offset = int(name == "shift")
        f.origin = (-offset, 0)
        f.body[window][88:93, 113 + offset : 118 + offset] = (1.0, 0.5, 0.25)
    if name in ("b", "both"):
        f.body[window][89:91, 201:204] = (0.2, 0.4, 0.8)
    if name in ("opaque", "partial", "clear", "slab", "mirror"):
        x = f.pad + 160
        area = np.s_[:, x : x + (3 if name == "slab" else 1)]
        f.transmission[area] = 1.0 if name == "clear" else 0.3 if name in ("partial", "slab") else 0.0
        if name == "slab":
            f.extinction[area] = 0.11
        if name == "mirror":
            f.albedo[area] = (0.8, 0.42, 0.12)
    if name == "scatter":
        f.extinction[:] = (0.02, 0.012, 0.008)
        f.albedo[:] = (0.35, 0.50, 0.6)
    if name in ("two-sided", "one-sided", "carrier"):
        # A blue field arriving from the left must still see the same
        # geometry when a surface or a moving medium itself emits red.
        f.body[window][88:93, 113:118, 2] = 1.0
        x = f.pad + 160
        if name == "carrier":
            f.extinction[:, x : x + 6] = 0.6
            f.body[:, x : x + 6, 0] = 0.25
        else:
            f.transmission[:, x] = 0.0
            power = f.emission if name == "two-sided" else f.lobe((1, 0))
            power[:, x, 0] = 0.5
    if name in ("left", "right"):
        sign = 1 if name == "right" else -1
        f.lobe((sign, 0))[window][90, 160] = (1.1, 2.2, 3.3)
    if name == "skin":
        f.transmission[window][50:130, 70:160] = 0.0
        f.emission[window][50:130, 145:160] = (1.0, 0.5, 0.25)
    if name == "sky":
        f.directed[:] = 1.0
        f.set_sky((0.0, 0.0, 0.0), distant=(1.0, 0.3, 0.1), exponent=64)
        f.world[8, 3] = 1.0
    if name == "refract":
        row = f.pad + 75
        labels = np.zeros_like(f.host)
        labels[row:] = 1
        f.set_sky((1.0, 1.0, 1.0))
        f.opening[:row] = 1.0
        f.extinction[row:] = (0.021, 0.0095, 0.0063)
        f.interfaces = InterfaceField(labels)
        f.interfaces.add(1, 1, 75, 0.0)
    if name == "coat":
        f.excitation[window][87:94, 156:164] = 1.0
    if name == "outside":
        f.body[f.pad + 90, f.pad - 20] = (1.0, 0.5, 0.25)
    return f


def relative(a, b):
    return float(np.linalg.norm(a - b) / max(np.linalg.norm(b), 1.0e-12))


def verify(profile="material"):
    names = (
        "a",
        "b",
        "both",
        "shift",
        "opaque",
        "partial",
        "clear",
        "slab",
        "scatter",
        "mirror",
        "two-sided",
        "one-sided",
        "carrier",
        "left",
        "right",
        "skin",
        "sky",
        "coat",
        "outside",
        "refract",
        "black",
    )
    results = {}
    originals = {}
    for start in range(0, len(names), 6):
        group = [specimen(k) for k in names[start : start + 6]]
        for f, _, view, field, _ in run(group, [profile]):
            inner = field[(slice(None),) + f.visible]
            # A view and this guarded field must also agree under an
            # independent cold seek in the reverse order.
            originals[f.name] = view.copy()
            results[f.name] = inner.copy()

    def mean(name):
        return results[name][0, ..., 0]

    r = {}
    r["linearity"] = relative(results["a"][:5] + results["b"][:5], results["both"][:5])
    r["world_shift"] = relative(mean("a")[:, :-1], mean("shift")[:, 1:])
    r["black_peak"] = float(results["black"].max())
    r["blocked_peak"] = float(mean("opaque")[:, 161:].max())
    r["clear_ratio"] = float(mean("clear")[90, 200] / mean("a")[90, 200])
    r["sheet_ratio"] = float(mean("partial")[90, 200] / mean("a")[90, 200])
    r["slab_ratio"] = float(mean("slab")[90, 200] / mean("partial")[90, 200])
    r["uniform_directional_error"] = float(np.max(abs(mean("sky") - 1.0)))
    r["unwanted_hemisphere"] = float(max(mean("left")[90, 170], mean("right")[90, 150]))
    r["excitation_only"] = float(results["coat"][0, :, :, 3].max())
    r["flat_interface"] = float(results["refract"][10, 80, 160, 0])
    assert r["flat_interface"] > 0.0
    # Both positive and negative wrap displacements occur here. A missing
    # or double-written column creates a black slit in this uniform stripe.
    assert float(results["refract"][10, 77:107, :, 0].min()) > 0.01
    np.testing.assert_allclose(results["refract"][10, ..., 0], results["refract"][10, ..., 1], atol=1.0e-6)
    assert not results["refract"][10, 116:, ...].any()
    r["offscreen"] = float(mean("outside")[90, 0])
    for key in ("two-sided", "one-sided"):
        assert results[key][0, :, 161:, 2].max() == 0.0
        assert mean(key)[90, 170] > 0.01
    assert mean("two-sided")[90, 150] > 0.01
    assert mean("one-sided")[90, 150] == 0.0
    r["emitting_medium_transmission"] = float(results["carrier"][0, 90, 200, 2] / mean("a")[90, 200])
    assert 0.0 < r["emitting_medium_transmission"] < 0.05 and mean("carrier")[90, 170] > 0.01
    assert r["black_peak"] == r["blocked_peak"] == 0.0
    assert r["linearity"] < 0.002 and r["world_shift"] < 0.001
    assert abs(r["clear_ratio"] - 1) < 0.002
    assert abs(r["sheet_ratio"] - 0.3) < 0.004
    assert abs(r["slab_ratio"] - np.exp(-0.22)) < 0.02
    assert r["uniform_directional_error"] < 0.04
    assert (
        r["unwanted_hemisphere"] < 1.0e-5
        and mean("left")[90, 150] > 0.005
        and mean("right")[90, 170] > 0.005
    )
    assert r["excitation_only"] > 1.0 and not results["coat"][:10, ..., :3].any()
    assert r["offscreen"] > 0.0
    assert results["scatter"][5].max() > 0.01 and results["mirror"][5].max() > 0.01
    assert mean("skin")[90, 161] > 0.05 and originals["skin"][0, 90, 154, 0] > 0.01
    assert not results["a"][5:10].any()
    replay = ["black", "right", "coat", "skin", "slab", "refract", "a"]
    for f, _, v, h, _ in run([specimen(k) for k in replay], [profile], compact=True):
        np.testing.assert_array_equal(v, originals[f.name])
        np.testing.assert_array_equal(
            h[2][f.visible], results[f.name][0, ..., 3] + results[f.name][5, ..., 3]
        )
        np.testing.assert_array_equal(
            h[3:, 64:-64, 64:-64], results[f.name][10, ..., :2].transpose(2, 0, 1)
        )
    r["order_checks"] = len(replay)
    return r


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    for key in ("material", "packed", "balanced", "quality", "economy"):
        results[key] = verify(key)
        print(key, results[key], flush=True)
    (OUT / "optical.json").write_text(json.dumps(results, indent=2))
