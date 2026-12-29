"""Frame-accurate playback from local CelesteRender captures. Silent display."""

import re
from argparse import ArgumentParser
from pathlib import Path

from PIL import Image

from gi_runtime import OPTICAL_METHODS, default_focus, run_hdr
from lab import OUT, cap, frame, run

FAMILIES = {"1A": 0, "4A": 1, "5A": 0, "6A": 2, "8A": 0}
PROFILES = ("material", "packed", "balanced", "quality", "economy", *OPTICAL_METHODS)


def replay_material(
    model, source, numbers, profile="material", guard=64, *, compose="auto", focus=None
):
    if not re.fullmatch("[a-z0-9-]+", source) or profile not in PROFILES:
        raise ValueError("Bad capture or material profile")
    if profile.startswith("beam") and model != 2:
        raise ValueError("Beam replay requires a 6A capture")
    if compose not in ("auto", "classic", "hdr"):
        raise ValueError("Unknown camera mode")
    camera = model == 2 and profile in OPTICAL_METHODS
    hdr = compose == "hdr" or (compose == "auto" and camera)
    if hdr and not camera:
        raise ValueError("The HDR camera requires a 6A capture and a Beam or Phase profile")
    if guard not in (40, 64) or any(n < 0 for n in numbers):
        raise ValueError("Bad guard or frame")
    for start in range(0, len(numbers), 24):
        batch = [frame(model, source, n, guard) for n in numbers[start : start + 24]]
        if hdr:
            for f, _, _, _, _, camera in run_hdr(batch, [profile], focus=focus, interface_only=True):
                yield f, cap.c.grade(camera.srgb)
        else:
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
    parser.add_argument("--compose", choices=("auto", "hdr", "classic"), default="auto")
    parser.add_argument(
        "--focus", type=float, help="HDR redistribution strength, 0..2.5 (Phase: 0, Beam: 1.5)"
    )
    parser.add_argument("--out", type=Path, default=OUT / "replay")
    args = parser.parse_args()
    if args.focus is None:
        args.focus = default_focus([args.method])
    if args.count < 1:
        parser.error("count must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    indices = range(args.first, args.first + args.count)
    for sample, image in replay_material(
        FAMILIES[args.chapter],
        args.capture,
        indices,
        args.method,
        args.guard,
        compose=args.compose,
        focus=args.focus,
    ):
        hdr = args.chapter == "6A" and args.method in OPTICAL_METHODS and args.compose != "classic"
        suffix = f"-hdr{args.focus:g}" if hdr else ""
        target = args.out / f"{sample.name}-{args.method}-g{args.guard}{suffix}.png"
        Image.fromarray(image).save(target)
        print(target, flush=True)
