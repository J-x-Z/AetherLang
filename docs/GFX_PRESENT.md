# 将 Aether 图像计划接入现有 Metal 渲染链

[渲染通道接口](../runtime/graphics/gfx_present.h) 在宿主的命令缓冲中编码一个全屏三角形。
输入直接绑定共享 `MTLBuffer`，输出直接写入宿主的 2D 颜色附件，包括由单平面
IOSurface 支撑的纹理。适配器无需中间图像、额外队列或 CPU 像素拷贝。
宿主控制命令提交、跨队列同步和最终显示。示例只离屏绘制。

## 从 Metal SDK 运行

`PKG` 指向已解压并带 Metal 的图形 SDK。使用 macOS 的 Clang 和系统框架。

~~~sh
out=$(mktemp -d "${TMPDIR:-/tmp}/aether-present.XXXXXXXX")
clang -std=c11 -O2 -fobjc-arc -fblocks -DAG_WITH_METAL -I "$PKG/include" \
  "$PKG/examples/graphics/present.m" "$PKG/lib/libaether_graphics.a" \
  -framework Foundation -framework Metal -framework IOSurface -o "$out/present"
"$out/present" "$PKG/kernels/gfx_present.metal"
~~~

[完整示例](../examples/graphics/present.m) 的 `draw` 函数可放在宿主两个编码器之间。
示例自行创建一个 37 × 23 的 BGRA8 IOSurface，按实际行距检查 620 个更新像素和
231 个保留像素。CPU 参考计算、初始化和锁定读回只用于验证。

## 宿主接入

1. 在准备阶段调用 `ag_present_new(device, msl, bytes, slots, &pass)`。
   传入宿主的 `MTLDevice` 和本版 `devicec metal-render` 生成的可信 UTF-8 MSL，
   源码上限 1 MiB。用 `ag_present_caps` 查询实际编译成功的格式位、设备注册 ID、
   统一内存、最大缓冲长度和在途槽数。编译问题可在同一线程通过
   `ag_present_error()` 查看，诊断在下次创建或预热时重置。
2. 用 `ag_image_compile(&d, AG_FUSED, 0, &plan)` 准备图像计划。仅支持
   `ag_image_steps(plan) == 1` 且无临时图像的计划。每次传入匹配的 `AGImageDesc`。
   可选调用 `ag_present_warm(pass, plan, &d, texture)` 同步预热，每个格式仅保留
   一个热变体及一个通用管线。特化键为输入操作、损伤宽度、复制倍率与源行距。
   只有开启缩放且两个维度恰好放大两倍时使用倍率 2。键变化时直接走通用管线。
3. 构造 `AGPresentView`。三个字段为原生 `MTLBuffer` 指针、起始偏移和元素数，
   偏移和数量都以 32 位字为单位。源和可选背景可以来自同一个共享缓冲的不同区间。
   `AG_OVER` 要求预乘 RGBA 背景，其他情况可传 `(AGPresentView){0}`。
4. 在单一编码线程上结束上一段编码。传入当前尚未提交的 `MTLCommandBuffer`，
   使用默认的资源保留方式。Metal 没有查询活跃编码器的公开属性。
   只在确认已有编码器都已结束后传 `AG_PRESENT_BETWEEN_ENCODERS`。缺少此标记
   会在访问命令缓冲前返回 `AG_INVALID`，适配器不会结束宿主的编码器。
5. 编码成功后可继续向同一命令缓冲追加宿主工作。图像计划和描述符在本次调用
   返回后即可释放或复用。宿主负责提交。例中通过 `waitUntilCompleted` 做同步验证，
   实时应用可以在自己的完成流程中调用 `ag_present_poll(ticket, &result)`。
   如果适配器的完成处理尚未运行，返回 `AG_PRESENT_PENDING`。稍后再查，
   避免在 Metal 回调线程中循环等待。每个成功创建的 pass 和 ticket 各调用一次
   `ag_present_release`。

~~~objc
AGPresentView src = {(__bridge void *)input, firstWord, wordCount};
AGPresentTicket *ticket = NULL;
int32_t rc = ag_present_encode(pass, (__bridge void *)command,
    (__bridge void *)target, plan, &d, src, (AGPresentView){0},
    AG_PRESENT_BETWEEN_ENCODERS, &ticket);
~~~

`AG_PRESENT_IDLE` 表示空损伤，没有绘制或票据。`AG_FULL` 表示当前没有可用槽。
宿主可保留最新损伤，待较早命令回收后再编码。每个 pass 允许 1 到 64 个在途绘制，
每个绘制占一个槽，每槽一个 32 字节共享故障记录。统计的元数据字节数为逻辑大小，
驱动的实际分配粒度可能更大。通用片元编码时 Metal 复制 128 字节参数。
提前释放票据不会提前回收 GPU 正在使用的记录。放弃尚未提交的命令时同时释放
该命令及相关票据。已入队的命令由宿主按队列约定提交。

