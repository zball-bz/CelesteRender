"""Isolated, unmodified CelesteTAS Any% playback for the material audit."""
import argparse
import hashlib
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
import zipfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build" / "anypct"
OUT = ROOT / "out" / "anypct"
ROUTE = "0 - Any%.tas"
sys.path.insert(0, str(ROOT / "tools"))
import capture


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(path, *cmd):
    return subprocess.check_output(["git", "-C", path, *cmd], encoding="utf8").strip()


def build(game):
    folder = BUILD / "probe"
    subprocess.run([
        "dotnet", "build", HERE / "probe" / "AnyReview.csproj", "-c", "Release", "-o", folder,
        "-p:Game=" + str(game), "-p:BaseIntermediateOutputPath=" + (BUILD / "obj").as_posix() + "/",
        "-p:UseSharedCompilation=false", "--nologo", "-v:q",
    ], cwd=HERE, check=True)
    return folder / "AnyReview.dll"


def snapshot(game, tas, exe):
    script = tas / ROUTE
    clock = re.search(r"FileTime:\s*([0-9:.]+)\((\d+)\)", script.read_text(encoding="utf-8-sig"))
    files = sorted(tas.rglob("*.tas"))
    with zipfile.ZipFile(game / "Mods/CelesteTAS.zip") as archive:
        manifest = archive.read("everest.yaml").decode("utf-8-sig")
    return {
        "entry": ROUTE, "revision": git(tas, "rev-parse", "HEAD"),
        "fileTime": clock[1], "timedSteps": int(clock[2]),
        "route": {p.relative_to(tas).as_posix(): digest(p) for p in files},
        "runtime": {f: digest(game / f) for f in [
            "Celeste.exe", "Celeste.dll", "FNA.dll", "lib64-win-x64/FNA3D.dll", "Mods/CelesteTAS.zip"
        ]},
        "tasVersion": re.search(r"Version:\s*([0-9.]+)", manifest)[1],
        "probe": digest(exe), "backend": "D3D11", "assets": {},
    }


def prepare(game, tas, exe, rig, dest, port):
    lock = snapshot(game, tas, exe)
    capture.prepare(rig, SimpleNamespace(game=game, bin=game / "lib64-win-x64", tas=tas / ROUTE, gi=False), port)
    route = rig / "route"
    for name, sha in lock["route"].items():
        p = route / name
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tas / name, p)
        if digest(p) != sha:
            raise RuntimeError(f"Changed TAS input {name}")
    for name, sha in lock["runtime"].items():
        if digest(rig / name) != sha:
            raise RuntimeError(f"Runtime mismatch: {name}")
    content = rig / "Content"
    for pattern in ["Maps/[0-8]*.bin", "Graphics/*.xml", "Graphics/Atlases/*.*"]:
        for path in sorted(content.glob(pattern)):
            if path.is_file():
                lock["assets"][path.relative_to(content).as_posix()] = digest(path)
    plug = rig / "Mods/RenderReview"
    plug.mkdir()
    shutil.copy2(exe, plug)
    shutil.copy2(HERE / "probe/everest.yaml", plug)
    settings = rig / "Saves/settings.celeste"
    source = settings.read_text(encoding="utf8")
    for name, val in {"WindowScale": "2", "VSync": "false", "Language": "english"}.items():
        source = re.sub(f"<{name}>[^<]*</{name}>", f"<{name}>{val}</{name}>", source)
    settings.write_text(source, encoding="utf8")
    lock["settings"] = {"game": digest(settings)}
    for path in sorted(settings.parent.glob("modsettings-*.celeste")):
        data = path.read_text(encoding="utf8").replace(f"DebugRCPort: {port}", "DebugRCPort: [local]")
        lock["settings"][path.name] = hashlib.sha256(data.encode()).hexdigest()
    lock["rebases"] = {name: [n for n, line in enumerate((route / name).read_text(encoding="utf-8-sig").splitlines(), 1)
                               if line.strip().lower().startswith("saveandquitreenter")] for name in lock["route"]}
    (dest / "lock.json").write_text(json.dumps(lock, indent=2), encoding="utf8")
    return route / ROUTE


