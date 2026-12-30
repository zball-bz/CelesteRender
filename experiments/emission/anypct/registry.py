"""One material keyspace for atlas bindings, collision cells and optical sources."""
import colorsys
import hashlib
import re
import sys
from dataclasses import asdict
from xml.etree import ElementTree

from audit import HERE, ROOT, load

sys.path.insert(1, str(HERE.parent))
from lighting import PROFILES as BASE_EMITTERS, Profile
from surfaces import TYPES

RULES = load(HERE / "rules.json")
STAGE = load(HERE / "materials.json")
LIGHTS = load(HERE.parent / "flatlight/sources.json")
for section in ("rho", "skin"):
    LIGHTS[section].update(STAGE[section])
PROFILES = dict(BASE_EMITTERS)
EMITTERS = {}
for group, spec in STAGE["lights"].items():
    for owner in spec["owners"]:
        if owner in PROFILES:
            raise ValueError("Duplicate light role: " + owner)
        EMITTERS[owner] = spec
        PROFILES[owner] = Profile(group, tuple(spec["color"]), spec["radiant"],
                                  spec["power"], spec["reach"], spec["radius"])
OBJECTS = {owner: obj for obj in STAGE["objects"] for owner in obj["owners"]}
COATINGS = [(re.compile(pattern["match"], re.I), pattern) for pattern in STAGE["coatings"]]
BACKDROPS = [(re.compile(rule["match"], re.I), rule) for rule in STAGE["backdrops"]]
LAYERS = ("world", "back", "front")
UNKNOWN = {"missing", "unknown", "target"}
STATUSES = {"existing": "有实验参数", "procedural": "程序材质 · 待验收", "protected": "保留原画", "optical": "有光学界面",
            "missing": "缺专用参数", "target": "动态渲染目标", "unknown": "未分类",
            "native": "原生特效 / UI", "auxiliary": "非表面"}


def rgb(key):
    hue = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) / 2**32
    return [round(v * 255) for v in colorsys.hsv_to_rgb(hue, 0.64, 0.94)]


def tiles(game, validation):
    result = {}
    for side, name in [("F", "Foreground"), ("B", "Background")]:
        path = f"Graphics/{name}Tiles.xml"
        data = (game / "Content" / path).read_bytes()
        if hashlib.sha256(data).hexdigest() != validation["locked"]["assets"][path]:
            raise ValueError(f"Unmatched tile dictionary: {path}")
        for node in ElementTree.fromstring(data):
            if node.get("id") == "z":
                continue
            result[side + node.attrib["id"]] = "game/tilesets/" + node.attrib["path"]
    if len(set(result.values())) != len(result):
        raise ValueError("Ambiguous tileset name; qualify by layer")
    return result


def tile_info(key, path):
    surface = TYPES.get(key)
    rho = LIGHTS["rho"].get(key, LIGHTS["rho"]["other"]) if key.startswith("F") else None
    tau = LIGHTS["latticeTransmission"] if key == "F4" else surface["trans"] if surface else None
    status = "missing"
    if surface:
        status = "procedural" if surface["id"] > 26 else "existing"
    return dict(key=key, label=surface["name"] if surface else path.split("/")[-1], rear=STAGE["rear"].get(key),
                skin=LIGHTS["skin"].get(key, surface["depth"] if surface else None), kind="tile", status=status,
                priority=None if surface else "P1", path=path, hrt=surface, rho=rho, transmission=tau,
                action="" if surface else "缺 H/R/T。先检查同族复用，按瓦片轮廓接缝和覆盖面积决定是否补微结构。")


def actor(kind):
    return kind in RULES["actors"] or kind.startswith("NPC")


