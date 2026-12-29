# 固定预算的 2D 材质输运

这是 **CelesteRender 的离线 Vulkan Compute 回放实验**。不启动游戏，不安装 Mod，不改 Compute ABI。原生测试不需要 Celeste 纹理。游戏回放依赖本机早期捕获和解码器，不能靠空检出复刻实录。

## 用法

原生基准需要 Git、CMake ≥ 3.22、C/C++17 编译器、Python 3.10+ 与 NumPy、SDL2 ≥ 2.26、Vulkan 驱动，以及 PATH 上的 `glslangValidator` 和 `spirv-val`。Linux 需 SDL2 开发包及可用的图形会话：测试创建隐藏的 SDL 窗口，不做 Present。使用 `vulkaninfo --summary` 和基准输出确认使用的是核显而非软件渲染器。Windows x64 使用 VS 2022；根工程可以下载 SDL2 SDK。构建产物在 `build/fixed-gi`，输出在 `out/fixed-gi`。

从仓库根目录运行（Linux 上 `python` 可替换为 `python3`）。第一条 CMake 命令生成应用补丁的 FNA3D 源码，基准单独编译带时间戳的库，不会替换游戏使用的库。

```sh
git submodule update --init --recursive
cmake -S . -B build/compute -DCELESTERENDER_COMPUTE=ON -DCMAKE_BUILD_TYPE=Release
cd experiments/emission/fixedgi
python -B build.py
python -B verify.py
python -B stress.py --repeats 31
python -B stress.py --compare --pad 64 --guard 64 --repeats 31
python -B stress.py --compare --pad 64 --guard 40 --repeats 31
```

`--compare` 在同一设备上交错测量四种方案，包含从黑场到整个网格发光、实墙、棋盘格、狭缝和迷宫。输出 `profiles-p64-g40.json` 等文件，含 P50 / P95 / P99 / 最大 GPU 毫秒、分项原始样本和相对 `material` 的全场浮点比较。比较跨设备数据时请记录 GPU、驱动和功耗模式，勿将 GPU 微基准当成游戏 FPS。

- `material` 为不变的基线。`packed` 只调整访存顺序：区间、角度矩分平面存放，X 轴叶节点按 16×8 读取并转置，接收按 8×16 分块。重点检查 `matches_material` 和 `max_abs_linear`。
- `balanced` 在同一布局下给四个距离分量分配不同终端跨度，允许近似误差。`economy` 是原来的低成本对照。档位不自动改变外沿；`--pad` 是输入几何和发光范围，`--guard` 是内层受光和反弹范围。
- 源码中 `line.comp` 和 `interface.comp` 目前要求工作组支持 512 个调用及 X 维 512。计时要求图形队列支持 Vulkan 时间戳。

直接用材质光栅，不创建灯、玩家或场景对象：

```python
from gi_runtime import run
from material import MaterialFrame

f = MaterialFrame("example")
v = f.visible
f.set_sky((0.35, 0.42, 0.60), direction=(0.9, -0.4), lobe=(0.4, 0.3, 0.18))
f.opening[v][:45, :] = 1.0
f.body[v][95:107, 61:73] = (1.8, 0.35, 0.06)  # 体发射
f.extinction[v][95:107, 61:73] = 0.45  # 同一材质仍遮挡其他光
f.excitation[v][95:107, 61:73] = 0.6  # 可选的涂层激发分量
f.transmission[:, f.pad + 140] = 0.0  # 一像素不透光界面
f.albedo[:, f.pad + 140] = (0.4, 0.25, 0.1)
f.emission[v][70:86, 140] = (0.0, 0.4, 0.9)  # 表面只向外发射
f.lobe((1, 0))[v][110, 212] = (3.0, 0.8, 0.1)  # 可选的余弦方向项
for _, _, view, fields, ticks in run([f], repeats=5):
    J = fields[0, ..., :3] + fields[5, ..., :3]
    print(J.max(), [t["ms"] for t in ticks if t["part"] == "full"])
```

`body` 是内禀体发射；`emission` 在体内是分布式光片、在界面上是表面辐亮度。前者为每单位长度的源，后者由指定的距离响应归一化。两者均为线性 RGB，不从最终亮度、bloom 或 UI 取色。折射层由可选的 `InterfaceField` 指定，参见 `verify.py`。区域编号只表示折射介质连通性，不参与光源可见性判断。

