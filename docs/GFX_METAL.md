# 从宿主调用 Metal 图形内核

[头文件](../runtime/graphics/gfx_metal.h) 暴露版本 1 的 C ABI。调用前检查
`ag_metal_abi() == AG_METAL_ABI`。运行时采用 ARC，仅依赖系统的 Foundation 和
Metal。可选的 [IOSurface 适配器](../runtime/graphics/metal_surface.m) 还需链接 IOSurface。
在 macOS 上用本版 devicec 生成受信的 MSL，部署时只需 MSL 和链接了运行时的宿主。
首次创建管线时系统仍会编译 MSL。

## 本地验证

从源码根目录运行。需要 Xcode 命令行工具和可访问的 Metal 设备。
`AETHC` 指向现有自举编译器。也可把 `--compiler "$AETHC"` 换成
`--devicec /path/to/devicec` 复用支持 `special_u32` 的本版设备编译器。

~~~sh
out=$(mktemp -d)
python3 -B tests/graphics/metal.py --compiler "$AETHC" --work-dir "$out"
cat "$out/metal.json"
~~~

脚本生成两个 MSL 文件、`libaether_metal.a` 和原生验证程序。环境中有
`rustc` 时还会编译并执行 [Rust 示例](../examples/graphics/metal.rs)。
复制示例时保留同目录的 [FFI 模块](../examples/graphics/ag_metal.rs)。
在已有上述产物的机器上也能单独链接，省去设备编译器。

~~~sh
rustc --edition=2021 examples/graphics/metal.rs -L "native=$out" \
  -l static=aether_metal -l framework=Foundation -l framework=Metal \
  -l framework=IOSurface -l objc -o "$out/host"
"$out/host" "$out/example.metal"
~~~

[原生测试](../tests/graphics/metal.m) 在 Apple M4 上用 73 个元素覆盖了部分尾组、
同一共享缓冲的多个区段、三段串行计算、常量默认值和显式特化、共享内存、异步回收、
真实队列等待、越界错误及 8 字节 IOSurface 往返。测试故意提交一个错误的 MSL
和一个越界的调度，报告中的 `expected_compile_errors=1` 和
`expected_fault_dispatch=2` 对应这两个检查。时间字段用于验证采集路径。

## C 宿主

以下函数接收 [metal.aeth](../examples/graphics/metal.aeth) 生成的 MSL。
Objective-C 宿主通过 `(__bridge void *)` 传入已有的 `id<MTLDevice>`、
`id<MTLCommandQueue>` 和 `id<MTLBuffer>`。两个原生上下文参数均为 NULL 时
使用默认设备创建队列。只给队列时沿用该队列的设备。

~~~c
#include "gfx_metal.h"
#include <stddef.h>

int run(void *device, void *queue, void *native, const void *msl, size_t n) {
    ag_metal_context *c = NULL;
    ag_metal_pipeline *k = NULL;
    ag_metal_buffer *b = NULL;
    ag_metal_frame *f = NULL;
    uint32_t p[AG_METAL_PARAMS] = {3}, value = 23;
    int rc = ag_metal_open(device, queue, 8, 2, &c);
    if (!rc) rc = ag_metal_specialize(c, msl, n, 0, &value, 1, &k);
    if (!rc) rc = ag_metal_import(c, native, &b);
    if (!rc) rc = ag_metal_begin(c, &f);
    /* The host has initialized 73 words and reserved another 73 for output. */
    ag_metal_view src = {b, 0, 73}, out = {b, 73, 73};
    if (!rc) rc = ag_metal_dispatch(f, k, p, src, src, out, 73, 64);
    if (!rc) rc = ag_metal_submit(f, NULL, NULL);
    if (!rc) rc = ag_metal_wait(f, NULL);
    ag_metal_release(f);
    ag_metal_release(b);
    ag_metal_release(k);
    ag_metal_release(c);
    return rc;
}
~~~

