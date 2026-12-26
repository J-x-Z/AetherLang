# AetherLang 0.4 图形计算与合成

从 [SDK 快速开始](GFX_SDK.md) 编译独立的 C++、Swift 和 Objective-C 宿主。需要嵌入现有呈现链时先读 [Cocoa-Way 3.0 指南](COCOA_WAY_3.md)。下面记录本地开发版的能力与测量，不改变正式版下载。

## 运行一条五阶段链

~~~sh
aether-graphics plan --src-width 960 --src-height 540 --width 1920 --height 1080 --ops 105 --mode separate --json
aether-graphics plan --src-width 960 --src-height 540 --width 1920 --height 1080 --ops 105 --mode fused --json
~~~

读取 BGRA8，最近邻放大两倍，逐通道 Gamma²，预乘 Alpha，覆盖到底图。五阶段合为一个执行组。中间图原始大小合计 33,177,600 B，分段执行复用后为 16,588,800 B，融合后为 0。该命令只做计划分析。运行实物参见 [CPU](../examples/graphics/host.cpp)、[Swift](GFX_SWIFT.md) 和 [自适应宿主](../examples/graphics/adaptive.cpp)。

- [图与布局](GFX_GRAPH.md) 的编译器分析重叠子资源的 RAW、WAR、WAW 和显式边，拒绝环与无生产者的读，去掉无用分支，为窗口和队列产生波次、等待、合并组及临时地址。可输出文本与执行图。队列是计划中的逻辑队列，宿主执行回调需满足所有等待。编译结果可重复取得。只变更标签时共享调度，布局改变重新规划。
- [设备编译器](DEVICE_KERNEL.md) 让一份 [像素程序](../runtime/device/gfx_image.aeth) 生成 Core、MSL 计算、MSL 顶点和片元、Vulkan 计算 GLSL。Core 继续编到 C 或 LLVM，GLSL 交给 glslc 生成 SPIR-V。独立 SDK 同时提供已生成文件、devicec 和源。Apple 上由驱动创建 Metal 管线，首次创建仍有成本。
- [图像编译器](../stdlib/gfx_image.aeth) 采用左上原点、像素步幅、半开损伤区。先做几何采样，再变换输入格式，处理颜色、透明度与混合，最后写出。最近邻取目标像素中心，仿射为有符号 Q16.16 向下取整、边界夹取。3×3 均值滤波使用夹取的邻居。2× 最近邻可共用两行的源值，CPU 连续行和通道搬运交给宿主向量化。空区域不发任务。
- 格式覆盖 RGBA、BGRA、XRGB、XBGR、全范围 BT.709 系数的打包 YCbCr 4:4:4 和线性 RGB10A2 逐通道 Reinhard 映射。Gamma² 不等于完整 sRGB 传递函数。没有 PQ/HLG、色域管理或多平面 YUV。整数操作逐阶段取整，默认精确。源为直通 Alpha 时用 PREMULTIPLY，OVER 底图为预乘 RGBA。多层按顺序提交多个计划到一个帧，读写视图不能隐式别名。
- [Metal](GFX_METAL.md) 和 [Vulkan](GFX_VULKAN.md) 可借用设备与队列。[渲染附件](GFX_PRESENT.md) 支持在宿主 Metal 命令缓冲中插入一次绘制。[共享与搬运](GFX_TRANSFER.md) 按所有权、代际、可见性、对齐及可用能力选路，缺少可导入句柄时显式回退。[资源池与调度](GFX_POOL.md) 管理水位、在途上限、延迟销毁、输入与显示截止期。没有自动跨 VM 共享物理页的承诺。
- [AGC1](GFX_COMMANDS.md) 是带副作用的受限命令序列。可嵌入真实 Vulkan 计算回放。对未知扩展、外部同步、查询或未证明可消除的操作，保留顺序，交给原后端。CLI `replay` 提供只读逻辑回放。见 [CLI 与 MCP](GFX_TOOLS.md)、[像素比较](GFX_EQUIV.md) 和 [跨语言宿主](GFX_HOSTS.md)。

