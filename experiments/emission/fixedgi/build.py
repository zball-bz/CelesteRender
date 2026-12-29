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
    for part in ["catalog", "angular", "footprint"]:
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


def columns():
    shader("prepare", read(HERE / "prepare.comp"))
    shader("columns", read(HERE / "sweep.comp"))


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
        elif task in ("classify", "line", "receiver", "interface"):
            shader(task, read(HERE / (task + ".comp")))
        else:
            raise ValueError(task)
