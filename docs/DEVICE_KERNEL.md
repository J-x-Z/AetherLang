# 设备程序和内核代理

## 分工

~~~text
Core AST → devicec → 受限类型及控制流检查 → C11 工作组 / MSL / GLSL → SPIR-V
                                      └→ CUDA C++ → Clang NVPTX → PTX
Core AST → qisac   → QISA v1 ───────────────────────────────┐
                                                         ↓
宿主或固件 → 授权、页池、事件、设备重建    调度器 ↔ 常驻的模拟态与程序计数器
   ↓                 ↑                       ↓ ↑
驱动和设备       CPU 代理  ←───── ABUS v1 请求和带票据的完成记录
~~~

受信底座先启动。页表、异常、中断、设备授权、DMA 隔离与驱动重置须独立于 GPU。CPU 代理验证所有需要特权的操作。GPU 只能请求已预授的服务，负责已编译任务的次序、派生、汇合和模拟。无设备时可单独运行代理、模拟调度并收集串口诊断。没有实现独立操作系统的硬件接管。

## 编写和调用

设备入口为一个 Core 的 `fn kernel`，见 [设备样例](../examples/device) 和 [调度程序](../runtime/device/scheduler.aeth)。可执行例子见 [宿主](../tests/regressions/devbus/schedule.aeth)。先用现有 Aether 编译器构建工具，再编译设备程序。工具也可由自举编译器构建。

~~~sh
sh scripts/build_device.sh "$OUT/bin"
export PATH="$OUT/bin:$PATH"
aether-device runtime/device/scheduler.aeth --target metal \
    --devicec "$OUT/bin/devicec" -o "$OUT/s.adk" --emit-source "$OUT/s.metal"
~~~