## 自动选择与可重复回放

`ag_image_compile` 的 AUTO 选择合法融合。需要在候选设备间取舍时，把驻留情况、传输成本和实测速率提交给 [ag_image_guide](../runtime/graphics/gfx_policy.h)。模型比较分段、融合和可行的共享内存分块方案。执行宽度、活跃阶段、线程组内存和算力是估算输入，不等同于硬件计数器。8×8 线程组载入邻域，6×6 内区写回。邻域复用的收益不一定抵消同步和无效 lane，按测量选择。

`AG_GENERIC` 固定普通路径。`AG_SPECIALIZE` 可提前预热。`AG_ADAPTIVE` 在 Metal 上异步编译热门操作、有效宽度和恰好 2× 的组合，在后续 dispatch 边界复查 guard。变化期间回退通用管线，有界缓存淘汰已完成项。Vulkan 用显式预热。图形反馈档案 AGT1 只保存已登记候选的测量值。键包含 IR、编译参数、设备、能力、驱动、精度和布局。工作量形状和数据驻留情况要加入键。每档最多 24 个候选，每项保留最近 128 个样本。加载时核对键、清单和摘要，损坏的档案不污染原状态。能耗目标无测量时拒绝选择。此处优化的是已验证计划，未对任意着色器做等价推断。

## M4 实测

[原始数据](results/graphics04) 来自 2026-12-26 的 macOS 27.3.1、Apple M4、16 GiB，图形源码 `8bd3d59`。使用已有自举编译器和当轮 devicec，具体编译器与库摘要见 [sdk.json](results/graphics04/sdk.json)。Vulkan 通过 MoltenVK 运行在同一片 GPU。CPU 与 GPU 图像载荷预分配，计时包含帧对象、编码、提交和等待完成。图像生成、逐像素验证和哈希在计时外。无显示器刷新、功率传感器或外部窗口系统计时。

[分辨率与变体汇总](results/graphics04/summary.csv) 有 40 个输入场景、648 种配置和 [15,124 次采样](results/graphics04/samples.csv.gz)。包括 720p、1080p、1440p、3024×1964 和 4K，各测复制、换色、缩放、Alpha、多层、损伤、五阶段和模糊。相同图像逐变体在交错计时前后对照独立 C 结果。CPU O2 通常预热 2 次取 11 次，GPU 预热 4 次取 31 次。1080p 五阶段 O2 预热 5 次取 101 次。LLVM O0 只作 1080p 低样本控制，预热 1 次取 3 次。分位数按最近秩计算，GPU 时间仅取正值，小样本尾部分位数常等于最大值。

1080p 五阶段，时间为 ms。一次 GPU 提交，逻辑访存按程序读写量估计，从 91,238,400 B 降到 24,883,200 B。融合方案最少需要 18,662,400 B 视图。为公平交错，测试常驻载荷实际分配 41,472,000 B。

| 实现 | P50 | P95 | P99 | GPU P50 | dispatch |
| --- | ---: | ---: | ---: | ---: | ---: |
| 手写 C 对照，LLVM 测试进程 | 7.933 | 11.152 | 16.738 | — | 0 |
| LLVM O2 分段 | 15.542 | 20.709 | 32.284 | — | 0 |
| LLVM O2 融合 | 6.320 | 8.457 | 16.897 | — | 0 |
| C 后端 O2 融合 | 6.055 | 6.303 | 6.406 | — | 0 |
| Metal 分段 | 3.549 | 5.833 | 6.764 | 3.226 | 5 |
| Metal 通用融合 | 1.095 | 1.673 | 2.618 | 0.730 | 1 |
| Metal 32 lane 特化 | 0.706 | 1.014 | 2.261 | 0.379 | 1 |
| 手写 Metal | 0.578 | 0.932 | 1.368 | 0.284 | 1 |
| Vulkan 64 lane 特化 | 0.704 | 2.298 | 3.272 | 0.278 | 1 |

