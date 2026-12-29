"""Offline Core viewer. Browsing a shot never launches Celeste or calls a server."""

import argparse
import base64
import copy
import json
import zlib
from pathlib import Path

import numpy as np

import runtime as rt

HERE = Path(__file__).resolve().parent


def uri(p):
    return "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def pack(root, frame):
    tag = frame["tag"]
    d = rt.read_frame(root, tag)
    control = d["scene"][2]
    transport = d["scene"][4]
    tags = transport.copy()
    tags[..., 3] = transport[..., 0]
    tags[..., 0] = 0
    for j, layer in enumerate(d["emission"]):
        tags[np.any(layer > 0, axis=2), 0] = j + 1
    visible = d["emission"].astype("f4").sum(0).astype("<f2")
    chunks = [d["art"], d["gi"], d["back"], d["scene"][1], control, tags, visible]
    extra = []
    with np.load(root / "basis" / (tag + ".npz"), allow_pickle=False) as basis:
        zero = np.zeros((rt.HEIGHT, rt.WIDTH, 3), dtype="<f2")
        for name in rt.BASIS:
            if name in basis:
                direct, physical, legacy, returned = basis[name]
                chunks.extend((direct, legacy, physical))
                extra.append(returned)
            else:
                chunks.extend((zero, zero, zero))
                extra.append(zero)
        rho = d["scene"][3].copy()
        # Alpha is unused by RGB reflectance, including in archived v1 shots.
        rho[..., 3] = basis["fillCover"] if "fillCover" in basis else 0
        extra.extend([basis["aperture"], rho, d["layers"]])
    return b"".join(a.tobytes() for a in chunks + extra)


def compact_data(root, db):
    # Full native outputs, not CSS lighting or interpolated images.
    options = [
        ("furnace-0", "b-04 · 熔岩断层"),
        ("frozen-0", "b-04 · 同机位冷态"),
        ("cycle-hot-2", "b-01 · 弹块蓄力"),
        ("cycle-hot-5", "b-01 · 碎裂"),
        ("cycle-hot-8", "b-01 · 重组"),
        ("cycle-cold-2", "b-01 · 冰块蓄力"),
        ("bridge-0", "b-03 · 熔岩桥"),
        ("vault-0", "d-03 · 弹块井"),
        ("shaft-0", "d-00 · 火墙竖井"),
        ("east-0", "b-04 · 双弹块"),
    ]
    frames = {f["tag"]: f for s in db["scenes"] for f in s["frames"]}
    shots = []
    for key, title in options:
        f = frames[key]
        shots.append(
            {
                "title": title,
                "mode": f["mode"],
                "ports": f["ports"],
                "block": f["counts"]["block"],
                "outputs": {
                    v: uri(root / "previews" / key / (v + ".png"))
                    for v in ["off", "self", "background", "coupled", "final", "return", "aperture"]
                },
            }
        )
    movie = root / "movies/Core8A-Comparison.mp4"
    result = {"shots": shots}
    if movie.is_file():
        result["clip"] = "data:video/mp4;base64," + base64.b64encode(movie.read_bytes()).decode("ascii")
    report = root / "verification.json"
    if report.is_file():
        result["metrics"] = json.loads(report.read_text(encoding="utf8"))["measurements"]
    return result


def bundle(root, mini=False, quick=False):
    db = copy.deepcopy(rt.load_catalog(root))
    name = "mini" if mini else "viewer"
    blobs = []
    if mini:
        db = compact_data(root, db)
    else:
        if quick:
            for s in db["scenes"]:
                if s["key"] == "cycle-hot":
                    s["frames"] = [
                        f for f in s["frames"] if f["pose"] in ("Waiting", "Loaded", "Broken", "Flash")
                    ]
                else:
                    s["frames"] = s["frames"][:1]
        db["defaults"] = rt.DEFAULT
        db["presets"] = rt.PRESETS
        db["groups"] = [{"id": i + 1, "key": name} for i, name in enumerate(rt.BASIS)]
        for s in db["scenes"]:
            s["image"] = uri(root / "previews" / s["frames"][0]["tag"] / "final.png")
            for f in s["frames"]:
                payload = base64.b64encode(zlib.compress(pack(root, f), 6)).decode("ascii")
                blobs.append(
                    f'<script type="application/octet-stream" id="data-{f["tag"]}">{payload}</script>'
                )
    data = json.dumps(db, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (HERE / (name + ".html")).read_text(encoding="utf8")
    files = (
        [HERE / (name + ".js")]
        if mini
        else [HERE.parent / "resolve.js", HERE / "mix.js", HERE / (name + ".js")]
    )
    scripts = "\n".join(src.read_text(encoding="utf8") for src in files)
    assert "</script" not in scripts.lower()
    return (
        page.replace("__CSS__", (HERE / (name + ".css")).read_text(encoding="utf8"))
        .replace("__JS__", scripts)
        .replace("__INDEX__", data)
        .replace("__BLOBS__", "\n".join(blobs))
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=rt.ROOT)
    p.add_argument("--mini", action="store_true")
    p.add_argument(
        "--quick", action="store_true", help="A smaller selection of native frames at the same precision"
    )
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    path = a.output or (
        rt.BUILD / "inline.html" if a.mini else a.root / ("Core8A-Quick.html" if a.quick else "Core8A.html")
    )
    page = bundle(a.root, a.mini, a.quick)
    path.write_bytes(page.encode("utf8"))
    print(path.name, path.stat().st_size)
