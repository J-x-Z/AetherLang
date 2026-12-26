# Cocoa-Way 3.0 图形接入指南

范围是 AetherLang 0.4 的独立组件。Cocoa-Way 部分依据 G2 实验及联调团队提供的记录，只读核查。除第 10 节明确标出的下游数据，测量来自 AetherLang 的独立宿主。

## 1. 可直接使用的部分

- [独立 SDK](GFX_SDK.md) 的 C ABI 1、Swift 模块、Rust 与 C++ 宿主、MSL、SPIR-V、静态库和动态库。选择已有设备，按需要链接。
- [帧图](GFX_GRAPH.md)、[资源池与调度](GFX_POOL.md)、[传输决策](GFX_TRANSFER.md) 可先旁路记录和比较。它们不改变 VZ 映射或 renderer 配额。
- [计算编码](GFX_METAL.md) 面向缓冲批次。[渲染附件](GFX_PRESENT.md) 可接收已有命令缓冲，在两个 encoder 之间直接写颜色目标。[Vulkan 回放](GFX_VULKAN.md) 只接已翻译并检查过的计算序列。

## 2. 先接哪些模块

| G2 参考位置 | 建议接点 | 必须保留 |
| --- | --- | --- |
| Renderer/Presentation.swift，encode 与 completion | 首先并行验证一个可选片元 pass | 现有 device、queue、bytesNoCopy、epoch、有效标记、校验、drawable、回调和 ACK |
| Renderer/Lifetime.swift、BlobDevice.swift、MapBoundary.swift | 维护代际、准备票据和退休账本 | VZ 映射序号、错误隔离、停机排空和回调持有 |
| Renderer/GuestBoundary.swift、Shim.c | 估计峰值并在创建前查询可行性 | 原始 capset、资源与上下文 ID、virgl pin、native unmap 和 destroy 顺序 |
| Guest/venus-wayland.c、venus-pacing.c | 只反馈损伤、时间和输入优先级 | wl_buffer.release、显示回调和 staging ACK 独立，输入载荷与按键顺序不合并 |

## 3. API 和最小宿主

解压独立图形 SDK 后按其 README 运行 [present.m](../examples/graphics/present.m)。对照 [host.swift](../examples/graphics/host.swift)、[Rust](../examples/graphics/metal.rs)、[资源轮换](../examples/graphics/rotation.c) 与 [自适应计划](../examples/graphics/adaptive.cpp)。后者在新进程中恢复已验证的选择。C 头 `gfx_present.h`、`gfx_image.h` 的查询返回 1 后才使用本版结构。下面是小端 XRGB8888 的关键参数。

~~~c
AGImageDesc d;
AGImage *plan = NULL;
if (ag_image_init(&d, width, height, width, height)) return BAD_DIMENSIONS;
d.src_stride = bytes_per_row / 4;
d.ops = AG_READ_BGRA | AG_OPAQUE_INPUT | AG_STORE_BGRA;
if (ag_image_compile(&d, AG_FUSED, 0, &plan)) return FALLBACK;
~~~

先检查行距与偏移为 4 的倍数，输入最后一个高字节被忽略。ARGB8888 若本已预乘应保留其 Alpha，勿增加 OPAQUE_INPUT 或重复预乘。只映射有效像素区，不将尾部标记计入 AGPresentView。准备期用 `ag_present_new` 和 `ag_present_warm`。每帧更新 d 的损伤区，调用 `ag_present_encode` 并传 `AG_PRESENT_BETWEEN_ENCODERS`。它创建和结束自己的 render encoder。宿主自行提交，`ag_present_poll` 结果为成功且其他消费者均结束后才推进原 ACK。明确未入队时方可回滚池票据。每张票据调用一次 `ag_present_release`。AG_FULL 表示应当背压，不能覆盖旧帧。

## 4. 数据流

原 Wayland SHM 实验从真实 stride 逐行写入 HOST3D staging slot，再以 vsock 消息和 marker 发布。宿主以 bytesNoCopy 视图交给已有片元着色器，完成校验与 ACK。建议保留 Guest 段和发布协议，只有宿主还要做颜色、2× 缩放或合成时，才把额外处理和最终绘制合成一次。已满足直接显示需求的原有片元路径保留。

单步无法表达时可用 `ag_metal_open` 和 `ag_metal_import` 复用队列与共享缓冲，再按 `ag_renderer_encode` 生成计算批次。分开跟踪这些工作和最终渲染。不能用独立 Vulkan 绘制探针的 CopyImageToBuffer 来断言 Wayland 流程还有第二次复制。损伤区外的内容须来自可信的已初始化目标，换到新 drawable 时可先完整绘制。

## 5. 实测依据

在 M4、1920×1080、BGRA8 单平面 IOSurface 上比较同一份 Aether 像素程序的两种后端。一个是在一个命令缓冲里编码计算和 blit，另一个直接绘制。两者均特化，并各提交一次。每项 5 次预热，101 轮交错，前后分别对照独立整数参考的全幅像素。下表按最近秩列出 P50/P95/P99 毫秒。含提交至完成和主机编码，不含资源创建与检查。