## 像素和同步约束

- 设备、命令缓冲、纹理和输入缓冲须属于同一 Metal 设备。输入使用跟踪访问的
  `MTLStorageModeShared` 缓冲，目标使用带 `MTLTextureUsageRenderTarget` 的
  单采样 2D 纹理，大小与 `dw, dh` 一致，存储模式为 shared 或 private。macOS
  还接受报告为 managed 的已有目标（包括 CAMetalDrawable），仅作为 GPU 颜色附件。
  这里不读 CPU 视图，不添加同步或中间图。若宿主另有 CPU 访问，须按
  [Metal 的托管资源同步约定](https://developer.apple.com/documentation/metal/synchronizing-a-managed-resource-in-macos)
  自行处理。输入依旧必须是受跟踪的 shared 缓冲。
  不接受堆资源、未跟踪访问、纹理子视图、缓冲派生纹理和多平面附件。
- 目标仅接受非 sRGB 的 `RGBA8Unorm` 和 `BGRA8Unorm`。片元输出逻辑 RGBA，
  物理排列由颜色附件决定。在 BGRA8 上无需附加 `AG_STORE_BGRA`。
  若传入的计划已含此位，适配器会消去软件输出交换，并依据原始描述符恢复可能
  被计划简化的 `AG_READ_BGRA`。RGBA8 目标拒绝 `AG_STORE_BGRA`。
  两种目标都拒绝 `AG_ENCODE_YUV`。硬件混合关闭，合成由片元内的图像操作完成。
- 损伤矩形为左上原点的半开区间。局部绘制使用 Load、裁剪矩形和 Store，
  宿主应先初始化保留区域。完整覆盖采用 DontCare 和 Store。
  `dst_stride` 用于图像计划的逻辑下标检查，附件的真实行距由 Metal 管理。
- 宿主须排除读写别名。适配器检查直接缓冲别名与 IOSurface 的本地可见映射重叠。
  不同虚拟地址映射到相同物理页时需由宿主识别。不得把另一个地址空间的裸地址
  当作本机缓冲使用。外部共享内存及无拷贝映射要保留到 GPU 完成。CPU 或其他
  队列再次使用相同资源前，须通过宿主完成信号建立可见性。IOSurface 的 CPU
  读写还需遵循其锁定协议。
- 完成后 `AG_FAULT` 表示片元校验出错，查看 `result.fault`。`AG_NATIVE`
  表示原生命令失败，可查 `result.native_error`。两者都应丢弃整帧。
  已提交的命令无法撤回。如果显示之前必须确保故障为零，先绘制到宿主保留的
  离屏纹理，确认完成后再交给显示流程。

## 已证明的逐像素路径

SDK 的 MSL 同时包含带运行时检查的片元和由 `devicec metal-pixel` 编译的
[逐像素映射](../runtime/device/gfx_pixel.aeth)。预热时原尺寸或精确 2× 最近邻、
通道交换、忽略输入 Alpha、整数 Gamma² 和预乘可以合并。编码前按帧复核源范围
`(sh - 1) * stride + sw`、视口、别名和目标。逐像素路径只绑定源缓冲，
无需为每个片元重算行列和访问故障记录。`ag_present_pointwise(ticket)`
返回 1 表示此次命中。它是 ABI 1 的新增查询符号，旧库链接时省略此调用。

未预热、旧 MSL、键失配或无法证明的像素计划使用带检查的路径。无效范围仍拒绝。
测例同时覆盖 25 项守卫、两个命中以及变更行距和损伤宽度后的回退。

## 复验

下列两种方式分别使用源码和已打包的 SDK。使用独立空目录，报告写入
`present.json` 和 `run.jsonl`。源码模式可加 `--backend c`，默认 LLVM。

~~~sh
out=$(mktemp -d)
python3 -B tests/graphics/present.py --compiler "$AETHC" --devicec "$DEVICEC" --work-dir "$out/source"
python3 -B tests/graphics/present.py --sdk "$PKG" --work-dir "$out/package"
~~~

测试覆盖宿主前后编码器、全幅和损伤更新、动态宽度回退、双倍缩放、双 BGRA
交换消去、映射别名、背压、提前释放与取消。专用测试片元主动写入故障码 77，
用于验证完成后的错误通路。正常图像绘制要求故障码为零。

独立 [CAMetalLayer 测试](../tests/graphics/drawable.m) 不开窗口，读取
drawable、默认描述符和 private 三个 1920×1080 目标。只在验收时额外编码
读回 blit，校验全部 6,220,800 个像素。M4 上前两个目标报告模式 1，
drawable 的 usage 为 23，旧版在预热返回 AG_UNAVAILABLE，现可直接绘制。
