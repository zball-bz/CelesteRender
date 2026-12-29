"""Assemble local analysis from captures, never from estimated timings."""

import argparse
import base64
import html
import json

from gi_runtime import BUILD, HERE, OUT

FEATURED = {
    "cycle-hot-2": "热态",
    "deep-0": "水下",
    "torches-0": "火炬",
    "belfry-0": "钟楼",
    "city-0": "街区",
}
PROFILE = {"economy": "低成本", "material": "默认", "quality": "高精度"}


def read(key):
    return json.loads((OUT / (key + ".json")).read_text(encoding="utf8"))


def comparison(inline=False):
    rows = read("frames")
    stress = read("stress")
    data = []
    panels = []
    tabs = []
    for k, label in FEATURED.items():
        tabs.append(f'<button aria-pressed="false">{rows[k]["chapter"]} <span>{label}</span></button>')
    keys = list(FEATURED)
    if not inline:
        keys += [k for k in rows if k not in keys]
    methods = ["previous", "reference", "material"]
    if not inline:
        methods += ["quality", "economy"]
    for key in keys:
        row = rows[key]
        data.append(
            {
                "name": key,
                "chapter": row["chapter"],
                "count": row["records"],
                "a": row["previous"]["full"][1],
                "b": {k: row[k]["gpu"]["full"][1] for k in PROFILE},
                "e": {k: row[k]["error"]["p99"] for k in PROFILE},
            }
        )
        tags = []
        for method in methods:
            path = OUT / "stills" / key / (method + ".png")
            if not path.exists():
                raise FileNotFoundError(path)
            src = (
                path.as_posix()
                if inline
                else "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
            )
            tags.append(
                f'<img data-mode="{method}" src="{html.escape(src)}" alt="{method} {key}" draggable="false">'
            )
        panels.append('<div class="plate" hidden>' + "".join(tags) + "</div>")
    if not inline:
        items = "".join(
            f'<option value="{i}">{rows[k]["chapter"]} · {k}</option>' for i, k in enumerate(keys)
        )
        tabs.append('<select id="more" aria-label="全部帧">' + items + "</select>")
        tabs.append(
            '<select id="profile" aria-label="材质档位"><option value="material">默认</option>'
            '<option value="quality">高精度</option><option value="economy">低成本</option></select>'
        )
    ticks = [0, 1, 16, 64, 256, 1024, 4096]

    def ms(which, n):
        return stress[which]["field-" + str(n)]["ms"]["full"][1]

    series = {"x": ticks, "a": [ms("old", n) for n in ticks[:5]], "b": [ms("commands", n) for n in ticks]}
    page = (HERE / "compare.html").read_text(encoding="utf8")
    page = page.replace("__TABS__", "".join(tabs)).replace("__PANELS__", "".join(panels))
    page = page.replace("__CASES__", json.dumps(data)).replace("__SERIES__", json.dumps(series))
    standalone = """
:root{--foreground:#f0f3fa;--background:#0b1019;--muted-foreground:#aab7cb;--secondary:#24344b;--border:#344258;
--chart-1:#66e2bc;--chart-2:#f3a272;--ring:#87e4d0;--radius:7px;--font-sans:"Segoe UI","Microsoft YaHei",sans-serif;
--font-mono:Consolas,monospace;color-scheme:dark}
html{background:var(--background);padding:20px 12px}
html body{max-width:960px;margin:auto}
select option{background:var(--background)}
"""
    if not inline:
        page = page.replace("/*STANDALONE*/", standalone)
    path = BUILD / "inline.html" if inline else OUT / "Compare.html"
    path.write_text(page, encoding="utf8")
    print(path)


