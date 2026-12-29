"""Readback-only scene shots. The game runs from a disposable, isolated copy."""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SCRATCH = REPO / "build/emission-lab"
SHOTS = {
    # Player spawn, not a teleport into empty space. The room chooses live light states.
    "torches": ("console load 5 2456 1488\n 600\n", 165, 3),
    "lanterns": ("console load 3 2864 -208\n 600\n", 185, 3),
    "inferno": ("console hearts 4\nconsole load 9 6872 -2032\n 600\n", 175, 3),
    "magma": ("console hearts 4\nconsole load 9 4496 -992\n 600\n", 162, 3),
    "storm": ("console load 10 9384 -1872\n 600\n", 182, 3),
    "lamps": ("console load 2 400 -56\n 600\n", 175, 2),
    "machine": ("console load 1 2920 -1608\n 600\n", 154, 2),
    "vault": ("console load 5 2936 1416\n 600\n", 172, 3),
    "city": ("console load 1\n 150\n  16,R\n  15,R,J\n  15,R\n 400\n", 151, 3),
    "temple": ("console load 5 3296 1768\n 480\n", 162, 2),
    "reflection": ("console load 6\n 110\n   1,S\n   1,D,J\n 480\n", 190, 2),
    "ridge": ("console load 4\n 480\n", 165, 2),
    "farewell": ("console load 10\n 480\n", 170, 2),
    "hotel": ("console load 3\n 480\n", 177, 2),
    "core": ("console hearts 4\nconsole load 9\n 480\n", 175, 2),
    "lake": ("console load 6 11364 -414\n 480\n", 164, 2),
}


def prepare(extra_probes=()):
    # Only work with fresh scratch files. The regular GI project includes install targets.
    source = REPO.parent / "CelesteGI/Source"
    out = SCRATCH / "probe"
    out.mkdir(parents=True, exist_ok=False)
    for path in source.glob("*.cs"):
        shutil.copy2(path, out / path.name)
    project = (source / "CelesteGI.csproj").read_text(encoding="utf-8-sig")
    head, sep, _ = project.partition('<Target Name="CopyFiles"')
    if not sep or "<Target Name=" in head or "<UsingTask" in head:
        raise RuntimeError("Unrecognized GI project: refusing to deploy")
    (out / "CelesteGI.csproj").write_text(head + "</Project>\n", encoding="utf8")
    main = out / "GIRenderer.cs"
    code = main.read_text(encoding="utf-8-sig")
    call = "Composite(composite, albedo, gameplay, darkness);"
    if code.count(call) != 1 or code.count("class GIRenderer") != 1:
        raise RuntimeError("Unexpected GI renderer version")
    code = code.replace("class GIRenderer", "partial class GIRenderer")
    main.write_text(
        code.replace(
            call, call + "\n        ExportIfRequested(level, albedo, gameplay, background, attached);"
        ),
        encoding="utf8",
    )
    for name in ("MaterialProbe.cs", "LightProbe.cs"):
        shutil.copy2(HERE / name, out / name)
    for path in extra_probes:
        shutil.copy2(path, out / path.name)
    print(out)


