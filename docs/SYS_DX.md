# DirectX 计算子集

`aether-dx` 将有效 HLSL 中受支持的整数计算映射到 Aether 设备内核。生成的内核经过 `device_parse_buffer`、`device_check` 和对应的发射器。工具本身不调用 GPU、执行原生代码或加载 DXIL。命令转换和着色器编译可单独使用。

## 输入约定

- 入口为 `[numthreads(64,1,1)] void main(uint3 tid : SV_DispatchThreadID)`，只取 `tid.x`，可先写 `uint i = tid.x;`。必须包含 `if (i < count) { ... }` 或 `if (i >= count) return;`。每个 lane 最多写自己的一个元素。语义见 Microsoft Learn 的 [SV_DispatchThreadID](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/sv-dispatchthreadid) 和 [numthreads](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/sm5-attributes-numthreads)。
- 一个 `cbuffer` 绑定到 b0，含 1–32 个独立声明的 `uint` 字段。按[常量打包规则](https://learn.microsoft.com/en-us/windows/win32/direct3dhlsl/dx-graphics-hlsl-packing-rules)放入 32 字参数块，首字段是有效元素数。t0、可选 t1 为 `StructuredBuffer<uint>`，u0 为 `RWStructuredBuffer<uint>`，本子集只允许写 u0。固定映射到参数、源、底图、目标四个槽。缺少 t1 时复用 t0 只读视图。另有设备故障元数据槽。
- 支持 `uint` 局部量、十进制与十六进制字面量、加减乘、位运算、字面量移位及除余、min/max。折叠纯常量和部分恒等式。限 64 KiB、标识符 63 字节、表达式节点共 256 个、嵌套 24 层。预处理、共享内存、原子、纹理、浮点、其他控制流及跨 lane 寻址不在范围内。请在接入端验证原始 HLSL，工具只检查此子集。
- `--specialize gain 3` 把指定的非计数字段关联到函数常量或 SpecId 0，默认值为 3。执行时可覆盖。常量与参数块不符会触发故障，必须丢弃该次输出。宿主可按值选择已准备的特化管线，其他值用通用管线。仅在布局、参数保护条件和资源状态仍匹配时复用计划。
- 成功返回 0，文件或内部检查错误返回 1，参数错误返回 2。遇到不支持的 HLSL 或 DXBC/DXIL 返回 3 并输出 `fallback`，保留旧输出。二进制只识别容器标记及必要的目录范围，不能据此判断二进制可信。此处没有 D3D11/12 驱动、DXGI、着色器模型全量验证或任意字节码翻译。

## 命令与回退

[asys_dx.h](../runtime/systems/asys_dx.h) 定义 ABI 1 的宿主描述。绑定、视图、管线均由调用方提供，最多 64 个无别名完整视图、1024 个常量块、4096 个管线和 4096 条输入命令。仅队列 0，调度必须为 `(ceil(count/64),1,1)`，X 范围 1–65535。

`adx_lower` 检查显式 COMMON、非像素 SRV、UAV 状态，转换前置状态必须匹配。重复写同一 UAV 要求显式 UAV 屏障或有效状态转换。这是对 [D3D12 资源屏障](https://learn.microsoft.com/en-us/windows/win32/direct3d12/using-resource-barriers-to-synchronize-resource-states-in-direct3d-12) 的保守子集，不推断隐式提升、衰减或可交换写入。仅相邻的全局屏障可合并。无效操作、查询和空间不足均不会修改资源或输出记录。成功后资源表代表预计终态，等设备成功再提交给宿主。

`adx_next` 只处理到第一个 EXECUTE，返回原命令长度 span。遇到 `ADX_FALLBACK` 时由宿主处理该原始列表，完成同步并刷新资源表后继续。状态冲突和缺失屏障是错误。已提交的操作失败后不能自动重放。转换后的记录可复制到 [AGCmd](../runtime/graphics/gfx_commands.h)，经 `ag_cmd_cached` 分析。仅无外部等待、可见栅栏或其他隐式副作用的边界可标记为可合批。

## Metal 缓冲区屏障

[Metal ABI 1](../runtime/graphics/gfx_metal.h) 增加 `ag_metal_buffer_barrier(frame)` 和
`AG_METAL_HAS_BUFFER_BARRIER`，原有结构体布局不变。屏障结束当前串行计算段。
下一次有效调度在同一个 [MTLCommandBuffer](https://developer.apple.com/documentation/metal/mtlcommandbuffer)
内开启新段。空屏障和连续屏障不创建新段，单帧最多 256 次调度。只有 `AG_CMD_SUBMIT`
会提交并等待。保留外部可观察的提交边界。

直接绑定的共享 MTLBuffer 必须启用 [Metal 依赖跟踪](https://developer.apple.com/documentation/metal/mtlhazardtrackingmode/tracked)。
同一缓冲区上的写后读、读后写和写后写由 Metal 排序。重复导入同一个原生缓冲区
共用使用计数。一个调度内，输出仍不可与输入重叠。禁止外部别名、未跟踪资源、
跨队列未同步访问和录制期间修改宿主映射。屏障既不解锁映射，也不通知 CPU。
检查提交和完成状态后再读取结果。无法创建后续编码器时，释放该帧，已录制的前缀
无法提交。设备故障按整帧的调度顺序报告首个失败编号，丢弃整帧输出。

## 构建与验证

~~~sh
mkdir -p "$OUT"
"$AETHC" build tools/dx/main.aeth --sysroot "$PWD" -I "$PWD/src_aether/core" --backend llvm -O2 -o "$OUT/aether-dx"
"$AETHC" build stdlib/sys_dx.aeth --sysroot "$PWD" --backend llvm -O2 --emit-obj -o "$OUT/sys_dx.o"
ar rcs "$OUT/libaether_dx.a" "$OUT/sys_dx.o"
"$OUT/aether-dx" check examples/systems/dx/mix.hlsl
"$OUT/aether-dx" metal examples/systems/dx/mix.hlsl "$OUT/mix.metal"
"$OUT/aether-dx" vulkan examples/systems/dx/mix.hlsl "$OUT/mix.comp" --specialize gain 3
glslc -fshader-stage=compute --target-env=vulkan1.0 -O "$OUT/mix.comp" -o "$OUT/mix.spv"
python3 -B tests/systems/dx.py --compiler "$AETHC" --graphics-sdk "$GRAPHICS_SDK" --hardware both --work-dir "$OUT/check"
~~~

另有 `kernel` 和 `core` 输出，分别为检查后的设备源码与宿主 Aether 映射。测试默认不要求图形包或 GPU。指定图形包会复用其 devicec 复编比较，选择 `--hardware metal|vulkan|both` 后运行 [宿主示例](../examples/systems/dx/run.c)。有 glslc 时独立编译原 HLSL 作为语法与资源布局对照，执行的是经过 Aether 设备检查的生成代码。Vulkan 需要 glslc 和 Vulkan 头，可用 `--vk-include` 指定。独立 spirv-val 可用时追加验证。

完整测试输出 `dx.json` 和 `samples.csv`。各变体预热一次，轮转测 31 轮。每轮 4 次调度、每次 65543 个元素。端到端计时包含命令展开、编码、提交和等待，排除准备管线、更新输入和逐元素验证。GPU 时间累加该计划中各次提交的 GPU 时长。统计 P50/P95/P99 使用最近秩，忽略不可用的 GPU 时间。Vulkan 通过已有回放器发出屏障。MoltenVK 与 Metal 可运行在同一块 Apple GPU，结果不代表 Windows 原生执行。

仅测 Metal 可用 `--hardware metal`，可选 `--systems-sdk "$SYSTEMS_SDK"` 从包内取翻译器、静态库及示例。
新版示例和图形包配套时，`hardware.metal.encoding` 为 `segmented`。同一输入配对轮换
同步提交路径，单独写入 `metal-drain.csv` 和 `hardware.metal.drain_summary`。
脚本核对提交、完成、调度次数和每个中间结果，并运行[分段回归](../tests/graphics/metal_barrier.m)。
旧示例或旧头文件走 `drain` 路径。原始历史报告缺少编码标记时按 `drain` 复算。

| 示例计划 | 逻辑提交 | Metal 分段提交 | Metal 同步对照 |
|---|---:|---:|---:|
| 保留三个列表边界 | 3 | 3 | 4 |
| 合并局部边界 | 1 | 1 | 4 |