| 内容 | 计算加 blit | 直接绘制 | 省去的显式复制 |
| --- | --- | --- | ---: |
| XRGB 全幅 | 0.905 / 1.572 / 2.377 | 0.760 / 1.960 / 2.722 | 8,294,400 B |
| XRGB 2× 加 Gamma² | 1.194 / 2.905 / 3.930 | 0.918 / 1.665 / 2.551 | 8,294,400 B |
| 同上，只更新 64 行 | 0.347 / 0.434 / 1.006 | 0.372 / 0.688 / 0.835 | 491,520 B |

[原始 CSV](results/graphics04/draw.csv) 同时提供进程 CPU 时间和 GPU 时间。64 行时须保留目标其他像素，直接绘制的中位数较高。全幅 XRGB 的 P95 也没有改善。不要根据中位数替换所有路径。重放命令如下。

~~~sh
clang -std=c11 -O2 -fobjc-arc -fblocks -I "$PKG/include" tests/graphics/attachment.m \
  "$PKG/lib/libaether_graphics.a" -framework Metal -framework Foundation -framework IOSurface -o "$OUT/draw"
"$OUT/draw" "$PKG/kernels/gfx_present.metal" "$PKG/kernels/gfx_image.metal" > "$OUT/draw.csv"
~~~

[G2 预算模拟与真实 Metal 工作](GFX_POOL.md) 两组各 3,000 帧，交替全幅和 64 行损伤，两逻辑窗口、四个目标、每组 6,000 个合成通知。50 MiB 在六次换代时背压，58 MiB 可六次重叠。都核验了 8,294,400 像素，17 个租约全部回收。该实验没有可见窗口。G2 历史 019–022 记录的 5,796 个 presented_time 全为零，不能用输入到 GPU 回调代替屏幕时延。

## 6. 哪些成本可能被消除

对原先需要独立计算结果再复制到显示附件的方案，直接绘制可省一个 8,294,400 B 的全尺寸目标和上表对应的一次显式 blit。计算分支可将五个图像阶段压为一次 dispatch，减少 16,588,800 B 复用后的临时存储。若本来就在同一命令缓冲中，这项变化不减少提交次数。Guest 的 8,294,400 B SHM 复制、16 B 标记和校验以及按 16 KiB 对齐的 8,306,688 B backing 仍在。没有证据说明现有 G2 的单次片元呈现还能省一次复制。

## 7. 未解决的限制

G2 run001 首次失败前的 11 个成功映射合计 51,412,992 B，约 49.03125 MiB。第 494 帧附近请求再加 8 MiB，达到 59,801,600 B，也就是 57.03125 MiB。整次实验的 49.109375 MiB 峰值不适合作为当时的精确基数。64 MiB aperture 和 50/58 MiB 业务预算是两条不同的限制。不能只改预算绕过每个 blob 的限制。

run019 的新旧池可并存到 1,449 帧后清理。50 MiB 回收方案成立的条件是旧代能先合法解除 pin 及映射。若 Guest 需要先建新池才退旧池，必须协商换代协议或保留共存预算。不可在同一条控制队列无限等待。`ag_pool_map` 是 CPU 独占借用，不能当成 VZ map。GPU 完成、VZ unmap 和 virgl 资源销毁须分别确认。virtqueue、Venus ring、完成水位和池游标有独立含义。

当前直接绘制限单步计划、受跟踪的单采样 2D RGBA8/BGRA8 Unorm 目标和共享输入。非该子集要在编码前选回原路径。跨 VM 地址互认、外部信号转换、原始 Venus 字节流优化和真实显示延迟均需独立验收。

## 8. 建议接入顺序

1. 固定 SDK 的 `sdk.json` 摘要，先在同一离屏目标和输入上逐像素比对。保留原后端的开关。
2. 在 Presentation 只替换额外处理分支，核对真实 stride、XRGB、受损区域、取消和故障丢帧，再记录实际呈现与 ACK。
3. 旁路采集每次 pin、映射、准备、提交和完成，按同队列连续前缀推进水位。验证重置和延迟释放后，再让账本参与背压。
4. 最后接入可分析的命令子集。用真实窗口拖动、点击、持续刷新和长时换代确认尾延迟与资源回落，保留未支持路径的原始语义。

## 9. 带行填充的片元对照

对于已融合的单个绘制，优先对比同等工作量。新增的[独立测试](../tests/graphics/attachment.m)
用同一宿主和库，向两个 pass 分别提供原有通用片元与带逐像素函数的新 MSL。每个源行
额外 7 个字，页对齐借用，尾部标记，单一 BGRA8 IOSurface，保持相同提交和同步。
在 1920×1080 M4 上每组做 151 轮 ABBA 或 BAAB，每侧 302 帧。前后均校验全图、
未覆盖区及尾标记。两侧没有显式 blit 或临时图像。单位为微秒。

