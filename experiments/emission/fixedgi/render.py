"""Frame-accurate playback from local CelesteRender captures. Silent display."""

import re
from argparse import ArgumentParser
from pathlib import Path

from PIL import Image

from lab import OUT, frame, run

FAMILIES = {"1A": 0, "4A": 1, "5A": 0, "6A": 2, "8A": 0}
PROFILES = ("material", "packed", "balanced", "quality", "economy", "beam", "beam-flat", "beam-live")


def replay_material(model, source, numbers, profile="material", guard=64):
    if not re.fullmatch("[a-z0-9-]+", source) or profile not in PROFILES:
        raise ValueError("Bad capture or material profile")
    if profile.startswith("beam") and model != 2:
        raise ValueError("Beam replay requires a 6A capture")
    if guard not in (40, 64) or any(n < 0 for n in numbers):
        raise ValueError("Bad guard or frame")
    for start in range(0, len(numbers), 24):
        batch = [frame(model, source, n, guard) for n in numbers[start : start + 24]]
        for f, _, view, fields, _ in run(batch, [profile], compact=True):
            yield f, f.display(view, fields)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("chapter", choices=FAMILIES)
    parser.add_argument("capture")
    parser.add_argument("first", type=int, nargs="?", default=0)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--guard", type=int, choices=(40, 64), default=64)
    parser.add_argument("--method", choices=PROFILES, default="material")
    parser.add_argument("--out", type=Path, default=OUT / "replay")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("count must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    indices = range(args.first, args.first + args.count)
    for sample, image in replay_material(
        FAMILIES[args.chapter], args.capture, indices, args.method, args.guard
    ):
        target = args.out / f"{sample.name}-{args.method}-g{args.guard}.png"
        Image.fromarray(image).save(target)
        print(target, flush=True)
