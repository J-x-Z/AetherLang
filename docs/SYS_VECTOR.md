# 批量转换 CPU 缓冲区

[sys_vector](../stdlib/sys_vector.aeth) 在一次调用中检查一批固定宽度记录，处理完整的向量块和剩余记录。运行时无需分配内存。目标平台为小端 64 位 ARM64 和 x86-64。所有记录按紧凑字节排列，无需匹配宿主结构体的填充。

## 接入

C、C++ 通过 [asys_vector.h](../runtime/systems/asys_vector.h) 使用四个 C ABI 函数。静态库包含 Aether 模块及原生辅助对象。设置 `SDK` 指向 Systems SDK 根目录后，可直接运行[队列示例](../examples/systems/vector.c)。

~~~sh
src="$SDK/examples"
[ -f "$src/vector.c" ] || src="$SDK/examples/systems"
work="$(mktemp -d)"
cc -O2 -std=c11 -I "$SDK/include" "$src/vector.c" \
   "$SDK/lib/libaether_vector.a" -o "$work/vector"
"$work/vector"
~~~

[Aether 示例](../examples/systems/vector.aeth) 原地转换 7 个网络字。以下命令在源码根目录运行，`AETHC` 指向配套的自举编译器。若已有 SDK，可直接沿用其中的归档。源码构建的两个对象需放在不同的归档成员中，方便 Aether 客户端只取原生辅助对象。

~~~sh
work="$(mktemp -d)"
"$AETHC" build stdlib/sys_vector.aeth --sysroot "$PWD" --backend llvm -O2 \
    --emit-obj -o "$work/sys_vector.o"
clang -std=c11 -O3 -fPIC -c runtime/systems/vector_native.c -o "$work/vector_native.o"
ZERO_AR_DATE=1 ar rcs "$work/libaether_vector.a" "$work/sys_vector.o" "$work/vector_native.o"
"$AETHC" build examples/systems/vector.aeth --sysroot "$PWD" --backend llvm -O2 \
    --link-object "$work/libaether_vector.a" -o "$work/network"
"$work/network"
~~~

## 记录格式

| 作业 | 输入 → 输出字节数 | 操作 | 优化路径 |
| --- | --- | --- | --- |
| ASV_BE32 | 4 → 4 | 网络序 u32 转为小端 u32 | NEON / SSE2 |
| ASV_DESCRIPTOR | 16 → 8 | 取偏移 8 的长度、标志和下一索引，舍弃地址 | NEON / SSE2 |
| ASV_XY16 | 4 → 8 | 小端有符号 i16 坐标 x、y 各自加偏移，展开为两个小端 i32 | NEON / SSE2 |
| ASV_METADATA | 32 → 16 | 提取文件记录后 16 字节，可存大小与修改时间 | Aether i32x4 |
| ASV_AFFINE32 | 4 → 4 | 小端 u32 标签乘 arg0 再加 arg1，按 2³² 取模 | Aether i32x4 |
| ASV_RGBA8 | 4 → 4 | 交换 R 与 B 两个字节，保留 G 与 A | NEON / SSE2 |
| ASV_HEADER | 32 → 16 | 提取图形命令前 16 字节 | Aether i32x4 |

`ASV_XY16` 的 arg0、arg1 分别为 x、y 的偏移，需把有符号 16 位值符号扩展到 32 位。其余作业除 `ASV_AFFINE32` 外将两参数清零。队列、元数据和命令操作只复制字节。调用方仍需校验字段、索引及资源句柄。环形队列跨尾部时在同一次借用内分两段调用，图像有行填充时按行传入有效像素。

## 调用与权限

1. 确认 `asys_vector_abi()==1`。调用 `asys_vector_shape(kind,count,&shape)` 获取两侧所需字节数。乘法溢出返回 `AS_RANGE`。
2. 持有稳定的源读权限和目标独占写权限，等待生产者、设备栅栏以及必要的缓存同步完成。仅普通 CPU 内存可设 `ASV_CPU_READY`。不要传 MMIO、设备地址或仍在写入的队列。使用 `asys_acquire` 得到的 `AS_HOST` 视图时，以 `view.host` 作为 data，复制 bytes、object、generation、offset，access 取 `view.rights | ASV_CPU_READY`。调用结束后执行必要的刷新及 `asys_release`。
3. data 指向视图起点，offset 是相对底层对象的字节偏移，不能再叠加到 data。alignment 须为实际满足的 2 的幂，1 允许任意字节对齐。对象 ID 与代际均非零。同一对象的不同映射须使用相同 ID 和代际。作业中的两项预期代际应来自提交时的快照。调用方负责映射寿命和这些声明的准确性。
4. `asys_vector_run(&src,&dst,&job,&report)` 同步返回。两缓冲区的有效范围及同一对象内的区间都必须互不重叠。仅在输入输出等宽、同一对象同一代际、指针和偏移完全相同且指定 `ASV_IN_PLACE` 时允许原地处理。控制结构与缓冲区分开存放。reserved 为零。零条记录也检查描述和权限，此时允许 bytes 为零的空指针。
5. 失败时目标和报告保持原样。权限、同步、代际、对齐错误分别为 `AS_PERMISSION`、`AS_SYNC`、`AS_STALE`、`AS_ALIGN`。不允许的别名返回 `ASV_ALIAS`。不支持的显式路径返回 `ASV_UNAVAILABLE`。

