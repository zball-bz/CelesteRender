"""Join all observed occurrences, make a material worklist and publish the local review."""
import argparse
import csv
import json
import shutil
from collections import Counter, defaultdict
from itertools import groupby

from audit import AREAS, BUILD, HERE, OUT, dump, load, signature
from bake import manifest
import comparison
import library
from registry import EMITTERS, LAYERS, PROFILES, UNKNOWN
from response import FIXTURES

FLAG_NAMES = ("换房", "过场", "暂停", "擦除", "死亡")
KIND_NAMES = {"tile": "瓦片", "decal": "贴花", "target": "动态 RT", "backdrop": "背景与前景",
              "emitter": "发光状态", "light": "外投光", "dynamic": "机关", "object": "其他物件",
              "dark": "暗部风险", "bloom": "仅 Bloom"}

# Review hypotheses, not applied parameter bindings. These must not count
# towards coverage or change the input to the Vulkan solver.
TILE_REVIEW = {
    "Fd": "先与 Fe 神庙砖石比对砖缝、倒角和边缘透射；不可把亮纹当灯。",
    "B8": "对照 B9 神庙背景。先标出开口与壁面，再把晶点发光和墙体微结构拆开。",
    "F6": "以 F5 石塔、F8 石台作参照，核对旧址和山顶复用时的接缝与明暗。",
    "Fi": "对照 Fj 裸岩和 F3 积雪，单独划出雪线，不把白色区域直接当自发光。",
    "B7": "先划分池壁与水域，按砖缝建立背景起伏；水面法线不烘进池壁。",
    "Fc": "与 B7 同看。区分池沿干湿、台阶轮廓和水面交线，检查角色入水前后。",
    "B5": "与 B2、B3 砖墙对照，保留旅馆石墙特有轮廓；核对开口有无误封。",
    "Fa": "以 F9 木梁与石材分区，核对木石过渡及活动门开合，避免整块同一粗糙度。",
    "Fl": "与 Fh 草皮同看，检验枯草镂空、薄边透射及风动时的稳定性。",
    "FG": "复查 Fg 晶岩能否复用；只在活动图集绑定出现，优先检查运动中的发光跟随。",
}


def csv_file(name, header, rows):
    path = OUT / (name + ".csv")
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    tmp.replace(path)


