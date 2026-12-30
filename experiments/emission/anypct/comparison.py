"""Same-sample A/B audit: refuse cross-capture optical comparisons."""
from collections import Counter
import re

import numpy as np

from audit import OUT, dump, load
from verify import read_script


def reference(version, digest):
    if not re.fullmatch("[0-9a-f]{16}", version):
        raise ValueError("Use a 16-character archived bake ID")
    directory = OUT / "data" / version
    # Pre-stage-3 packages kept these records only beside the active
    # catalog. Archive them before report.py publishes the new catalog.
    names = ("capture.json", "checks.json", "coverage.json")
    if not all((directory / name).is_file() for name in names):
        prior = read_script(OUT / "catalog.js", "reviewCatalog")
        proof = load(OUT / "checks.json")
        if (not directory.is_dir() or prior["version"] != version or prior["digest"] != digest
                or proof["version"] != version or proof["world"] != prior["summary"]["all"]["samples"]):
            raise ValueError("No verified baseline from this exact capture")
        legacy = (dict(version=version, digest=digest), proof, prior["summary"])
        for name, value in zip(names, legacy):
            if not (directory / name).exists():
                dump(directory / name, value)
    capture = load(directory / "capture.json")
    checked = load(directory / "checks.json")
    if (checked["version"] != version or capture["version"] != version or capture["digest"] != digest):
        raise ValueError("Baseline must be a verified render of the exact same capture")
    return directory


def match(page, timeline, directory):
    """Attach only a few counters; the left image is lazy-loaded from the previous bake."""
    pid = page["id"]
    old = read_script(directory / str(pid) / "timeline.js", "reviewTimeline")
    if old["id"] != pid:
        raise ValueError("Baseline visit mismatch")
    totals = Counter()
    worst = None
    for s, other in zip(timeline["shots"], old["shots"], strict=True):
        if any(s[k] != other[k] for k in ("index", "serial", "step", "frame", "time")):
            raise ValueError(f'Unaligned observation {pid}:{s["index"]}')
        if not (directory / str(pid) / f'{s["index"]}.js').is_file():
            raise FileNotFoundError("Missing baseline packet")
        m, b = s["metrics"], other["metrics"]
        if not m and not b:
            continue
        if m["old"] != b["old"] or m["useful"] != b["useful"]:
            raise ValueError("Reference pixels or dark-test eligibility changed")
        risk = bool(other.get("risk"))
        s["prior"] = dict(mean=b["new"], lost=b["lost"], risk=risk)
        totals["before"] += risk
        totals["after"] += bool(s.get("risk"))
        totals["new"] += int(s.get("risk", False) and not risk)
        if risk:
            totals["useful"] += b["useful"]
            totals["lostBefore"] += b["lost"]
            totals["lostAfter"] += m["lost"]
            score = b["lost"] / b["useful"]
            if worst is None or score > worst[0]:
                worst = (score, s["index"])
    if page["chapter"] != "UI":
        page["prior"] = dict(totals, index=worst[1] if worst else page["default"])


def aggregate(pages, timelines, directory, write_table):
    visits = [p for p in pages if p["chapter"] != "UI"]
    baseline = load(directory / "coverage.json")["all"]
    previous = sum(p["prior"]["before"] for p in visits)
    if baseline["riskSamples"] != previous or baseline["visits"] != len(visits):
        raise ValueError("Archived risk counts do not match per-sample evidence")
    counts = Counter()
    jumps = [[], []]
    for p in visits:
        for k in ("before", "after", "new", "lostBefore", "lostAfter", "useful"):
            counts[k] += p["prior"].get(k, 0)
        counts["affected"] += p["prior"]["before"] > 0
        counts["addedVisits"] += p["prior"]["new"] > 0
    for entry in timelines:
        last = None
        for s in entry["shots"]:
            if not s["metrics"]:
                continue
            t, m = s["time"], s["metrics"]
            if t["flags"] or t["zoom"] != "1":
                last = None
                continue
            if last and 0 < s["step"] - last["step"] <= 8:
                old = last["metrics"]
                ref = m["old"] - old["old"]
                jumps[0].append(abs(s["prior"]["mean"] - last["prior"]["mean"] - ref))
                jumps[1].append(abs(m["new"] - old["new"] - ref))
            last = s
    write_table("comparison", ["访问", "章节", "房间", "第几次", "原候选采样", "当前候选采样", "新增候选采样",
                               "原候选有效像素", "原候选旧版丢失像素", "原候选当前丢失像素", "同帧对照"],
                ([p["id"], p["chapter"], p["room"], p["occurrence"], q["before"], q["after"], q["new"],
                  q.get("useful", 0), q.get("lostBefore", 0), q.get("lostAfter", 0),
                  f'index.html#v={p["id"]}&i={q["index"]}&compare=1'] for p in visits for q in [p["prior"]]))
    return dict(version=directory.name, **counts, priorMissing=baseline["missing"],
                priorMissingArea=baseline["missingArea"], priorTileArea=baseline["tileArea"],
                priorFallback=baseline["vertexFallback"], priorPending=baseline["pending"],
                stablePairs=len(jumps[0]),
                stepErrorP95=[round(float(np.percentile(x, 95)), 3) if x else None for x in jumps])
