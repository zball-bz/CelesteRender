"""60 Hz offline TAS film and a synchronized normal-control / timing view."""

import argparse
import json
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from beam_motion import CACHE, CLIPS, COUNT, RESULT

# Half-open capture ranges, not positions in the concatenated movie.
REPLAYS = (("clip-lake", 55, 103, 4), ("clip-under", 40, 82, 4), ("clip-under", 328, 364, 8))
TARGET = (1920, 1080)
INK, GRAY, MINT, GOLD = "#ecf3fa", "#a1b3c5", "#69e3ce", "#ffc578"


@lru_cache(None)
def font(size, bold=False):
    file = "msyhbd.ttc" if bold else "msyh.ttc"
    path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / file
    if not path.is_file():
        path = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
    return ImageFont.truetype(str(path), size)


def label(draw, xy, text, size=23, color=INK, bold=False, right=False):
    draw.text(xy, text, fill=color, font=font(size, bold), anchor="rm" if right else "lm")


def panel(im, values, x, y, width, height):
    im.paste(Image.fromarray(values).resize((width, height), Image.Resampling.NEAREST), (x, y))


def heat(values, signal):
    # One transfer curve for the entire movie, never a per-frame normalization.
    t = np.clip(np.arcsinh(np.abs(signal) * 150.0) / np.arcsinh(30.0), 0.0, 1.0)
    context = values @ np.array([0.04, 0.11, 0.015], "f4")
    color = np.where((signal >= 0.0)[..., None], [255, 161, 61], [61, 165, 255])
    return np.clip(context[..., None] + [4, 9, 16] + color * t[..., None], 0, 255).astype("u1")


def energy(signal):
    v = np.clip(np.log1p(20.0 * signal) / np.log1p(20.0), 0.0, 1.0)
    return np.clip(np.stack((8 + 245 * v**2, 14 + v * 251, 23 + 220 * np.sqrt(v)), 2), 0, 255).astype("u1")


def detail_window(record, center):
    """Keep both the player and the closest moving surface in the crop."""
    from lab import cap

    cap.select(2)
    s = cap.c.Sample(record["clip"], record["frame"])
    if s.info["update"] != record["update"]:
        raise ValueError("The source capture no longer matches this replay")
    px, py = center
    col = int(np.clip(px, 0, 319)) + (s.material.shape[1] - 320) // 2
    heights = [edge.y[col] for edge in s.interfaces if edge.active[col]]
    surface = min(heights, key=lambda h: abs(h - py), default=py)
    y = py - 49 + np.clip(0.4 * (surface - py), -23, 23)
    return s, int(np.clip(round(px) - 80, 0, 160)), int(np.clip(round(y), 0, 90))


def magnified_normals(im, s, x, y):
    """Diagnostic only: draw the input curve normals on the narrow-flux panel."""
    from water_view import interface_samples

    crop = im.crop((640, 669, 1280, 1029))
    d = ImageDraw.Draw(crop)
    left = x + (s.material.shape[1] - 320) // 2
    for edge, _, slope, active in interface_samples(s):
        for j in range(left, left + 160):
            if not active[j]:
                continue
            cx = 4 * (j - left) + 2
            cy = round(4 * (float(edge.y[j]) - y))
            d.line((cx - 2, cy, cx + 1, cy), MINT, 2)
            if (j + s.origin[0]) % 8 == 0:
                direction = np.array([-slope[j], 1.0])
                dx, dy = direction * (edge.sign * 24 / np.linalg.norm(direction))
                segment = (cx, cy, int(cx + dx), int(cy + dy))
                d.line(segment, INK, 4)
                d.line(segment, GOLD, 2)
    im.paste(crop, (640, 669))


class Replay:
    """Common edit list and identical integer-pixel crops for all A/B panels."""

    def __init__(self, records):
        self.records = records
        self.program = [(i, 1) for i in range(COUNT)]
        offset = {}
        for name, _ in CLIPS:
            offset[name] = next(i for i, row in enumerate(records) if row["clip"] == name)
        for name, start, end, rate in REPLAYS:
            for k in range(start, end):
                self.program.extend([(offset[name] + k, rate)] * rate)

    def detail(self, i):
        row = self.records[i]
        center = [r["player"] for r in self.records[max(0, i - 4) : i + 5] if r["clip"] == row["clip"]]
        return detail_window(row, np.mean(center, axis=0))

    def sequence(self):
        last, frame = None, None
        for entry in self.program:
            if entry != last:
                frame = self.draw(*entry)
                last = entry
            yield frame