def report():
    by_chapter = read("benchmark")["summary"]
    all_data = by_chapter["all"]
    values = all_data["material"]
    stress = read("stress")
    tests = read("optical")["material"]
    motion = read("motion")
    total = motion["all"]
    video = read("video")
    lines = []

    def add(s=""):
        lines.append(s)

    add("# 从灯列表到统一材质场")
    add()
    add(
        "[逐帧滑动对照](Compare.html) · [新版 1080p60](Material-GI-1080p60.mp4) · [左右对照](Material-GI-AB.mp4) · [算法与复现](../../experiments/emission/fixedgi/README.md)"
    )
    add()
    add(
        "**目标是固定输运预算，而不是在每个房间都比稀疏算法快。** 世界光栅 448×308，原生画面 320×180，四侧各外扩 64 px。两种方案均冷启动，不靠场景历史、动态降采样或限制实录灯数。"
    )
    add()
    add("## 实录 GPU 成本与端到端误差")
    add()
    add(
        "RTX 4090 / Vulkan / 驱动 595.79。每帧先预热 3 次，计时 13 次取中位数，再统计各场景中位数。旧组为上一版 R-HRC + 逐灯可见性、凹口补射线和 DDA 表层。新组含 GPU 命令转材质、角度表、直达、三轮返回、表层和折射。旧水面折射在 CPU 显示器中，不算旧 GPU 时间。两组均不含导出、CPU 输入解码及几何整理、上传、回读、CPU 合成和编码；不是游戏整帧 FPS。"
    )
    add()
    add("| 章节 | 场景 | 上版 → 默认 ms | 新版范围 ms | J / F 相对 L2 | 显示均差 / P99 / 峰值 |")
    add("|---|---:|---:|---:|---:|---:|")
    for label, group in by_chapter.items():
        z = group["material"]
        q = z["display"]
        add(
            f"| {label} | {z['count']} | {z['previous'][1]:.3f} → {z['full'][1]:.3f} | {z['full'][0]:.3f}–{z['full'][3]:.3f} | {z['J'][1]:.2f}% / {z['F'][1]:.2f}% | {q['mean']:.3f} / {q['p99']} / {q['peak']} |"
        )
    add()
    add(
        "J 为直接平均辐亮度，F 为四向半空间入射；相对 L2 在可见区线性 RGB 上计算后取场景中位数。显示误差的基准是相同输入下的独立 1024 向 DDA 及其原有显示器。每像素取 8 位 RGB 通道绝对差的最大值，合并像素统计，编码前计算。它同时包含有意的材质模型变化，并非仅数值积分误差。"
    )
    add()
    add(
        f"默认档在 {values['new_faster']} / {values['count']} 个场景更快，最差单场景 P99 为 {values['worstP99']}。5A 的近距离强光对方向通量最敏感，旧离散灯的柔化和材质面积并不等价。水体附近会看到局部变化：激发光和遮挡现在来自同一光学场，不再单读玩家预烘焙。"
    )
    add()
    add("| 档位 | 中位 ms | 跨场景 P95 ms | 显示均差 | P99 | 超过 8 级 |")
    add("|---|---:|---:|---:|---:|---:|")
    for key, label in PROFILE.items():
        d = all_data[key]
        q = d["display"]
        add(
            f"| {label} | {d['full'][1]:.3f} | {d['full'][2]:.3f} | {q['mean']:.3f} | {q['p99']} | {100 * q['above8'] / q['pixels']:.3f}% |"
        )
    add()
    stage_names = {
        "material": "命令转材质",
        "cones": "角度表",
        "direct": "R-HRC 直达",
        "returns": "返回",
        "line": "表层扫描",
        "shade": "接收",
        "interface": "折射",
    }
    add(
        "默认档分项中位数："
        + "，".join(f"{name} {values['stages'][key]:.3f} ms" for key, name in stage_names.items())
        + "。中位数不具可加性。"
    )
    add()
    add("## 密度与几何压力")
    add()
    add(
        "固定相机与几何，改变旧格式发光记录数；非空批次固定总输入功率。旧组只测到 256，不对更高数量外推。每档 31 次，单位 ms。"
    )
    add()
    add("| 记录 | 上版中位 | 材质中位 | 材质 P99 | 材质转换中位 |")
    add("|---:|---:|---:|---:|---:|")
    for n in (0, 1, 16, 64, 256, 1024, 4096):
        k = "field-" + str(n)
        d = stress["commands"][k]["ms"]
        previous = f"{stress['old'][k]['ms']['full'][1]:.3f}" if k in stress["old"] else "—"
        add(f"| {n} | {previous} | {d['full'][1]:.3f} | {d['full'][3]:.3f} | {d['material'][1]:.3f} |")
    add()
    native = stress["native"]
    pixels = [r["ms"]["full"][1] for k, r in native.items() if k.startswith("pixels-")]
    geom = [r["ms"]["full"][1] for k, r in native.items() if not k.startswith("pixels-")]
    add(
        f"另走完全无灯命令的原生入口，0–137,984 个独立发光 texel 的中位数范围为 {min(pixels):.3f}–{max(pixels):.3f} ms；全空、全实、棋盘格、缝隙、条纹和随机迷宫为 {min(geom):.3f}–{max(geom):.3f} ms。4096 条重合命令与相同总功率的 1 条相比，输出相对 L2 为 {100 * stress['commands']['cluster-4096']['relativeError']:.4f}%。"
    )
    add()
    add(
        f"原生控制：黑场峰值 {tests['black_peak']:.1f}；单像素不透光墙背后 {tests['blocked_peak']:.1f}；30% 薄片实测 {100 * tests['sheet_ratio']:.3f}%；光源叠加误差 {100 * tests['linearity']:.4f}%；世界平移一像素误差 {100 * tests['world_shift']:.5f}%。折射平界面检查正负斜率跨边界、连续性和倒序独立重放。"
    )
    add()
    add("## 运动")
    add()
    add(
        "每段取同一实录的 64 px 上版结果作为 A，当前材质结果作为 B。每批独立倒序和正序各求解一次，逐元素比较回读的两张画面和紧凑附加场。对齐后帧差 = 先算 B−A，再按相机世界偏移对齐相邻帧，在相同底色的非角色像素上比较该误差的变化；换房、切模式不混算。它不是感知闪烁分数。"
    )
    add()
    add("| 片段 | 帧数 | 对上版均差 | P99 | 对齐后帧差 P99 | 峰值 |")
    add("|---|---:|---:|---:|---:|---:|")
    for k, d in motion.items():
        q = d["display"]
        add(
            f"| {k} | {d['frames']} | {q['mean']:.3f} | {q['p99']} | {d['difference']['p99']} | {q['peak']} |"
        )
    add()
    q = total["gpu_ms"]
    peak = total["worst"]
    add(
        f"倒序一致 {total['order_checks']} / {total['frames']}。每帧预热后单次 GPU 计时 P50/P95/P99/最高：{q[0]:.3f} / {q[1]:.3f} / {q[2]:.3f} / {q[3]:.3f} ms，最慢为 {peak['clip']} 的捕获帧 {peak['frame']}（{peak['records']} 条发光记录）。固定调度不等于每一次墙钟时间完全相同。"
    )
    if "peak_test" in total:
        repeat = total["peak_test"]["ms"]
        add()
        add(
            f"把这一个最慢帧单独重放 61 次，逐像素核对显示结果不变，计时中位数 {repeat[0]:.3f} ms，P99 {repeat[2]:.3f} ms，最高 {repeat[3]:.3f} ms。复测不替换上面的实录峰值。"
        )
    add()
    add(
        f"两份视频都为无声 60 fps。各校验 {video['clean']['frames']} 个时间戳及 {len(video['clean']['positions'])} 个片段首中尾解码画面；比较数据来自编码前原生帧。"
    )
    add()
    add(
        "[逐帧记录](frames.json) · [Vulkan 时间戳](timings.csv) · [压力原始样本](stress.json) · [光学控制](optical.json) · [动态记录](motion.csv) · [成片验证](video.json)"
    )
    (OUT / "Report.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--gallery-only", action="store_true")
    args = parser.parse_args()
    comparison()
    comparison(True)
    if not args.gallery_only:
        report()