实时宿主通常把设备、管线和缓冲跨帧保留。每帧单线程录制，按依赖顺序调用
`ag_metal_dispatch`，最后一次提交。每次成功录制会立即复制 32 个 u32 参数，
绑定三个以 u32 为单位的视图，并初始化单独的 32 字节 AdMeta。读取视图可以重叠，
输出不得与读取区间重叠。整个工作组都会执行，内核负责保护尾部。支持
32、64、128、256 线程，使用 `SharedU32`、`SharedF32` 或依赖 64 路 lane 语义时
设置 `AG_METAL_GROUP64`。运行时也会检查 devicec 的组屏障和静态组内存。

## 生命周期和失败处理

- 每个非空输出句柄释放一次。同步编译失败仍可返回拥有诊断信息的句柄。
  `ag_metal_pipeline_error` 和 `ag_metal_frame_error` 返回借用的字符串。
  录制失败时可直接释放整帧，取消尚未提交的命令。
- 每帧最多 256 个调度。上下文允许 1 至 64 帧，计数包含录制中的帧。
  达到上限时 `ag_metal_begin` 返回 `AG_METAL_BUSY`。宿主队列若已被其他使用者占满，
  Metal 自身仍可能等待空闲命令缓冲。
- `ag_metal_poll` 非阻塞，`AG_METAL_PENDING` 表示还未完成。回调在 Metal 完成线程
  收到借用的结果，回调返回后 `ag_metal_wait` 才结束。回调应尽快通知宿主线程，
  不要在回调内等待自身。传给回调的用户指针须保持有效。提前释放已提交的帧、
  管线或缓冲句柄无需等待 GPU，正在使用的对象会保留至完成。
- GPU 完成时检查各个 AdMeta，报告首个失败调度的序号，从 1 开始。故障后同帧
  后续命令可能已经执行，调用者应丢弃这一帧的全部结果。
- 只接收同设备、具有危险跟踪的共享 MTLBuffer，字节长度为 4 的倍数。
  重复导入同一对象共享占用计数。地址重叠的不同对象会被拒绝。宿主必须避免
  不可见的物理别名，并自行完成外部队列、进程或虚拟机间的同步和访问授权。
  `ag_metal_contents` 返回借用的共享指针。录制前结束 CPU 访问，所有引用它的帧
  完成后再访问。占用期间映射返回 NULL，显式读写返回 `AG_METAL_BUSY`。
  不要在其他线程释放仍在调用中的句柄。
- 仅加载受信构建生成的 `aether_main`。原生接口无法隔离恶意 MSL，
  也无法验证不受信任的原生指针。

## 后台编译与计量

`ag_metal_prepare` 使用默认常量。通过 `ag_metal_specialize` 传入连续的
u32 常量，索引从 0 开始，最多 32 项。两者都可传 `AG_METAL_ASYNC`，
随后通过 `ag_metal_pipeline_poll` 或 `ag_metal_pipeline_wait` 获取结果。
仅在新管线成功并且参数条件满足时切换，失败或尚未完成时继续使用旧管线。
同一上下文内的相同请求会合并。后台队列串行构建，每份 MSL 上限为 16 MiB。
LRU 容量为 1 至 256 项，所有位置均在编译时拒绝新请求。淘汰缓存不影响宿主
已经持有的管线。键覆盖源码、设备、OS 构建、SDK、ABI 布局、精度策略、
工作组约束和常量值。该缓存限当前进程和上下文。

`ag_metal_get_caps` 报告 Metal 推荐工作集、当前分配和两者之差。
这些值不能保证后续分配成功。实际执行宽度、静态组内存和线程组上限由具体管线提供。
`ag_metal_get_stats` 中的 `live_bytes` 与 `peak_bytes` 统计唯一缓冲的逻辑长度，
包含导入对象。每个活跃帧槽另按需分配并复用 8192 字节的元数据缓冲。
`read_bytes` 和 `write_bytes` 只计适配器显式复制，包括单平面 IOSurface 的
带锁局部复制。直接映射与原生导入不复制载荷。每次提交的调度另计
128 字节参数复制和 32 字节元数据写入。计数不包括驱动内部流量或宿主自行读写。
`gpu_ns`、`queue_ns` 来自驱动时间戳，无法取得时为 0，
`elapsed_ns` 从提交到进入完成处理。
