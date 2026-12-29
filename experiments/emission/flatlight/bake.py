"""Offscreen Vulkan jobs, linear readback and an independent SDR resolve."""
import argparse
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image
from scipy.ndimage import convolve1d

from scene import BUILD, PRIMARY, GUARD, H, W, prepare, rgb8, runtime

EXE = BUILD / "gpu/Release/flatlight-bake.exe"
BLOOM = .16


def dispatch(jobs, display=False, quiet=True):
    """Each job is (key, scene bytes, light rows, optional display buffer)."""
    with TemporaryDirectory(dir=BUILD) as path:
        folder = Path(path)
        batch = []
        keys = []
        for key, scene, taps, *view in jobs:
            if key in keys:
                raise ValueError("Duplicate key: " + key)
            keys.append(key)
            batch.append(f"{key} view {len(taps)}")
            (folder / (key + ".scene")).write_bytes(scene)
            taps.astype("<f4").tofile(folder / (key + "-view.taps"))
            if display:
                (folder / (key + "-view.display")).write_bytes(view[0])
        runtime.run(folder, batch, display, EXE, BUILD, quiet)
        for key in keys:
            if display:
                v = np.fromfile(folder / (key + "-view.rgba"), "u1").reshape(H, W, 4)
                if not (v[..., 3] == 255).all():
                    raise ValueError("Bad display alpha")
                yield key, v[..., :3].copy()
            else:
                raw = np.fromfile(folder / (key + "-view.f32"), "<f4")
                final = raw[:8*H*W].reshape(2, H, W, 4)
                air = raw[8*H*W:].reshape(14, H+2*GUARD, W+2*GUARD, 4)
                v = np.concatenate([final, air[:, GUARD:GUARD+H, GUARD:GUARD+W]])
                if not np.isfinite(v).all() or v.min() < -1e-5:
                    raise ValueError(f"{key}: invalid transport {v.min()} .. {v.max()}")
                yield key, v


def display_buffer(d, bloom=0., exposure=1., bounce=1., visible=1., power=1.):
    header = struct.pack("<I6fI", 0, exposure, visible, power, bounce, bloom, 1., 0)
    v = np.zeros((H, W, 4), "<u4")
    v.view("<f4")[..., 1:] = d.emission
    return header + v.tobytes()


def bloom_delta(v):
    bright = v * np.maximum(0., 1.-1./np.maximum(.0001, v.max(2, keepdims=True)))
    result = -bright
    for weight, radius, sigma in [(.7, 4, 1.65), (.3, 11, 4.75)]:
        x = np.arange(-radius, radius+1)
        kernel = np.exp(-.5*(x/sigma)**2)
        kernel /= kernel.sum()
        temp = convolve1d(bright, kernel, axis=1, mode="constant")
        result += weight * convolve1d(temp, kernel, axis=0, mode="constant")
    return result


def srgb(v):
    v = np.clip(v, 0., 1.)
    return rgb8(np.where(v <= .0031308, v*12.92, 1.055*v**(1./2.4)-.055))


def tonemap(v):
    p = v.max(2, keepdims=True)
    h = np.maximum(0., p-.60)
    ratio = np.where(p > .60, (.60+.40*h/(.40+h))/np.maximum(.00001, p), 1.)
    t = np.clip(p/.075, 1e-30, 1.)
    hue = v * ratio * (t**(-.47) * (.53+.47*t))
    x = np.maximum(0., v-.60)
    channel = np.minimum(v, .60) + .40*x/(.40+x)
    u = np.clip((p-1.)/4., 0., 1.)
    return srgb(hue + (channel-hue) * (.44*u*u*(3.-2.*u)))


def resolve(d, direct, bounce, bloom=0., exposure=1.):
    v = (d.emission + direct + bounce) * exposure
    if bloom:
        v += bloom * bloom_delta(v)
    out = tonemap(v)
    out[d.actor] = d.art[d.actor]
    return out


def save(path, rgb):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb).save(path)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("tags", nargs="*", default=PRIMARY)
    cli.add_argument("--angles", type=int, default=256)
    cli.add_argument("--bloom", type=float, default=0.)
    cli.add_argument("--mode", default="all")
    args = cli.parse_args()
    frames = {k: prepare(k) for k in args.tags}
    jobs = [(k, *d.job(args.mode, args.angles)) for k, d in frames.items()]
    for key, v in dispatch(jobs, quiet=False):
        d = frames[key]
        D, B = v[:2, ..., :3]
        out = BUILD / "proof" / key
        save(out / "art.png", d.art)
        save(out / (args.mode+".png"), resolve(d, D, B, args.bloom))
        save(out / "direct.png", tonemap(D))
        save(out / "bounce.png", tonemap(B*6.))
        print(key, "D/B", round(float(D.sum()), 1), round(float(B.sum()), 1))


if __name__ == "__main__":
    main()
