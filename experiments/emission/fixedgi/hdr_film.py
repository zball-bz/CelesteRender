"""60 Hz 6A replay, with an optional side-by-side camera and normal-response view."""

import json

import numpy as np
from PIL import Image, ImageDraw

from beam_film import (
    GOLD,
    GRAY,
    INK,
    MINT,
    REPLAYS,
    TARGET,
    Replay,
    encode,
    label,
    panel,
)
from beam_motion import CLIPS, COUNT
from hdr_motion import CACHE, CAMERAS, RESULT

LAVENDER = "#b0bdf8"
BLUE = "#73bbff"


def heat(context, response):
    """One fixed scale and identical backing art for both response maps."""
    dim = context @ np.array([0.042, 0.115, 0.018], "f4")
    bg = dim[..., None] + np.array([4, 10, 18], "f4")
    t = np.sqrt(np.minimum(np.abs(response) / np.float32(16), 1.0))[..., None]
    colors = np.array([[79, 175, 255], [255, 179, 83]], "f4")
    return np.rint(bg + t * (colors[(response > 0).astype("u1")] - bg)).astype("u1")


class CameraCompare(Replay):
    def __init__(self, records, metrics, rgb, response):
        super().__init__(records)
        self.rgb, self.response = rgb, response
        self.plate = Image.new("RGB", TARGET, "#0b1420")
        d = ImageDraw.Draw(self.plate)
        label(d, (28, 36), "原合成", 30, LAVENDER, True)
        label(d, (992, 36), "线性 HDR 合成", 30, MINT, True)
        label(d, (28, 643), "原合成  /  法线响应", 23, INK, True)
        label(d, (1306, 643), "HDR 合成  /  法线响应", 23, INK, True)
        label(d, (28, 1053), "下图：实录法线减去网格法线，取变化最大的 RGB 通道", 20, GRAY)
        label(d, (1306, 1053), "增加", 20, GOLD)
        label(d, (1380, 1053), "减少", 20, BLUE)
        label(d, (1892, 1053), "固定色标   |Δ| ≥ 16 饱和", 20, GRAY, right=True)

        label(d, (678, 686), "浅水区  /  平均绝对变化", 24, INK, True)
        label(d, (1242, 686), "8 bit  ·  全片", 20, GRAY, right=True)
        self.x = np.linspace(680, 1210, COUNT).round().astype(int)
        self.curves = []
        values = np.array([[r[k]["response"] for r in records] for k in CAMERAS], "f4")
        top = max(1, int(np.ceil(np.nanmax(values))))
        for level in (0, top / 2, top):
            y = 946 - round(144 * level / top)
            d.line((680, y, 1210, y), "#344557")
            label(d, (1245, y), f"{level:g}", 16, GRAY, right=True)
        cut = self.x[CLIPS[0][1]]
        d.line((cut, 802, cut, 946), "#59687b")
        for j, name in enumerate(CAMERAS):
            color = (LAVENDER, MINT)[j]
            x = 680 + j * 280
            label(d, (x, 745), ("原合成", "HDR")[j], 22, color)
            mean = metrics[name]["water_normal_response"]["mean"]
            label(d, (x + 97, 744), f"{mean:.2f}", 39, color, True)
            # Leave gaps where the pool is out of view, and never join the cut.
            curve = 946 - values[j] * 144 / top
            self.curves.append((curve, color))
            for i in range(1, COUNT):
                if records[i]["frame"] and np.isfinite(curve[i - 1 : i + 1]).all():
                    d.line((self.x[i - 1], round(curve[i - 1]), self.x[i], round(curve[i])), color, 2)
        label(d, (680, 993), "曲线为逐帧均值，空白处无可测浅水区", 20, GRAY)

    def draw(self, i, rate):
        row = self.records[i]
        im = self.plate.copy()
        d = ImageDraw.Draw(im)
        if rate == 1:
            crop = np.s_[:, :]
            speed = "原速   /   60 fps"
        else:
            _, x, y = self.detail(i)
            crop = np.s_[y : y + 90, x : x + 160]
            speed = f"局部 2×   /   1/{rate} 速"
        a, b = (frame[crop] for frame in self.rgb[i])
        for j, pixels in enumerate((a, b)):
            panel(im, pixels, j * 960, 74, 960, 540)
            panel(im, heat(a, self.response[i, j][crop]), j * 1280, 669, 640, 360)
        title = "湖面上浮" if row["clip"] == "clip-lake" else "倒悬水池"
        label(d, (930, 36), f"6A  ·  {title}    /    {row['frame']:03d}", 23, GRAY, right=True)
        label(d, (1892, 36), speed, 23, INK, right=True)
        label(d, (1242, 1053), "同一光场与水面  ·  均关闭原版斜光", 20, GRAY, right=True)
        x = self.x[i]
        d.line((x, 799, x, 948), "#a6b6c7")
        for curve, color in self.curves:
            if np.isfinite(curve[i]):
                y = round(curve[i])
                d.ellipse((x - 5, y - 5, x + 5, y + 5), fill=color)
        return np.asarray(im)


def main():
    metrics = json.loads((RESULT / "metrics.json").read_text(encoding="utf8"))
    records = json.loads((CACHE / "motion.json").read_text(encoding="utf8"))
    rgb = np.load(CACHE / "rgb.npy", mmap_mode="r")
    response = np.load(CACHE / "response.npy", mmap_mode="r")
    if len(records) != COUNT or rgb.shape != (COUNT, 2, 180, 320, 3) or response.shape != rgb.shape[:-1]:
        raise ValueError("Recording cache is incomplete")
    report = {"focus": metrics["focus"], "stock_water_rays": False, "slow_replays": REPLAYS}
    report["clean"] = encode("6A-HDR.mp4", rgb[:, 1], COUNT, True, directory=RESULT)
    view = CameraCompare(records, metrics, rgb, response)
    report["compare"] = encode(
        "6A-HDR-Compare.mp4", view.sequence(), len(view.program), False, directory=RESULT
    )
    (RESULT / "video.json").write_text(json.dumps(report, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
