# 设备队列与主机 FIFO

[asys_queue.h](../runtime/systems/asys_queue.h) 提供独立 C ABI。启动时检查 `aq_abi()==1` 和 `aq_capabilities()` 位图。[queue.c](../examples/systems/queue.c) 分别演示 split 与 packed 请求。队列格式依据 [VirtIO 1.2 第 2.7、2.8 节](https://docs.oasis-open.org/virtio/virtio/v1.2/virtio-v1.2.html)。

## 接入

- 设备端使用 64 位小端、缓存一致的普通 RAM。调用方负责固定映射、协商特性、传输层、门铃和中断注入。只传 `AQ_INDIRECT`、`AQ_EVENT_IDX` 两种本地选项，格式由 `AQ_SPLIT` 或 `AQ_PACKED` 选择。未实现 legacy、IN_ORDER、IOMMU 转译或非一致 DMA。
- `aq_layout` 返回各区最小字节数和建议的 128 字节对齐偏移。队列大小 1–32768，split 要求 2 的幂。配置中的表、driver、device、payload 地址均为 GPA，四个区间必须在同一借用映射内且彼此分离。间接表和数据均放在 payload。所有其他 API 参数须由宿主提供有效、互不重叠的私有缓冲区。
- 双方从已清零的环开始。用非零 owner 建立 `aq_open`。同一设备端的所有调用由宿主串行化，owner 用于识别误用。驱动可并发发布。不要在设备回写前变更在途描述符或重用缓冲区。队列不保留客户机可修改的链指针，取件时会验证 GPA、读写顺序、环和长度，将段信息快照到私有池。每链最多 size 段，间接表最多 size 项。池默认 2 × size 项，可设为 size–131072。
- `aq_take` 按发布顺序消费。即使返回 `AQ_EMPTY`、`AQ_FULL` 或错误也要先处理 `taken` 个成功请求。非法头保留在原位。用 `aq_read` 聚合可读段，`aq_write` 分散写入可写段，两者从各自逻辑流的 0 偏移起算。写入不得留洞，完成长度必须等于连续已初始化长度。可把私有副本交给异步工作线程，串行端按返回顺序调用 `aq_complete`。整批验证成功后才发布，按 `interrupt` 至多通知一次。队列满时优先回收在途请求。
- 只接收单个只读 8 字节值时，可在没有在途票据时调用 `aq_pull_u64`，容量不超过环大小。直接验证、读取并完成，省去票据和段池操作。遇到 `AQ_VARIANT` 先交付已返回的前缀和中断，再用通用取件检查下一项。
- 向 Guest 批量送输入时，检查 `aq_capabilities() & AQ_CAP_WRITE_U64`（128），再用 `aq_write_u64(q, owner, events, count, &written, &irq)`。每个事件占连续 8 字节，按线格式原样写入。每个对端描述符必须是单段、仅写、恰好 8 字节。所有返回路径先通知 `irq`，消费 `written` 个事件。`AQ_VARIANT` 时由通用路径从第一个未交付事件继续，`AQ_EMPTY` 时保留后缀等待补充，其他错误不得越过坏描述符。无在途票据时可用，分离环与打包环均支持。旧静态库继续用 `aq_take`、`aq_write`、`aq_complete`，重新链接时才引用新符号。
- `aq_arm(q,owner,1,&ready)` 打开通知后复查，ready 非零时继续取件。0 抑制通知。启用 EVENT_IDX 后可用较大的阈值合并通知，split 按可用头计数，packed 按槽计数。阈值大于 1 时安排超时复查。无特性时退回开关模式。
- `aq_handoff` 转交空闲队列并保留游标。`aq_reset` 要求先停止对端、结清在途票据并重新初始化环内存，重置游标，保留统计和票据序号。存在活动票据时转交、重置和关闭都返回 `AQ_BUSY`。旧票据不可跨队列使用。

## 主机并发

[输入对照](../tests/systems/queue_input.c) 覆盖非对齐、跨 16 位回绕、1/8/32 条、EVENT_IDX
及逐批线格式校验。M4 LLVM 本机，32 条 split，含填环、写入和校验的每批平均耗时，
31 轮中位数从 483 降至 99 ns。packed 从 507 降至 90 ns。这里没有计入虚拟机退出或中断注入。

`aq_channel_new` 创建容量为 1–1048576 的 2 次幂 FIFO，元素为 64 位值。SPSC 使用 acquire/release，无锁，两个游标按 128 字节分隔。MPSC 用 CAS 预留并逐槽发布，有序消费，先预留的生产者被挂起会阻塞后续出队。两种模式均只允许一个消费者。`aq_push` 和 `aq_pop` 返回实际处理的前缀长度，0 表示需重试。

消费者可用 `aq_poll` 自适应调节 0–1024 次重试预算，空闲后调用 `aq_signal_wait`。生产者成功提交一批后调用 `aq_signal_raise`。单消费者事件会保留并合并待处理信号，醒来后应重新检查队列。超时单位毫秒，`UINT32_MAX` 表示持续等待。所有参与者退出后再释放通道和事件。

## 构建与复验

从仓库根目录运行，设置 `AETHC` 指向自举器，`OUT` 指向新的输出目录。

```sh
mkdir -p "$OUT"
"$AETHC" build stdlib/sys_queue.aeth --sysroot "$PWD" --backend llvm -O2 --emit-obj -o "$OUT/queue.o"
cc -std=c11 -O2 -c runtime/systems/queue_wait.c -o "$OUT/queue_wait.o"
ar rcs "$OUT/libasys_queue.a" "$OUT/queue.o" "$OUT/queue_wait.o"
cc -std=c11 -O2 -I runtime/systems examples/systems/queue.c "$OUT/libasys_queue.a" -pthread -o "$OUT/example"
"$OUT/example"
cc -std=c11 -O2 -I runtime/systems tests/systems/queue_hot.c "$OUT/libasys_queue.a" -o "$OUT/hot"
"$OUT/hot" 11 8192 > "$OUT/hot.csv"
python3 -B tests/systems/queue.py --compiler "$AETHC" --work-dir "$OUT/check"
```

可将后端换成 `c`。核心只需 libc，使用事件时另链接等待层，POSIX 用 pthread，Windows 用 Kernel32。测试入口面向 POSIX，`--quick` 缩短并发和随机检查并跳过计时。默认生成 `queue.json` 和 `samples.csv`。每种变体预热一轮，再轮转测 31 轮，每轮处理 131072 条 8 字节只读消息。统计量为各轮平均每请求耗时的最近秩 P50/P95/P99。计入单线程驻留环的驱动发布、取件、读值和回写，不含初始化、系统唤醒和虚拟机退出。`c-direct` 是只支持该固定输入的手写 C 对照，不提供完整链或异步票据语义。

## 分离环输入批次

固定 8 字节路径只在没有在途票据时执行。以批首槽位为起点，64 个循环编号的描述符用本地位图检查重复，窗口外的描述符沿用私有占用表。长度和标志合并读取，仍逐项验证方向与 GPA。错误前缀、回绕和 EVENT_IDX 的发布规则不变。新增线格式测试覆盖窗口边缘、两类重复、16 位回绕、坏地址后的修复和中断抑制。

上面的 [queue_hot.c 测试](../tests/systems/queue_hot.c) 使用 64 和 128 槽常驻分离环，覆盖 1、8、32、64 项批次。输出轮次、路径、编号顺序、环深度、批量、批次数和总纳秒数。计入驱动发布、设备服务及中断决定，计时后逐槽检查完成记录和数据。固定 C 仅处理该夹具的合法输入。M4 本机 LLVM -O2，128 槽、每轮 8192 批、每批 32 项，11 轮平均批耗时的中位数如下。

| 描述符编号 | 通用路径 | 旧固定路径 | 新固定路径 | 固定 C |
| --- | ---: | ---: | ---: | ---: |
| 顺序 | 434.2 ns | 80.9 ns | 40.5 ns | 31.9 ns |
| 置换 | 436.9 ns | 81.7 ns | 47.3 ns | 31.8 ns |

同深度顺序单条从 5.3 到 5.5 ns，未见改善。64 条从 157.3 到 78.5 ns。这是本机单线程微基准，未经过虚拟机、显示或实际中断注入。不要与单次计时的设备侧延迟或含完整驱动校验的输入测试直接相减。