class Compare(Replay):
    def __init__(self, records, metrics, rgb, light):
        super().__init__(records)
        self.rgb, self.light = rgb, light
        phase = "phase" in metrics["gpu_ms"]
        profiles = ("phase", "beam") if phase else ("beam", "beam-live")
        captions = ("PS-RHRC  ·  成片", "原 Beam  ·  对照") if phase else ("四分量 · 成片", "两分量 · 性能档")
        self.plate = Image.new("RGB", TARGET, "#0b1420")
        d = ImageDraw.Draw(self.plate)
        label(d, (30, 36), "对照  /  网格法线", 29, GRAY, True)
        solver = "PS-RHRC" if phase else "光束输运"
        label(d, (990, 36), f"{solver}  /  实录水面法线", 29, MINT, True)
        label(d, (30, 644), "受光变化  ·  实录法线减去对照", 24, INK, True)
        measured = "界面反射与折射  ·  实际受光" if phase else "界面反射与折射  ·  窄光束强度"
        label(d, (666, 644), measured, 24, INK, True)
        label(d, (1310, 644), "Vulkan  /  GPU 耗时", 24, INK, True)
        label(d, (1890, 644), metrics["gpu"], 20, GRAY, right=True)
        label(d, (30, 1052), "增强", 20, GOLD)
        label(d, (100, 1052), "减弱", 20, "#64b6ff")
        label(d, (185, 1052), "固定色标  |ΔY| ≥ 0.20 饱和", 19, GRAY)
        timing = "每帧中位数 · 含 HDR，不含传输、编码与 Present" if phase else "每帧中位数 · 不含传输、合成、编码与 Present"
        label(d, (1310, 1052), timing, 19, GRAY)
        self.times = np.array([[r[p] for p in profiles] for r in records])
        self.top = max(25.0, np.ceil(np.max(self.times) / 5) * 5)
        self.xs = np.linspace(1312, 1855, len(records)).round().astype(int)
        self.ys = (963 - self.times * 190 / self.top).round().astype(int)
        for value in (0, 1000 / 60, self.top):
            y = round(963 - value * 190 / self.top)
            d.line((1310, y, 1858, y), "#334354", 1)
            label(
                d,
                (1897, y),
                f"{value:.1f}" if 0 < value < self.top else str(int(value)),
                15,
                GRAY,
                right=True,
            )
        for j, name in enumerate(profiles):
            x = 1310 + j * 293
            color = (MINT, GOLD)[j]
            label(d, (x, 690), captions[j], 19, color)
            d.line(list(zip(self.xs.tolist(), self.ys[:, j].tolist())), color, 2)
            p95 = metrics["gpu_ms"][name]["full"]["p95"]
            label(d, (x, 1005), f"P95   {p95:.2f} ms", 20, color)
        d.line((self.xs[CLIPS[0][1]], 773, self.xs[CLIPS[0][1]], 963), "#526174", 1)

    def draw(self, i, rate):
        row = self.records[i]
        im = self.plate.copy()
        d = ImageDraw.Draw(im)
        slow = rate != 1
        if slow:
            stage, x, y = self.detail(i)
            crop = np.s_[y : y + 90, x : x + 160]
        else:
            crop = np.s_[:, :]
        a, b = (v[crop] for v in self.rgb[i])
        delta, pencil = (v[crop] for v in self.light[i])
        panel(im, a, 0, 74, 960, 540)
        panel(im, b, 960, 74, 960, 540)
        panel(im, heat(b, delta), 0, 669, 640, 360)
        panel(im, energy(pencil), 640, 669, 640, 360)
        if slow:
            magnified_normals(im, stage, x, y)
        legend = "对数显示 · 金色短线为水面法线" if slow else "线性光强 · 对数显示，非最终画面"
        label(d, (666, 1052), legend, 20, GRAY)
        title = "6A  ·  " + ("湖面上浮" if row["clip"] == "clip-lake" else "倒悬水池")
        label(
            d, (930, 36), f"{title}   /   {row['frame']:03d}   ·   两侧均关闭原版斜光", 22, GRAY, right=True
        )
        playback = f"2× 局部  ·  1/{rate} 速" if slow else "原速  ·  60 fps"
        label(d, (1890, 36), playback, 23, INK, right=True)
        d.line((self.xs[i], 772, self.xs[i], 963), "#a2adbf", 1)
        for j, color in enumerate((MINT, GOLD)):
            x, y = self.xs[i], self.ys[i, j]
            d.ellipse((x - 5, y - 5, x + 5, y + 5), fill=color)
            label(d, (1310 + j * 293, 734), f"{self.times[i, j]:.2f} ms", 33, INK, True)
        return np.asarray(im)