def run(game, port, names, dest):
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def rc(path):
        with local.open(f"http://localhost:{port}/" + path, timeout=12) as r:
            return r.read().decode("utf8")

    def tas():
        return re.sub(r"<[^>]+>", " ", rc("tas/info"))

    def stop():
        if "Running: True" in tas():
            rc("tas/sendhotkey?id=Start&action=press")
            wait(lambda: "Running: True" not in tas(), 5)

    def wait(test, timeout=65):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            if process.poll() is not None:
                raise RuntimeError("Game exited")
            if (out / "error.txt").exists():
                raise RuntimeError((out / "error.txt").read_text(encoding="utf8")[:1600])
            if test():
                return
            time.sleep(0.04)
        raise TimeoutError("Scene or TAS did not become ready")

    out = game / "scene-capture"
    out.mkdir()
    for name in names:
        (game / (name + ".tas")).write_text(SHOTS[name][0], encoding="ascii")
    env = dict(os.environ, EVEREST_SAVEPATH=str(game), FNA3D_DISABLE_TRACING="1")
    env.pop("CELESTERENDER_CAPTURE", None)
    st = subprocess.STARTUPINFO()
    st.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    st.wShowWindow = subprocess.SW_HIDE
    process = subprocess.Popen(
        [game / "Celeste.exe", "--graphics", "Vulkan", "--disable-splash"], cwd=game, env=env, startupinfo=st
    )
    ready = False
    try:
        log = game / "log.txt"
        wait(lambda: log.is_file() and f"http://localhost:{port}/" in log.read_text(errors="replace"))
        ready = True
        wait(lambda: re.search(r"Game Info:\s*Oui(?:TitleScreen|MainMenu)\b", tas()))
        for name in names:
            stop()
            script, at, frames = SHOTS[name]
            tasPath = urllib.parse.quote(str(game / (name + ".tas")), safe="")
            print("Loading", name, flush=True)
            rc("tas/playtas?filePath=" + tasPath)

            def arrived(at=at):
                info = tas()
                m = re.search(r"CurrentFrame:\s*(\d+)", info)
                return "Running: True" in info and m and int(m[1]) >= at

            wait(arrived, 36)
            status = rc("gi")
            if "lastMode=2" not in status:
                raise RuntimeError(status[:650])
            tmp = out / "next"
            tmp.write_text(f"{name} {frames}", encoding="ascii")
            tmp.rename(out / "request")
            current = out / name
            wait((current / "done").exists, max(25, 10 + frames * 2))
            (current / "status.txt").write_text(status, encoding="utf8")
            (current / "take.tas").write_text(script, encoding="utf8")
            meta = json.loads((current / "00" / "scene.json").read_text(encoding="utf-8-sig"))
            if not (current / "00" / "fg.raw").is_file():
                raise RuntimeError("Incomplete capture")
            shutil.copytree(current, dest / name)
            print(
                name,
                meta["sid"],
                meta["room"],
                meta["origin"],
                meta["offset"],
                "frames",
                frames,
                "water",
                len(meta["water"]),
                "lights",
                meta["emitters"],
                "darkness",
                meta["darkness"],
                flush=True,
            )
    except Exception:
        if (game / "log.txt").is_file():
            print("\n".join((game / "log.txt").read_text(errors="replace").splitlines()[-12:]), file=sys.stderr)
        raise
    finally:
        if ready and process.poll() is None:
            try:
                stop()
                rc("console?command=exit")
                process.wait(6)
            except (OSError, subprocess.TimeoutExpired, RuntimeError):
                pass
        if process.poll() is None:
            process.terminate()
            process.wait(10)


def main(extra_probes=()):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--prepare", action="store_true", help="Create a non-deploying probe project")
    cli.add_argument("--all", action="store_true", help="Capture the full set")
    cli.add_argument("--dest", type=Path, default=SCRATCH / "sources")
    cli.add_argument("scenes", nargs="*")
    args = cli.parse_args()
    if args.prepare:
        prepare(extra_probes)
        return
    if args.all:
        args.scenes = list(SHOTS)
    if not args.scenes or len(set(args.scenes)) != len(args.scenes) or not set(args.scenes) <= SHOTS.keys():
        cli.error("Select --prepare, --all, or unique names from: " + ", ".join(SHOTS))
    sys.path.insert(0, str(REPO / "tools"))
    import capture

    dest = args.dest.resolve()
    if any((dest / n).exists() for n in args.scenes):
        raise SystemExit("A requested capture already exists. Use a fresh --dest.")
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="CelesteRender-Scene-") as folder:
        game = Path(folder)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        template = SimpleNamespace(
            game=REPO.parent / "Celeste-dev",
            bin=REPO / "build/replay/fna3d/Release",
            gi=True,
            tas=REPO / "tests/walk-1a.tas",
        )
        capture.prepare(game, template, port)
        for ext in ("dll", "pdb"):
            f = "CelesteGI." + ext
            shutil.copy2(SCRATCH / "probe/bin/Release/net8.0" / f, game / "Mods/CelesteGI/bin" / f)
        run(game, port, args.scenes, dest)


if __name__ == "__main__":
    main()
