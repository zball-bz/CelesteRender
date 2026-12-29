# 6A · 线性 HDR 合成

这是 [Beam 光束输运](../beam/README.md) 之后的离线 Vulkan 相机，不是新的 GI 求解器。相机不反馈给光场，不引入历史帧。**HDR 指内部场景亮度可超过 1；视频仍是 SDR、BT.709、1080p60，不是 HDR10。**

## 复现

按 [fixedgi](../README.md) 准备环境。从 `experiments/emission/fixedgi` 运行。已有完整构建时可以用 `python -B build.py host hdr`；首次构建运行：

```sh
python -B build.py
python -B beam_check.py
python -B hdr_check.py
```

以上不需要本机实录。相机回归检查超白阶梯、黑色覆盖、预乘与加色图层、跨池和跨单像素遮挡的隔离、逐通道交换守恒、禁用增强时的输运一致性、连续切黑。

有本机 6A 捕获和解码器时：

```sh
python -B render.py 6A clip-under 345 --guard 40 --method beam --compose classic
python -B render.py 6A clip-under 345 --guard 40 --method beam --compose hdr --focus 0
python -B render.py 6A clip-under 345 --guard 40 --method beam
python -B hdr_motion.py --repeats 1
python -B hdr_film.py
```

单帧回放的 `--compose auto` 在 `beam`、`beam-flat`、`beam-live` 上启用 HDR；其他方法保持原样。`--focus` 是局部散射重分配的强度，范围 0–2.5，默认 1.5。设 0 只关掉重分配，保留窄束本身、线性水体和最终曲线。选 `classic` 才是完整旧合成。

## 三次调度

[相机输入](../water_view.py) 只包含未打光的颜色、发射、遮挡、池编号、几何与美术层。所有光照均直接读同一 GPU 提交中的接收端、激发场和窄束场，不从已经映射的画面猜光照。

1. [light](light.comp)：把漫反射、发射和背景开口放在线性空间。原来分别给墙面增益、水体、荧光做的亮度压缩不再使用。用第 10 场的窄束标量和接收亮度的较小者作为窄束预算，剩余的宽光沿用接收光色度。窄束不是叠在完整散射上的第二盏灯。跨材质边界会截断 3×3 帐篷滤波，滤波结果只引导下一步。
2. [scatter](scatter.comp)：沿四个轴向各取四个邻点。对一对可连通的像素，用窄束引导值之差给出转移量，逐 RGB 通道裁到供体原始散射的 65% 以内，再统一除以 16。两端取相反数；边缘缺样不重归一化。池壁、另一水池、角色、晶体、水线和瀑布都会截断搜索。**这一项在合成前按池守恒**，不意味着折射取样、色调映射或最终画面均值守恒。
3. [compose](compose.comp)：透射只按捕获 UV 采样一次，倒影走独立坐标。全程透射率为 T、均匀路径散射为 S 时，前半程散射为 `S / (1 + sqrt(T))`；倒影要通过这半程，不能把眼前的散射整个盖掉。水线和水帘在映射前处理。原版前景和视差加色按美术的预乘/加色语义在无上限浮点 sRGB 编码中合成，转回线性后才应用一次固定的 RGB 同比亮度曲线。最后量化并回读，CPU 只再应用游戏的 Reflection 调色表。无逐帧自动曝光。

窄束是标量而非完整方向光谱，聚焦重分配是为了提高可读性的显示近似，不是新增折射路径或无偏焦散估计。镜面坐标仍是侧视美术近似。

## 视频和测量

两段 TAS 的来源和裁切见 [Beam 说明](../beam/README.md)。逐帧校验更新号、房间和水前底图并移除原版斜光。每帧解两次：实录法线和网格法线；每个解同时交给两套合成。两套相机都不读取之前的影片。缓存写到 `build/fixed-gi/hdr6a`，成片写到 `out/fixed-gi/hdr6a`，不覆盖 Beam 的成片。

- `6A-HDR.mp4` 是四分量实录法线、无标注、无音轨的正片。`6A-HDR-Compare.mp4` 先按原速左右对照，再对同一裁剪窗口做 1/4 和 1/8 速回放。下方热图只用于诊断，颜色表示实录法线相对网格法线的正负变化，绝对值 16 饱和。
- `metrics.json` 的法线响应是两种法线在**同一合成**下，最终 8 位 RGB 最大通道绝对差的分布。统计位于同一水体、界面向内 1 至不足 40 像素的样本，排除水线、角色、遮挡、水帘和受保护的晶体。它不是新旧画面的像素误差，也不是物理真值。亮度为调色后的图像按 sRGB 反解再求 Rec.709 Y；相邻帧均值变化剔除剪接点。
- `gpu_ms.hdr` 只计三个合成 dispatch；`gpu_ms.full` 是实录法线四分量解加这三步。每帧每种法线预热三次。均不含 CPU 几何打包、上传、回读、调色表、编码或 Present。`video.json` 记录帧数、时间戳与解码抽检。