def verify(path, reference, count):
    fields = (
        "stream=width,height,codec_name,avg_frame_rate,color_space,nb_frames:frame=best_effort_timestamp_time"
    )
    info = json.loads(
        subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path])
    )
    (stream,) = info["streams"]
    if (
        stream["codec_name"] != "h264"
        or stream["color_space"] != "bt709"
        or stream["avg_frame_rate"] != "60/1"
        or int(stream["nb_frames"]) != count
        or (stream["width"], stream["height"]) != TARGET
    ):
        raise ValueError("Wrong stream format")
    pts = np.array([float(f["best_effort_timestamp_time"]) for f in info["frames"]])
    if len(pts) != count or np.max(abs(pts - np.arange(count) / 60.0)) > 1.0e-6:
        raise ValueError("Unexpected frame timestamps")
    choose = "select=" + "+".join(f"eq(n\\,{i})" for i in reference)
    pixels = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-nostdin",
            "-i",
            path,
            "-vf",
            choose + ",scale=1920:1080:in_color_matrix=bt709",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    decoded = np.frombuffer(pixels, "u1").reshape(len(reference), 1080, 1920, 3)
    mae = [float(np.abs(a.astype("i2") - b).mean()) for a, b in zip(decoded, reference.values())]
    if max(mae) > 4.0:
        raise ValueError(f"Decode mismatch: {mae}")
    return {
        "frames": count,
        "seconds": count / 60,
        "bytes": path.stat().st_size,
        "max_pts_error": float(np.max(abs(pts - np.arange(count) / 60.0))),
        "samples": list(reference),
        "max_sample_mae": max(mae),
    }


def encode(name, frames, count, clean, *, directory=RESULT):
    size = "320x180" if clean else "1920x1080"
    checks = {0, 48, CLIPS[0][1] - 1, CLIPS[0][1], CLIPS[0][1] + 50, CLIPS[0][1] + 345, COUNT - 1, count - 1}
    if not clean:
        checks.update(range(COUNT, count, 120))
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path = Path(tmp) / name
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            size,
            "-r",
            "60",
            "-i",
            "pipe:0",
            "-an",
            "-filter_threads",
            "4",
            "-vf",
            "scale=1920:1080:flags=neighbor:out_color_matrix=bt709,format=yuv420p",
            "-color_primaries",
            "bt709",
            "-colorspace",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:v",
            "libx264",
            "-crf",
            "10",
            "-preset",
            "fast",
            "-threads",
            "8",
            "-g",
            "120",
            "-movflags",
            "+faststart",
            str(path),
        ]
        samples = {}
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as ff:
            try:
                for i, image in enumerate(frames):
                    if i in checks:
                        samples[i] = image.repeat(6, 0).repeat(6, 1) if clean else image.copy()
                    ff.stdin.write(image.tobytes())
            finally:
                ff.stdin.close()
        if ff.returncode or set(samples) != checks:
            raise RuntimeError(f"{name}: incomplete export")
        report = verify(path, samples, count)
        path.replace(directory / name)
        print(name, report, flush=True)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpu", default="Offscreen", help="Device label from the benchmark log")
    args = parser.parse_args()
    summary = json.loads((RESULT / "metrics.json").read_text(encoding="utf8"))
    records = json.loads((CACHE / "motion.json").read_text(encoding="utf8"))
    rgb = np.load(CACHE / "rgb.npy", mmap_mode="r")
    light = np.load(CACHE / "light.npy", mmap_mode="r")
    if len(records) != COUNT or len(rgb) != COUNT or len(light) != COUNT:
        raise ValueError("Recording cache is incomplete")
    if any("ray_pixels_excluded" not in shot for shot in summary["clips"]):
        raise ValueError("Old water-art cache; rerun beam_motion.py without the stock shaft layer")
    report = {"gpu": args.gpu, "stock_water_rays": False, "slow_replays": REPLAYS}
    report["clean"] = encode("6A-Beam.mp4", rgb[:, 1], COUNT, True)
    view = Compare(records, {**summary, "gpu": args.gpu}, rgb, light)
    report["compare"] = encode("6A-Beam-Compare.mp4", view.sequence(), len(view.program), False)
    (RESULT / "video.json").write_text(json.dumps(report, indent=2), encoding="utf8")
