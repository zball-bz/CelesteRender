"""The two sides of an opaque wall may not exchange light through display shading."""

import tempfile
from pathlib import Path

import numpy as np

from bake import SHAPE, dispatch


def wall_cases(exe, spv):
    with tempfile.TemporaryDirectory(prefix="Emission-Walls-") as temp:
        folder = Path(temp)
        jobs = []

        def add(name, width, through=0, depth=2, vertical=False, reverse=False, attached=False):
            s = np.zeros((3, 180, 320, 4), "u1")
            s[0][:] = [180, 180, 180, 255]
            s[1][:] = [128, 128, 100, 170]
            s[2][:] = [12, 32, 255, 60]
            layer = s[2].swapaxes(0, 1) if vertical else s[2]
            layer[:, 90 : 90 + width] = [1, 17, through, round(20 * depth)]
            if name == "double":
                layer[:, 78:80] = [1, 17, 128, 60]
            if name in ("player", "attached", "attachedwall"):
                layer[:, 55:58] = [0, 2, 0, 0]
            if name == "throughcorner":
                layer[93, 19] = [0, 1, 0, 0]
            if name == "touchcorner":
                layer[94, 19] = [0, 1, 0, 0]
            xy = (16, 90) if name.endswith("corner") else (139 if reverse else 56, 90)
            if vertical:
                xy = xy[::-1]
            s.tofile(folder / (name + ".scene"))
            np.array([*xy, 145, 5, 100, 100, 100, int(attached), 0, 0, 1, 0], dtype="<f4").tofile(
                folder / (name + "-test.taps")
            )
            jobs.append(name + " test 1")

        add("none", 0)
        add("thin", 1)
        add("reverse", 1, reverse=True)
        add("horizontal", 1, vertical=True)
        add("both", 1, vertical=True, reverse=True)
        add("thick", 16)
        add("deep", 16, depth=9)
        for width in [1, 8, 24]:
            add("pass" + str(width), width, through=64)
        add("double", 7, through=64)
        add("player", 0)
        add("attached", 0, attached=True)
        add("attachedwall", 1, attached=True)
        add("touchcorner", 0)
        add("throughcorner", 0)
        dispatch(folder, jobs, exe, spv)

        def read(name):
            return np.memmap(folder / (name + "-test.f32"), dtype="<f4", mode="r", shape=SHAPE)

        def check():
            dark = []
            bright = []
            for kind in ["thin", "reverse", "horizontal", "both", "thick", "deep"]:
                f = read(kind)
                if kind in ("horizontal", "both"):
                    f = f.swapaxes(1, 2)
                width = 16 if kind in ("thick", "deep") else 1
                front, back = f[:3, :, :90, :3], f[:3, :, 90 + width :, :3]
                if kind in ("reverse", "both"):
                    front, back = back, front
                assert np.max(back) == 0, kind
                assert front[2].max() > 0, kind
                dark.append(float(back.max()))
                bright.append(float(front[2].max()))
            thin, thick, deep = read("thin"), read("thick"), read("deep")
            assert np.max(thin[3, :, 90]) == 0 and np.max(thin[4, :, 90]) > 0
            assert np.array_equal(thick[3:], deep[3:]), "display skin leaked into physical flux"
            assert deep[0, 90, 93, 0] > thick[0, 90, 93, 0] > 0
            assert np.array_equal(thick[2, :, :90], deep[2, :, :90])
            ref = read("none")[0, 90, 123, 0]
            ratios = [float(read("pass" + str(w))[0, 90, 123, 0] / ref) for w in (1, 8, 24)]
            assert max(abs(r - 64 / 255) for r in ratios) < 0.00001
            two = float(read("double")[0, 90, 123, 0] / ref)
            assert abs(two - 64 * 128 / 255**2) < 0.00001
            assert read("player")[0, 90, 123, 0] < read("attached")[0, 90, 123, 0]
            assert abs(float(read("attached")[0, 90, 123, 0] / ref) - 1) < 0.00001
            assert read("attachedwall")[0, 90, 123, 0] == 0
            assert read("touchcorner")[0, 94, 20, 0] > 0
            assert read("throughcorner")[0, 94, 20, 0] == 0
            return {
                "cases": len(jobs),
                "backside_max": max(dark),
                "lit_face_min_bounce": min(bright),
                "face_flux_changed_with_skin": False,
                "transmission": ratios,
                "two_sheets": two,
                "corner_and_attached_checks": True,
            }

        return check()
