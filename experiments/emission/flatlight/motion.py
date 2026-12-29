"""Replay recorded Core or City updates, without interpolation, bloom or new capture."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from scipy.ndimage import distance_transform_edt

from bake import dispatch, display_buffer
from scene import BUILD, CLIPS, CITY_CLIP, H, W, OUT, core, prepare


def sources(city=False):
    clips = CITY_CLIP if city else CLIPS
    for key, count in clips.items():
        folder = (BUILD if city else core.BUILD) / "clips" / key
        paths = sorted((p for p in folder.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
        if not (folder / "done").is_file() or [int(p.name) for p in paths] != list(range(count)):
            raise ValueError(f"Incomplete capture: {key}")
        log = [core.read(p, "core") for p in paths]
        if not (np.diff([c["update"] for c in log]) == 1).all():
            raise ValueError(f"Nonconsecutive simulation updates: {key}")
        for i, c in enumerate(log):
            m = core.read(paths[i], "scene")
            origin = np.add(m["origin"], m["offset"]).tolist()
            yield {"tag": f"{key}-{i}", "update": c["update"], "mode": c["mode"], "origin": origin}


def stable_pairs(previous, frame, d, pixels, hist):
    # Compare the same static world texels, not the same screen coordinates.
    # Reject newly revealed art, actor contacts and room changes. This is a
    # temporal diagnostic, not a claim that moving lights must have zero effect.
    ok = (d.flags & 16 != 0) & (distance_transform_edt(~d.actor) > 24)
    origin = np.asarray(frame["origin"])
    if previous is not None and previous[0] == d.room:
        _, old_origin, old_mask, old_art, old_pixels = previous
        dx, dy = old_origin - origin
        if abs(dx) < W and abs(dy) < H:
            p = np.s_[max(dy,0):H+min(dy,0), max(dx,0):W+min(dx,0)]
            q = np.s_[max(-dy,0):H+min(-dy,0), max(-dx,0):W+min(-dx,0)]
            stable = ok[p] & old_mask[q] & (d.art[p] == old_art[q]).all(2)
            diff = np.abs(pixels[p][stable].astype(int)-old_pixels[q][stable]).max(1)
            hist["scroll" if dx or dy else "fixed"] += np.bincount(diff, minlength=256)
    return d.room, origin, ok, d.art, pixels


def replay(frames, raw, angles):
    protected = 0
    switches = []
    previous = None
    city = frames[0]["tag"].startswith("clip-city-")
    prior = None
    hist = {key: np.zeros(256, "i8") for key in ("fixed", "scroll")}
    with raw.open("wb") as out:
        for i in range(0, len(frames), 16):
            batch = frames[i:i+16]
            scenes = {f["tag"]: prepare(f["tag"]) for f in batch}
            jobs = [(k, *d.job(angles=angles), display_buffer(d)) for k, d in scenes.items()]
            for (k, rgb), record in zip(dispatch(jobs, display=True), batch, strict=True):
                d = scenes[k]
                if k != record["tag"] or not np.array_equal(rgb[d.actor], d.art[d.actor]):
                    raise ValueError(f"Frame order / actor mismatch: {k}")
                protected += int(d.actor.sum())
                if city:
                    prior = stable_pairs(prior, record, d, rgb, hist)
                state = (d.room, record["mode"])
                if state != previous:
                    switches.append({"frame": out.tell()//(H*W*3), "room": d.room, "mode": state[1]})
                previous = state
                out.write(rgb.tobytes())
            print(f"Rendered {i+len(batch)} / {len(frames)}", flush=True)
    if raw.stat().st_size != len(frames)*H*W*3:
        raise ValueError("Incomplete replay")
    report = {"frames": len(frames), "angles": angles, "bloom": 0, "actorPixels": protected,
              "changedActorPixelsBeforeEncoding": 0, "cuts": switches}
    if city:
        for key, bins in hist.items():
            total = int(bins.sum())
            if total:
                report[key] = {"sameTileSamples": total, "over8": int(bins[9:].sum()),
                               "p99": int(np.searchsorted(bins.cumsum(), .99*total))}
    return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--city", action="store_true")
    cli.add_argument("--out", type=Path, default=OUT)
    args = cli.parse_args()
    frames = list(sources(args.city))
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / ("City-XY-1080p60.mp4" if args.city else "Core-XY-1080p60.mp4")
    report = args.out / ("city-motion.json" if args.city else "motion.json")
    for path in (target, report):
        if path.exists():
            raise FileExistsError(path)
    with TemporaryDirectory(dir=args.out) as folder:
        raw, encoded = Path(folder)/"frames.rgb", Path(folder)/target.name
        stats = replay(frames, raw, 256)
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "320x180",
            "-r", "60", "-i", raw, "-vf", "scale=1920:1080:flags=neighbor:out_color_matrix=bt709,format=yuv420p",
            "-an", "-c:v", "libx264", "-crf", "12", "-preset", "fast", "-color_primaries", "bt709",
            "-colorspace", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", encoded,
        ], check=True)
        video = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-of", "json", "-count_frames", "-show_streams", encoded,
        ]))["streams"]
        stream, = video
        if (int(stream["nb_read_frames"]), stream["avg_frame_rate"], stream["width"], stream["height"]) != (
                len(frames), "60/1", 1920, 1080):
            raise ValueError("Encoded clip does not match the replay")
        stats["seconds"] = float(stream["duration"])
        stats["codec"] = stream["codec_name"]
        encoded.rename(target)
    report.write_text(json.dumps(stats, indent=2), encoding="utf8")
    print(stats)


if __name__ == "__main__":
    main()
