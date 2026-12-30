"""Build calibrated light sources and material data from the isolated probe captures."""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import numpy as np
from PIL import Image

import capture_sources as capture
import lighting
import surfaces

OUTPUT = capture.REPO / "out/emission-lab"
NAMES = {
    "torches": ("5A", "镜寺火廊", 0.13),
    "lanterns": ("3A", "旅馆灯笼", 0.36),
    "magma": ("8A", "熔岩断层", 0.38),
    "storm": ("9", "闪电回廊", 0.44),
    "lake": ("6A", "倒影晶脉", 0.41),
    "machine": ("1A", "机械指示灯", 0.46),
    "lamps": ("2A", "旧址吊灯", 0.39),
    "vault": ("5A", "神庙密室", 0.15),
    "inferno": ("8A", "核心火墙", 0.43),
    "temple": ("5A", "镜寺入口", 0.18),
    "core": ("8A", "山口微光", 0.83),
    "city": ("1A", "雪与钢梁", 1.0),
    "ridge": ("4A", "暮色山脊", 1.0),
    "reflection": ("6A", "积雪峭壁", 1.0),
    "hotel": ("3A", "旅馆外墙", 1.0),
    "farewell": ("9", "告别序章", 1.0),
}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def bind_masks(folder, objects, field, masks):
    """Deduplicate isolated, unoccluded sprite masks. A foreground overlap may
    hide part of one instance but must never erase a texel in the shared map."""
    by_id = {o["id"]: o for o in objects}
    for record in field.records:
        if record["rule"] not in ("vertex", "bloom-only"):
            continue
        obj = by_id[record["id"]]
        if not obj["mask"]:
            continue
        isolated = np.fromfile(folder / obj["mask"], dtype="u1").reshape(field.art.shape)
        w = lighting.emission_weight(record["kind"], isolated) * (isolated[..., 3] > 0)
        y, x = np.nonzero(w)
        if not len(y):
            continue
        x0, y0 = int(x.min()), int(y.min())
        patch = np.rint(255 * w[y0 : y.max() + 1, x0 : x.max() + 1]).astype("u1")
        h, b = patch.shape
        name = record["kind"] + "-" + sha256(bytes([b, h]) + patch.tobytes()).hexdigest()[:12]
        item = masks.setdefault(
            name, {"kind": record["kind"], "width": b, "height": h, "pixels": patch.ravel().tolist(), "uses": 0}
        )
        item["uses"] += 1
        if np.any((field.owner == record["id"]) & (w <= 0)):
            raise ValueError("A visible emitter doesn't match its isolated mask")
        record.update(mask=name, xy=[x0, y0])


