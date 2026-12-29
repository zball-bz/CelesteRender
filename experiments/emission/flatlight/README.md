# FlatLight · 纯二维的光源与遮挡实验

这个分支实验验证一个具体问题：**不在合成阶段给所有表面加常量，1A 的夜景还能不能读清楚？** 这不等于没有环境光。夜空是真实参与遮挡和反射的外部光源，不能把看不到天空的密室也一起提亮。

这里是离线参考实现，不是游戏安装包。使用 CelesteRender 的 Vulkan Compute ABI，读取实录的独立图层，输出 320×180 的图像。CPU 只准备场景、做对照和打包；原生打光与最终显示都可以直接在 GPU 上完成。没有深度场、屏幕坐标补光、逐房间曝光补偿、自动曝光或帧间混合。

## 看什么

本机输出在 `out/flatlight`，不会随源代码分发：

- `FlatLight.html`：离线单文件。切换五章十组视图，拖动画面比较。默认固定曝光、无 Bloom。「只留局部灯」只关新增投光，保留灯芯和远景自身颜色。「同能量平铺」把新增的线性 RGB 总量按受光底色平摊，是反例而非默认路径。「遮挡差值」保持角色像素不变，只改变光路，再将绝对色差放大三倍。
- `frames`、`bloom`：同一批实录的原生像素 PNG，分别关闭和开启镜头散射。`metrics.json` 保存角度收敛、反射贡献、轮廓及校准数据。
- `City-XY-1080p60.mp4`：1A 前三房间连续 360 个游戏更新。`Core-XY-1080p60.mp4`：8A 冷热切换 180 帧和弹块、火球 258 帧。两段均为无声、关闭 Bloom、整数最近邻放大。`city-motion.json` 和 `motion.json` 记录切点和编码前校验。视频本身是有损 H.264 预览，不是像素校验基准。

## 光源与接收面

| 场景 | 能量来自哪里 | 特意不做的事 |
| --- | --- | --- |
| 1A 起点 / 7a | 共用一套冷色天幕和斜向主光。起点无局部灯；7a 屏内有三个机械信号灯，右边屏外还有草莓的 VertexLight | 不让白雪、标牌或钢梁发光，不从已合成画面的亮度反推天空功率 |
| 4A 山脊 / 6A 湖岸 | 通过空出的前景和背景瓦片采样暖色落日或冷色晨光 | 不把每块云都当成一盏灯 |
| 5A 镜寺 | 原有对象灯，另试验挂饰中心和远景红晶体。蓝紫挂饰由指定的像素形状识别，不是原版声明的灯 | 不给封闭寺庙引入天空；绿色砖纹不发光 |
| 6A 水道 | Fg 晶岩仅在明确的材质与调色板上发光。暴露面向外投光，晶体内部只在相同连续材质内接收内向散射。远景橙色岩隙另有源项 | 不重复累加旧的晶岩点样本，不对水面包围盒统一乘暗色 |
| 8A 核心 | 从分离的视差层获取实际可见相位上的热/冷裂隙；实体按弹块、冰核、熔岩、火球、碎片的状态发光 | 不混合旧投影层，不把热态灯留在冷态，也不把普通冰面当灯 |

所有参数是可复核的美术假设，不是测得的物理光度。`sources.json` 定义天幕色、主方向、发射强度、体内受光宽度和反射率。`scene.py` 复用原实验的对象识别、可见发光蒙版和材质法线。角色像素直接按原始图层恢复，轮廓仍然参与透射和遮挡。可见天空是从开口看到的远景，不是参与反射的一堵墙；背景瓦片、洞穴岩壁、非自亮装饰也使用同一个光场。

## 求解与合成

1. **到达光。** 在 XY 平面内，以像素中心为起点做等角度、确定性 DDA。`S(u) = dome + key · (256/35) · max(0, u·toward)^8`，归一化使主光强度不会随方向改变。天空只在前后瓦片均未占据的开口注入，并扣掉角色。对一段可见的开口或发光薄层 `[a,b]`，径向权重为 `30(b−a)/((30+a)(30+b))`，即归一化核 `30/(30+s)²` 的积分。不会因为开口多了几个采样点就重复加亮。离开捕获域不注入任何光。小灯使用有软半径的二维扩散和解析位置采样。
2. **遮挡。** 墙体的透射率按连续墙段取最小值一次，再吸收长光程；不透明墙一像素即阻断。角色、水、半透物逐段按实际长度吸收。发光晶岩的外射只在射线首次进入该墙段时取得。墙面视觉受光厚度和透射率是两个量，调宽表层不会使另一侧漏光。
3. **三次返回。** 空气侧分别保存四个朝向的余弦加权入射值。回采只取命中那一侧的能量、材质反射率和剩余不透射份额。`B₀=0, Bₖ₊₁=K(D+Bₖ)`，两组面缓存交替读写；最终的 `B₃` 已经包含前两次，不能再相加。明亮的可见灯芯、Bloom 和墙体内部的受光都不回灌。
4. **表面。** 墙内部从自身出发，只沿连续实体找第一个朝空气的边界，用短边缘和弱长尾两个核还原轮廓内的光。微法线和粗糙度只改变局部响应，不改变可见性。入射 RGB 线性混入少量自身均值以保留像素画色相，这一项在没有入射时同样为零。
5. **显示。** 场景线性域先算 `E + D + B₃`，默认曝光 1。可选 Bloom 只重新分配超过 1 的峰值分量，不重复加上原高光。最后一次性做保零的暗部曲线、0.60 开始的高光压缩和 sRGB 编码。这里的 HDR 指中间光场，成品是 SDR。页面里的光源与反弹滑块混合预烘焙的线性基底，不是在浏览器里重跑 Vulkan。

