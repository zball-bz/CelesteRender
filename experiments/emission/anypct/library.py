"""Export and verify the shared numeric surfaces used by the review adapter."""
import hashlib

import numpy as np
from PIL import Image
from scipy.ndimage import sobel

from audit import OUT, dump, load
from registry import TYPES
from surfaces import field, texture_file


def arrays(spec):
    hrt = field(spec)
    # Only the periodic microstructure component, not the world silhouette.
    h = (hrt[..., 0].astype("f4") - 128) * (0.4 / 255.0)
    dx, dy = (-sobel(h, axis=k, mode="wrap") * (3.8 / 8) for k in (1, 0))
    nz = 1.0 / np.sqrt(1 + dx*dx + dy*dy)
    unit = np.stack((dx*nz, dy*nz, nz), axis=-1)
    normal = np.rint(128 + 127*unit).astype("u1")
    return hrt, normal


def export(version, materials):
    directory = OUT / "materials" / version
    directory.mkdir(exist_ok=True, parents=True)
    manifest = {}
    filenames = set()
    for k, spec in TYPES.items():
        names = [texture_file(spec), texture_file(spec).removesuffix("-HRT.png") + "-N.png"]
        if any(name.casefold() in filenames for name in names):
            raise ValueError(f"Case insensitive collision: {names}")
        filenames.update(name.casefold() for name in names)
        data = arrays(spec)
        for filename, pixels in zip(names, data):
            temp = directory / (filename + ".tmp")
            Image.fromarray(pixels).save(temp, format="PNG")
            temp.replace(directory / filename)
        manifest[k] = dict(hrt=names[0], normal=names[1], used=k in materials,
                           profile=spec, rawHash=hashlib.sha256(data[0].tobytes()).hexdigest())
    dump(directory / "index.json", manifest)
    return manifest


def check(version, materials):
    directory = OUT / "materials" / version
    manifest = load(directory / "index.json")
    if set(manifest) != set(TYPES):
        raise ValueError("Incomplete surface library")
    names = set()
    for k, item in manifest.items():
        spec = TYPES[k]
        if item["used"] != (k in materials) or item["profile"] != spec:
            raise ValueError(f"Wrong binding for {k}")
        if k in materials and materials[k]["hrt"] != spec:
            raise ValueError(f"Renderer and library disagree on {k}")
        hrt, normal = arrays(spec)
        if (hrt.shape != (32, 32, 4) or not np.all(hrt[..., 3] == 255) or not np.ptp(hrt[..., 0]) or
                np.abs(hrt[..., 2].astype("f4") - 255*spec["trans"]).max() > .501):
            raise ValueError(f"Invalid height/roughness/transmission for {k}")
        if hashlib.sha256(hrt.tobytes()).hexdigest() != item["rawHash"]:
            raise ValueError(f"Non-repeatable HRT: {k}")
        for slot, pixels in (("hrt", hrt), ("normal", normal)):
            name = item[slot]
            if name.casefold() in names:
                raise ValueError(f"Duplicate file: {name}")
            names.add(name.casefold())
            with Image.open(directory / name) as stored:
                if not np.array_equal(pixels, np.asarray(stored)):
                    raise ValueError(f"Changed material data {k}/{slot}")
        # Compare the encoded boundary normals with derivatives of a tiled
        # neighbourhood. Clamp-to-edge normals introduce a moving seam.
        z = np.tile(hrt[..., 0].astype("f4"), (3, 3))
        x, y = (-sobel(z, axis=i)[32:64, 32:64] * (0.4/255 * 3.8/8) for i in (1, 0))
        n = (normal.astype("f4") - 128) / 127
        expected = np.stack([x, y, np.ones_like(x)], -1)
        expected /= np.linalg.norm(expected, axis=-1, keepdims=True)
        if np.max(np.abs(n - expected)) > .004:
            raise ValueError(f"Periodic normal mismatch for {k}")
    return len(names)
