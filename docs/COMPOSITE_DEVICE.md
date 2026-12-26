# 常驻 GPU 的逐元素执行

`stdlib/comp_device.aeth` 复用 `device.aeth` 的队列、预算、事件和 ADK1 校验。
C 与 ctypes 调用 [ac_device.h](../runtime/composite/ac_device.h) 的 ABI 1。
一条会话绑定一块设备，最多 16 个活动缓冲区、1 个主 kernel 和 4 个附加 kernel。
Metal 用 1，Vulkan 用 2。主机数组元素类型为 F32（1）或 U32（2）。

## 构建及复验

在仓库根目录运行。下面的 `SDK` 所在目录应包含 `aethc-native`、`aether-device`、`devicec` 和
`runtime/device/`。示例用 macOS 的 Metal provider。Vulkan 改用 `--target vulkan`、
`vulkan.so` 与后端编号 2，打包 SPIR-V 还需 `glslc`。macOS 的 Vulkan 包需保留
provider 到 `../../lib/libMoltenVK.dylib` 的相对路径。

~~~sh
OUT=$(mktemp -d)
"$SDK/aethc-native" build stdlib/comp_device.aeth --sysroot "$PWD" \
    --backend llvm -O2 --emit-obj -o "$OUT/device.o"
cc -O2 -fPIC -std=c11 -c runtime/compute/loader.c -o "$OUT/loader.o"
ar rcs "$OUT/libacd.a" "$OUT/device.o" "$OUT/loader.o"
cc -dynamiclib "$OUT/device.o" "$OUT/loader.o" -o "$OUT/libacd.dylib"
for op in add mul; do
    "$SDK/aether-device" "tests/composite/device_$op.aeth" --devicec "$SDK/devicec" \
        --target metal -o "$OUT/$op.adk"
done
cc -O2 -std=c11 -Iruntime/composite tests/composite/device.c "$OUT/libacd.a" -o "$OUT/client"
"$OUT/client" 1 "$SDK/runtime/device/metal.dylib" "$OUT/add.adk" "$OUT/mul.adk"
python3 -B tests/composite/device.py --compiler "$SDK/aethc-native" --hardware both \
    --work-dir "$OUT/check"
~~~

主库只链接通用加载器，GPU SDK 由指定的 provider 引入。Linux 共享库使用
`-shared` 和 `-ldl`，链接静态库的应用也需 `-ldl`。测试脚本可用
`--hardware metal|vulkan|both` 和 `--backend llvm|c|both`；
预编译库使用 `--library FILE --include HEADERS --bin-dir "$SDK"`，也可分别指定
`--pack`、`--devicec`、`--metal-provider`、`--vulkan-provider`。
`results.json` 保留 ADK 摘要、数据量、执行计数和测试结果。

## 数据和生命周期

1. `acd_open` 要求非零字节预算、显式 provider 路径和可信的主 ADK1。
   成功取得会话与 kernel 0，失败返回 NULL，若传入错误指针则写入负码。
   `acd_load` 返回附加 kernel 索引，`acd_unload` 可释放附加 kernel。
   拷入宿主映像仅供加载，调用返回后可释放传入字节。
2. `acd_alloc` 返回不透明非负句柄，负值均为错误。一个数组含 1 到 4,194,240 个元素，
   以 64 线程一组向上取整。上传、回读按从零开始的元素数计；上传短前缀
   保留已经初始化的尾部。禁止读未初始化的区域。释放后的句柄失效，
   同一库实例中缓冲区编号单调分配并在耗尽时拒绝分配。kernel 索引仅在所属会话内有效。
3. `acd_submit(s, kernel, x, y, out, n)` 绑定三个不同句柄。三者类型与长度必须匹配，
   且长度等于 n。只读绑定也不能重叠。每次成功提交必须调用一次 `acd_wait`。
   完成后可直接把 out 绑定为后续输入，不用上传或回读中间数组。
   这条路径每个节点有一次宿主等待，同一会话最多一个在途命令。
4. 在途期间更改资源或再次提交会返回 `ACD_BUSY`。一次操作发生并发争用也可返回该错误。
   调用方负责串行化多步事务，在所有调用线程退出后调用 `acd_close`。
   关闭会等待未消费事件并释放所有资源。关心计算结果或错误时须先显式等待。
   发生设备执行或索引故障后，会话保留首个错误并拒绝继续计算。先关闭再新建会话。
5. `acd_stats` 的内存包含 provider 计费的缓冲区、元数据和暂存区，排除驱动、流水线和宿主控制结构。
   上传和下载统计显式传输的逻辑字节量，不能推算物理总线流量。Vulkan 暂存回读另记
   `transfer_submits` 与 `transfer_bytes`，其等待也计入 `waits`。执行次数只计成功提交的计算。

## 内核契约与实测边界

只接受三个同类型绑定 `ReadU32, ReadU32, WriteU32` 或 `ReadF32, ReadF32, WriteF32`，
不接受共享数组。生成器必须对 `global_id()` 做 `i < len(out)` 判断，
并为每个有效元素完整写入一次。运行时检查布局、摘要、目标设备及设备报告的边界错误。
摘要无法证明着色器可信或所有路径均完整写入。仅加载受信任的 provider 和编译输出。
内核不符合契约或设备不可用时，调用方决定是否回退。

在 macOS arm64 的 M4 上，LLVM 和 C 宿主分别通过 Metal、Vulkan/MoltenVK。
每组对 1、63、64、65、129、4097、65537 个 U32 执行 `(x+y)*y+x`，
按模 2³² 逐元素对照 C，复用中间缓冲区。每组共 21 次计算，
上传 559648 字节，下载 279824 字节，中间回读为零，校验和 150541172239609。
每组另测 193 个可精确表示的 F32 值、句柄失效、容量和预算拒绝、
提交中关闭与设备侧受检越界。该数据反映同一台机器的两条 API 路径。
未评估独立显卡、跨设备传输或异步流水吞吐。
