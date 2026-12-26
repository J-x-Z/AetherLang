# CPU、Metal 与 vQPU 的统一任务票据

[task_compute](../stdlib/task_compute.aeth) 在一个 [task_queue](../stdlib/task_queue.aeth) 里管理有序矩阵乘法批次和可暂停的 QISA 程序。提交返回 `Ticket`。最终状态取自 `TaskReceipt.slot.state`，只有 `TASK_OK` 表示全部成功。`Result::Ok(receipt)` 表明可以读取回执，回执本身可能记录失败、取消或部分完成。

## 构建与验证

在 0.4 开发树根目录使用匹配的自举编译器、Python 3 和本机 C 工具链。轻量入口跑 CPU、vQPU 和独立故障夹具。第二条测试命令还需要 macOS Metal 和支持 ASan、UBSan 的 Clang。

```sh
compiler="$(command -v aethc-native)"
out="$(mktemp -d)"
python3 -B tests/task_compute04.py --compiler "$compiler" --work-dir "$out/cpu"
python3 -B tests/task_compute04.py --compiler "$compiler" --work-dir "$out/full" \
    --backends llvm c --metal --sanitize
```

[验收脚本](../tests/task_compute04.py)写出 `tasks.json`，包含编译器、源码和产物指纹、命令、原始输出、逐票据用量与断言结果。CPU 路径只需链接 [compute 装载器](../runtime/compute/loader.c) 和[时钟及线程宿主](../runtime/tasks/platform.c)。后者需要应用提供 `aether_task_worker` 回调。可运行的 Aether 用法见[测试程序](../tests/task_compute04/driver.aeth)中的 `worker`、`common` 和 `mixed_kinds`。程序以现有 `--link-object` 方式链接两个对象文件。Metal 由显式提供的动态库加载。

## 调用约定

1. 用 `task_compute_new(epoch, capacity, limit)` 建立主管。选择无复用的非零 epoch，票据以 epoch、id 和 slot 联合校验。每个主管同一时刻只有一个调用方。跨线程转交时，原线程停止访问主管及其队列，直到工作线程交还控制权。通过适配器维护每张票据和其对应的资源，勿直接改内部队列。
2. `TaskWindow` 指定非零组号，以及 `task_now()` 同一单调时钟的毫秒时间。`not_before` 或 `deadline` 为 0 时不设置对应边界。`task_compute_submit_gemm` 接收同一设备队列的 1 至 65,536 个 `TaskProduct`。`task_compute_submit_qisa` 接收 `TaskProgram`。两者计入相同的槽位和字节预算，超出时返回 `TASK_FULL`。
3. `task_compute_take` 轮询选择一个到时任务，启动第一个乘法或按票据所有者打开 vQPU。无可运行项返回 `TASK_EMPTY`。调用者仍要检查已提交票据的状态，过期任务可能在领取前终止。启动失败会保留可查询和释放的票据。
4. `task_compute_status` 检查期限并返回快照。`task_compute_poll` 对运行中任务推进一次，检查当前事件、发出下一条乘法或运行一片 vQPU。`task_compute_wait` 按顺序等待批次，或让 vQPU 运行到下一个显式暂停、外部等待或终态。尚未领取的任务不会被等待调用自动领取。
5. `task_compute_cancel` 和 `task_compute_cancel_group` 请求取消。组号 0 还关闭新提交。`task_compute_lost` 是主管显式发出的设备丢失通知，停止该队列中整个任务类别的后续提交。需要按设备独立隔离时，为不同设备建立不同主管。驱动的一般执行错误保留原码，不会自动推断为丢失。
6. 终态前释放返回 `TASK_LIVE`。终态可重复读取，`task_compute_release` 返回最后一份按值回执并释放该槽的资源。此后旧票据返回 `TASK_STALE`。所有任务释放后调用 `task_compute_drop`。更换主管时换用新的 epoch。

## 已提交工作的处理

