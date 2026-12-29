"""8A shots for the optional material probe. Run from the repository on Windows x64."""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import capture_sources as probe


def shot(x, y, mode=1, count=1, action="", at=172):
    # The normal game command triggers the actual CoreModeListener and parallax swaps.
    text = f"console hearts 4\nconsole load 9 {x} {y}\n 110\nconsole core {mode}\n"
    return text + (action or " 720\n"), at, count


TAKES = {
    "furnace": shot(4496, -992, count=3),
    "frozen": shot(4496, -992, mode=2, count=2),
    "east": shot(5304, -1048, count=2),
    "eastice": shot(5304, -1048, mode=2),
    "shaft": shot(6872, -2032, count=2),
    "bridge": shot(4048, -992, count=2),
    "vault": shot(7008, -3648, count=2),
    "run": shot(2952, -2032, action=" 132\n  40,R\n 480\n", count=6, at=241),
    "cycle-hot": shot(
        3088, -848, count=10, action=" 148\n   6,R\n  18,R,J\n  17,R\n  32\n   1,L,X\n  12,L\n 600\n"
    ),
    "cycle-cold": shot(
        3088, -848, mode=2, count=8, action=" 148\n   6,R\n  18,R,J\n  17,R\n  32\n   1,L,U,X\n  22,L\n 600\n"
    ),
}


CLIPS = {
    "clip-thermal": shot(
        4496, -992, count=180, at=175, action=" 126\nconsole core 2\n  74\nconsole core 1\n 600\n"
    ),
    "clip-impact": (TAKES["cycle-hot"][0], 218, 258),
}

if __name__ == "__main__":
    probe.SCRATCH = probe.REPO / "build/core8a"
    clips = "--clips" in sys.argv
    if clips:
        sys.argv.remove("--clips")
        if not any(k in sys.argv for k in CLIPS):
            sys.argv.append("--all")
    if "--dest" not in sys.argv and not any(item.startswith("--dest=") for item in sys.argv):
        sys.argv.extend(["--dest", str(probe.SCRATCH / ("clips" if clips else "study"))])
    probe.SHOTS = CLIPS if clips else TAKES
    probe.main([HERE / "CoreProbe.cs"])