def owner_info(kind, *, target=False):
    key = ("target/" if target else "entity/") + kind
    if target:
        category, status, p = "target", "target", "P1"
        action = "获取独立渲染目标和遮罩；不能按普通精灵归属像素。"
    elif kind in RULES["noSurface"]:
        category, status, p, action = "logic", "auxiliary", None, ""
    elif actor(kind):
        category, status, p, action = "actor", "protected", None, ""
    elif kind in RULES["optics"]:
        category, status, p, action = "interface", "optical", None, ""
    elif kind in PROFILES:
        category, status, p, action = "emitter", "existing", None, ""
    elif kind in RULES["special"]:
        category, status, p = "dynamic", "missing", "P1"
        action = "检查动画、碰撞、受光与外投光是否同步；为状态建立材质规则。"
    elif kind in RULES["passThrough"]:
        category, status, p, action = "overlay", "native", None, ""
    else:
        category, status, p = "object", "unknown", "P2"
        action = "核对物件身份和有效像素，优先绑定现有材质族。"
    info = dict(key=key, label=kind, kind=category, status=status, priority=p,
                action=RULES["notes"].get(kind, action), owner=kind)
    if not target and kind in OBJECTS:
        info.update(status="procedural", optical=OBJECTS[kind], kind="dynamic", priority=None, action="")
    elif not target and kind in EMITTERS and not actor(kind):
        info.update(status="procedural")
    return info


def classify(asset, by_path):
    layer, owner, path = (asset[k] for k in ("layer", "owner", "path"))
    if layer not in LAYERS:
        return dict(key="native/" + layer, label=layer, kind="native", status="native", priority=None, action="")
    if asset["source"] != "atlas":
        return owner_info(owner or path, target=True)
    if path in by_path:
        return tile_info(by_path[path], path)
    if layer != "world":
        if owner == "Parallax":
            key = layer + "/" + path
        else:
            key = layer + "/" + owner
        if layer == "back":
            # A StarsBG batch may contain both a flat fill and actual stars.
            # Preserve separate material evidence for these two surfaces.
            for pattern, rule in BACKDROPS:
                if pattern.match(path):
                    return dict(key=key if owner == "Parallax" else key + "/stars", label=path if owner == "Parallax"
                                else rule["label"], kind="backdrop", status="procedural", priority=None,
                                action="", plate=rule)
        return dict(key=key, label=path if owner == "Parallax" else owner, kind="backdrop",
                    status="missing", priority="P1" if layer == "back" else "P2",
                    action="按实际图层区分天空开口、远景自亮和受光背景。" if layer == "back" else
                           "复核原有混合模式，前景遮罩不应同时作为墙体。")
    if owner == "Decal":
        # Atlas paths remain intact in the binding table. Only collapse the
        # two-digit animation suffix within a single decoration family.
        family = re.sub(r"\d{2,}$", "", path)
        for match, coat in COATINGS:
            if match.match(family.removeprefix("game/decals/")):
                return dict(key="decal/" + family, label=family, kind="decal", status="procedural",
                            priority=None, action="", optical=coat)
        return dict(key="decal/" + family, label=family, kind="decal", status="unknown", priority="P2",
                    action="区分贴花、窗户或发光装饰，先检查遮罩和发光需求。")
    return owner_info(owner or path)


def registry(assets, tile_paths, objects, sources, used_tiles):
    by_path = {p: k for k, p in tile_paths.items()}
    rows = {}
    bindings = []
    for a in assets:
        mat = classify(a, by_path)
        rows[mat["key"]] = mat
        bindings.append(dict(a, key=mat["key"]))
    for k in sorted(used_tiles):
        if k not in tile_paths:
            raise ValueError("Unknown grid code " + k)
        rows[k] = tile_info(k, tile_paths[k])
    # Some lights/triangle effects have no corresponding sprite at all.
    owners = {a["owner"] for a in bindings if a["layer"] in LAYERS}
    for name in sorted((objects - owners) | (sources - {m.get("owner") for m in rows.values()})):
        mat = owner_info(name)
        rows[mat["key"]] = mat
    for i, k in enumerate(sorted(rows), 1):
        m = rows[k]
        m.update(id=i, rgb=rgb(k))
        profile = PROFILES.get("Fg" if k in ("Fg", "FG") else m.get("owner"))
        if profile and m["kind"] != "target":
            m["light"] = asdict(profile)
    for a in bindings:
        a["mid"] = rows[a["key"]]["id"]
    return dict(schema=RULES["schema"], statuses=STATUSES, materials=rows, assets=bindings,
                tiles=tile_paths, emitters={k: asdict(v) for k, v in PROFILES.items()},
                environment=RULES["sky"], opticalParameters=LIGHTS, lightRoles=STAGE["lights"])