`asys_vector_paths(kind)` 返回可用路径的位集合。作业 path 只选一项。默认 `ASV_AUTO` 按作业和编译目标选取优化路径。编译辅助对象时使用 `-DASV_PORTABLE=1` 可关闭 NEON/SSE2 辅助，保留标准库的 Aether 向量。未提供原生辅助的操作回退到 `ASV_GENERIC`。通用循环也可能被编译器自动向量化。少于 4 条的批次全部走通用循环，report.path 记录实际选择。bulk_records 是按 4 条分组的优化部分，tail_records 是通用部分。source_bytes 和 target_bytes 分别表示覆盖的输入和输出范围。

## 验证与测量

从源码运行下列测试，工作目录需为空。单独使用 SDK 时可执行第二条，无需 Aether 编译器。

~~~sh
python3 -B tests/systems/vector.py --compiler "$AETHC" --work-dir "$work/check"
python3 -B tests/systems/vector.py --sdk "$SDK" --work-dir "$work/sdk-check" --quick
~~~

`--quick` 跳过计时。`--assembly` 使用 llvm-objdump 保存指令片段。源码模式下，`--cross` 使用 Clang、LLD 和 llvm-readobj 将同一份生成的 C 及辅助内核交叉链接为 ARM64 和 x64 的 Windows DLL、Linux 共享库，并核对架构和导出符号。`--x86` 在已安装 Rosetta 的 Apple Silicon 上执行 x86-64 SSE2 测试。目标设备实跑需另行验证。

测试覆盖 0–67 条、16 种地址余数、允许的原地操作、显式与自动路径、输入只读和尾部保护页。每组与独立 C 实现逐字节核对。计时在重复使用的内存上进行，先预热，再轮换顺序测量 9 轮，每项每轮至少 1,048,576 条。通用与自动路径均计入 ABI 检查，独立 C 直接内核省略检查。输出 `vector.csv`、`vector-raw.json` 保留整数纳秒、次数和校验值，`vector-summary.json` 提供每条记录的中位耗时，`commands.json` 保存命令及输出。

一次 Apple M4 本机测量使用自举 0.4.0-dev LLVM -O2 和 Apple Clang 21 -O3。表内前三列耗时来自 1,024 条批次，单位为 ns/条，最后一列为 16,383 条批次在两端各偏移 1 字节时的耗时比。两种批量同时改变工作集和对齐，不能单独归因于其中一项。

| 作业 | 通用 | 自动 | 直接 C | 大批通用 / 自动 |
| --- | ---: | ---: | ---: | ---: |
| BE32 | 0.0654 | 0.0373 | 0.1318 | 0.98 |
| DESCRIPTOR | 0.1492 | 0.1055 | 0.1359 | 0.99 |
| XY16 | 0.7884 | 0.0781 | 0.3279 | 6.22 |
| METADATA | 0.2512 | 0.1474 | 0.2470 | 1.23 |
| AFFINE32 | 0.3428 | 0.0805 | 0.2835 | 3.48 |
| RGBA8 | 0.0694 | 0.0414 | 0.0614 | 1.04 |
| HEADER | 0.2540 | 0.1523 | 0.2580 | 1.18 |

M4 的辅助对象中可见 `rev32.16b`、`zip2.2d`、`saddw.4s`、`saddw2.4s` 和 `tbl.16b`，Aether 对象中可见 `mla.4s` 和向量加载。大批字节序和描述符处理在本次测量中略慢于通用路径。3 条小批次全部使用通用循环，直接 C 内核耗时更低。上述数据仅覆盖驻留缓冲区的转换，不含队列同步、I/O 或图形提交。
