"""Capture a short render regression fixture in a disposable Windows Everest instance."""

import argparse
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def prepare(game, args, port):
    """Copy runtime files only. Never launch a test TAS in the user's install."""
    source = args.game.resolve()
    for path in source.iterdir():
        if path.is_file() and (path.suffix.lower() in {".exe", ".dll", ".json", ".yaml"} or
                               path.name in {"BuildIsFNA.txt", "gamecontrollerdb.txt", "steam_appid.txt"}):
            shutil.copy2(path, game)
    for name in ("Content", "everest-lib", "EverestSplash", "piton-apphosts", "CelesteStudio"):
        if (source / name).is_dir():
            shutil.copytree(source / name, game / name)
    # In particular, do not follow orig/Saves or orig/Content junctions.
    (game / "orig").mkdir()
    for path in (source / "orig").iterdir():
        if path.is_file():
            shutil.copy2(path, game / "orig")
    native = game / "lib64-win-x64"
    shutil.copytree(source / native.name, native, ignore=shutil.ignore_patterns("FNA3D.dll"))
    shutil.copy2(args.bin / "FNA3D.dll", native / "FNA3D.dll")

    saves, mods = game / "Saves", game / "Mods"
    saves.mkdir()
    mods.mkdir()
    settings = (source / "Saves/settings.celeste").read_text(encoding="utf-8-sig")
    for key, value in {"Fullscreen": "false", "LaunchInDebugMode": "true", "WindowScale": "4",
                       "VSync": "true", "SFXVolume": "0", "MusicVolume": "0"}.items():
        settings = re.sub(f"<{key}>[^<]*</{key}>", f"<{key}>{value}</{key}>", settings)
    (saves / "settings.celeste").write_text(settings, encoding="utf-8")
    # Initialize the disposable profile for the pinned Everest baseline.
    # Otherwise its first-run menu can cancel a TAS just as DebugRC starts.
    (saves / "modsettings-Everest.celeste").write_text(
        f"DebugRCPort: {port}\nDebugModeInEverest: true\nDiscordRichPresence: false\n"
        "AutoUpdateModsOnStartup: false\nCurrentVersion: 1.6662.0\n", encoding="utf-8")
    (saves / "modsettings-CelesteTAS.celeste").write_text(
        "Enabled: true\nInfoHud: false\nShowHitboxes: false\nSimplifiedGraphics: false\n"
        "LaunchStudioAtBoot: false\nAttemptConnectStudio: false\nShowStudioUpdateBanner: false\n",
        encoding="utf-8")
    shutil.copy2(source / "Mods/CelesteTAS.zip", mods)
    if args.gi:
        shutil.copytree(source / "Mods/CelesteGI", mods / "CelesteGI")
        (saves / "modsettings-CelesteGI.celeste").write_text("Enabled: true\n", encoding="utf-8")
    shutil.copy2(args.tas, game / "capture.tas")


def capture(game, args, port):
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def rc(path):
        with local.open(f"http://localhost:{port}/{path}", timeout=5) as response:
            return response.read().decode("utf-8")

    env = dict(os.environ, EVEREST_SAVEPATH=str(game), CELESTERENDER_CAPTURE=str(args.output),
               CELESTERENDER_START="trigger", CELESTERENDER_FRAMES=str(args.frames),
               CELESTERENDER_PASSES="1" if args.passes else "0")
    env.pop("FNA3D_DISABLE_TRACING", None)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    child = subprocess.Popen([game / "Celeste.exe", "--graphics", args.driver, "--disable-splash"],
                             env=env, cwd=game, startupinfo=startup)
    ready = False
    deadline = time.monotonic() + args.timeout

    def poll():
        if child.poll() is not None:
            raise RuntimeError(f"Celeste exited ({child.returncode})")
        if time.monotonic() > deadline:
            raise RuntimeError("Capture timed out; check the TAS, DebugRC and command size limit")
        time.sleep(0.03)

    try:
        log = game / "log.txt"
        while not log.exists() or f"http://localhost:{port}/" not in log.read_text(errors="replace"):
            poll()
        ready = True
        if not (args.output / "commands.bin").exists():
            raise RuntimeError("Capture is not armed. Build with -DCELESTERENDER_REPLAY=ON")
        # DebugRC starts in the title screen constructor. Wait until it is the
        # active scene: an earlier load command can be undone by startup.
        while True:
            poll()
            info = re.sub(r"<[^>]+>", " ", rc("tas/info"))
            if re.search(r"Game Info:\s*Oui(?:TitleScreen|MainMenu)\b", info):
                break
        tas = urllib.parse.quote(str(game / "capture.tas"), safe="")
        rc("tas/playtas?filePath=" + tas)
        while True:
            poll()
            info = re.sub(r"<[^>]+>", " ", rc("tas/info"))
            match = re.search(r"CurrentFrame:\s*(\d+)", info)
            if match and "Running: True" in info and int(match[1]) >= args.at:
                break
        if args.gi and "lastMode=2" not in rc("gi"):
            raise RuntimeError("CelesteGI is not rendering the requested scene")
        print(f"Trigger requested at TAS frame {match[1]}", flush=True)
        (args.output / "start").touch(exist_ok=False)
        while not (args.output / "manifest.txt").is_file():
            poll()
    finally:
        if ready and child.poll() is None:
            try:
                if "Running: True" in rc("tas/info"):
                    rc("tas/sendhotkey?id=Start&action=press")
                    time.sleep(0.25)
                rc("console?command=exit")
                child.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New capture directory, e.g. captures/1a.crtrace")
    parser.add_argument("--game", type=Path, default=ROOT.parent / "Celeste-dev")
    parser.add_argument("--bin", type=Path, default=ROOT / "build/replay/fna3d/Release")
    parser.add_argument("--tas", type=Path, default=ROOT / "tests/walk-1a.tas", help="Self-contained TAS")
    parser.add_argument("--at", type=int, default=150, help="Trigger once the TAS reaches this frame")
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--driver", choices=["Vulkan", "D3D11"], default="Vulkan")
    parser.add_argument("--gi", action="store_true", help="Include the installed unpacked CelesteGI mod")
    parser.add_argument("--passes", action="store_true", help="Capture all color pass outputs, starting one present after trigger")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This capture helper targets Windows; use native capture on other systems")
    args.output = args.output.resolve()
    if args.output.exists() or args.at < 0 or args.frames < 1 or args.timeout < 1:
        parser.error("Use a new output directory, nonnegative --at and positive --frames and --timeout")
    for path in [args.bin / "FNA3D.dll", args.bin / "celesterender-replay.exe",
                 args.game / "Celeste.exe", args.game / "Mods/CelesteTAS.zip", args.tas]:
        if not path.is_file():
            parser.error(f"Missing {path}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="CelesteRender-") as temp:
        game = Path(temp)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        prepare(game, args, port)
        try:
            capture(game, args, port)
        except Exception:
            if (game / "log.txt").is_file():
                print("\n".join((game / "log.txt").read_text(errors="replace").splitlines()[-10:]),
                      file=sys.stderr)
            raise
    manifest = (args.output / "manifest.txt").read_text(encoding="ascii")
    if args.passes and not manifest.startswith(("CelesteRender 2\n", "CelesteRender 3\n")):
        raise RuntimeError("Expected a pass capture. Rebuild the replay library with pass support.")
    print(args.output)
    print(manifest, end="")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as exc:
        sys.exit(str(exc))
