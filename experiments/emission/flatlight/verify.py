"""Synthetic geometry and energy checks for the actual Vulkan transport path."""
import numpy as np

from bake import BLOOM, dispatch, display_buffer, resolve, tonemap
from scene import H, W, PAD, VIEW, Scene, prepare, rows


def check(test, reason):
    if not test:
        raise AssertionError(reason)


def fixture():
    planes = np.zeros((5, H, W, 4), "u1")
    planes[0] = (190, 190, 190, 255)
    planes[1] = (128, 128, 0, 255)
    planes[2] = (0, 32, 0, 45)
    planes[3] = (130, 130, 130, 0)
    planes[4] = planes[0]
    grid = np.zeros((H+2*PAD, W+2*PAD, 4), "u1")
    lamps = rows([[60, 90, 100, 4, 20., 20., 20., 0., 0., 0., 0., 0.]])
    return Scene("test", "", "", planes, grid, np.zeros((4, 4), "<f4"),
                 np.zeros((H, W, 3), "f4"), lamps, rows([]), lamps)


def wall_scene(width=1, tau=0, sky=False, skin=42):
    d = fixture()
    d.grid[:, PAD+80:PAD+80+width, 1:3] = (17, tau)
    d.planes[2, :, 80:80+width, 1:4] = (17, tau, skin)
    if sky:
        d.lamps = rows([])
        d.params[0, :3] = (1., .8, .6)
        d.grid[:, :PAD+80, 0] = 255
    return d


def sky_mean(x, y, n):
    # Integral of 30/(30+s)^2 up to the exact exit of a completely open grid.
    angle = (np.arange(n)+.5)*2*np.pi/n
    u, v = np.cos(angle), np.sin(angle)
    dx = np.where(u > 0, W+PAD-x-.5, x+PAD+.5)
    dy = np.where(v > 0, H+PAD-y-.5, y+PAD+.5)
    t = np.minimum(320., np.minimum(dx/abs(u), dy/abs(v)))
    return np.mean(t/(t+30.))


def synthetic():
    empty = fixture()
    empty.lamps = rows([])
    sky = fixture()
    sky.lamps = rows([])
    sky.grid[..., 0] = 255
    sky.params[0, :3] = 1.
    actor = fixture()
    actor.grid[VIEW][:, 78:81, 1] |= 2
    actor.planes[2, :, 78:81, 1] |= 2
    attached = fixture()
    attached.grid[:] = actor.grid
    attached.planes[:] = actor.planes
    attached.lamps[:, 7] = 1.
    outside = fixture()
    outside.lamps[0, 0] = -4
    outside.grid[:, PAD-7, 1] = 1
    outside.outer_rho = np.zeros_like(outside.grid)
    outside.outer_rho[:, PAD-7, 0] = 128
    jobs = {
        "empty": empty, "clear": fixture(), "actor": actor, "attached": attached,
        "outside": outside,
        "opaque": wall_scene(), "thin": wall_scene(tau=102), "thick": wall_scene(5, 102),
        "sky": sky, "sealed": wall_scene(sky=True),
        "short": wall_scene(8, skin=20), "deep": wall_scene(8, skin=180),
    }
    jobs["sealed"].params[3, :3] = (3., 2., 1.)
    v = dict(dispatch([(k, *d.job(angles=128)) for k, d in jobs.items()]))
    check(not v["empty"].any(), "No lights must mean no incident, reflected or shaded energy")
    check(np.allclose(v["outside"][2, 90, 2], v["clear"][2, 90, 66]), "Light lost at screen edge")
    check(v["outside"][7, 90, 2, 0] > 0 and v["outside"][7, 90, 2, 1] == 0,
          "Missing reflection from the offscreen red wall")
    for name in ("sealed", "opaque"):
        check(not v[name][:, :, 81:].any(), "Backlight through an opaque one-pixel partition: "+name)
        check(v[name][1, 90, 67, 0] > 0., "Missing front face reflection")
        check(v[name][0, 90, 80, 0] > 0., "Missing surface light")
    check(np.array_equal(v["deep"][2:], v["short"][2:]), "Skin changed outgoing energy")
    check(v["deep"][0, 90, 85, 0] > v["short"][0, 90, 85, 0], "Surface response did not deepen")
    q = lambda k: float(v[k][2, 90, 100, 0])
    ref = 20./np.sqrt(40**2+4**2)/(1.+.5*40**2/100**2)
    expected = {"clear": ref, "actor": ref*np.exp(-1.8), "attached": ref,
                "thin": .4*ref, "thick": .4*ref*np.exp(-.44)}
    err = max(abs(q(k)-val) for k, val in expected.items())
    check(err < 2e-6, f"Analytical lamp check: {err}")
    err_sky = max(abs(float(v["sky"][2, y, x, 0])-sky_mean(x, y, 128))
                  for x, y in ((0, 0), (10, 150), (159, 89), (319, 179)))
    check(err_sky < 2e-5, f"Aperture quadrature mismatch: {err_sky}")
    return {"fixtures": len(v), "opaqueLeak": 0, "noSources": 0, "discError": float(err),
            "skyError": float(err_sky)}


