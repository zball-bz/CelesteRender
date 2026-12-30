"""Index the complete draw stream without conflating it with the sampled pixel masks."""
import argparse
import gzip
import hashlib
import json
import zlib
from collections import Counter
from itertools import groupby
from pathlib import Path

import numpy as np

from audit import BUILD, OUT, ROOT, RUNS, dump, load, reports, signature, timeline
from registry import LAYERS, registry, tiles

W, H, PAD = 320, 180, 64
CACHE = BUILD / "index"


def unpack(stream, rec):
    stream.seek(rec["start"])
    raw = zlib.decompress(stream.read(rec["size"]))
    planes = np.frombuffer(raw, "u1").reshape(-1, H, W, 4)
    count = 6 + int(rec["haveMesh"]) if rec["hasWorld"] else 1
    if len(planes) != count:
        raise ValueError(f"Corrupt sample {rec['serial']}: expected {count} planes")
    if rec["hasWorld"]:
        # CPU sprite coverage and native pixel centre rounding can differ at
        # a rotated edge. A completely empty game-layer texel cannot carry
        # an actor, emitter or occluder. Keep the raw capture untouched.
        empty = (planes[1, ..., 3] == 0) & (planes[3].view("<u4")[..., 0] != 0)
        if empty.any():
            planes = planes.copy()
            planes[3, empty] = 0
            rec["emptyStamps"] = int(empty.sum())
    return planes


def tile_grid(rec, side):
    codes = np.asarray(rec["geometry"][side], "u1").reshape(40, 57)
    y, x = rec["y"] % 8, rec["x"] % 8
    return codes.repeat(8, axis=0).repeat(8, axis=1)[y:y + H + 2 * PAD, x:x + W + 2 * PAD]


def groups(sections):
    """Keep every visit separate. Group consecutive menus/loaders into interludes."""
    extra = sum(1 for s in sections if s["chapter"])
    for playing, items in groupby(sections, key=lambda s: bool(s["chapter"])):
        if playing:
            yield from items
            continue
        parts = list(items)
        group = dict(parts[0], id=extra, chapter="UI", room=" → ".join(dict.fromkeys(s["room"] for s in parts)),
                     occurrence=1, samples=sum(s.get("samples", 0) for s in parts))
        for k in ("last", "stop", "rawEnd", "lastTicks"):
            group[k] = parts[-1][k]
        extra += 1
        yield group


def span(table, key, frame, n=1):
    stat = table.setdefault(key, [frame, frame, 0, 0])
    if stat[2] == 0 or stat[1] != frame:
        stat[2] += 1
    stat[1] = frame
    stat[3] += n


def pack_path(i):
    return CACHE / f"visit-{i:03}.json.gz"


def packets(i):
    with gzip.open(pack_path(i), "rt", encoding="utf8") as stream:
        return json.load(stream)


def trace(part, rec):
    """Continuous ranges, not first/last envelopes across an inactive gap.

    All game updates enter this index. A short event can have no sample;
    record -1 instead of claiming it was visible in an adjacent image.
    """
    live = {}
    keys = {"object:" + k for k in rec["objects"]}
    keys.update("anim:" + k for k in rec["states"])
    for src in rec["sources"]:
        key = src["kind"] + ":" + src["owner"]
        keys.add(key)
        if rec["size"]:
            on_screen = 0 <= src["x"] < W and 0 <= src["y"] < H
            score = (on_screen, src["alpha"])
            if score > part["lightScore"].get(key, (False, -1)):
                part["lightScore"][key] = score
                part["lightExample"][key] = len(part["shots"])
    for k in sorted(keys):
        run = part["active"].get(k)
        if run is None:
            run = [rec["last"], rec["last"], -1, -1, 0]
            part["ranges"].setdefault(k, []).append(run)
        run[1] = rec["last"]
        run[4] += 1
        if rec["size"]:
            if run[2] == -1:
                run[2] = len(part["shots"])
            run[3] = len(part["shots"])
        live[k] = run
    part["active"] = live