| 情形 | 状态和计量 |
|---|---|
| 有序 FP32 GEMM | 主管复制描述符并保留底层存储的视图。调用方可释放原句柄，仍需避免并发修改共享数据。每个批次最多一个设备事件在途，前一项成功后才会发出下一项。CPU 在 `compute_gemm` 中同步执行，Metal 通过真实事件完成 |
| 命令失败 | `attempts` 统计尝试次数，`submitted` 统计接受数，`completed` 统计完成数。首项失败为 `TASK_ERROR`，已完成前缀后失败为 `TASK_PARTIAL`。`error` 和 `native` 保留计算接口和驱动的错误码，不自动重试或改用 CPU |
| 取消、超时、丢失 | 未启动的任务直接终止。在途命令仍须通过 `compute_event_poll` 或 `compute_event_wait` 确认终态并回收事件。即使物理写入完成，先到的终止请求仍决定逻辑结果。命令不会回滚，后继命令不会发出。等待超时不会强制中断驱动 |
| 供应端异常 | 如果等待错误后事件仍挂起，票据保留为 `TASK_RUNNING`，记录错误并继续占有资源。后续等待可排空原事件。先前的错误阻止整批被标为成功。供应端一直不返回时无法安全回收其在途资源 |
| QISA | 一个完整程序计一个完成单位。提交时复制输入，领取时由 `vq_open` 校验并拥有映像。`fuel` 为硬指令预算，`slice` 为 1 至 64 条指令，保证每片的提交记录都能从轨迹环中读出。`steps` 和 `spent` 分开记录已提交指令和已消耗预算。首条之前失败为 `TASK_ERROR`，有已提交指令后失败为 `TASK_PARTIAL` |
| 调度与内存 | `slot` 记录接纳、启动、结束时刻和进度。乘法按描述符、视图及每次引用的逻辑元素预留字节，别名会重复计入。QISA 按状态池预算、两份映像和校验临时空间上界预留。`metrics.peak_bytes` 分别记录提交时观测到的共享计算队列用量高点或本 vQPU 状态池峰值。控制结构、驱动内部和进程总内存另计 |

[参考 vQPU](../stdlib/vqpu.aeth) 的 `VQ_YIELDED` 表示下一次推进将继续执行。`VQ_WAITING` 期间可以用 `task_compute_signal` 取出一次 `TaskSignal`。再取同一个请求返回 `TASK_EMPTY`。用 `task_compute_reply` 提供 0 或 1，必须同时匹配外层票据和 vQPU 的所有者、代次、序号与通道。陈旧、重复或已经取消的回执会被拒绝。请求丢失后可取消或等到期限，适配器不替应用重发。`measurements`、`resets`、`draws`、`requests`、`delivered`、`replies` 分别统计测量、重置、抽样、外部等待、投递和有效答复。该约定只覆盖当前进程的主管生命周期。

## 本机实测

`a95e43e` 在 macOS arm64、Apple M4 和自举 `0.4.0-dev` 上，通过 LLVM 与 C 两套生成路径。每套有 CPU 15 份、Metal 18 份、[注入故障](../tests/task_compute04/provider.c) 6 份回执。另对生成的 C 及宿主启用 ASan、UBSan，复跑 CPU 和注入故障，共核对 99 份回执。LLVM 构建有目标 triple 覆盖提示，C 构建有内建函数重复声明警告。

- 每套 CPU 队列发出 6 次乘法，Metal 队列发出 7 次，全部收到确认。两级结果依次为 `[19,22,43,50]` 和 `[85,126,193,286]`，与 Python 独立计算一致。CPU 队列峰值 64 字节，Metal 队列峰值 81,920 字节，释放后计费均为 0。
- 同一主管同时持有 CPU、Metal、vQPU 三张运行中票据。在量子测量与外部回复之间注入 GPU 丢失通知。GPU 仅排空首项，结果为 `TASK_LOST`，CPU 与量子任务均完整结束。未制造物理 GPU 故障。
- Hadamard 测量后执行两次外部等待，最终只有一次测量、一次重置和两次有效答复。燃料在测量后耗尽时保留一次抽样。144 条指令跨越轨迹环，完整记录 70 次测量和 70 次重置。
- 故障夹具验证原生错误 77、输出不可读、挂起中取消、等待跨过 50 毫秒期限和错误等待后迟到的成功。真实 Metal 使用独立供应端。此次覆盖稠密 FP32 乘法与 CPU 参考 vQPU，未验证其他 GPU、实体量子设备或跨进程恢复。