def js_file(path, name, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(name + "(" + json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                   + ");\n", encoding="utf8")
    tmp.replace(path)


def qualify(s):
    """Conservative *candidate*, not a judgment of artistic intent or stock equivalence."""
    m, t = s["metrics"], s["time"]
    if not m or t["flags"] or t["zoom"] != "1":
        return False
    return m["useful"] >= 7000 and m["lost"] >= 0.55 * m["useful"] and m["new"] < 0.50 * m["old"]


def frame_info(page, shots):
    previous = None
    events = defaultdict(list)
    for s in shots:
        now = s["time"]
        names = []
        if previous is None:
            names.append("进入")
        elif now["scene"] != previous["time"]["scene"]:
            names.append(now["scene"])
        if previous and s["metrics"]:
            for i, flag in enumerate(FLAG_NAMES):
                bit = 1 << i
                if (now["flags"] ^ previous["time"]["flags"]) & bit:
                    names.append(flag + ("开始" if now["flags"] & bit else "结束"))
            for key, label in [("dream", "梦境"), ("dark", "暗室"), ("grade", "调色")]:
                if s[key] != previous[key]:
                    names.append(f"{label}：{s[key]}")
            for sign, a, b in [("+", s, previous), ("−", previous, s)]:
                names.extend(sign + k for k in sorted(set(a["session"]) - set(b["session"])))
            if bool(s["metrics"]["wet"]) != bool(previous["metrics"]["wet"]):
                names.append("水体入镜" if s["metrics"]["wet"] else "水体离镜")
        if names:
            events[s["index"]].extend(names)
        previous = s
    ranges = page.pop("ranges")
    # Group by real presence, never guess a scripted encounter from room ID.
    for key in ("object:BadelineOldsite", "object:AngryOshiro", "object:FinalBoss", "object:Seeker",
                "object:DreamMirror", "vertex:ClutterSwitch", "object:TheoCrystal", "object:Cassette"):
        for _, _, i, j, _ in ranges.get(key, []):
            if i < 0:
                continue
            events[i].append(key.split(":")[1] + " 出现")
            if j + 1 < len(shots):
                events[j+1].append(key.split(":")[1] + " 离开")
    dark = []
    for hit, seq in groupby(shots, qualify):
        group = list(seq)
        if not hit or len(group) < 3:
            continue
        peak = max(group, key=lambda s: s["metrics"]["lost"] / s["metrics"]["useful"])
        for shot in group:
            shot["risk"] = True
        m = peak["metrics"]
        dark.append(dict(first=group[0]["frame"], last=group[-1]["frame"], example=peak["index"],
                         count=len(group), ratio=round(m["lost"] / m["useful"], 4),
                         open=m["open"], old=m["old"], new=m["new"], frame=peak["frame"]))
    stable = [s for s in shots if s["metrics"] and not s["time"]["flags"] and s["time"]["zoom"] == "1"]
    pool = stable or shots
    page["default"] = pool[len(pool) // 2]["index"]
    page["events"] = len(events)
    page["sampledStates"] = [k[5:] for k, runs in ranges.items() if k.startswith("anim:")
                             and any(run[2] >= 0 for run in runs)]
    page["intervals"] = sum(len(rows) for rows in ranges.values())
    page["unsampled"] = sum(r[2] == -1 for rows in ranges.values() for r in rows)
    page["wetSamples"] = sum(s["metrics"].get("wet", 0) > 0 for s in shots)
    page["fluxSamples"] = sum(s["metrics"].get("flux", 0) > 0 for s in shots)
    page["riskSamples"] = sum(v["count"] for v in dark)
    page["closedRisk"] = sum(s["metrics"]["open"] == 0 for s in shots if s.get("risk"))
    page["darkRanges"] = dark
    page["totals"] = {k: sum(s["metrics"].get(k, 0) for s in shots)
                      for k in ("marked", "unknown", "untagged", "emit", "power")}
    page["skipped"] = dict(Counter(reason for s in shots for _, reason in s["metrics"].get("skipped", [])))
    page["casts"] = dict(Counter(q["via"] for s in shots for q in s["metrics"].get("casts", [])))
    return dict(id=page["id"], ranges=ranges, events=[[i, " · ".join(names)] for i, names in sorted(events.items())],
                shots=[{k: x for k, x in s.items() if k not in ("session", "sha", "bytes")} for s in shots])


def material_use(p, assets, mats):
    """Aggregate sprite evidence by shared material, not by animation frame."""
    used = {}

    def get(key):
        return used.setdefault(key, dict(first=None, last=None, pixels=0, grid=0, best=0, aid=0, example=None))

    def add(k, span):
        u = get(k)
        if u["first"] is None or span[0] < u["first"]:
            u["first"] = span[0]
        if u["last"] is None or span[1] > u["last"]:
            u["last"] = span[1]
        return u

    for i, span in p["bindings"].items():
        a = assets[int(i) - 1]
        if a["layer"] not in LAYERS:
            continue
        u = add(a["key"], span)
        if not u["aid"]:
            u["aid"] = a["id"]
        if i in p["visible"]:
            _, pixels, best, frame = p["visible"][i]
            u["pixels"] += pixels
            if best > u["best"]:
                u.update(best=best, example=frame, aid=a["id"])
    for k, span in p["tiles"].items():
        add(k, span)["grid"] = span[3]
    for obj, span in p["objects"].items():
        key = "entity/" + obj
        # A tile owner can have separate scenery masks. Its mere presence
        # as a tile grid does not prove the scenery sprite was also drawn.
        if key in mats and key not in used and not any(
            assets[int(i) - 1]["owner"] == obj for i in p["bindings"]
        ):
            add(key, span)
    return used


def worklist(visits, assets, mats):
    issues = {}
    usage = defaultdict(list)

    def submit(p, key, title, kind, priority, reason, action, hit, material=None):
        issue = issues.setdefault(key, dict(key=key, title=title, kind=kind, priority=priority, reason=reason,
                                           action=action, material=material, occurrences=[]))
        issue["occurrences"].append(dict(id=p["id"], **hit))

    vertex = {k[7:] for p in visits for k in p["lights"] if k.startswith("vertex:")}
    for p in visits:
        for dark in p["darkRanges"]:
            key = "dark:" + p["chapter"] + "/" + p["room"]
            submit(p, key, p["chapter"] + " · " + p["room"], "dark", "P0",
                   "连续采样中，大量原本有细节的像素在 GI 诊断里接近全黑。",
                   "先排除特殊合成、调色和过场，再核对背景开口、光源、碰撞代理与可读性。", dark)
        for k, u in material_use(p, assets, mats).items():
            m = mats[k]
            usage[k].append(dict(id=p["id"], **u))
            if m["status"] not in UNKNOWN and not (m["kind"] == "emitter" and m["action"]):
                continue
            title = k + " · " + m["label"] if m["kind"] == "tile" else m["label"]
            reason = {"unknown": "尚未分类；仅保留底色", "target": "不是可追溯的图集精灵",
                      "missing": "没有专用的光学参数", "existing": "已有发光实验，需验证动态状态",
                      "procedural": "已有程序材质，待复核状态变化"}[m["status"]]
            submit(p, "mat:" + k, title, m["kind"], m["priority"] or "P1", reason,
                   TILE_REVIEW.get(k, m["action"]), u, k)
        for key, span in p["lights"].items():
            kind, owner = key.split(":", 1)
            if kind == "vertex" and owner not in PROFILES:
                submit(p, key, owner, "light", "P1", "实测 VertexLight 无专用功率曲线，暂用半径代理。",
                       "核对开启、熄灭、载体与颜色；标定 Q 和局部 E，不要重复叠加 Bloom。",
                       dict(first=span[0], last=span[1], count=span[2], owner=owner, example=p["lightExample"].get(key)))
            if kind == "bloom" and owner not in vertex and owner not in FIXTURES:
                submit(p, key, owner, "bloom", "P2", "全路线只观察到 BloomPoint，没有对应的 VertexLight。",
                       "判断是纯镜头效果还是需要外投光；当前不把 Bloom 自动当成 Q。",
                       dict(first=span[0], last=span[1], count=span[2], owner=owner, example=p["lightExample"].get(key)))
    for item in issues.values():
        occ = item["occurrences"]
        item["visits"] = len({o["id"] for o in occ})
        item["pixels"] = sum(o.get("pixels", 0) for o in occ)
        item["grid"] = sum(o.get("grid", 0) for o in occ)
        item["hits"] = sum(o.get("count", 0) for o in occ)
        item["impact"] = item["pixels"] + item["hits"] * 1000
        if item["kind"] == "dark":
            worst = max(occ, key=lambda o: o["ratio"])
            item["reason"] = (f'峰值帧 {worst["frame"]}：可读区域中 {worst["ratio"]:.1%} 接近全黑，'
                              f'画面均值 {worst["old"]:.1f} → {worst["new"]:.1f}，'
                              f'天空开口 {worst["open"]/57600:.1%}。')
    ordered = sorted(issues.values(), key=lambda a: (a["priority"], -a["impact"], -a["visits"], a["key"]))
    lookup = {v["id"]: v for v in visits}
    for v in visits:
        v["issues"] = []
    for i, item in enumerate(ordered):
        for page in {hit["id"] for hit in item["occurrences"]}:
            lookup[page]["issues"].append(i)
    return ordered, usage


def summarize(visits, assets, mats, issues):
    submitted = {int(k) for v in visits for k in v["bindings"] if assets[int(k) - 1]["layer"] in LAYERS}
    seen = {int(k) for v in visits for k in v["visible"]}
    used = {assets[i - 1]["key"] for i in submitted}
    used.update(k for v in visits for k in v["tiles"])
    tile = {k for k in used if mats[k]["kind"] == "tile"}
    missing = sorted(k for k in tile if not mats[k]["hrt"])
    pixels = Counter()
    for v in visits:
        for k, stat in v["visible"].items():
            pixels[assets[int(k) - 1]["key"]] += stat[1]
    vertex = {k[7:] for v in visits for k in v["lights"] if k.startswith("vertex:")}
    bloom = {k[6:] for v in visits for k in v["lights"] if k.startswith("bloom:")}
    totals = Counter()
    for v in visits:
        totals.update(v["totals"])
    return dict(visits=len(visits), rooms=len({(v["chapter"], v["room"]) for v in visits}),
                updates=sum(p["counts"] for p in visits), samples=sum(p["worldSamples"] for p in visits),
                submissions=len(submitted), seen=len(seen), paths=len({assets[k-1]["path"] for k in submitted
                                                                    if assets[k-1]["source"] == "atlas"}),
                seenPaths=len({assets[k-1]["path"] for k in seen if assets[k-1]["source"] == "atlas"}),
                totalArea=sum(pixels.values()), pendingArea=sum(n for k, n in pixels.items() if mats[k]["status"] in UNKNOWN),
                tileArea=sum(pixels[k] for k in tile), missingArea=sum(pixels[k] for k in missing),
                tiles=len(tile), missing=missing, materials=len(used), pending=sum(mats[k]["status"] in UNKNOWN for k in used),
                types=len({k for v in visits for k in v["objects"] if ":" not in k}),
                intervals=sum(p["intervals"] for p in visits), unsampled=sum(p["unsampled"] for p in visits),
                emptyStamps=sum(p["emptyStamps"] for p in visits),
                states=len({k for v in visits for k in v["states"]}), lights=len(vertex | bloom),
                sampledStates=len({k for v in visits for k in v["sampledStates"]}),
                vertex=len(vertex), vertexFallback=len(vertex - set(PROFILES)), bloom=len(bloom), bloomOnly=len(bloom-vertex),
                lightRoles=len(vertex & set(EMITTERS)), bloomFixtures=len((bloom-vertex) & FIXTURES),
                procedural=Counter(mats[k]["kind"] for k in used if mats[k]["status"] == "procedural"),
                casts=sum((Counter(v["casts"]) for v in visits), Counter()),
                wetVisits=sum(p["wetSamples"] > 0 for p in visits), wetSamples=sum(p["wetSamples"] for p in visits),
                fluxSamples=sum(p["fluxSamples"] for p in visits),
                riskVisits=sum(bool(p["darkRanges"]) for p in visits),
                closedRisk=sum(p["closedRisk"] for p in visits),
                riskSamples=sum(p["riskSamples"] for p in visits), totals=totals,
                priorities=Counter(issues[i]["priority"] for i in {i for v in visits for i in v["issues"]}),
                skipped=sum((Counter(v["skipped"]) for v in visits), Counter()))


def light_mode(source):
    kind, owner = source.split(":", 1)
    if kind == "bloom":
        return "仅作灯具锚点" if owner in FIXTURES else "仅观察"
    if owner in EMITTERS:
        return "材质族初值"
    return "已有实验参数" if owner in PROFILES else "半径代理"


def tables(pages, metadata, issues, usage, registry):
    loc = {p["id"]: p for p in pages}
    assets, mats = registry["assets"], registry["materials"]
    csv_file("rooms", ["访问", "章节", "房间", "第几次", "TAS 起", "TAS 止", "输入步起", "输入步止", "关卡更新数",
                       "采样", "场景采样", "瓦片", "缺 HRT", "提交绑定（所有层）", "掩码命中数", "光源", "水域采样",
                       "P0 风险采样", "调色", "过场更新", "换房更新", "原始脚本", "审阅入口"],
             ([p["id"], p["chapter"], p["room"], p["occurrence"], p["rawStart"], p["rawEnd"], p["start"], p["stop"],
               p.get("counts", 0), p["samples"], p["worldSamples"], " ".join(sorted(p["tiles"])),
               " ".join(sorted(k for k in p["materialKeys"] if mats[k]["kind"] == "tile" and not mats[k]["hrt"])),
               len(p["bindings"]), len(p["visible"]), " ".join(p["lights"]), p["wetSamples"], p["riskSamples"],
               " ".join(p["grades"]), p.get("story", 0), p.get("transition", 0), " ".join(p.get("inputs", [])),
               "index.html#v=" + str(p["id"])] for p in pages))
    entries = defaultdict(list)
    for p in pages:
        for key, span in p["bindings"].items():
            entries[int(key)].append((p["id"], span, p["visible"].get(key, [0]*4)))
    csv_file("assets", ["绑定 ID", "层", "对象", "图集路径或目标", "来源", "材质键", "状态", "涉及段数", "绘制记录",
                        "绘制次数", "命中采样", "分层命中像素累计", "访问 ID"],
             ([a["id"], a["layer"], a["owner"], a["path"], a["source"], a["key"],
               registry["statuses"][mats[a["key"]]["status"]], len(e), sum(s[2] for _, s, _ in e),
               sum(s[3] for _, s, _ in e), sum(s[0] for _, _, s in e), sum(s[1] for _, _, s in e),
               " ".join(str(i) for i, _, _ in e)] for a in assets for e in [entries[a["id"]]]))
    csv_file("missing", ["优先级", "问题键", "类别", "目标", "原因", "建议动作", "受影响访问数", "掩码像素累计", "访问 ID", "初始状态"],
             ([i["priority"], i["key"], KIND_NAMES[i["kind"]], i["title"], i["reason"], i["action"], i["visits"],
               i["pixels"], " ".join(str(o["id"]) for o in i["occurrences"]), "待核验"] for i in issues))
    csv_file("occurrences", ["问题键", "访问 ID", "章节", "房间", "第几次", "首帧", "末帧", "代表绑定 ID", "代表采样",
                             "诊断受影响比例", "审阅入口"],
             ([i["key"], p["id"], p["chapter"], p["room"], p["occurrence"], h["first"], h["last"], h.get("aid", ""),
               h.get("example", ""), h.get("ratio", ""), f'index.html#v={p["id"]}&f={h["first"]}']
              for i in issues for h in i["occurrences"] for p in [loc[h["id"]]]))
    csv_file("lights", ["访问 ID", "章节", "房间", "光源", "首帧", "末帧", "帧数", "次数", "当前解释"],
             ([p["id"], p["chapter"], p["room"], src, *span, light_mode(src)]
              for p in pages for src, span in p["lights"].items()))
    csv_file("states", ["访问 ID", "章节", "房间", "第几次", "观测键", "TAS 起", "TAS 止", "更新数",
                        "首采样", "末采样", "是否有采样", "定位"],
             ([p["id"], p["chapter"], p["room"], p["occurrence"], key, first, last, count,
               i if i >= 0 else "", j if j >= 0 else "", int(i >= 0),
               f'index.html#v={p["id"]}&' + (f'i={i}' if i >= 0 else f'f={first}')]
              for part in metadata for p in [loc[part["id"]]] for key, spans in part["ranges"].items()
              for first, last, i, j, count in spans))
    csv_file("samples", ["访问 ID", "采样", "更新", "游标", "实际输入步", "IGT ticks", "原画均值", "诊断均值", "暗部候选",
                         "开口像素", "水域像素", "直射均值", "漫反射均值", "折射通量和", "原始脚本", "脚本行"],
             ([p["id"], s["index"], s["serial"], s["frame"], s["step"], s["time"]["fileTicks"],
               m.get("old", ""), m.get("new", ""), int(s.get("risk", False)), m.get("open", ""), m.get("wet", ""),
               m.get("direct", ""), m.get("bounce", ""), m.get("flux", ""), s["time"]["input"], s["time"]["line"]]
              for p in metadata for s in p["shots"] for m in [s["metrics"]]))
    dump(OUT / "issues.json", issues, compact=True)
    dump(OUT / "material-usage.json", usage, compact=True)

def percent(n, d):
    return f"{100*n/d:.1f}%" if d else "—"


def markdown(summary, issues, loc, validation, version):
    t = summary["all"]
    ratio = percent(t["tileArea"] - t["missingArea"], t["tileArea"])
    lines = [
        "# Any% · 阶段 3 材质审阅",
        "",
        "[打开本地审阅页](index.html) · [逐房与过场](rooms.csv) · [资产](assets.csv) · [问题](missing.csv) · "
        "[出现位置](occurrences.csv) · [光源](lights.csv) · [连续状态区间](states.csv) · [逐样本诊断](samples.csv)",
        "",
        f'本机官方 {validation["pin"]["revision"][:12]}，游戏计时 **{validation["pin"]["fileTime"]}**。'
        f'从建档到 Journal，{t["visits"]} 次进入、{t["rooms"]} 个不同章/房间组合；'
        f'{t["samples"]} 个关卡样本均有原画和 Vulkan PS-RHRC 诊断，另有 {summary["uiSamples"]} 个原生 UI 样本。',
        "",
        f'全程提交过 {t["paths"]} 个不同场景图集路径，{t["seenPaths"]} 个在采样掩码命中。'
        f'瓦片 {t["tiles"]} 族，缺 {len(t["missing"])} 族；按有归属的瓦片精灵分层像素累计，'
        f'实验 HRT 覆盖 {ratio}。{t["vertex"]} 类实际 VertexLight 中 {t["lightRoles"]} 类使用新增的材质族初值，'
        f'{t["vertexFallback"]} 类仍使用半径代理；参数覆盖不代表已逐个验收。',
        f'共 {t["intervals"]:,} 段连续的对象、动画与光源观测，其中 {t["unsampled"]:,} 段仅有逐更新记录，'
        f'没有落在任何画面采样上；检查台将其标记为“仅记录”。{t["states"]} 个不同实体/动画组合中，'
        f'{t["sampledStates"]} 个至少有一次实采画面记录。',
        "",
        "## 分章",
        "",
        "| 段 | 房间 / 进入 | 关卡样本 | 瓦片 HRT 像素覆盖 | 缺 HRT | 暗部候选访问 | 水体入镜访问 |",
        "|---|---:|---:|---:|---|---:|---:|",
    ]
    for area, s in summary["areas"].items():
        lines.append(f'| {area} {AREAS[area]} | {s["rooms"]} / {s["visits"]} | {s["samples"]} | '
                     f'{percent(s["tileArea"] - s["missingArea"], s["tileArea"])} | '
                     f'{" ".join(s["missing"]) or "—"} | {s["riskVisits"]} | {s["wetVisits"]} |')
    if "comparison" in summary:
        c = summary["comparison"]
        lines += ["", "## 同一采集的前后版本对照", "",
                  f'对照 {c["version"]} → {version}，[按房间定位](comparison.csv)。原版诊断标出 '
                  f'{c["affected"]} 次访问、{c["before"]} 个候选采样；新版 {t["riskVisits"]} 次访问、'
                  f'{c["after"]} 个候选采样，其中新增 {c["new"]} 个。',
                  f'只看原候选帧的同一批可读像素，接近黑色的比例从 {percent(c["lostBefore"], c["useful"])} '
                  f'变为 {percent(c["lostAfter"], c["useful"])}。这不是游戏画面通过率。',
                  f'稳定视角的 {c["stablePairs"]:,} 对相邻样本中，诊断帧均值变化与参考帧均值变化的绝对差 P95 '
                  f'为 {c["stepErrorP95"][0]} → {c["stepErrorP95"][1]}（0–255）。此项只筛查亮度跳变，不能替代动态审阅。', ""]
        for p in loc.values():
            if p.get("prior", {}).get("before"):
                a = p["prior"]
                lines.append(f'- [{p["chapter"]} {p["room"]} · 第 {p["occurrence"]} 次]'
                             f'(index.html#v={p["id"]}&i={a["index"]}&compare=1) · {a["before"]} → {a["after"]} 个候选采样')
    lines += ["", "## 材质与光源", "",
              f'[材质贴图清单](materials/{version}/index.json) · 高度、粗糙度和透射为 HRT 三个通道，'
              '另附周期微法线。最终法线还会叠加轮廓，雪线和移动载体按实际绑定处理。',
              f'本轮有 {t["casts"].get("follow", 0)} 次随行泡泡的投光从原位置移到玩家，另有 '
              f'{t["casts"].get("inferred", 0)} 次在原锚点离开外沿后，依据实际 spin 精灵定位。'
              '推断项与原始 VertexLight 记录分开。灯柱与拉链平台仅用 Bloom 定位，不叠加同一灯的两份功率。']
    gaps = [i for i in issues if i["kind"] == "tile"]
    first_two = sum(i["pixels"] for i in gaps[:2])
    if gaps:
        lines += ["", "## 缺失瓦片 · 按实际采样中分层掩码面积排序", ""]
    if first_two:
        lines += [f'前两族占全部未覆盖瓦片掩码的 {percent(first_two, t["missingArea"])}。以下均为待验证建议，'
                  '覆盖面积不能直接解释暗部问题，光源和开口需独立核对。', ""]
    if gaps:
        lines += ["| 键与名称 | 访问 | 掩码像素（累计） | 最大样本所在位置 | 下一步建议 |", "|---|---:|---:|---|---|"]
    for issue in gaps:
        o = max(issue["occurrences"], key=lambda x: x.get("best", 0))
        p = loc[o["id"]]
        lines.append(f'| {issue["title"]} | {issue["visits"]} | {issue["pixels"]:,} | '
                     f'[{p["chapter"]} {p["room"]}](index.html#v={p["id"]}&i={o["example"] or 0}) | {issue["action"]} |')
    lines += ["", "## 自动发现的暗部候选（不是验收结论）", "",
              "排除换房、暂停、过场、死亡、擦除、缩放。连续 ≥3 帧样本、每帧 ≥7,000 个原画与未打光底图均可读的像素，"
              "其中 ≥55% 在 GI 中亮度降至 6/255 或以下，且整图均值不到原画的一半。只用作排查顺序。", ""]
    if t["riskSamples"]:
        lines += [f'{t["riskSamples"]} 个候选采样中有 {t["closedRisk"]} 个的视口内几何天空开口为零。'
                  '这是背景开口代理和光源设计的排查线索，不排除镜头外入射，也不证明具体根因。', ""]
    else:
        lines += ["同一阈值下未检出连续过暗的采样段。该检查不排除局部过暗、色偏、漏光或短暂闪烁。", ""]
    for i in (k for k in issues if k["kind"] == "dark"):
        worst = max(i["occurrences"], key=lambda x: x["ratio"])
        lines.append(f'- [{i["title"]}](index.html#v={worst["id"]}&i={worst["example"]}) · '
                     f'{worst["first"]}–{worst["last"]}，该段峰值 {worst["ratio"]:.1%}。')
    lines += ["", "## 尚待人工复核", "",
              "按问题键统计，不把同一材质重复出现的房间计为多个缺口。点击类别里的代表项可定位到具体场景。", "",
              "| 类别 | 项数 | 代表项 |", "|---|---:|---|"]
    for kind, number in summary["issueKinds"].most_common():
        item = max((i for i in issues if i["kind"] == kind), key=lambda i: (i["impact"], i["visits"]))
        hit = max(item["occurrences"], key=lambda o: o.get("best") or o.get("count", 0))
        lines.append(f'| {KIND_NAMES[kind]} | {number} | '
                     f'[{item["title"]}](index.html#v={hit["id"]}&f={hit["first"]}) |')
    lines += [
        "", "## 口径与边界", "",
        "- 0A 是序章，8A 是尾声。5A、6A 仅取磁带，之后走 B 面；不是所有可选房间的普查。",
        "- 提交记录按裁剪后的精灵包围盒；像素层是逐层、最后一个达到 16/255 阈值的可追踪精灵。图集路径、绑定、材质键并非同一概念。",
        "- 关卡每 8 个输入步采样并补状态首帧，非关卡通常每 24 步，保留实测节奏，不是全帧录像。原画为最终画面中心点采样至 320×180。",
        "- GI 是原生 320×180 未加 HUD、镜头缩放、擦除、前景叠加、原生调色等的诊断。实体碰撞框和背景开口为代理；"
        "暗室、梦境、反射 RT、动画发光及大片遮罩需复核。未为追求亮度而引入自动曝光或统一环境底光。",
        "- 审阅缺口包括特殊合成、材质分类、光源标定、原有参数待验证；不等于需要生成的图片数。"
        "贴花按路径去掉末尾动画编号试分组，仍保留原始路径。原画与采集包仅留在本机。",
        "- 路线验证对照仅重放采集中观察到的升空抖动。相同的是关卡逻辑和相机记录，不保证所有粒子和加载更新逐像素相同。",
    ]
    (OUT / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf8")


def publish(previous=None):
    source, version, config = manifest()
    if config != load(OUT / "bake.json"):
        raise ValueError("Review packets do not match the current survey and renderer")
    validation = load(OUT / "validation.json")
    digest = signature(source["raw"])
    if previous == version:
        raise ValueError("Choose a different reference version")
    control = comparison.reference(previous, digest) if previous else None
    registry = load(OUT / "registry.json")
    pages = source["pages"]
    metadata = []
    lookup = {}
    for p in pages:
        shots = load(BUILD / "bakes" / version / f'{p["id"]}.json')
        if len(shots) != p["samples"] or any(s["index"] != i or bool(s["metrics"]) != (p["chapter"] != "UI")
                                           for i, s in enumerate(shots)):
            raise ValueError(f'Incomplete scene data for {p["id"]}')
        meta = frame_info(p, shots)
        if control:
            comparison.match(p, meta, control)
        metadata.append(meta)
        lookup[p["id"]] = p
        js_file(OUT / "data" / version / str(p["id"]) / "timeline.js", "reviewTimeline", meta)
        p["materialKeys"] = []
        p["issues"] = []
    visits = [p for p in pages if p["chapter"] != "UI"]
    assets, mats = registry["assets"], registry["materials"]
    issues, usage = worklist(visits, assets, mats)
    for key, occurrences in usage.items():
        for o in occurrences:
            lookup[o["id"]]["materialKeys"].append(key)
    stats = summarize(visits, assets, mats, issues)
    if stats["updates"] != validation["matchedLevelRecords"] or stats["visits"] != validation["survey"]["visits"]:
        raise ValueError("Lost game states while indexing")
    summary = dict(all=stats, areas={c: summarize([p for p in visits if p["chapter"] == c], assets, mats, issues)
                                     for c in AREAS}, uiSamples=validation["sampled"] - stats["samples"],
                   sections=len(pages), issueKinds=Counter(i["kind"] for i in issues),
                   registryStates=Counter(m["status"] for m in mats.values()))
    if control:
        summary["comparison"] = comparison.aggregate(pages, metadata, control, csv_file)
    textures = library.export(version, mats)
    dump(OUT / "coverage.json", summary)
    tables(pages, metadata, issues, usage, registry)
    markdown(summary, issues, lookup, validation, version)
    dump(OUT / "data" / version / "capture.json", dict(version=version, raw=source["raw"], digest=digest))
    for name in ("review.js", "review.css", "index.html"):
        shutil.copyfile(HERE / name, OUT / name)
    js_file(OUT / "catalog.js", "reviewCatalog", dict(
        areas={**AREAS, "UI": "菜单与幕间"}, version=version, pin=validation["pin"],
        digest=digest, summary=summary, pages=pages, registry=registry, textures=textures, issues=issues, kinds=KIND_NAMES,
        flags=FLAG_NAMES))
    print(OUT / "index.html")
    print("Visits:", stats["visits"], "P0 candidate visits:", stats["riskVisits"],
          "tile keys:", stats["tiles"], "missing HRT:", stats["missing"], "review items:", len(issues))


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--compare", help="Verified previous bake of this capture to show on the left")
    publish(args.parse_args().compare)