def play(rig, entry, port, dest, mode, limit, tape):
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def request(path):
        with local.open(f"http://localhost:{port}/" + path, timeout=10) as result:
            return result.read().decode("utf8")

    start = time.monotonic()
    start_info = subprocess.STARTUPINFO()
    start_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    start_info.wShowWindow = subprocess.SW_HIDE
    env = dict(os.environ, EVEREST_SAVEPATH=str(rig), FNA3D_DISABLE_TRACING="1",
               RENDER_REVIEW_OUT=str(dest), RENDER_REVIEW_MODE=mode, RENDER_REVIEW_LIMIT=str(limit))
    env.pop("CELESTERENDER_CAPTURE", None)
    env.pop("RENDER_REVIEW_SHAKE", None)
    if tape:
        env["RENDER_REVIEW_SHAKE"] = str(tape)
    proc = subprocess.Popen(
        [rig / "Celeste.exe", "--graphics", "D3D11", "--disable-splash"], cwd=rig,
        env=env, startupinfo=start_info, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
    )
    log = rig / "log.txt"
    ready = False
    try:
        sent, status, last_change = False, "", start
        while proc.poll() is None:
            now = time.monotonic()
            if (dest / "failure.txt").exists():
                raise RuntimeError((dest / "failure.txt").read_text(encoding="utf8"))
            if (dest / "end.json").exists():
                end = json.loads((dest / "end.json").read_text(encoding="utf8"))
                print("finished", end, round(now - start, 1), "seconds", flush=True)
                break
            if not ready and log.is_file():
                ready = f"http://localhost:{port}/" in log.read_text(errors="replace")
            if ready and not sent:
                info = re.sub(r"<[^>]+>", " ", request("tas/info"))
                if re.search(r"Game Info:\s*OuiTitleScreen\b", info):
                    request("tas/playtas?filePath=" + urllib.parse.quote(str(entry), safe=""))
                    sent = True
                    last_change = now
                    print("Started", entry.name, mode, flush=True)
            if sent and (dest / "progress.txt").exists():
                try:
                    fresh = (dest / "progress.txt").read_text(encoding="utf8")
                except OSError:
                    fresh = ""
                if fresh and fresh != status:
                    last_change = now
                    status = fresh
                    print("frame", fresh, round(now - start, 1), "s", flush=True)
            if now - last_change > (120 if sent else 90):
                if ready:
                    print(re.sub(r"<[^>]+>", " ", request("tas/info"))[:800], flush=True)
                raise TimeoutError("No title screen or TAS progress")
            time.sleep(0.2 if sent else 0.1)
        else:
            raise RuntimeError(f"Game exited early ({proc.returncode})")
    finally:
        if ready and proc.poll() is None:
            try:
                request("console?command=exit")
                proc.wait(8)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if proc.poll() is None:
            proc.terminate()
            proc.wait(10)
        if log.exists():
            shutil.copy2(log, dest / "game.log")
        for f in ("errorLog.txt", "Saves/0.celeste"):
            if (rig / f).exists():
                shutil.copy2(rig / f, dest / Path(f).name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="New run id under build/anypct")
    parser.add_argument("--game", type=Path, default=ROOT.parent / "Celeste-dev")
    parser.add_argument("--tas", type=Path, default=ROOT.parent / "CelesteTAS-official")
    parser.add_argument("--mode", choices=["baseline", "survey"], default="baseline")
    parser.add_argument("--pair", help="Baseline only: replay observed summit shakes from this survey id")
    parser.add_argument("--limit", type=int, default=0, help="Stop a smoke test after N TAS frames")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9-]+", args.name) or args.limit < 0:
        parser.error("Use a new lowercase run id and a non-negative limit")
    tape = None
    if args.pair:
        if args.mode != "baseline" or not re.fullmatch("[a-z0-9-]+", args.pair):
            parser.error("Only a baseline can use a paired survey")
        tape = BUILD / "runs" / args.pair / "shakes.json"
        if not tape.exists() or not json.loads(tape.with_name("end.json").read_text())["survey"]:
            parser.error("Missing completed survey")
    game, tas = args.game.resolve(), args.tas.resolve()
    dest = BUILD / "runs" / args.name
    if dest.exists():
        parser.error("Refusing to overwrite a run")
    exe = build(game)
    dest.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="rig-", dir=BUILD) as temp:
        rig = Path(temp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        entry = prepare(game, tas, exe, rig, dest, port)
        play(rig, entry, port, dest, args.mode, args.limit, tape)


if __name__ == "__main__":
    main()
