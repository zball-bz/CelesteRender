"""Build a self-contained viewer from the verified offline linear bases."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import zlib

import numpy as np

from scene import HERE, OUT, PRIMARY
from study import CACHE

SHOTS = {
    "city": ("起点", "夜空光", "起点没有局部灯。夜空光只从前后景都空出的地方进入，雪面接光，镂空钢梁允许少量光穿过。"),
    "machine": ("缆车", "夜空光", "屏内只有三盏红色机械灯，右边屏外还有一颗草莓。这里沿用起点的夜空参数，没有单独补光。"),
    "ridge": ("落日", "暮光", "冷色天空和低角度暖光共用山脊的开口。留意同一根岩柱的向阳面与背光面。"),
    "temple": ("暗廊", "挂饰投光", "没有天光。除了玩家和追踪怪的灯，试把墙上 12 枚蓝紫挂饰当作微光源。这是材质假设，不是原版灯。"),
    "torches": ("火廊", "晶体与挂饰", "火炬和蓝焰属于局部灯。远处的红晶体不只自己发亮，还能把光投到砖墙和地面。"),
    "lake": ("水下晶岩", "晶岩与岩隙", "晶岩从暴露面向水道放光，也在同一块晶岩内散射。橙色来自远景岩隙，不从水面矩形抬亮整屏。"),
    "reflection": ("湖岸", "晨光", "天光经湖岸的开口进入。前景岩石会遮挡光线，浅色的雪面不会自行发光。"),
    "furnace": ("热态断层", "热裂隙", "保留熔岩、弹块和道具的局部光。改变背景热裂隙的投光，观察上方岩壁和弹块背面。"),
    "frozen": ("冷态断层", "冷裂隙与冰核", "同一房间冷却后，熔岩消失。冷裂隙与冰核能照亮大部分边缘，左上窄井深处仍然很暗。"),
    "cycle-hot": ("弹射", "热裂隙", "火球和弹块按实录状态发光；热裂隙独立调节。选择「遮挡差值」看角色挡住了哪些光路。"),
}
CAPTIONS = {
    "off": "左：旧版只去掉最终填充。新方案还改变了光源、传输与色调映射，不是只改了一个开关。",
    "art": "左：同一帧的原始游戏图层合成，不含新增光照。",
    "local": "左：只关闭新增投光，灯芯、远景自身颜色和原有对象灯不变。两侧默认使用相同曝光。",
    "uniform": "左：把新增投光的全图线性 RGB 总量按底色均匀分配，不计算遮蔽。右侧默认值和它等能量。",
    "direct": "左：关闭三次反弹，保留直接光和可见自发光。",
    "reflection": "左：只看间接光，显示增益 ×4。它来自受光的墙面，不包括灯芯和 Bloom。",
    "unblocked": "左：保持角色原画，但允许光穿过角色。对照图固定使用默认曝光和强度。",
    "delta": "左：角色挡光前后两张默认图的绝对差值 ×3。越亮说明附近受影响越大，角色本身没有被改色。",
    "sources": "左：蓝色为天空开口，橙色为远景光源，青色为发光晶岩，浅黄为灯采样点，粉色为角色，灰色为实体。",
}


def encode(data):
    return base64.b64encode(data).decode("ascii")


def movie(name):
    # An even number of encoded pixels per game pixel preserves the palette
    # at chroma subsampling boundaries. Use a seekable WebM, not a stream.
    with TemporaryDirectory() as directory:
        dest = Path(directory) / (name+".webm")
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-i", OUT/(name+"-XY-1080p60.mp4"),
            "-an", "-vf", "scale=640:360:flags=neighbor", "-c:v", "libvpx-vp9", "-b:v", "0",
            "-crf", "13", "-g", "60", "-threads", "4", "-row-mt", "1", "-speed", "3",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_trc", "bt709",
            "-color_primaries", "bt709", dest,
        ], check=True)
        return encode(dest.read_bytes())


def build(clips):
    metrics = json.loads((OUT/"metrics.json").read_text(encoding="utf8"))
    data = {"scenes": [], "captions": CAPTIONS, "bloom": metrics["bloomOptional"]}
    embedded = []
    for tag in PRIMARY:
        key = tag.rsplit("-", 1)[0]
        title, control, note = SHOTS[key]
        s = metrics["covers"][tag]
        multiple = metrics["allFrames"][key]
        data["scenes"].append({
            "tag": tag, "chapter": s["chapter"], "room": s["room"], "name": title,
            "control": control, "note": note, "previous": s["previous"]["dark"],
            "edges": s["edges"], "total": multiple["edges"], "oldTotal": multiple["previous"]["dark"],
            "newTotal": multiple["new"]["dark"],
        })
        with np.load(CACHE / (tag+".npz")) as z:
            raw = b"".join(z[k].tobytes() for k in ("art", "off", "uniform", "unblocked", "sources", "flags"))
            light = z["light"].astype("<f2")
            if not np.isfinite(light).all() or np.any(light < 0):
                raise ValueError("Invalid optical field: "+tag)
            raw += light.tobytes()
            # Only the regression runner reads these RGB8 reference bytes.
            (CACHE / (tag+".check")).write_bytes(b"".join(z[k].tobytes() for k in ("plain", "bloom", "local")))
        encoded = encode(zlib.compress(raw, 6))
        embedded.append(f'<script type="application/octet-stream" id="data-{tag}">{encoded}</script>')

    if clips:
        for chapter, name in (("1A", "City"), ("8A", "Core")):
            embedded.append(f'<script type="application/octet-stream" id="clip-{chapter}">{movie(name)}</script>')

    def read(name):
        return (HERE / name).read_text(encoding="utf8")

    html = (read("viewer.html").replace("/*STYLE*/", read("viewer.css"))
            .replace("/*MIX*/", read("mix.js")).replace("/*VIEW*/", read("viewer.js"))
            .replace("CATALOG", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
            .replace("POSTER", encode((OUT/"frames"/(PRIMARY[0]+".png")).read_bytes()))
            .replace("PAYLOAD", "\n".join(embedded)))
    dest = OUT / "FlatLight.html"
    dest.write_text(html, encoding="utf8")
    print(dest.name, dest.stat().st_size, "bytes")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--clips", action="store_true", help="Include the rendered 1A and 8A clips")
    build(cli.parse_args().clips)
