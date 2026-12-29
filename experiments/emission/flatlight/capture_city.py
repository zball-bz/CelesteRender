"""Optional 1A motion test. Use the existing continuous probe in a disposable game."""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import capture_sources as capture


def main():
    if len(sys.argv) != 1:
        raise SystemExit("Run capture_city.py without arguments")
    source = capture.REPO.parent / "CelesteTAS-official/1A.tas"
    route, marker, _ = source.read_text(encoding="utf-8-sig").partition("#lvl_4\n")
    commands = [s.strip() for s in route.splitlines() if s.strip() and not s.startswith("#")]
    if not marker or not commands or commands[0] != "console load 1" or not all(
            re.fullmatch(r"\d+(,[A-Z])*", s) for s in commands[1:]):
        raise ValueError("Expected a standalone movement-only opening of 1A.tas")
    if sum(int(s.split(",")[0]) for s in commands[1:]) < 456:
        raise ValueError("Opening is too short for the selected capture")
    capture.SCRATCH = capture.REPO / "build/core8a"
    capture.SHOTS = {"clip-city": (route, 76, 360)}
    sys.argv[1:] = ["--all", "--dest", str(capture.REPO / "build/flatlight/clips")]
    capture.main()


if __name__ == "__main__":
    main()
