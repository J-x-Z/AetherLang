# Vulkan 图像执行与命令回放

[执行器](../runtime/graphics/gfx_vulkan.h) 使用 Vulkan 计算队列和受信的
devicec SPIR-V。[回放入口](../runtime/graphics/gfx_replay.h) 可以执行
[命令优化器](../runtime/graphics/gfx_commands.h) 生成的计算子集。
版本 1 支持单队列的 BIND、DISPATCH、BARRIER 和 SUBMIT。原生图形管线、
渲染通道、交换链与其他命令交由宿主处理。

## 从静态 SDK 运行

`PKG` 指向已解包且包含 Vulkan 的图形 SDK 根目录。Apple Silicon 上需要外部的
Vulkan 头文件及 MoltenVK。示例使用预编译的 SPIR-V，运行时无需 Aether 编译器、
Python 或 glslc。MoltenVK 仍会为当前设备创建计算管线。

~~~sh
out=$(mktemp -d)
prefix=${HOMEBREW_PREFIX:-/opt/homebrew}
clang -O2 -std=c11 -I "$PKG/include" -I "$prefix/include" \
  "$PKG/examples/graphics/vulkan_replay.c" "$PKG/lib/libaether_graphics.a" \
  "$prefix/lib/libMoltenVK.dylib" -o "$out/vulkan_replay"
"$out/vulkan_replay" "$PKG/kernels/gfx_image.spv"
~~~

追加 `--measure` 会分别记录首次调用和热态交替执行的 31 对样本。
示例对同一份 AGC1 捕获建立原始和优化计划，动态替换参数块索引，
检查每轮输入、全部中间结果及输出。

## 直接录制

1. 检查 `ag_vk_abi() == AG_VK_ABI`。用 `ag_vk_open(NULL, 3, 16, &c)` 创建
   最多 3 个并行帧、每帧 16 次调度的上下文。也可传入
   `ag_vk_host {instance, physical, device, queue, family}` 借用同一设备的计算队列。
   宿主串行化对上下文及队列的访问，确保原生对象活到最后一次使用结束。
   `ag_vk_get_host` 返回的句柄为借用。上下文仅销毁自行创建的设备和实例。
2. 用 `ag_vk_alloc(c, bytes, &b)` 创建持久映射的 HOST_VISIBLE 和 HOST_COHERENT
   存储缓冲。通过 `ag_vk_import(c, vkBuffer, bytes, mapped, &b)` 借用已有对象。
   传入 NULL 映射时仅允许 GPU 访问。非空指针必须指向缓冲起点并保持一致映射。
   宿主保证原生长度、存储用法、设备归属、队列族所有权和外部同步。
   同一上下文中重复导入相同 VkBuffer 会共用底层记录，长度或映射冲突会被拒绝。
   不同缓冲的可见映射重叠也会被拒绝。宿主必须排除不同对象或不同上下文之间
   隐藏的内存别名。这里没有隐式导入外部文件描述符或跨虚拟机内存。
3. 用 `ag_vk_prepare(c, spv, length, &k)` 创建通用管线。也可调用
   `ag_vk_specialize(c, spv, length, values, count, &k)`，依次覆盖从 0 开始的常量。
   `gfx_image` 的三个常量是操作掩码、区域宽度和精确复制倍率（0 通用、2 双倍）。运行参数与特化条件不符时
   内核记录故障。上下文复用 Vulkan 管线缓存，宿主可跨帧保留管线句柄。
4. 调用 `ag_vk_begin(c, &f)` 和 `ag_vk_bind(f, k)`。连续绑定同一个管线时
   会去重。`ag_vk_bind_force` 始终向 Vulkan 录制绑定。
   `ag_vk_dispatch(f, NULL, p, src, base, dst, pixels)` 复用现有管线，
   也可以直接在第二个参数传入新的管线。每个 `ag_vk_view` 包含
   `{buffer, offset, count}`，偏移和长度以 u32 为单位。`offset * 4` 必须满足
   `ag_vk_get_caps` 报告的 `alignment_bytes`。每个描述符的字节数不得超过
   `max_range_bytes`。允许三个视图使用同一共享缓冲，输出与读取区间必须分离。
5. 一个帧中的调度共享一个命令缓冲，每次调度按顺序绑定自己的描述符集、
   32 个 u32 参数和 32 字节 AdMeta。只要连续调度存在可见的读写、写读或写写
   冲突，就会补齐所需的计算屏障。`ag_vk_barrier` 可显式插入完整的计算屏障。
   跨提交的可见性由起始和末尾的内存屏障保证。外部队列同步由宿主负责。
6. `ag_vk_submit(f)` 异步提交，随后调用非阻塞的 `ag_vk_poll(f, &timing)` 或
   `ag_vk_wait(f, &timing)`。`AG_VK_PENDING` 表示尚未完成。成功后可通过
   `ag_vk_contents` 直接访问或用 `ag_vk_read` 与 `ag_vk_write` 局部复制，
   两个复制函数的偏移和长度均以字节为单位。已录制但未回收的缓冲禁止 CPU 访问。
   每次完成都会检查各调度独立的故障标志，`fault_dispatch` 从 1 开始。