def build_frame(path, textures, masks):
    meta = json.loads((path / "scene.json").read_text(encoding="utf-8-sig"))
    origin = np.add(meta["origin"], meta["offset"])
    objects = json.loads((path / "lights.json").read_text(encoding="utf-8-sig"))
    arrays = surfaces.typed(path, meta)
    planes, counts = surfaces.pack(arrays, meta)
    surfaces.apply_fields(planes, origin, textures)
    emit = lighting.Field(planes, origin).collect(objects, path, meta, surfaces.IDS["Fg"])
    bind_masks(path, objects, emit, masks)
    if emit.unknown:
        raise RuntimeError(f"Assign an explicit policy for {emit.unknown}")
    # Owners are frame-local. Stable keys are material + world texel or label + component.
    tags = np.stack([emit.group, emit.owner & 255, emit.owner >> 8, emit.excited], axis=2).astype("u1")
    outputs = {"planes": planes, "tags": tags, "emission": emit.visible.astype("<f2")}
    groups = []
    for key, samples in emit.samples.items():
        if samples or (emit.group == lighting.IDS[key]).any():
            groups.append(key)
            outputs["sources_" + key] = np.array(samples, dtype="<f4").reshape(-1, 12)
    for v in outputs.values():
        assert np.isfinite(v).all()
    assert np.array_equal(planes[0], arrays["albedo"])
    assert np.array_equal(planes[1], arrays["composite"])
    assert np.array_equal(planes[2], arrays["background"])
    assert np.array_equal(emit.group != 0, emit.visible.max(2) > 0)
    info = {
        "room": meta["room"],
        "origin": origin.tolist(),
        "groups": groups,
        "records": emit.records,
        "deduplicated": emit.deduplicated,
        "tiles": dict(counts),
        "owners": len(objects),
        "surfaces": int((tags[..., 0] > 0).sum()),
        "bloom": int((arrays["bloom"][..., 3] > 0).sum()),
        "lights": meta["emitters"],
        "albedo": sha256(planes[0].tobytes()).hexdigest(),
    }
    return info, outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=capture.SCRATCH / "sources")
    parser.add_argument("--root", type=Path, default=OUTPUT)
    args = parser.parse_args()
    profiles = surfaces.PROFILES
    textures = {p["id"]: surfaces.field(p) for p in profiles}
    directory = args.root / "textures"
    directory.mkdir(parents=True, exist_ok=True)
    for p in profiles:
        # Export data as RGBA8 so V1 can also load the numerical resources as HRT.
        Image.fromarray(textures[p["id"]]).save(directory / surfaces.texture_file(p))
    write_json(directory / "surfaces.json", profiles)
    props = {k: vars(v) for k, v in lighting.PROFILES.items()}
    far = {
        sid: {"kind": kind, "palette": {bytes(rgb).hex(): weight for rgb, weight in keys.items()}}
        for sid, (kind, keys) in lighting.FAR_KEYS.items()
    }
    write_json(directory / "emission.json", {"sources": props, "far": far})
    base = args.root / "inputs"
    base.mkdir(exist_ok=True)
    catalog = {
        "format": "CR-E1",
        "screen": [320, 180],
        "materials": profiles,
        "masks": {},
        "groups": [
            {"id": lighting.IDS[k], "key": k, "name": info[0], "color": info[1]}
            for k, info in lighting.GROUPS.items()
        ],
        "scenes": [],
    }
    total = 0
    for key, (chapter, label, ambient) in NAMES.items():
        folder = args.sources / key
        if not (folder / "done").is_file():
            raise RuntimeError(f"Missing capture for {key}")
        scene = {"key": key, "chapter": chapter, "label": label, "ambient": ambient, "frames": []}
        for index, d in enumerate(sorted(folder.glob("[0-9][0-9]"))):
            info, arrays = build_frame(d, textures, catalog["masks"])
            tag = key + "-" + str(index)
            info["tag"] = tag
            np.savez_compressed(base / (tag + ".npz"), **arrays)
            scene["frames"].append(info)
            total += 1
            if index == 0:
                # The data preview encodes linear peak (white = 1) times chroma, not albedo.
                e = arrays["emission"].astype("f4")
                rgba = np.zeros_like(arrays["tags"])
                rgba[..., :3] = np.rint(255 * e / np.maximum(e.max(2, keepdims=True), 1)).astype("u1")
                rgba[..., 3] = np.where(e.max(2) > 0, 255, 0)
                Image.fromarray(rgba).save(directory / (key + "-E.png"))
                print(
                    key,
                    info["room"],
                    info["surfaces"],
                    "emitting pixels:",
                    {k: len(arrays["sources_" + k]) for k in info["groups"]},
                    flush=True,
                )
        catalog["scenes"].append(scene)
    mask_dir = directory / "emitters"
    mask_dir.mkdir(exist_ok=True)
    for name, m in catalog["masks"].items():
        data = np.array(m["pixels"], dtype="u1").reshape(m["height"], m["width"])
        Image.fromarray(data).save(mask_dir / (name + ".png"))
    write_json(mask_dir / "index.json", catalog["masks"])
    write_json(base / "index.json", catalog)
    print(f"{total} frames. Art unchanged.")


if __name__ == "__main__":
    main()
