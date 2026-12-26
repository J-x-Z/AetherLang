# 图形 IR、帧图和临时内存

[图编译器](../stdlib/gfx_graph.aeth) 是普通 AetherLang 标准库模块。可从 AetherLang 用 `use gfx_graph::*` 导入，也可把它编成目标文件并使用 [C ABI](../runtime/graphics/gfx_graph.h)。它不需要 GPU。图中记录管线、着色阶段、命令缓冲、窗口和绑定的整数标识，具体句柄由调用方管理。

## 试运行

在源码根目录运行下面的命令。示例只编译并导出计划。上传任务写入一张 16 KiB 纹理，两个窗口分别在自己的队列上等待上传，然后并行读取。

```sh
aethc-native build examples/graphics/graph.aeth --sysroot . --backend llvm -O2 -o /tmp/graph-example
/tmp/graph-example
python3 -B tests/graphics/graph.py --compiler "$(command -v aethc-native)" --work-dir /tmp/graph-tests
```

[双窗口示例](../examples/graphics/graph.aeth) 展示 AetherLang 调用。[C 测试](../tests/graphics/graph.c) 通过 `ag_plan_execute` 实际执行缩放、逐像素计算和混合，比较融合前后的每个结果。独立随机对照按字节计算依赖、物理地址重叠和最后的外部缓冲内容。

## 从图到执行

1. `ag_graph_new(resources, passes, accesses)` 预留容量。上限分别为 1024、256 和 4096，均须非零。每个资源、视图、Pass 的 ID 从 1 开始。构建函数出错返回负数。检查每次调用，后续成功操作会清除上次的错误码。
2. 用 `ag_graph_resource` 声明 Buffer、Texture、Image 或只读 Sampler。字节数须非零，对齐须为 2 的幂。`ag_graph_layout` 记录格式、布局、行跨度、精度、色彩空间和 Alpha 模式。`ag_graph_location` 记录设备、地址空间和所有者。调用方负责验证这些后端标识，并保证不同根资源的可写存储互不重叠。共享同一存储的范围必须声明为同一根的视图。
3. `ag_graph_view` 在根上定义半开字节区间和子资源编号。编译器按区间判断重叠。子资源编号仅供后端定位。非连续纹理范围可分解为多段或声明覆盖整个根的保守范围。视图起点仍需满足具体后端的绑定要求。
4. 用 `ag_graph_pass` 添加渲染、计算、复制或 CPU 任务。`ag_graph_pipeline` 记录管线、阶段掩码、命令缓冲、Surface 和 Swapchain。`ag_graph_bind` 将资源访问关联到描述符，`ag_graph_use` 只声明访问。访问在同一 Pass 内合并，读取旧值发生在写入前。`AG_WRITE` 承诺完全覆盖指定范围，保留旧内容时应加 `AG_PARTIAL` 或指定更小的写视图。
5. `ag_graph_edge` 增加显式前驱。`ag_graph_sync` 可为同一对 Pass 指定一种 Barrier、Fence、Semaphore 或 Timeline 及其值，后设置覆盖先设置。`ag_graph_compile(g,options,budget)` 失败返回空指针，立即读取 `ag_graph_error(g)`。预算以字节计，0 表示不限。
6. 计划中的位置从 0 开始，`ag_plan_pass(plan,i)` 返回原始 ID，`ag_plan_group(plan,i)` 返回从 1 开始的执行组。按位置查询 `ag_plan_command` 和 `ag_plan_binding`，按资源 ID 查询 `ag_plan_info`。C 的 `ag_plan_execute` 同步按组调用回调，首个错误立即停止。异步编码器须自行实现等待、信号和实际提交。
7. 每次成功编译持有一个计划引用，使用完毕调用 `ag_plan_drop`。图用 `ag_graph_drop` 释放。主机须串行管理构建和引用计数，可以在图释放后继续读取持有的计划。回调收到的是借用引用。

`ag_graph_dump` 和 `ag_plan_dump` 可用空指针和容量 0 查询长度，再分配长度加 1 的空间。返回值始终为完整文本长度，不含结尾零。非空且容量大于 0 时截断也会补零。对照原始 ID 可查看删去的 Pass、融合组、每条依赖的原因位、等待、区间和偏移。

## 依赖与调度