### 屏外与运动

显示区域 320×180，光路读取四周各 64 px 的已捕获几何，直接光和三次反弹的求解区域各向外扩 40 px（400×260）。这样卷屏时墙的另一侧不会刚进镜头才突然有光。屏外保留瓦片的材质身份和透射。草莓使用世界位置和有限支持半径，不能因为贴图被裁剪就删掉灯。其他屏外动态物、超出捕获域的光和不可见视差层仍不保证完整。

`motion.py` 逐段检查模拟更新号连续，比较编码之前的角色像素。对 1A 相邻帧还会按世界原点对齐，只比较同房间、两帧原画一致、距角色均大于 24 px 的匹配前景。指标取 RGB 三通道绝对差的最大值，固定镜头与移动镜头分开累计。这个量也包含真实光源变化，不能直接解释成纯噪声。

## 复现

需要已有父实验的 `out/emission-lab/inputs`、`build/emission-lab/sources` 和 `build/core8a/study`。采集步骤分别见 [发光材质](../README.md) 和 [8A 实录](../core8a/README.md)。本实验不会安装或替换游戏运行库。

在仓库根目录运行。假设已按 [Compute 文档](../../../docs/COMPUTE.md) 构建 `build/compute`，Python 3.10+ 有 NumPy、SciPy、Pillow；网页校验需 Node.js 18+。CMake 找到 `glslangValidator` 和 `spirv-val` 时会生成并校验着色器。

```powershell
cmake -S experiments/emission -B build/flatlight/gpu -G "Visual Studio 17 2022" -A x64 -DCR_FLATLIGHT=ON
cmake --build build/flatlight/gpu --config Release
python -B experiments/emission/flatlight/verify.py
python -B experiments/emission/flatlight/study.py
python -B experiments/emission/flatlight/web.py
node experiments/emission/flatlight/check.cjs
```

如果着色器工具只在 Linux / WSL 上可用，在计算前于相同仓库根目录另行执行：

```sh
for name in transport resolve; do
  glslangValidator -V -Os --target-env vulkan1.0 -DFLATLIGHT=1 \
    "experiments/emission/$name.comp" -o "build/flatlight/$name.spv" || exit 1
  spirv-val --target-env vulkan1.0 "build/flatlight/$name.spv" || exit 1
done
```

只检查一个画面可用 `python -B experiments/emission/flatlight/bake.py city-0 --angles 256`，结果在 `build/flatlight/proof`。`--mode local` 禁用新增投光，`--mode dome` 去掉方向主瓣，`--mode black` 则关闭所有投光但保留可见发光。不要在同一构建目录混用 `CR_CORE8A` 和 `CR_FLATLIGHT`。

两条视频另需 FFmpeg 和 ffprobe。已有 `build/core8a/clips` 后可用 `python -B experiments/emission/flatlight/motion.py`。1A 用 `motion.py --city`；首次取得其输入可用 `capture_city.py`，它从相邻的 `CelesteTAS-official/1A.tas` 读取开头三房间，只在一次性游戏副本里运行，依赖已构建的连续实录探针 `build/core8a/probe`。已有片段不会覆盖，重跑影片请用 `--out 新目录`。两条 MP4 都在默认输出目录后，执行 `web.py --clips` 将可拖动的 640×360 WebM 预览嵌入网页。静帧滑块不会改变已经编码的视频。

### 怎么读结果

- `baseline.py` 只做旧版对照。先复算原合成并要求与捕获的 Gameplay RGB 各通道最多相差 1，再仅移除最终填充。旧版光场不参与新光照。新旧比较包含模型和显示曲线的差异；同一新管线的 `local`、`uniform`、`direct`、`first` 和 `noCurve` 分别用于隔离新增光、分布、反弹次数和暗部曲线。
- `metrics.json` 的 `covers` 是十张代表帧，`allFrames` 是对应 31 帧的累计。`edges` 要求前景材质确实匹配、四邻有空气、非自亮，且旧版正常打光时最亮通道 >8。`dark` 计渲染后最亮通道 ≤8 的数量。`artEdges/artDark` 放宽到原画可见的非发光非角色边界，包含移动物和冰面覆盖。`weakTop` 比较朝上边界与正上方相邻像素，三通道最大差 ≤8。阈值是诊断，不等于人眼判定。
- `verify.py` 测无光归零、单像素墙、分面、透射、角色、开放天空积分和屏外反射。`study.py` 比较 512/1024 个角度、分光源线性叠加和 GPU/NumPy 输出。`check.cjs` 读取最终 HTML 里的半精度基底，逐通道与 GPU 参考图比较。静帧 1024 个方向，视频 256；内部表面探测最多 96 个方向。60 fps 是视频时间轴，不是实时性能声明。
