"""Align CelesteTAS playbacks by the observed input step and exact Level state, not wall time."""
import argparse
import csv
import gzip
import hashlib
import itertools
import json
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build/anypct"
OUT = ROOT / "out/anypct"
RUNS = BUILD / "runs"
AREAS = {
    "0A": "序章", "1A": "废弃城市", "2A": "古代遗迹", "3A": "天际度假山庄",
    "4A": "黄金山脊", "5A": "镜之神殿 · 取磁带", "5B": "镜之神殿 B 面",
    "6A": "深沉反思 · 取磁带", "6B": "深沉反思 B 面", "7A": "山顶", "8A": "尾声",
}
COLUMNS = ["step", "frame", "chapter", "room", "x", "y", "cameraX", "cameraY", "zoom",
           "state", "flags", "fileTicks", "deaths", "input", "line"]
NUMBERS = ["update", "frame", "flags", "step", "fileTicks", "total"]


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def dump(path, data, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, allow_nan=False,
                         indent=None if compact else 2, separators=(",", ":") if compact else None)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf8")
    tmp.replace(path)


def reports(folder):
    with gzip.open(folder / "frames.jsonl.gz", "rt", encoding="utf8") as stream:
        for line in stream:
            yield json.loads(line)


def timeline(folder):
    with (folder / "timeline.tsv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            for key in NUMBERS:
                row[key] = int(row[key])
            yield row


def signature(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def check(folder):
    meta = load(folder / "lock.json")
    stats = load(folder / "stats.json")
    end = load(folder / "end.json")
    log = (folder / "game.log").read_text(encoding="utf8", errors="replace")
    if "ENCOUNTERED A CRITICAL ERROR" in log or (folder / "failure.txt").exists():
        raise ValueError(f"Capture failed: {folder.name}")
    if end["last"] != end["total"] or not end["last"] or end["scene"] != "OuiJournal::":
        raise ValueError(f"Not a complete route: {end}")
    if end["frames"] != end["draws"] or end["fileTime"] != meta["timedSteps"] * 170000:
        raise ValueError(f"Update/draw or end clock mismatch: {end}")
    if (stats["CheatMode"] or stats["AssistMode"] or stats["FileSlot"] != 0 or stats["Time"] != end["fileTime"]
            or [c["ID"] for c in stats["areas"]] != list(range(9))):
        raise ValueError("Save flags or time differ from official route")
    for c in stats["areas"]:
        b = c["ID"] in (5, 6)
        if not c["modes"][int(b)]["Completed"] or (b and not c["Cassette"]):
            raise ValueError(f"Missing chapter clear/cassette: {c}")
    modules = [s.split("for module ")[-1].rstrip(".") for s in log.splitlines() if "Registered code module " in s]
    if len(modules) != 3 or not all(any(m.startswith(prefix) for m in modules)
                                    for prefix in ["Everest ", "CelesteTAS ", "RenderReview "]):
        raise ValueError(f"Unexpected mods: {modules}")
    versions = [s.split("VersionCelesteString: ", 1)[1] for s in log.splitlines() if "VersionCelesteString: " in s]
    if not versions or "FNA3D Driver: " + meta["backend"] not in log or "CelesteTAS " + meta["tasVersion"] not in modules:
        raise ValueError("Unexpected game backend")
    used = load(folder / "used.json")
    selected = {key: meta["route"][key] for key in used}
    rows = list(timeline(folder))
    if len(rows) != end["frames"] or rows[-1]["frame"] != end["last"]:
        raise ValueError("Truncated timeline")
    rebases, paused = [], Counter()
    prev = old_total = step = 0
    for idx, row in enumerate(rows, 1):
        if row["update"] != idx:
            raise ValueError("Missing game update")
        if row["frame"] != prev:
            step += 1
            if row["frame"] != prev + 1:
                rebases.append(dict(at=step, before=prev, after=row["frame"], totalBefore=old_total,
                                    totalAfter=row["total"], file=row["input"], line=int(row["line"])))
                if (row["total"] == old_total or row["input"] not in selected or
                        int(row["line"]) not in meta["rebases"][row["input"]]):
                    raise ValueError(f"Unexplained input discontinuity {rebases[-1]}")
        else:
            paused[row["scene"]] += 1
        if row["step"] != step:
            raise ValueError("Invalid logical input ordinal")
        prev, old_total = row["frame"], row["total"]
    if end["step"] != step or old_total != end["total"]:
        raise ValueError("Incorrect terminal cursor")
    visits, sections = [], []
    order = Counter()
    for (chapter, room), group in itertools.groupby(rows, key=lambda r: (r["chapter"], r["room"] or r["scene"])):
        rr = list(group)
        part = dict(first=rr[0]["update"], last=rr[-1]["update"], start=rr[0]["step"], stop=rr[-1]["step"],
                    rawStart=rr[0]["frame"], rawEnd=rr[-1]["frame"], firstTicks=rr[0]["fileTicks"],
                    lastTicks=rr[-1]["fileTicks"], chapter=chapter, room=room)
        if chapter:
            order[chapter, room] += 1
            part.update(id=len(visits), occurrence=order[chapter, room],
                        inputs=sorted({r["input"] for r in rr}), counts=len(rr),
                        transition=sum(bool(r["flags"] & 1) for r in rr),
                        story=sum(bool(r["flags"] & 2) for r in rr),
                        pause=sum(bool(r["flags"] & 4) for r in rr),
                        wipe=sum(bool(r["flags"] & 8) for r in rr),
                        dead=sum(bool(r["flags"] & 16) for r in rr))
            visits.append(part)
        sections.append(part)
    if [key for key, _ in itertools.groupby(v["chapter"] for v in visits)] != list(AREAS):
        raise ValueError("Unexpected chapter order")
    states = [[r[k] for k in COLUMNS] for r in rows if r["chapter"]]
    profile = dict(version=versions[0], modules=modules, scripts=selected, runtime=meta["runtime"],
                   revision=meta["revision"], assets=meta["assets"], settings=meta["settings"],
                   entry=meta["entry"], fileTime=meta["fileTime"], timedSteps=meta["timedSteps"],
                   backend=meta["backend"])
    report = dict(name=folder.name, **end, paused=paused, gameSteps=len(states), reparse=rebases,
                  deaths=stats["TotalDeaths"], stats=stats["areas"], rooms=len(order), visits=len(visits),
                  inputFiles=len(used), profileHash=signature(profile), stateHash=signature(states), probe=meta["probe"])
    return profile, report, rows, states, visits, sections


def verify(reference, recorded, *, allow_new=False):
    profile, anchor, _, expected, _, _ = check(reference)
    other, report, rows, states, visits, sections = check(recorded)
    if other != profile:
        raise ValueError("Inputs, settings, maps or runtime changed")
    if (anchor["probe"] != report["probe"] or anchor["survey"] or not report["survey"]
            or report["replayed"] or not anchor["replayed"]):
        raise ValueError("Require an observational survey and its paired control from the same build")
    shakes = load(recorded / "shakes.json")
    if (not shakes or len(shakes) != report["shakeCount"] or len(shakes) != anchor["shakeCount"]
            or shakes != load(reference / "shakes.json")):
        raise ValueError("Unpaired summit shake trace")
    pin = dict(revision=profile["revision"], entry=profile["entry"], version=profile["version"],
               modules=profile["modules"], backend=profile["backend"], fileTime=profile["fileTime"],
               timedSteps=profile["timedSteps"], scripts=signature(profile["scripts"]),
               runtime=signature(profile["runtime"]), assets=signature(profile["assets"]),
               steps=report["step"], cursor=report["last"], reparse=report["reparse"],
               route=signature([[v[k] for k in ("chapter", "room", "start", "stop")] for v in visits]))
    if not allow_new and pin != load(HERE / "baseline.json"):
        raise ValueError("The pinned Any% profile changed. Use --allow-new only for an intentional rebaseline.")
    if anchor["stats"] != report["stats"] or anchor["step"] != report["step"]:
        raise ValueError("Different save outcome")
    if expected != states:
        if len(expected) != len(states):
            raise ValueError(f"Level count mismatch {len(expected)} vs {len(states)}")
        diffs = Counter(k for a, b in zip(expected, states) for k, x, y in zip(COLUMNS, a, b) if x != y)
        raise ValueError(f"Level replay mismatch: {diffs}")
    by_update = {}
    for s, section in enumerate(sections):
        for i in range(section["first"], section["last"] + 1):
            by_update[i] = s
    count = total = pos = previous = last_step = 0
    index = load(recorded / "capture.json")
    assets = load(recorded / "assets.json")
    if index["assets"] != len(assets) or any(a["id"] != i for i, a in enumerate(assets, 1)):
        raise ValueError("Broken asset table")
    for rec in reports(recorded):
        serial = rec["serial"]
        row = rows[serial - 1]
        if (serial <= previous or rec["last"] != row["frame"] or rec["step"] != row["step"]
                or rec["start"] != pos or not 0 <= rec["step"] - last_step <= 1):
            raise ValueError(f"Invalid frame index: {serial}")
        last_step = rec["step"]
        previous = serial
        section = sections[by_update[serial]]
        if rec["size"]:
            if bool(rec["geometry"]) != rec["hasWorld"]:
                raise ValueError(f"Missing geometry: {serial}")
            pos += rec["size"]
            count += 1
            section["samples"] = section.get("samples", 0) + 1
        if rec["hasWorld"]:
            total += 1
            section["world"] = section.get("world", 0) + 1
        if row["chapter"]:
            section["tracked"] = section.get("tracked", 0) + 1
    if (count != index["sampleCount"] or pos != (recorded / "frames.bin").stat().st_size or
            last_step != report["step"] or previous != report["frames"]):
        raise ValueError("Incomplete frame packet stream")
    if any(not v.get("samples") or v.get("tracked", 0) != v["counts"] for v in visits):
        raise ValueError("Missing visit evidence")
    summary = dict(control=anchor, survey=report, locked=profile, matchedLevelRecords=len(states),
                   matchedColumns=COLUMNS, sampled=count, rendered=total,
                   shakeRooms=dict(Counter(x["room"] for x in shakes)), shakeHash=signature(shakes),
                   pin=pin, capture=index)
    dump(OUT / "validation.json", summary)
    dump(OUT / "route.json", sections)
    print("Matched", len(states), "level records,", len(visits), "visits,", report["rooms"], "rooms,", count, "samples")
    return summary, visits


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--baseline", default="match")
    args.add_argument("--survey", default="route")
    args.add_argument("--allow-new", action="store_true", help="Evaluate a new route, without changing the pin")
    opt = args.parse_args()
    verify(RUNS / opt.baseline, RUNS / opt.survey, allow_new=opt.allow_new)