def materials():
    city, machine, temple, lake, hot, cold = [prepare(k) for k in (
        "city-0", "machine-0", "temple-0", "lake-0", "furnace-0", "frozen-0")]
    for d in (city, machine, temple, lake, hot, cold):
        grid = d.grid[VIEW]
        check(not grid[d.solid, 0].any(), "Sky opens in a solid")
        check(not d.emission[d.actor].any(), "Actor reclassified as an emitter")
        check(not d.planes[4, d.actor, :3].any(), "Actor contaminates world shading")
        check(np.all((d.planes[3, ..., 3] == 0) | d.solid), "Block owner detached")
        if d.chapter not in ("1A", "4A"):
            check(not grid[..., 0].any(), "An indoor scene received an outdoor sky")
    check(np.array_equal(city.params, machine.params), "Night rig must be shared")
    onscreen = ((machine.lamps[:, :2] >= 0) & (machine.lamps[:, :2] < [W, H])).all(1)
    check(len(city.lamps)+len(city.extra) == 0 and onscreen.sum() == 3, "Unexpected City fixture")
    check((machine.lamps[~onscreen, 11] == 1).all(), "Offscreen fruit has unbounded support")
    check(not city.emission[city.solid].any() and not city.grid[..., 3].any(), "Bright snow became a lamp")
    check(len(temple.extra) == 12, "Lost a pendant or matched a sprite")
    check(not len(lake.lamps) and len(lake.legacy) != 0, "Crystal double counting")
    check(not len(hot.extra) and len(cold.extra), "Wrong Core state")
    # Tone mapping must preserve absolute black, neutral middle grey and hue ordering.
    x = np.linspace(0., 20., 100000, dtype="f4")
    pixel = tonemap(np.tile(x[:, None, None], (1, 1, 3)))[:, 0, 0]
    check(pixel[0] == 0 and not (np.diff(pixel.astype(int)) < 0).any(), "Non-monotonic tone curve")
    return {"cityLamps": 0, "machineVisibleLamps": 3, "machineOuterTaps": int((~onscreen).sum()),
            "pendants": len(temple.extra)}


def resolve_check():
    d = prepare("cycle-hot-2")
    jobs = [("test", *d.job(angles=128))]
    _, v = next(dispatch(jobs))
    D, B = v[:2, ..., :3]
    data = [(0., 1., 1.), (BLOOM, 1., 1.), (.35, 1.45, .6)]
    views = [(f"x{i}", *jobs[0][1:], display_buffer(d, glow, ev, b))
             for i, (glow, ev, b) in enumerate(data)]
    diff = []
    for i, (_, got) in enumerate(dispatch(views, display=True)):
        glow, ev, b = data[i]
        ref = resolve(d, D, B*b, glow, ev)
        diff.append(int(np.abs(ref.astype(int)-got).max()))
        check(np.array_equal(got[d.actor], d.art[d.actor]), "Actor changed during display")
    check(max(diff) <= 1, f"GPU display vs independent linear resolve: {diff}")
    return {"exposureAndBloomError": diff}


if __name__ == "__main__":
    print("Path checks:", synthetic())
    print("Sources:", materials())
    print("Resolve:", resolve_check())