资源版本按 Pass 声明顺序建立。编译器沿各视图边界切分根范围，保留外部可见范围的最后一次写入和所有 `AG_P_SIDE_EFFECT`。从这些根向前追溯 RAW 和显式依赖，删除无用写入，再重建 RAW、WAR、WAW。副作用 Pass 按声明顺序与其他存活 Pass 隔开。使用未初始化字节、依赖已关闭的显式前驱或存活图成环都会报错。`ag_graph_enable` 可以局部启停 Pass，下一次编译重新分析结构。

`ag_plan_dependency`、`ag_plan_wait`、`ag_plan_signal` 的两个参数均为原始 Pass ID。每对有直接边的不同组至少需要队列内顺序，跨队列自动提升为信号量等待，显式 Fence 或 Timeline 保留。自动值为生产者位置加 1，仅用于本计划中的边标识。显式值按原样传递。编码器负责为每条跨队列边提供可用的实际同步对象并处理多帧代次。没有直接边时返回 0。`ag_plan_wave` 是最早可执行层次，相同层次的独立组可以并发。

| 策略 | 行为 |
| --- | --- |
| `AG_THROUGHPUT`（默认） | 优先较浅的就绪任务，保留跨队列并发 |
| `AG_LATENCY` | 优先剩余依赖路径较长的就绪任务 |
| `AG_MEMORY` | 优先继续已开始的依赖链，插入串行边以增加可证明的复用机会 |
| `AG_POWER` | 优先当前队列，插入串行边限制同时活跃的队列 |

每次选一个策略，可另加 `AG_NO_ALIAS` 和 `AG_FUSE`。策略采用启发式排序，实际延迟、功耗和吞吐量须在设备上测量。

## 内存和多帧

`AG_R_IMPORT`、`AG_R_EXPORT`、`AG_R_HISTORY` 由调用方提供存储。导入与历史资源视为已初始化。单独导出要求写满整个范围。历史资源的 `ag_plan_history` 读位表示需要先前帧内容，写位表示当前帧更新。调用方须在下一帧读取前等待生产者，覆盖前等待仍使用旧版本的读写者，或提供轮换存储。`ag_graph_frame` 保存帧号，不能替代 GPU 完成信号。

`ag_plan_first` 和 `ag_plan_last` 给出包含两端的使用位置，未使用时为 `AG_UNUSED`。临时资源以 `ag_plan_alignment` 对齐的单一逻辑区间为基准，`ag_plan_offset` 给出字节偏移。外部、未使用和组内消除项返回 `AG_NO_OFFSET`。独占临时资源用 `AG_R_DEDICATED`。规划器只在布局兼容、容量和对齐足够、旧资源所有使用都先于新资源、两者跨组时复用。存在无序访问的根独占区间。纹理还要求相同容量。具体后端必须支持这些布局与复用规则，否则使用 `AG_NO_ALIAS`。

`ag_plan_bytes` 是单帧临时区间的保守高水位，含槽间对齐。`ag_plan_unaliased` 给出同一顺序下保留组内临时项且关闭复用的大小。两个数值都会检查加法和对齐溢出。预算不含外部存储、驱动开销、分配器尾部取整或其他在途帧。静态最后一次使用只证明同一计划内的顺序。实际回收须等待相关队列完成。

`ag_graph_bound` 为动态资源设置字节上界，`ag_graph_resize` 只能在界内更新，现有视图和行跨度仍须能放下。根访问按上界分析，保证扩展不会暴露未初始化尾部。仅改变已声明动态尺寸、帧号或 `ag_graph_tag` 时，新快照共享结构和地址，旧计划保持原值。同一选项和参数再次编译直接复用缓存，再次检查预算。`ag_graph_hits` 统计结构复用。缓存保留最近一套选项，布局、访问和控制流变化会重新分析。

## 融合的约定

只在编码器能实现整组语义时传 `AG_FUSE`。相邻且管线、阶段、命令缓冲、Surface、Swapchain、队列和种类均一致的渲染或计算 Pass 可以成组。首段可标记 `AG_P_GEOMETRY`，下游必须承诺 `AG_P_ELEMENTWISE`，只能按相同坐标读取主输入，可再读取一张独立且只读的底图。按此顺序声明读取。需要邻域、变换或独立同步的下游必须断组。单写目标须完整覆盖，组内中间值不得逃逸、复用为其他输入或存在额外读者。视图、动态尺寸、跨帧访问、部分写和副作用保守回退。

融合会取消中间分配，编码器须在一次组回调中保持所有中间结果的精度与舍入。通用帧图只决定合法的执行组。是否生成单个实际内核和减少驱动提交由后端决定。