| 负载 | GPU P50 通用 → 逐像素 | 编码至完成 P50 | P95 | P99 |
| --- | --- | --- | --- | --- |
| XRGB | 196 → 154 | 492 → 447 | 861 → 734 | 1188 → 1205 |
| 960×540，2× 和 Gamma² | 512 → 109 | 877 → 457 | 1041 → 706 | 1387 → 1409 |
| 2× 和 Gamma²，64 行 | 33 → 18 | 266 → 262 | 389 → 374 | 937 → 631 |

全幅两项墙钟 P99 略升。这里隔离了编译路径的影响，与原生手写片元、真实 VMM
延迟的比较需在下游同一套测量中完成。[原始时序](results/graphics04/point.csv)
可用 `python3 -B tests/graphics/results.py` 复算。复跑时前两个参数为新 SDK
的 `gfx_present.metal`、`gfx_image.metal`，第三个参数是单用 `devicec metal-render`
从 `gfx_image.aeth` 生成的基线。两份 MSL 均用 `ag_present_warm` 预热，使用相同
`AG_READ_BGRA | AG_OPAQUE_INPUT`，不必改动已有的提交逻辑。

## 10. 真实宿主对照和编码成本

Cocoa-Way 团队在独立工作树中测试了 `9b1ec0e`，通过 `AG_PRESENT_ABI 1`
借用真实 CAMetalLayer、BGRA8 纹理和宿主命令缓冲。macOS 返回的 managed
纹理只用作 GPU 颜色附件，CPU 不读其副本。源缓冲仍要求 shared。默认纹理、
private 和真实 drawable 在 M4 的 Metal 验证层上分别对照全图读回，合计
6,220,800 像素。旧版本曾在 warm 时返回 -15。

- 下游离屏 ABBA/BAAB 每侧 302 帧。原生和 SDK 都直接绘制。1080p XRGB 的 GPU
  中位数分别为 164.375 和 164.166 µs。带填充的 2× Gamma² 分别为 109.749 和
  102.708 µs。64 行更新的两种负载均相差不到 1 µs。
- 下游 `p034–p037` 在四次独立离线 VZ 启动中运行 Arch Linux ARM64 的 vkcube，
  经 Venus 和 MoltenVK 输出到同一 1080p、75 Hz 显示环境。顺序为原生、SDK、SDK、
  原生。共 5,796 帧，每帧比对 9 行，640 次合成按键。计时从预定发送时刻到
  CAMetalDrawable.presentedTime。没有测量显示器物理扫描或人的按键动作。
- 每侧 2,882 条有效编码样本，SDK 的编码 P50 多 7.125 µs。整帧 P95、P99 基本
  持平，SDK 最大值较高。单独的 `p033` 在第 1,256 帧、第 144 次刺激时因两种
  行哈希交替提前结束，原因未定。此前还有一次旧版 managed 预热被拒及一次 60 Hz
  刺激与 75 Hz 不匹配。本表只统计四次完整运行。

| 路径 | 编码 P50 µs | 按键到呈现 P50 ms | P95 | P99 | 最大值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 手写原生 | 15.583 | 31.812 | 37.917 | 38.516 | 39.350 |
| SDK 9b1ec0e | 22.708 | 31.909 | 37.908 | 38.490 | 47.221 |

针对编码开销，新适配器每个 owner 在创建时分配一份 pass 描述符。逐次更新加载方式和
颜色附件，创建 encoder 后立即清空纹理引用。完成票据的寿命仍独立于槽，旧票据可以
在槽复用后读取。AG_FULL 不分配新票据。保持单一编码 owner，跨线程只做受支持的完成
通知和票据查询。

独立宿主按相同 MSL、相同点映射、相同命令及回调对照新旧 adapter。
[原始样本](results/graphics04/encode.csv)每侧每种负载 302 次，两个入口各用独立
ObjC 类名并链接同一份图形库。只测 `ag_present_encode` 调用，准备命令、提交和等待
另存为完整路径时序。下表单位为微秒。节省取同轮两侧差值的中位数。

| 负载 | 编码 P50 旧 → 新 | P95 | P99 | 配对节省 |
| --- | ---: | ---: | ---: | ---: |
| XRGB | 6.041 → 5.667 | 11.834 → 11.000 | 17.583 → 22.750 | 0.334 |
| 2× Gamma² | 6.750 → 6.125 | 9.208 → 8.542 | 11.833 → 11.084 | 0.500 |
| 局部 64 行 | 6.292 → 5.750 | 8.417 → 7.417 | 11.792 → 10.834 | 0.541 |

XRGB 的 P99 上升，结果无法解释下游全部编码差值。新适配器尚未经上述四次 VZ
序列复测。下游记录保留在其工作区的 `metal-9b1ec0e-abba.json` 和
`present-9b1ec0e-p034-p037.json`。不随包复制对方日志。

~~~sh
w=$(mktemp -d)
git show 9b1ec0e:runtime/graphics/present.m > "$w/previous.m"
python3 -B tests/graphics/encode_pair.py --sdk "$PKG" \
  --previous "$w/previous.m" --work-dir "$w/comparison"
python3 -B tests/graphics/encode_pair.py --summarize docs/results/graphics04/encode.csv
~~~

系统队列、设备和共享区域接入详见[系统指南](COCOA_WAY_SYSTEMS.md)。
