"""Bridge native float16 fields, JS and the lossless local data pack."""

import argparse
import json
import subprocess
import tempfile
import zlib
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUTPUT = REPO / "out/emission-lab"
CACHE = REPO / "build/emission-lab/fields"


def pack_frame(folder, root, frame):
    tag = frame["tag"]
    with np.load(root / "inputs" / (tag + ".npz"), allow_pickle=False) as scene:
        chunks = [scene[key].tobytes() for key in ("planes", "tags", "emission")]
    with np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as data:
        for key in frame["groups"]:
            field = data[key]
            if (
                field.shape != (3, 180, 320, 3)
                or field.dtype != np.dtype("<f2")
                or not np.isfinite(field).all()
            ):
                raise ValueError(f"Invalid basis {tag}/{key}")
            chunks.append(field.tobytes())
    binary = b"".join(chunks)
    if len(binary) != 180 * 320 * (24 + 6 + 18 * len(frame["groups"])):
        raise ValueError(tag)
    (folder / (tag + ".deflate")).write_bytes(zlib.compress(binary, 6))


def main(root=OUTPUT, cache=CACHE):
    cache.mkdir(exist_ok=True, parents=True)
    catalog = json.loads((root / "inputs/index.json").read_text(encoding="utf8"))
    for scene in catalog["scenes"]:
        for frame in scene["frames"]:
            pack_frame(cache, root, frame)
    (cache / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf8"
    )
    with tempfile.TemporaryDirectory(prefix="Emission-Layers-") as t:
        temp = Path(t)
        subprocess.run(["node", HERE / "inspect.cjs", cache, temp], check=True)
        for image in sorted(temp.glob("*.rgba")):
            name, mode = image.stem.split("-")
            dest = root / "previews" / name
            dest.mkdir(parents=True, exist_ok=True)
            Image.frombytes("RGBA", (320, 180), image.read_bytes()).save(dest / (mode + ".png"))
    print("Emissive fields:", sum(f.stat().st_size for f in cache.glob("*.deflate")), "bytes")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=OUTPUT)
    cli.add_argument("--cache", type=Path, default=CACHE)
    a = cli.parse_args()
    main(a.root, a.cache)