- 以 ReadF32、ReadU32、WriteF32、WriteU32 或 AtomicU32 声明设备参数。写缓冲允许本程序读回，禁止同次绑定重复句柄。每个单元对齐 4 字节。SharedU32 和 SharedF32 是局部工作组存储，普通变量为线程私有。线程间通信需统一到达的 barrier。原子操作仅保证对应 u32 单元的原子性。编译器检查地址空间、屏障、类型和静态界限，程序作者仍须保证互斥写和初始化。越界记录设备错误并使该会话失效。
- ADK1 工件包含 48 字节头、有效负载及 SHA-256，摘要只检查破损。仅加载来自可信构建的程序。CPU 参考目标生成 C 动态库。device_open 绑定主程序，device_load_kernel 允许添加同设备管线。DeviceKey 和 DeviceKernel 绑定调用方唯一的 context、epoch、slot 与 generation。不得重复发放 context。宿主上传或读回以元素计，溢出按剩余长度检查。一个上下文同一时刻仅运行一个命令，单次操作遇到并发占用会返回 COMPUTE_BUSY，轮询保守返回 COMPUTE_PENDING。调用者负责串行化多步骤事务，在所有使用者退出后关闭会话。device_failure 可读取首个致命错误码和驱动状态。
- `jxz device` 和 `aether-device` 共用[原生打包器](../tools/device/pack.aeth)。CPU 工作组用 C 编译器生成共享库，Vulkan 用 glslc 生成 SPIR-V，Metal 保留 MSL。CUDA 用启用了 NVPTX 的 Clang 生成 sm_75 PTX。每个目标均用 ADK1 封装。编译器、打包器、源文件、生成代码、目标设备、宿主和工具版本参与缓存键。缓存命中前复核内容摘要。`scripts/device.py` 保留旧脚本的兼容入口。
- device_submit 或 device_submit_kernel 一次加入 1 至 256 轮。device_poll 不转移所有权，device_wait 成功后方可重新访问。越界或终止错误会隔离会话。收割完在途事件后，持有者仍可用 device_free 和 device_unload_kernel 释放有效句柄。重复释放、过期或跨会话句柄会被拒绝。隔离期间不能分配、读写、提交或 reset。先关闭子服务，再关闭主会话。恢复执行需要重新打开设备。
- Metal 使用共享内存和命令完成。Vulkan 要求可映射且主机一致的内存，以屏障和围栏同步。离散显卡的本地映射缺少主机缓存时，可通过 ABI 尾部的 `stage_read` 复制到有缓存的暂存区。`device_read` 和 `sv_read` 维持最大 1 MiB 窗口。显式调用 `device_read_window` 或 `sv_read_window` 时，最后一个参数只接受 `DEVICE_STAGE_WINDOW`（1 MiB）或 `DEVICE_STAGE_LARGE`（4 MiB）。全态读取示例见 [sv_cases.aeth](../tests/regressions/math/sv_cases.aeth)。需重新编译调用方。
- 同时最多一个暂存窗口，按实际分配计费，等待和复制结束即释放。4 MiB 请求不会抬高计划预算。超出余量时先按 1 MiB 分段，余下数据能容纳时可一次读完。独立尾段小于 16 KiB、旧提供方缺少该接口或无法暂存时读取一致映射。已提交的复制失败会返回错误。试用前对比[预算和计时](CONSOLIDATION041.md#windows-x64-实测)。
- 用 `AETHER_VK_VENDOR`（十六进制 PCI 厂商号）限定适配器。核显可另设 `AETHER_VK_HEAP=shared`，只允许非设备本地堆上普通的主机可见、一致且缓存的内存。独显、缺少合适堆或未知模式会拒绝打开。清除该变量恢复默认选择。提供程序跳过未启用的 [AMD 一致内存类型](https://docs.vulkan.org/spec/latest/chapters/memory.html#VUID-vkAllocateMemory-deviceCoherentMemory-02790)，并按同一堆报告和分配。驱动提供的[可用预算](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceMemoryBudgetPropertiesEXT.html)会随其他负载变化，不能当作已预留的空间。
- queue.submitted 和 syncs 包含暂存复制。transfer_submits 和 transfer_bytes 单列其中的复制，passes 仅统计计算派发。downloaded 为交给主机的逻辑字节，不能与 transfer_bytes 相加估算总线流量。设备级别的驱动内部流量不可见。
- 使用 dvs_open 借用专用 BusHost，可选绑定同所有者的单轨迹 vQPU。dvs_post 提交 1 至 3 项 DeviceRoot，4 个小端 u32 依次为种子、标志、优先级和文件偏移。标志低位请求读取四字节，第二位向等待通道 31 发信。每批最多各一项。批次号单调递增。dvs_run 推进固定轮数，dvs_step 只转发邮箱，dvs_drain 取出至多 2 条完成，下次派发确认。DeviceDone 依次记录批次号、根下标、状态、值、摘要、路径、子项数、文件值。
- 每组独占 8 项和 64 条循环轨迹。每轮至多 8 次选择，优先级叠加就绪年龄，等分循环。64 个工作项归约，组内线程零独占队列。等待 I/O 或子项时让出执行权，完成环满时保留待发布项。多个组互不等待。宿主可停止空闲提交，收到事件后以相同程序唤醒。当前 Metal 和 Vulkan 均为有界分批提交，没有永久驻留线程或设备动态创建原生命令图。
- 文件与模拟态联动的样例固定执行 QISA、设备内边缘分布、三轮调度、一次 ABUS 交接、三轮调度、QISA 续跑。分布由等待序号与世代校验，只有模拟器支持这种无损观测。每次完成另检查 4 字节越界标志。五次提交期间没有状态或任务决策下载。dvs_checkpoint 限已排空且未绑定量子态的可信本地实例，恢复须为同一宿主端口新世代且无后续读写。设备内的量子快照在设备销毁时一并丢失。

## 可选 CUDA 工作组

在配备 NVIDIA 工具链的 Linux x86-64 主机，给 `scripts/package.py` 加上 `--bundle-cuda` 可将驱动适配器和 PTX 一并装入本地包，供 `jxz qisa schedule`、`sample` 和 `observe` 调用。通用 Linux 下载包内置 CPU 和 Vulkan。Linux x86-64 开发树可以直接编译并加载 PTX，不依赖 Python、nvcc 或 CUDA-Q。需要支持 NVPTX 的 Clang、与驱动兼容的 CUDA 头文件和 libcuda。指定的设备需要至少 7.5 计算能力以及并发托管内存访问能力。使用 `CUDA_VISIBLE_DEVICES` 选择第一块可见卡。提供方采用[驱动内存接口](https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__MEM.html)、主上下文、独立流和[内核提交](https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__EXEC.html)。故障时隔离受影响的会话，不重放已提交的命令。

~~~sh
bin="$WORK/math-sdk/bin"
export AETHER_CUDA_CLANG=/usr/bin/clang CUDA_INCLUDE=/opt/cuda/include
sh scripts/build_device_provider.sh cuda "$bin" "$WORK/build-cuda"
"$bin/jxz" qisa schedule bench cuda "$WORK/folded.aqi" fp32 --repeat 21
~~~

使用[数学指南](MATH_UPGRADE.md)先构建本地开发 SDK 和输入文件。CUDA 只提供 ADK1 工作组，不提供 GEMM，也不实现 CUDA-Q 或 cuStabilizer。0.4.1 在 CachyOS 的 RTX 3060 Laptop 上运行了 statevector、vqpu、sample、parity、branch、born 和 pauli。单独的 PTX 编译和 sm_86 汇编测试不计作设备执行。参见[采样模式与调用方式](VQPU.md#采样设备与结果编号)。驱动故障注入使用模拟驱动。

## ABUS v1

固定 64 字节小端，逐项 u32。无指针、文件描述符和路径。

| 字节 | 内容 |
| --- | --- |
| 0–15 | 四字节 ABUS、版本 1、字节数 64、操作 1 至 8 |
| 16–31 | owner、epoch、请求 ID、资源槽 |
| 32–47 | 资源代际、资源偏移、长度、页槽 |
| 48–63 | 页代际、页内偏移、状态、返回值 |

消息在提交前检查权限、版本、正向范围和零状态。版本或操作不支持返回 2，拒绝授权 3，过期 4，范围 5，忙 6，空 7，重复 8，取消 9，超时 10，丢失 11，I/O 12，关闭 13，已领取 14，满 15。端口保留完成信用，提交至取走结果期间独占数据页。每个端口串行处理，多个生产者使用不同分片。领取前可取消，领取后禁止以相同票据重放。CPU 在相同有效请求重读时只重发最后一次响应，设备比对前 14 个字段。请求号耗尽须重建。超时只处理未领取请求，无法强制终止已经进行的 POSIX 调用。服务重启先停止驱动或确认在途操作已结束，重建能力与页，递增 epoch。

宿主授予预打开文件的前缀和明确权限。POSIX 代理提供时钟、读文件、日志、交付、重启通知、唤醒与虚拟块读写。GPU 调度样例只授予读取。写入拒绝追加模式，见 [Linux pwrite 语义](https://man7.org/linux/man-pages/man2/pread.2.html)。QEMU Linux 中的普通用户临时文件验证了权限与服务生命周期。真实 DMA 仍需要固定页、缓存维护、IOMMU 映射、设备屏障、中断及撤销后的排空。

## Linux 驱动的替换边界

| 环境 | 设备所有者 | 独立的启动和故障恢复 |
| --- | --- | --- |
| 当前宿主模式 | 现有内核驱动独占硬件，CPU 用户进程管理上下文 | CPU 可在设备服务未启动时提交、诊断或重建。M4 实测 Metal、MoltenVK，CachyOS 实测 NVIDIA、AMD Vulkan 及文件服务，Linux 来宾另测虚拟块 |
| x86_64 驱动域 | 可先用 [KVM](https://docs.kernel.org/virt/kvm/api.html) 让现有 Linux 侧持有 GPU，共享队列从虚拟块开始 | 需要运行独立 Linux 驱动域时才考虑 VMX root 或 SVM。俗称的 Ring −1 不增加 CPL。移交前需隔离 IOMMU、DMA 及中断，停止队列并复位。宿主失败由独立特权层接管。此次 QEMU 没有实现自有 VMM |
| 高通 ARM64 | Android EL0 代理和厂商驱动。Fold6 在 shell UID 下实跑 Adreno 750 Vulkan、反馈与授权文件请求 | 自有 EL1 未验证。UID 0 不授予 EL1，EL1 本身无法托管独立的 EL1 客体。须逐机核对 EL2、[pKVM](https://source.android.com/docs/core/virtualization/architecture)、[Gunyah](https://github.com/quic/gunyah-hypervisor) 与授权接口，无接口则保留宿主模式 |

[HongMeng 论文 §5.2](https://www.usenix.org/system/files/osdi24-chen-haibo.pdf) 的 Linux Driver Container 在用户态部署复用 Linux KAPI 的驱动代码，通过虚拟架构接入内存、线程、同步、工作队列及模拟中断。普通进程容器共享原内核，驱动虚拟机则承担完整客体、授权和隔离成本。移植到 LDC 得先按驱动依赖补齐 KAPI，设计设备前端和驱动后端。twin driver 可将只读状态和高频中断路径留在特权侧，更新及错误交回 LDC，需额外处理一致性与故障切换。复杂 GPU 还依赖固件装载、页表与地址空间、上下文调度、栅栏、故障回报、电源和复位接口。当前未复用 Linux 内核驱动源代码。

测试用 Linux 镜像由调用者提供，Linux 内核独立适用 GPL-2.0-only 及其系统调用例外。QEMU、固件、Aether 源码和厂商驱动也单独取得。仓库只保留自己的协议、测试程序和临时集成脚本。若以后移入驱动代码，须按文件 SPDX、导出符号和再分发条件单独核对。

## 复验

~~~sh
python3 -B tests/device_programs.py --compiler "$SEED" --work-dir "$OUT/programs"
python3 -B tests/device_service.py --compiler "$SEED" --work-dir "$OUT/service-cpu"
for target in metal vulkan; do
    python3 -B tests/device_service.py --compiler "$SEED" --device "$target" --work-dir "$OUT/service-$target"
done
python3 -B tests/kernel_agent.py --seed "$SEED" --selfhost "$NATIVE" --qemu --work-dir "$OUT/kernel"
python3 -B tests/devbus_driver.py --compiler "$SEED" --selfhost "$NATIVE" --work-dir "$OUT/block" --linux "$BZIMAGE"
python3 -B tests/aether_boot.py --seed "$SEED" --aether "$AETHER" --firmware "$EDK2" --work-dir "$OUT/uefi"
~~~

裸机 ABUS 由模拟队列供给。x86_64 UEFI 另在 Aether 源码 0a659fe 的临时副本链接 Win64 COFF 代理，通过 AGT1 版本、大小与四页内存交接。错误版本被拒绝，正确版本返回后继续 Arch 初始化。AArch64 只测 QEMU virt 裸机。以上都没有以固件驱动 GPU。

## 0.4 图形映射与特化

普通整数除法仍要求非零字面量。`udiv0(x,y)` 接受两个 u32，返回截断整数商，除数为零时返回零。两个参数分别只求值一次。`special_u32(slot,default)` 的两个参数必须是 u32 字面量，编号 0 到 31。同一槽的默认值须相同。该值在整个工作组内一致，可以用作分支条件。Metal 用函数常量，Vulkan 用 SPIR-V SpecId，普通 ADK、CPU 和 CUDA 源码走声明的默认值。自定义宿主要显式给 Metal 传入常量集，采用默认值时也要给空集合。Vulkan 图形适配器允许把过长的一维网格分成多行，组号按 `x + numGroupsX * y` 展平，z 必须为 1，总 lane 数须在 u32 内。

~~~sh
devicec core runtime/device/gfx_image.aeth "$OUT/map.aeth"
aethc-native build "$OUT/map.aeth" --emit-obj --backend llvm -O2 -o "$OUT/map.o"
~~~

`core` 复用同一个类型检查和表达式树，输出可以用 C、LLVM 继续编译的普通 Core。适用于相互独立的 u32 映射。每个 lane 只能访问自己的输出或共享只读输入，宿主负责保证没有数据竞争。不接受原子操作、浮点值、工作组同步或共享存储。`cpu` 仍能作为完整 64 lane 工作组语义的对照。入口 `int32_t aether_map_v1(uint32_t **buffers, uint32_t *lengths, uint32_t count, uint32_t start, uint32_t lanes)` 使用元素数和半开全局索引区间，整个区间的结束位置可由 u32 表示。数组和各缓冲须为有效、对齐的指针，写入区不得和其他缓冲重叠。成功返回 0，参数错误返回 1，越界返回 5，失败后丢弃本轮输出。

可用 `python3 -B tests/graphics/core.py --compiler "$AETHC" --work-dir "$OUT/host-map"` 验证两个后端。

### Metal 渲染附件

`devicec metal-render runtime/device/gfx_image.aeth "$OUT/gfx_present.metal"` 通过同一棵已检查的表达式树生成全屏三角形 `ag_vertex` 和片元入口 `ag_fragment`。目标编号 6。输入按顺序为三个 `ReadU32` 和一个 `WriteU32`，槽 0 是至少 32 个字的 [图像步骤](../runtime/graphics/gfx_image.h)，槽 1、2 为源与底图。槽 3 只表示颜色附件。槽 4 仍是 32 字节 AdMeta，包含故障字和七个以元素计的长度。由宿主校验布局、有效像素范围与步幅，传入匹配的 `AGImageDesc`。输出是线性 RGBA8 或 BGRA8 Unorm，通道顺序由附件控制。

片元全局索引从损伤区左上角按行计数，`lane()` 和 `group_id()` 基于 64 个逻辑像素，与设备 SIMD 宽度无关。拒绝读取附件、共享存储和组内同步。每个覆盖到的像素必须恰好写入一次自己的 `y * stride + x`。缺写、多写或错位写入置故障位，完成后应丢弃该帧。宿主调用顺序和借用约束见 [Metal 渲染示例](GFX_PRESENT.md)。

## 单点片元映射

`devicec metal-pixel runtime/device/gfx_pixel.aeth pixel.metal` 输出目标 7 的独立函数。
编译器检查一个只读和一个只写缓冲、仅以 `global_id()` 索引、唯一且无条件的
末尾写入，拒绝具备其他设备副作用的内核。与 `metal-render` 输出一同编译。
宿主证明每个片元映射到源矩形内，使用函数常量 32、33 给出源行距和复制位移，
用户特化槽从 64 开始。适用条件和失败路径见[渲染通道](GFX_PRESENT.md)。
