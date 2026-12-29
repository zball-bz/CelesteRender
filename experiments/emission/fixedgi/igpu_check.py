"""Native optical regressions plus one-pixel barriers and padded-domain checks."""

import copy
import json

import numpy as np

from gi_runtime import OUT, run
from igpu.cases import extra
from igpu_bench import error
from material import MaterialFrame
from verify import specimen, verify

FAST = ("igpu", "igpu-low", "igpu-eco")
CANDIDATES = ("igpu-exact", *FAST)
METHODS = ("material", *CANDIDATES)


def barriers(pad, guard):
    y, x = np.indices((180 + 2 * pad, 320 + 2 * pad))
    x -= pad
    y -= pad
    for name, distance in (
        ("vertical", x - 160),
        ("horizontal", y - 90),
        ("diagonal", x - y - 70),
        ("backslash", x + y - 250),
        ("stair", x - y // 3 - 120),
        ("steep", y - x // 3 - 64),
        ("sealed", np.maximum(abs(x - 125), abs(y - 93)) - 30),
    ):
        f = MaterialFrame(name, pad, guard, (-112, 123))
        wall = distance == 0
        f.transmission[wall] = 0.0
        f.albedo[wall] = (0.54, 0.35, 0.22)
        source = (distance < -10) & (distance > -24)
        f.body[source] = (1.5, 0.9, 0.7)
        f.excitation[source] = 1.6
        f.extinction[~wall] = (0.004, 0.009, 0.019)
        f.albedo[~wall] = (0.4, 0.35, 0.22)
        yield f, (distance > 0)[f.visible], (distance < 0)[f.visible]

    for name, distance, strip, probe in (
        ("left", x, abs(y - 90) < 12, (90, 0)),
        ("right", 319 - x, abs(y - 90) < 12, (90, 319)),
        ("top", y, abs(x - 160) < 12, (0, 160)),
        ("bottom", 179 - y, abs(x - 160) < 12, (179, 160)),
    ):
        for blocked in (False, True):
            f = MaterialFrame("outer-" + name + ("-wall" if blocked else ""), pad, guard, (198, -13))
            f.body[(distance == -pad) & strip] = (1.75, 0.9, 0.8)
            if blocked:
                f.transmission[distance == -pad + 4] = 0.0
            yield f, np.ones((180, 320), bool) if blocked else None, None if blocked else probe


def visible(f, fields):
    g = f.guard
    return fields[:, g : g + 180, g : g + 320]


def check_barriers():
    results = {}
    cases = list(barriers(64, 40))
    masks = {f.name: (shadow, lit) for f, shadow, lit in cases}
    for start in range(0, len(cases), 4):
        frames = [f for f, _, _ in cases[start : start + 4]]
        for f, method, view, fields, _ in run(frames, METHODS):
            a = visible(f, fields)
            shadow, lit = masks[f.name]
            probe = {}
            if shadow is not None:
                probe["shadow_direct"] = float(a[:5, shadow].max())
                probe["shadow_returns"] = float(a[5:10, shadow].max())
                probe["shadow_view"] = float(view[:, shadow].max())
                assert max(probe.values()) == 0, (f.name, method, probe)
            if lit is not None:
                probe["lit"] = float(a[0, :, :, 0][lit].max())
                assert probe["lit"] > 0, (f.name, method, probe)
            results.setdefault(f.name, {})[method] = probe
    return results


def check_channels():
    """Separate the emitter's own radiance from transmission of other channels."""
    result = {}
    pad, guard = 64, 40
    y, x = np.indices((180 + 2 * pad, 320 + 2 * pad))
    x -= pad + 160
    y -= pad + 90
    for i, (dx, dy) in enumerate(((1, 0), (-1, 0), (0, 1), (0, -1))):
        distance = x * dx + y * dy
        band = distance == 0
        frames = []
        for surface in (False, True):
            name = "surface" if surface else "volume"
            f = MaterialFrame(f"{name}-{i}", pad, guard)
            if surface:
                f.transmission[band] = 0.0
            f.lobe((dx, dy))[band] = (1.0, 0.5, 0.1)
            frames.append(f)
        f = MaterialFrame(f"aperture-{i}", pad, guard)
        f.transmission[band] = 0.0
        f.set_sky((1.0, 0.0, 0.0), (dx, dy), exponent=64, distant=(0.0, 1.0, 0.0))
        f.opening[band] = 1.0
        f.directed[band] = 1.0
        f.body[distance == -20, 2] = 1.0
        frames.append(f)
        f = MaterialFrame(f"absorber-{i}", pad, guard)
        f.extinction[band] = 48.0
        f.body[distance == -8] = 1.0
        frames.append(f)
        for f, m, v, h, _ in run(frames, METHODS):
            mean = visible(f, h)[0]
            back = mean[(distance < 0)[f.visible]]
            front = mean[(distance > 0)[f.visible]]
            if f.name.startswith("aperture"):
                record = dict(open_back=float(back[:, 0].max()), open_front=float(front[:, 0].max()),
                              beam=float(back[:, 1].max()), wrong_direction=float(front[:, 1].max()),
                              blocked=float(front[:, 2].max()))
                assert min(record[k] for k in ("open_back", "open_front", "beam")) > 0
                assert record["wrong_direction"] == record["blocked"] == 0, (m, record)
            elif f.name.startswith("absorber"):
                record = dict(before=float(back[:, 0].max()), after=float(front[:, 0].max()))
                assert record["before"] > 0 and record["after"] < 1.0e-5, (m, record)
            else:
                record = dict(front=float(front[:, 0].max()), back=float(back[:, 0].max()))
                assert record["front"] > 0.05 and record["back"] == 0, (m, record)
            result.setdefault(f.name, {})[m] = record
    return result


def check_storage():
    """Same batch with both scratch sizes, changing shapes and projections in one process."""
    frames = [specimen("left"), specimen("refract")]
    for p, g in ((0, 0), (96, 96), (77, 52), (64, 40), (32, 16)):
        f = next(f for f in extra(p, g) if f.name == "random")
        f.name += f"-{p}-{g}"
        frames.append(f)
    frames.append(specimen("black"))
    originals = {}
    exact = {}
    for f, method, v, h, _ in run(frames, METHODS):
        if method == "material":
            baseline = v, h
        elif method == "igpu-exact":
            assert all(np.array_equal(a.view("u4"), b.view("u4")) for a, b in zip(baseline, (v, h))), f.name
            exact[f.name] = True
        else:
            originals[f.name, method] = v, h
    for f, method, v, h, _ in run(frames[::-1], FAST[::-1]):
        for a, b in zip(originals.pop((f.name, method)), (v, h)):
            np.testing.assert_array_equal(a.view("u4"), b.view("u4"), err_msg=f"{f.name}/{method}")
    assert not originals
    return {"matches_material": exact, "compact_reversed": len(FAST) * len(frames)}


def margins():
    # Identical source and geometry canvases in every run. Include a bright
    # reflector beyond guard=40 to expose the actual loss of indirect light.
    wall = MaterialFrame("outer-bounce")
    wall.transmission[:, 64 - 50] = 0
    wall.albedo[:, 64 - 50] = (0.92, 0.7, 0.4)
    wall.body[64 + 48 : 64 + 132, 64 - 46 : 64 - 42] = (1.2, 0.6, 0.4)
    results = {}
    for source in [wall, *(f for f in extra() if f.name in ("mixed", "outer", "random", "glass"))]:
        frames = []
        for guard in (64, 40, 32, 24, 16):
            f = copy.copy(source)
            f.guard = guard
            f.name += "-" + str(guard)
            frames.append(f)
        base = {}
        for f, method, view, fields, _ in run(frames, ("material", *FAST)):
            inner = visible(f, fields)
            if f.guard == 64:
                base[method] = view, inner
            v, h = base[method]
            np.testing.assert_array_equal(h[:5], inner[:5], err_msg=f"{f.name}/{method} clipped direct input")
            results.setdefault(source.name, {}).setdefault(method, {})[f.guard] = {
                "screen_rgb": error(v[..., :3], view[..., :3]),
                "returns": error(h[5:10], inner[5:10]),
                "refraction": error(h[10], inner[10]),
            }
    return results


if __name__ == "__main__":
    dest = OUT / "igpu"
    dest.mkdir(parents=True, exist_ok=True)
    checks = {"optics": {m: verify(m) for m in CANDIDATES}}
    for name, fn in (
        ("barriers", check_barriers),
        ("channels", check_channels),
        ("storage", check_storage),
        ("margins", margins),
    ):
        print("Checking", name, flush=True)
        checks[name] = fn()
        (dest / "checks.json").write_text(json.dumps(checks, indent=2, allow_nan=False), encoding="utf8")
    print(dest / "checks.json")