## 核显实验档

[核显实验说明](igpu/README.md) 介绍可选的 `igpu-exact`、`igpu`、`igpu-low` 和 `igpu-eco`。它们仅接收原生材质，不改变上面的默认档位或原有四档对照。完整构建后可运行 `python3 -B igpu_check.py` 和 `python3 -B igpu_bench.py --pad 64 --guard 40 --repeats 31`。需要保留原版数值时应先检查 `igpu-exact` 的逐位比较。后三个档位的角度离散是近似算法。

## 实录回放

6A 的新实验见 [动态水面光束输运](beam/README.md)。`beam`、`beam-flat` 和 `beam-live` 使用同一份逐帧的水体网格和材质；反射和折射重新进入场景，不再调用原有的水下投影。默认求解器不变。6A 回放统一去掉原版水体的装饰性斜光网格。用 `render.py` 回放以上三档时默认走 [Vulkan 线性 HDR 合成](hdr/README.md)，加 `--compose classic` 可重现旧显示结果。

[PS-RHRC 相空间输运](phase/README.md) 在 R-HRC 下行时采集界面光场，将五个有符号矩转成有限宽度的反射、折射光束。用 `python -B phase_check.py` 验证合成透镜、遮挡和返回光；有本地 6A 捕获时可用 `python -B render.py 6A clip-under 58 --method phase --guard 40`。Phase 默认不启用额外的 HDR 聚光。

本机需有 `build/sky-hrc`、`build/ridge-light`、`build/water-6a`、FlatLight/Core 捕获、SciPy、Pillow。完整对照需上一轮控制组的可执行文件与数据；视频另需 FFmpeg 和 ffprobe。

```powershell
python -B render.py 8A cycle-hot 2
python -B render.py 4A belfry --method quality
python -B render.py 6A clip-under 80 --count 4
python -B stress.py --imported --repeats 31
python -B benchmark.py
python -B gi_motion.py
python -B film.py
python -B report.py
```

`benchmark.py` 重新生成旧方案和 1024 向 DDA 控制；仅在确认捕获、参数和控制程序未变时才用 `--reuse-controls`。控制组的旧水面显示仍用旧缓存，以便比较真实的端到端变化。**新路径不读旧光照、玩家专属缓存或历史帧**。`gi_motion.py` 使用上轮 64 px 外扩的原生 RGB 作为只读对照，检查帧对齐与倒序重放；它不把该 RGB 传进求解器。

| 全局档位 | R-HRC 终端跨度 | 终端以上 | 表层 | 折射采样 |
|---|---:|---|---:|---:|
| economy | 32 px | 全行双向扫描 | 48 向 | 1 |
| material（默认） | 64 px | 全行双向扫描 | 64 向 | 1 |
| packed | 64 px | 全行双向扫描 | 64 向 | 1 |
| balanced | 64 / 64 / 32 / 16 px | 全行双向扫描 | 64 向 | 1 |
| quality | 128 px | 全行双向扫描 | 96 向 | 4 |

档位由调用方选定，不随房间、灯数、可见性或遮挡复杂度切换。终端跨度不是传播截断距离。几何通常外扩 64 px；`--guard 40` 只收缩接收和反弹区域。

## 材质与输运