7. 所有拥有的句柄各调用一次 `ag_vk_release`。录制的帧持有已绑定管线和缓冲的引用，
   缓存可以提前移除外部引用。释放未提交帧会取消录制，释放在途帧会等待其 fence。
   仅在 GPU 完成或取消后复用帧槽。设备丢失后应丢弃结果并重建上下文。

上下文最多容纳 64 帧，每帧最多 256 次调度。`max_dispatches` 只限制调度数。
一帧可以在首次调度前切换管线，引用表按需扩展到最多 65,536 条不同管线，
与命令流长度上限一致。同一槽内重复绑定只保留一个引用，不影响强制绑定的录制次数。
超过上限时新增管线返回 `AG_VK_BOUNDS`，扩容失败返回 `AG_VK_MEMORY`。
两种情况下原有绑定和引用均保持有效。
没有空闲帧槽时 `ag_vk_begin` 返回 `AG_VK_BUSY`。只加载符合当前 ABI 的可信
SPIR-V，入口为 `main`，set 0 的五个 storage buffer 依次为参数、输入、
背景、输出和元数据。每组 64 个线程，内核负责尾部保护。超过 65535 组时，
调度器向 Y 方向展开，当前 devicec 使用 `group.x + numGroups.x * group.y`
重建线性组号。旧版仅使用 X 坐标的内核不可直接用于这类大网格。

## 捕获、参数与失败边界

[完整示例](../examples/graphics/vulkan_replay.c) 通过 `ag_cmd_capture` 序列化
命令模板和动态参数，再用 `ag_cmd_replay` 恢复计划。捕获只包含数值 ID，
宿主通过 `ag_vk_bindings` 提供管线表、视图表、32 字参数块表和队列 ID。
索引从 0 开始。带 `AG_CMD_PARAM` 的 DISPATCH 使用参数向量选择参数块，
调用 `ag_vk_replay` 时传入 NULL、0 可复用捕获值。

回放会先展开参数、检查指令和引用范围，并将全部批次录制到不同的空闲帧槽。
所有批次必须能够同时容纳，之后才会向同一队列逐批提交，最后等待全部已接受的批次。
要允许优化器合并相邻提交，只能对没有外部可见同步点、隐藏别名或外部观察的
同队列边界设置 `AG_CMD_LOCAL`。此接口不接受跨队列信号量或呈现操作。

| 结果阶段 | 宿主处理 |
| --- | --- |
| `AG_REPLAY_RECORD` | 无提交，遇到不支持命令、越界或缺少帧槽时可交回宿主 |
| `AG_REPLAY_SUBMIT` | 已尝试提交，查看 attempts 和 submissions，禁止自动重放 |
| `AG_REPLAY_WAIT` | 已提交的工作发生故障，丢弃结果，不能假设没有副作用 |
| `AG_REPLAY_DONE` | 所有批次已完成并通过元数据检查 |

`command` 是展开计划中的零基索引，未知时为 UINT32_MAX。可用 `ag_cmd_origin`
定位原始记录。`fault_dispatch` 是出错批次内从 1 开始的调度序号。录制期校验
不能证明着色器内的动态访存一定合法，设备故障仍会单独上报。

## 源码验证与计量

从源码仓库根目录运行。需要 C 编译器、Vulkan 开发文件和 glslc。
`AETHC` 指向自举编译器，`DEVICEC` 指向本版设备编译器。
省略 `--devicec` 时脚本会在工作目录内构建它。

~~~sh
out=$(mktemp -d)
python3 -B tests/graphics/vulkan.py --compiler "$AETHC" --devicec "$DEVICEC" --work-dir "$out/vk"
python3 -B tests/graphics/replay.py --compiler "$AETHC" --devicec "$DEVICEC" --work-dir "$out/replay"
~~~

已有完整 SDK 时，第二条测试也可以直接运行
`python3 -B tests/graphics/replay.py --sdk "$PKG" --work-dir "$out/sdk"`。
`vulkan.json` 包含二维网格探针和故障定位结果。`replay.json` 和
`samples.txt` 记录原始数据。示例刻意使用 64 × 37 像素和重复绑定，在 M4
经 MoltenVK 实测，原始和优化计划都保留 3 次派发与 3 次描述符绑定。
Vulkan 管线绑定调用从 192 次减至 3 次，计算屏障从 6 次减至 3 次，
队列提交从 3 次减至 1 次。每次提交另有两个固定的可见性屏障。

`cpu_ns` 是调用线程的 CPU 时间，`elapsed_ns` 从回放入口计至完成回收，
包含参数展开、录制、提交和等待，排除输入准备、捕获、编译和结果比对。
`gpu_ns` 是各批首尾时间戳跨度之和，可能包含排队或重叠时间。
缺少时间戳的轮次不参与 GPU 分位数。首次调用使用独立帧池，两个计划共用
设备和队列，驱动缓存可能已预热。热态样本按最近秩法计算分位数。
这些计数和时间只适用于这一合成负载，不能预测完整应用的帧率。