def summarize(rec, row, part, stream, assets):
    """Keep a report of true observations, never derive asset identities from RGB."""
    f = row["frame"]
    if row["chapter"]:
        trace(part, rec)
    for key, n in rec["draws"].items():
        aid = int(key)
        if not 1 <= aid <= len(assets):
            raise ValueError(f"Undeclared binding: {aid}")
        span(part["bindings"], aid, f, n)
    for key in rec["objects"]:
        span(part["objects"], key, f)
    for key in rec["states"]:
        span(part["states"], key, f)
    for src in rec["sources"]:
        span(part["lights"], src["kind"] + ":" + src["owner"], f)
    if not rec["size"]:
        return
    planes = unpack(stream, rec)
    rec["time"] = {k: row[k] for k in ("scene", "input", "line", "fileTicks", "x", "y", "cameraX", "cameraY",
                                        "zoom", "state", "flags")}
    rec["index"] = len(part["shots"])
    if rec["hasWorld"]:
        ids = planes[3:6].view("<u4").reshape(3, H, W)
        part["emptyStamps"] += rec.get("emptyStamps", 0)
        for layer, plane in zip(LAYERS, ids):
            if plane.max() > len(assets):
                raise ValueError(f"Out-of-range mask id {f}")
            counts = np.bincount(plane.ravel())
            for aid in np.flatnonzero(counts[1:]) + 1:
                if str(aid) not in rec["draws"] or assets[aid - 1]["layer"] != layer:
                    raise ValueError(f"Orphan mask {f}/{aid}")
                n = int(counts[aid])
                top = part["visible"].setdefault(int(aid), [0, 0, 0, 0])
                top[0] += 1
                top[1] += n
                if n > top[2]:
                    top[2:] = n, rec["index"]
        g = rec["geometry"]
        for side, prefix in [("fg", "F"), ("bg", "B")]:
            tile = tile_grid(rec, side)
            codes = np.bincount(tile[PAD:PAD + H, PAD:PAD + W].ravel())
            for code in np.flatnonzero(codes[1:]) + 1:
                span(part["tiles"], prefix + chr(code), f, int(codes[code]))
            part["halo"].update(prefix + chr(n) for n in set(g[side]) if n)
        for key in g["flags"]:
            span(part["flags"], key, f)
        for m in g["moving"]:
            span(part["moving"], m["owner"], f)
        for b in g["bodies"]:
            span(part["water"], "body", f)
            for curve in b["curves"]:
                span(part["water"], "top" if curve["sign"] > 0 else "bottom", f)
                for k in ("tension", "ripples"):
                    if curve[k]:
                        span(part["water"], k, f, curve[k])
        part["grades"].add(g["grade"] or "none")
        part["worldSamples"] += 1
    part["shots"].append(rec)


def collect(game):
    validation = load(OUT / "validation.json")
    folder = RUNS / validation["survey"]["name"]
    if load(folder / "end.json")["frames"] != validation["survey"]["frames"]:
        raise ValueError("Validation refers to a different survey")
    assets = load(folder / "assets.json")
    booster_paths = {str(a["id"]): "red" if "/boosterRed" in a["path"] else "green"
                     for a in assets if a["layer"] == "world" and a["owner"] == "Booster"
                     and a["path"].startswith("game/objects/booster/booster")}
    booster_evidence = {}
    paths = tiles(game, validation)
    CACHE.mkdir(parents=True, exist_ok=True)
    records = iter(reports(folder))
    rec = next(records)
    route = iter(timeline(folder))
    pages, objects, sources, used_tiles = [], set(), set(), set()
    with (folder / "frames.bin").open("rb") as stream:
        for meta in groups(load(OUT / "route.json")):
            info = dict(meta, shots=[], worldSamples=0, emptyStamps=0, bindings={}, visible={}, objects={}, states={}, lights={},
                        tiles={}, halo=set(), flags={}, water={}, moving={}, grades=set(), ordinal=len(pages),
                        ranges={}, active={}, lightExample={}, lightScore={})
            for update in range(meta["first"], meta["last"] + 1):
                row = next(route)
                if row["update"] != update:
                    raise ValueError("Timeline is not contiguous")
                if rec is not None and rec["serial"] == update:
                    summarize(rec, row, info, stream, assets)
                    rec = next(records, None)
            samples = info.pop("shots")
            # Use stable instance IDs across the entire route. Off-screen
            # lights and cropped black sprite outlines cannot tell red from
            # green. Frames with both variants are not identifying evidence.
            for s in samples:
                variants = {booster_paths[k] for k in s["draws"] if k in booster_paths}
                if len(variants) == 1:
                    for item in s["instances"]:
                        if item["kind"] == "Booster" and item["sprites"]:
                            booster_evidence.setdefault(item["id"], set()).update(variants)
            del info["active"], info["lightScore"]
            if not samples or len(samples) != info["samples"]:
                raise ValueError(f"Incomplete review: {meta['id']}")
            if meta["chapter"] != "UI" and not info["worldSamples"]:
                raise ValueError(f"No world frame: {meta['chapter']} {meta['room']}")
            objects.update(k for k in info["objects"] if ":" not in k)
            sources.update(k.split(":", 1)[1] for k in info["lights"])
            used_tiles.update(info["halo"])
            info["halo"] = sorted(info["halo"])
            info["grades"] = sorted(info["grades"])
            path = pack_path(meta["id"])
            with gzip.open(path.with_suffix(".tmp"), "wt", encoding="utf8", compresslevel=2) as out:
                out.write(json.dumps(samples, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
            path.with_suffix(".tmp").replace(path)
            pages.append(info)
    if rec or next(route, None) is not None or sum(s["samples"] for s in pages) != validation["sampled"]:
        raise ValueError("Incomplete report stream")
    record = registry(assets, paths, objects, sources, used_tiles)
    record["boosterVariants"] = {str(uid): next(iter(observed)) for uid, observed in booster_evidence.items()
                                 if len(observed) == 1}
    raw = {}
    for name in ("frames.bin", "frames.jsonl.gz", "timeline.tsv", "assets.json"):
        with (folder / name).open("rb") as input_data:
            raw[name] = hashlib.file_digest(input_data, "sha256").hexdigest()
    digest = signature([validation, raw, record, pages])
    dump(OUT / "registry.json", record)
    dump(OUT / "inventory.json", dict(digest=digest, raw=raw, pages=pages), compact=True)
    print(len(pages), "sections;", len(objects), "entity types;", len(sources), "light owners;",
          len(used_tiles), "grid families;", len(record["materials"]), "material keys")
    print(Counter(m["status"] for m in record["materials"].values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, default=ROOT.parent / "Celeste-dev")
    collect(parser.parse_args().game)