1. **输入。** `optics.glsl` 的 32 字节单元描述 RGB 消光、透射或体介质标记、反照/散射率、开口、发射、涂层激发与定向开口。朝向项是另一个固定分辨率的加性纹理。原生入口可以让每个 texel 独立发光。旧捕获的 4096 条上限仅限其旧命令格式；`catalog.comp` 和 `import.comp` 把它们转成同一光栅，不按亮度筛选、裁掉尾部或遍历接收者。旧格式没有真实体发光贴图时，用局部宿主覆盖率按等面积圆的投影宽度归一化。此近似只在导入器中。有限光源通过守恒的两轴交换获得面积，不能穿过不连续的消光层。朝向、材质和发射强度可以变化，求解器无物件 ID、章节分支或灯列表。
2. **直接项。** `transport.comp` 对每个半弦计算透射及双向辐亮度；区间按 `T = T1*T2; L+ = L2+ + T2*L1+; L- = L1- + T1*L2-` 合成。物理透射层次只建一次/轴，四个距离基逐次复用，源在叶节点已经按基相加。光片、开口、体和界面具有不同的量纲与响应，不需要独立遮挡求解。旧软半径对应的 2D Green 函数用有符号指数系数近似，必须在相加后才截断负辐亮度；这是兼容曲线，不是新的物理光源。
3. **窄角与涂层。** 两个复指数表示定向开口的平滑远距窗，另外两阶复用相同记录槽，传递正、反两个方向的标量激发辐亮度。它与 RGB 一同经过直接项和漫反射；任何材质均可写入，不靠识别角色或颜色阈值。定向远距窗使用单一全局轴、cos⁶⁴ 或更窄的角分布、标量消光，是有限秩近似，不是任意光谱或任意多个独立定向天空。
4. **接收。** 在终端对每个斜率和截距做前后缀扫描，把远场跨过所有区间；伴随下行还原均值 J 和四向余弦通量 F。所有接收点应用同一局部边界条件：主轴上紧邻的界面遮住它后面的光，却仍能发射。没有凹口队列和局部补射线。
5. **反弹。** `prepare.comp` 先计算每个面的 `rho*(1-tau)*F` 和介质的 `(sigma_s/sigma_t)*J`。固定 32 向、三轮 `B <- K(D+B)`；体散射和宽面反射共用零极点。刻画皮层渗入的参数不改变遮挡，更不反哺反弹。
6. **表层和光学显示。** `line.comp` 利用有理斜率光线每 (q,p) 像素重复，用固定周期取样和并行后缀最小值，找到首个外界面与连通材料内部的发光夹杂。折射先按名义斜率做分段前缀，再固定 13 列重建扰动和静止界面通量。不是屏幕亮度再发光，也不从每个物体边缘额外开一轮传播。旧实录的镜面映射、合成、折射 UV、色调映射仍在离线 CPU 显示器中。

全场输出 `fields` 为 11 个带外沿的 RGBA32F 平面：0=直接 J，1..4=直接 F(+x,-x,+y,-y)，5=返回 J，6..9=返回 F，10 的 xy 为折射与平界面通量。0..9 的第四分量为附加材质响应。原生 view 的两个 320×180 平面是经过法线和皮层响应的直接与间接光。紧凑回读只保留显示器需要的数据。

## 测量边界

可以直接从 [固定调度](fixed.hpp) 核算默认档。448×308、64 px 终端时，每次求解发出 **226 次 compute dispatch**：

| 阶段 | dispatch 数 | 固定依据 |
|---|---:|---|
| 环境角度矩 | 11 | 1024 到 1 的逐层限制 |
| 直达 | 120 | 2 轴 × 4 阶 × (叶 1 + 上行 6 + 终端 1 + 下行 6 + 接收 1) |
| 返回 | 90 | 3 次 × (预积分 1 + 448 / 16 列条带 + 合并 1) |
| 接收与折射 | 5 | 分类、表层扫描、受光、两个入射方向 |

旧输入再加 7 次（投影、定标、加性写入、两次材质生成、两次有限面积交换），即 **233 次**。不计传输命令和计时标记。输入全黑也执行同一组场求解；既没有为密集房间增加新的传播，也没有靠识别简单房间跳过传播。终端沿世界网格对齐，边界无效区间会被屏蔽。

离线测试程序为所有档位和最大 96 px 外沿预留空间。按 [缓冲区声明](profile.hpp) 和 [各阶段资源](fixed.hpp) 相加，显式缓冲容量约 **379 MiB**（含约 34 MiB 回读，非驱动实测显存）。这是当前实验宿主的预分配，不是 448×308 实时接入的内存下限。

`timing.inc` 只编入本地测试 DLL。Vulkan 时间戳从 GPU 材质生成（包括旧命令栅格化）到折射结束，预热后计时。原生材质已经光栅化；不计捕获解码、CPU 贴图/曲线识别、上传、回读、离线颜色合成、视频编码和 Present。复杂度固定指分辨率、档位和迭代次数确定后没有按灯数、凹口数、穿透长度分配的求解工作；不意味着 GPU 时钟、缓存命中率、原子写竞争或采样耗时完全不变。
