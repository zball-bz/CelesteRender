"""Silent, integer-scaled exports and independent decode checks."""

import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from gi_motion import CLIPS, COUNT, frames
from gi_runtime import OUT

FILES = {"clean": "Material-GI-1080p60.mp4", "ab": "Material-GI-AB.mp4"}


def sequence(mode):
    for key in CLIPS:
        _, old, new = frames(key)
        yield key, new if mode == "clean" else np.concatenate([old, new], axis=2)


def export(mode):
    clean = mode == "clean"
    src = "320x180" if clean else "640x180"
    filt = (
        "scale=1920:1080:flags=neighbor:out_color_matrix=bt709,format=yuv420p"
        if clean
        else "scale=2560:720:flags=neighbor:out_color_matrix=bt709,format=yuv420p,pad=2560:768:0:48:0x101721"
    )
    if not clean:
        for x, label, color in [
            (24, "Previous    /    mixed sources", "bdcad9"),
            (1304, "Unified materials    /    fixed budget", "77e6d2"),
        ]:
            filt += rf",drawtext=fontfile='C\:/Windows/Fonts/seguisb.ttf':text='{label}':x={x}:y=9:fontsize=24:fontcolor=0x{color}"
    dest = OUT / FILES[mode]
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        file = Path(tmp) / "export.mp4"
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
            src,
            "-r",
            "60",
            "-i",
            "pipe:0",
            "-an",
            "-filter_threads",
            "4",
            "-vf",
            filt,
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
            "6",
            "-g",
            "120",
            "-movflags",
            "+faststart",
            str(file),
        ]
        total = 0
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            try:
                for key, batch in sequence(mode):
                    for rgb in batch:
                        proc.stdin.write(rgb.tobytes())
                        total += 1
                    print(mode, key, total, flush=True)
            finally:
                proc.stdin.close()
        if proc.returncode or total != COUNT:
            raise RuntimeError((total, proc.returncode))
        info = verify(mode, file)
        file.replace(dest)
        return info


def verify(mode, path):
    fields = "stream=width,height,codec_name,avg_frame_rate,color_space,nb_frames:frame=best_effort_timestamp_time"
    data = json.loads(
        subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", fields, "-of", "json", path])
    )
    assert len(data["streams"]) == 1
    vid = data["streams"][0]
    assert vid["avg_frame_rate"] == "60/1" and vid["color_space"] == "bt709" and vid["codec_name"] == "h264"
    assert int(vid["nb_frames"]) == COUNT
    expected = (1920, 1080) if mode == "clean" else (2560, 768)
    assert (vid["width"], vid["height"]) == expected
    pts = np.array([float(f["best_effort_timestamp_time"]) for f in data["frames"]])
    time_error = float(abs(pts - np.arange(COUNT) / 60.0).max())
    assert time_error < 1.0e-6
    base = 0
    positions, refs = [], []
    for _, seq in sequence(mode):
        for j in [0, len(seq) // 2, len(seq) - 1]:
            refs.append(seq[j].copy())
            positions.append(base + j)
        base += len(seq)
    filt = "select=" + "+".join("eq(n\\," + str(i) + ")" for i in positions)
    if mode == "ab":
        filt += ",crop=2560:720:0:48"
    filt += f",scale={refs[0].shape[1]}:180:flags=neighbor+full_chroma_int:in_color_matrix=bt709"
    pixels = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            path,
            "-vf",
            filt,
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    ref = np.stack(refs)
    image = np.frombuffer(pixels, "u1").reshape(ref.shape)
    mae = float(abs(ref.astype("i2") - image).mean())
    assert mae < 3.0, mae
    return {
        "frames": COUNT,
        "seconds": COUNT / 60,
        "bytes": path.stat().st_size,
        "positions": positions,
        "mae": mae,
        "maxTimeError": time_error,
    }


if __name__ == "__main__":
    checks = {k: export(k) for k in FILES}
    (OUT / "video.json").write_text(json.dumps(checks, indent=2))
    print(checks)