手写 Metal 仍有优势。CPU 直通 Alpha 混合的分离整数乘积、2× 跨行复用和双 16 位通道运算是根据早期变体回归做的针对性优化。保留了 [混合对照](results/graphics04/layers-ab.json.gz) 和 [复制对照](results/graphics04/replica-ab.json.gz)，两轮的编译环境与负载独立。正式矩阵在普通桌面环境中采集，不能把不同进程的细小差距解读为后端固定排名。

[跨进程调优](results/graphics04/profiles.json) 以 P95 为目标，限制 P99 不超过 16.67 ms、工作集不超过 192 MiB。40 项选择中 CPU 13、Metal 22、Vulkan 5，固定候选再次启动后校验输出。1080p 五阶段重放的 P50/P95/P99 为 0.701/1.125/1.886 ms。每个设备应重新校准。[帧图](results/graphics04/graph_bench.json) 的 8 窗口样本由 49 个声明保留 33 个节点。按标记更新平均每次 49.5 ns，完整重规划 22.334 μs，均取批次耗时除以批量后的中位数。

[回放](results/graphics04/replay.json) 在 64×37 上交错测试 31 轮，逻辑记录 204→10，实际绑定 192→3，屏障 6→3，提交 3→1，dispatch 保持 3，输出一致。主机端到端 P50/P95/P99 从 354/1268/2287 μs 到 250/472/695 μs。同步等待使提交合并在这个构造的高冗余序列上特别有利。不能据此推断普通游戏渲染收益。

[差分](results/graphics04/regression.json) 在 C 和 LLVM 的 O0/O2、Metal 和 Vulkan 各对 136 个夹具的三种模式核对 246,780 个字，含行尾、保护区、空矩形和 XRGB 未定义位。另有两后端随机帧图与命令、损伤、别名、缓存变更和故障回调。macOS 宿主验证了 C、C++、Swift、Rust 和 Objective-C。无盘 Linux [arm64](results/graphics04/arm64-linux.json) 与 [x86_64](results/graphics04/amd64-linux.json) 交叉链接后在 QEMU 客户机每架构跑 56 个图像配置和两次帧图执行。该证据只覆盖 CPU，未测原生 Linux GPU。

## 复现

在仓库根目录提供绝对路径 `AETHC`、`JXZ`、`DEVICEC` 和新输出目录 `OUT`。图形 SDK 单独构建不必重新自举。Apple 双后端使用现有系统框架、Vulkan 头、MoltenVK 和 glslc。非 Apple 和 CPU 模式见脚本帮助。可单独执行最后一条离线重算。

~~~sh
python3 -B scripts/engineering04.py graphics --compiler "$AETHC" --jxz "$JXZ" --out "$OUT" --hardware both --rotation
python3 -B scripts/build_graphics.py --compiler "$AETHC" --devicec "$DEVICEC" --out "$OUT/sdk" --hardware both
python3 -B scripts/build_graphics.py --compiler "$AETHC" --devicec "$DEVICEC" --out "$OUT/c2" --backend c
python3 -B scripts/build_graphics.py --compiler "$AETHC" --devicec "$DEVICEC" --out "$OUT/o0" --opt 0
PKG="$OUT/sdk"
python3 -B tests/graphics/check.py --sdk "$PKG" --hardware both --work-dir "$OUT/clients"
python3 -B tests/graphics/benchmark.py --sdk "$PKG" --c-sdk "$OUT/c2" --o0-sdk "$OUT/o0" --work-dir "$OUT/matrix"
python3 -B tests/graphics/profile_bench.py --sdk "$PKG" --bench "$OUT/matrix" --work-dir "$OUT/profiles"
python3 -B tests/graphics/graph_bench.py --sdk "$PKG" --work-dir "$OUT/graph"
python3 -B tests/graphics/results.py
~~~

完整开发包通过 `scripts/package.py --bundle-graphics` 选入，附加 `--bundle-vulkan` 构建 Vulkan 适配器。安装后 `aether04 --bin` 显示当前工具目录，`aether04 --graphics-sdk` 显示独立包。加载项目前先核对发布者提供的摘要。`sdk.json` 用于检查文件配套性，不能单独证明分发来源。
