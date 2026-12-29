"""Build the standalone Vulkan material benchmark. No game assets needed."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build/fixed-gi"
K = BUILD / "kernels"
K.mkdir(exist_ok=True, parents=True)


def read(path):
    return path.read_text(encoding="utf8")


def write(path, src):
    if not path.exists() or read(path) != src:
        path.write_text(src, encoding="utf8")


def run(*args):
    subprocess.run(args, cwd=BUILD, check=True)


def tool(name):
    path = shutil.which(name)
    if path:
        return [path]
    directory = "glslang" if name == "glslangValidator" else "spirv"
    fallback = Path("../core8a-fire") / directory / "usr/bin" / name
    if os.name == "nt" and (BUILD / fallback).is_file():
        return ["wsl.exe", "--exec", fallback.as_posix()]
    raise FileNotFoundError(f"{name} is required on PATH (install glslang and SPIR-V Tools)")


def shader(name, src, defines=()):
    file = "kernels/" + name
    from projection import RATES

    src = src.replace('#include "optics.glsl"', read(HERE / "optics.glsl"))
    src = src.replace("GI_RATES", "vec4(" + ",".join(map(str, RATES)) + ")")
    write(K / (name + ".comp"), src)
    run(
        *tool("glslangValidator"),
        "-V",
        "-Os",
        "--target-env",
        "vulkan1.0",
        *["-D" + d for d in defines],
        file + ".comp",
        "-o",
        file + ".spv",
    )
    run(*tool("spirv-val"), "--target-env", "vulkan1.0", file + ".spv")


def host():
    generator = ["-G", "Visual Studio 17 2022", "-A", "x64"] if os.name == "nt" else []
    run("cmake", "-S", HERE, "-B", "obj", *generator, "-DCMAKE_BUILD_TYPE=Release")
    run("cmake", "--build", "obj", "--config", "Release", "--target", "fixed-bench", "--parallel", "6")


def directions():
    import numpy as np

    from directions import table

    np.concatenate([table(n, q) for n, q in [(6, 10), (8, 13), (12, 17)]]).tofile(K / "angles.dat")


def material():
    from projection import projection

    projection().tofile(K / "spectrum.dat")
    for part in ["fit", "scale", "splat"]:
        shader("import-" + part, read(HERE / "import.comp"), [part.upper() + "=1"])
    for part in ["catalog", "angular", "footprint", "motion-pack"]:
        shader(part, read(HERE / (part + ".comp")))


def transport():
    source = read(HERE / "transport.comp")
    for name in ["leaf", "rise", "fall", "receive", "expand", "narrow", "terminal"]:
        definitions = [name.upper() + "=1"]
        if name in ["expand", "narrow"]:
            definitions.append("FALL=1")
        if name == "terminal":
            definitions.extend(["FALL=1", "NARROW=1"])
        shader("material-" + name, source, definitions)
        shader("packed-" + name, source, [*definitions, "PACKED=1"])
    shader("packed-tile", source, ["LEAF=1", "PACKED=1", "TILE_X=1"])


def igpu():
    """Opt-in native pipelines. No change to the control shaders."""
    for part in ("classify", "interface", "receiver", "prepare"):
        shader("igpu-" + part, read(HERE / (part + ".comp")), ["IGPU=1"])
    shader("igpu-line", read(HERE / "igpu/line.comp"))
    bounce = read(HERE / "igpu/bounce.comp")
    shader("igpu-bounce8", bounce, ["ANGLES=1"])
    shader("igpu-bounce16", bounce, ["ANGLES=2"])
    source = read(HERE / "transport.comp")
    flags = ["IGPU=1", "PACKED=1"]
    shader("igpu-leaf", source, [*flags, "LEAF=1"])
    shader("igpu-tile", source, [*flags, "LEAF=1", "TILE_X=1"])
    shader("igpu-receive", source, [*flags, "RECEIVE=1"])
    direct = read(HERE / "igpu/direct.comp")
    for angles, step in ((4, 10), (2, 16)):
        shader(f"igpu-optics{8 * angles}", direct, ["PREPARE=1", f"ANGLES={angles}"])
        shader(f"igpu-direct{8 * angles}", direct, [f"ANGLES={angles}", f"DEPTH={step}"])
    shader("igpu-reduce", direct, ["COMBINE=1"])
    # Keep the original direction tables and benchmark profiles unchanged.
    from directions import table

    table(3, 6).tofile(K / "igpu-angles.dat")
    shader("eco-direct", direct, ["ECO=1", "ANGLES=2", "DEPTH=16"])
    shader("eco-reduce", direct, ["ECO=1", "ANGLES=2", "COMBINE=1"])
    shader("eco-prepare", read(HERE / "prepare.comp"), ["IGPU=1", "ECO=1"])
    shader("eco-bounce", bounce, ["ECO=1", "ANGLES=1"])


def columns():
    shader("prepare", read(HERE / "prepare.comp"))
    shader("columns", read(HERE / "sweep.comp"))


def beam():
    from beam.bins import constants, reduced_spectrum

    folder = HERE / "beam"
    includes = {
        "common.glsl": read(folder / "common.glsl"),
        "packet.glsl": read(folder / "packet.glsl"),
        "bins.glsl": constants(),
        "spectrum.glsl": reduced_spectrum(),
    }
    for part in ("layout", "prepare", "sweep", "scatter", "resolve"):
        source = read(folder / (part + ".comp"))
        for name, body in includes.items():
            source = source.replace(f'#include "{name}"', body)
        shader("beam-" + part, source, ["DEPTH=9"] if part == "sweep" else [])


def phase():
    from phase.basis import constants

    folder = HERE / "phase"
    common = read(folder / "common.glsl")
    layout = read(HERE / "beam/layout.comp")
    layout = layout.replace('#include "common.glsl"', read(HERE / "beam/common.glsl"))
    shader("phase-layout", layout, ["PHASE=1"])
    shader("phase-classify", read(HERE / "classify.comp"), ["IGPU=1", "PHASE=1"])
    hierarchy = read(HERE / "transport.comp")
    flags = ["PACKED=1", "PHASE=1"]
    shader("phase-leaf", hierarchy, [*flags, "LEAF=1"])
    shader("phase-tile", hierarchy, [*flags, "LEAF=1", "TILE_X=1"])
    shader("phase-receive", hierarchy, [*flags, "RECEIVE=1"])
    root = hierarchy.replace('#include "stagger.glsl"', read(folder / "stagger.glsl"))
    shader("phase-stagger", root, ["PACKED=1", "FALL=1", "NARROW=1", "STAGGER=1"])
    for part in ("extract", "resolve", "transport"):
        src = read(folder / (part + ".comp")).replace('#include "common.glsl"', common)
        if part == "transport":
            for name, taps in (("lite", 8), ("normal", 16), ("fine", 32)):
                shader("phase-" + name, src.replace('#include "cubature.glsl"', constants(taps)))
        elif part == "extract":
            for span in (16, 32):
                shader(f"phase-extract{span}", src, [f"SLAB={span}"])
        else:
            shader("phase-" + part, src)
            shader("phase-repack", src, ["REPACK=1"])


def hdr():
    folder = HERE / "hdr"
    common = read(folder / "common.glsl")
    for part in ("light", "scatter", "compose"):
        source = read(folder / (part + ".comp")).replace('#include "common.glsl"', common)
        shader("hdr-" + part, source)


if __name__ == "__main__":
    for task in sys.argv[1:] or [
        "host",
        "directions",
        "material",
        "transport",
        "columns",
        "classify",
        "line",
        "receiver",
        "interface",
        "igpu",
        "beam",
        "phase",
        "hdr",
    ]:
        if task == "host":
            host()
        elif task == "directions":
            directions()
        elif task == "material":
            material()
        elif task == "transport":
            transport()
        elif task == "columns":
            columns()
        elif task == "igpu":
            igpu()
        elif task == "beam":
            beam()
        elif task == "phase":
            phase()
        elif task == "hdr":
            hdr()
        elif task in ("classify", "line", "receiver", "interface"):
            shader(task, read(HERE / (task + ".comp")))
        else:
            raise ValueError(task)
