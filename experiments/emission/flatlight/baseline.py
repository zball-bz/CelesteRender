"""Offline control only: replay the captured CelesteGI composite with its fill removed.

Readback from the old renderer is never used by scene.py or the Vulkan lighting pass.
Replaying the original fill must first reproduce the capture to one 8-bit code.
"""
import json

import numpy as np

from scene import H, W, CORE, RAW, composite, core, lighting


def luma(v):
    return v @ np.array([.2126, .7152, .0722])


def without_fill(d):
    key, number = d.tag.rsplit("-", 1)
    folder = (core.BUILD / "study" if key in CORE else RAW) / key / f"{int(number):02d}"
    m = json.loads((folder / "scene.json").read_text(encoding="utf8"))
    x, y = m["offset"]
    border = m["border"]

    def read(key, kind, *shape):
        return np.fromfile(folder / (key+".raw"), kind).reshape(shape)

    a = read("albedo", "u1", H, W, 4)
    bg = read("background", "u1", H, W, 4)
    if not np.array_equal(composite(a, bg), d.art):
        raise ValueError("Unmatched control capture: "+d.tag)
    target = read("composite", "u1", H, W, 4)
    medium = read("scattered", "<f2", *m["domain"][::-1], 4).astype(float)[y:y+H, x:x+W]
    own = (medium[..., 3] >= .9) & (luma(medium[..., :3]) > .001)
    F = read("fluence", "<f2", H+2*border, W+2*border, 4)[border:border+H, border:border+W, :3]
    sky = read("sky", "<f2", 4).astype(float)
    sky_lum = max(.0001, luma(sky[:3]/max(.0001, sky[3])))
    presence = min(1., 4*sky[3]) * min(1., sky_lum/.08)
    fill = (1.-m["darkness"])**2.4 * (1.-presence) + .5*presence
    flux = F.astype("f4") * (m["gain"]/(2.*np.pi)) * (.5/sky_lum)**presence
    alpha = a[..., 3:4]/255.
    base = lighting.linear(255.*a[..., :3]/np.maximum(1., a[..., 3:4]))
    yy, xx = np.indices((H, W))
    water = read("waterSurface", "<f4", 4, W)
    trans = np.ones_like(base)
    for i, (left, top, right, bottom) in enumerate(m["water"]):
        mask = (xx >= left) & (xx < right) & (yy >= top) & (yy < bottom)
        depth = np.maximum(0., yy-water[i])
        trans[mask] *= np.exp(-depth[mask, None]*np.array([.035, .012, .008]))

    def bayer(i, j):
        return (2*i+3*j)%4

    dither = (4*bayer(xx%2, yy%2)+bayer(xx//2%2, yy//2%2))/16.-.5

    def shade(bias):
        light = flux+bias
        light = .8*light+.2*luma(light)[..., None]
        light[own] *= np.minimum(1., 2./np.maximum(.0001, light[own].max(1, keepdims=True)))
        rgb = base*light*trans
        p = rgb.max(2, keepdims=True)
        shoulder = .6-.4*np.expm1(-np.maximum(0., p-.6)/.4)
        burn = np.clip((p-1.)/3., 0., 1.)*.15
        c = np.where(p <= .6, rgb, shoulder*((1.-burn)*rgb/np.maximum(.00001, p)+burn))
        code = np.where(c <= .0031308, 12.92*c, 1.055*c**(1/2.4)-.055)
        out = a.copy()
        out[..., :3] = np.rint(alpha*np.clip(255.*code+dither[..., None], 0., 255.)).astype("u1")
        return out

    diff = np.abs(shade(fill)[..., :3].astype(int)-target[..., :3])
    if diff.max() > 1:
        raise ValueError(f"{d.tag}: control is not comparable (error {diff.max()})")
    return composite(target, bg), composite(shade(0.), bg), int(diff.max())
