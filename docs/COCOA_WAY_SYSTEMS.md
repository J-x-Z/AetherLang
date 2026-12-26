# Cocoa-Way Systems Integration Guide

建议先在宿主的输入设备使用批量写入，再接资源预算和追踪。显示侧沿用已有的原生呈现路径做对照。[图形接入指南](COCOA_WAY_3.md)给出了借用 Metal 的接口、实际呈现时序和一次未解释的异常。

## 取得和核对组件

在已安装 0.4 开发包的 Mac 上执行。若只拿到独立 Systems SDK，先将 `S` 设为其绝对路径。外部收据可用 `--sha256` 指定预期的 `sdk.json` 摘要。检查器只核对配套性和内容，不负责确认发布者身份。

~~~sh
S=${S:-$(aether04 --systems-sdk)}
W=$(mktemp -d)
python3 -B "$S/verify.py" --native
cc -O2 -std=c11 -I"$S/include" "$S/examples/queue.c" \
    "$S/lib/libaether_queue.a" -lpthread -lm -o "$W/queue"
"$W/queue"
"$S/bin/aether-vdevice" generate "$S/examples/devices/timer.json" --out "$W/timer"
"$S/bin/aether-protocol" generate "$S/examples/protocol/guest.ap" --out "$W/guest"
~~~

ABI 1 面向 64 位小端宿主。SDK 有 14 个静态库。C 客户端直接使用 `include` 中的声明。
Queue、IR、Region、Device、Protocol 分别查询 `aq_abi`、`asys_abi`、`asys_region_abi`、
`asdev_abi`、`ap_abi`。VMM 可以只链接一个库。常规部署无需携带编译器、构建脚本
或生成器。静态链接时头文件和归档应使用同一份清单。扩展入口须在重链接时确认符号
可用，运行时能力位不能替代链接检查。

| 接入点 | 可用组件与数据流 | 宿主仍须负责 |
| --- | --- | --- |
| 输入虚拟设备 | [Queue](SYS_QUEUE.md) 从逐描述符 take、write、complete 改为按批处理连续的可写记录 | 固定客体内存，协商特性，检查 owner，投递中断 |
| 内存窗口 | `asys_layout` 计算有序布局，`asys_admit` 判断当前申请，AGPool 分配，`ASRegion` 借用 | 映射、租户、代次、同步操作、孔径及连续区间核验 |
| 设备事件 | 设备 JSON 生成 MMIO 静态分派、寄存器策略、PCI 读取、复位、快照与 C/Rust 接口 | 注册地址区间，推进时钟，连接输入源和 IRQ 控制器 |
| 宿主客户机协议 | [APR1](SYS_PROTOCOL.md) 生成五种语言的编解码和兼容性检查 | 传输、连接管理、句柄映射、有效载荷寿命 |
| 显示命令 | 门铃映射到有界 AGC1 计划，授权路由决定资源和管线 | 资源表、窗口状态、真实 Metal 或 Vulkan 队列、GPU 完成确认 |
| 调度观察 | [AVP1/AVT1](SYS_PROFILE.md) 每写入者独立采样，批量导出，离线路径分析和策略选择 | 统一时钟、工作负载身份、选择允许启用的策略与回退 |
| 跨语言宿主 | [Rust、CMake 和 SwiftPM](SYS_HOSTS.md) 均支持本地路径，另有[跨语言 LTO](SYS_LTO.md)实验 | 目标、部署版本、链接工具和最终程序的验收 |

### 输入设备

单一消费 owner 可用 `aq_write_u64`。下列函数仅尝试快路径，`bytes` 指向已按协议编码的
8 字节小端记录。`used` 是实际完成的前缀，所有返回路径上都要先处理前缀和中断。

~~~c
#include "asys_queue.h"
int push_events(AQQueue *q, uint64_t owner, const void *bytes, uint32_t count,
                uint32_t *used, uint32_t *irq) {
    *used = *irq = 0;
    if (aq_abi() != 1 || !(aq_capabilities() & AQ_CAP_WRITE_U64))
        return AQ_VARIANT;
    return aq_write_u64(q, owner, bytes, count, used, irq);
}
~~~

`AQ_VARIANT` 留下第一个不匹配的描述符。通用路径从第 `used` 条事件继续处理，
不能重发前缀。`AQ_EMPTY` 等待驱动补充并用 `aq_arm` 重新检查，出现损坏链时停在该链。
packed 和 split 各自覆盖回绕、间接描述符、分段和 EVENT_IDX。设备侧串行消费，
异步工作线程通过 SPSC 或 MPSC 通道交还完成记录，保持规定的队列顺序。
具体代码见[队列示例](../examples/systems/queue.c)和[写入测试](../tests/systems/queue_input.c)。

### 区域、门铃和完成

1. 对固定的宿主映射获得 AGPool 租约。用 `asys_region_open` 提供对象、非零代次、
   四域权限和已经建立的地址基准。CPU 指针只对 `AS_HOST` 有效。重新开放必须换代。
2. `asys_acquire` 校验所有权、字节范围和对齐。非一致映射先完成宿主同步。
   `AS_COMPLETED`、`AS_ACQUIRED` 和 `AS_FLUSHED` 是宿主对已发生操作的声明。
   SDK 不会代替宿主等待外部栅栏或做缓存维护。
3. 共享窗口的 `asdev_read_view` 成功时保留借用，使用后先 release 再 finish。
   GPU 的 `asdev_gpu_take` 按宿主给出的 `AVRoute` 验证 1 到 64 次调度，在返回前
   复制有界命令并释放命令视图。失败保留队首。该接口不能把任意客体数据作为着色器。
4. 宿主持有资源与管线直到实际 GPU 完成，随后用 `asdev_finish` 结算票据。
   销毁计划用 `ag_cmd_drop`。同一对象的重置必须等相关使用结束。
   [可运行门铃示例](../examples/systems/doorbell.c)处理 120 字节命令，
   CPU 模式只验证计划，GPU 模式分别对照 191×109 个像素。
5. 已有 Graphics SDK 时用其 `pool` 和 `commands` 符号，避免同名实现重复链接。
   在 CMake 中设置 `AETHER_SYSTEMS_GRAPHICS_TARGET`。用 `ag_pace_*` 收集负载和
   截止时间时，先以旁路观察为主，避免两个调度器各自积压待呈现帧。

[区域示例](../examples/systems/region.c)跨两个进程传递 4 KiB 映射。G2 的首次 8 MiB
换代前已知分配为 51,412,992 B，新申请使投影达到 59,801,600 B。50 MiB 预算下应背压。
58 MiB 只在专用申请的形状、总孔径、在途数与可用区间都满足时才可放行。
下游用 `9b1ec0e` 重放，50 MiB 暂停一次，58 MiB 未暂停，两组均回收 12/12。
释放顺序来自合成模型。日志缺少资源身份，不能据此推断真实释放时间或放宽租户策略。

## 证据与适用条件

下表列出不同层次的独立测量，不能将各项节省直接相加。[原始数据与复算方法](results/systems04/README.md)
包含本机 4,486 条计时样本和两条舍入检查。下游虚拟机结果由联调团队提供，未将其日志复制进开发包。

| 工作负载 | 观察 | 限制 |
| --- | --- | --- |
| HVF ARM64 EL1，split 输入，32 条一批 | 下游 `input-a374320.json` 共 18 组、1,253,376 条报告。两轮设备侧 P50 通用 458 ns，专用 83 ns，固定 C 41 ns。完整 HVC 回合分别 1,292、916–917、833–875 ns | 包 a374320 的队列模块。合成消息和回绕测试，未测真实 OS 输入延迟 |
| 64 个寄存器读写 | LLVM 通用 14.898 ns，生成分派 3.819 ns，固定 C 1.204 ns 每次访问 | 地址分布、检查范围和宿主调度影响总耗时 |
| HLSL 整数映射，4 次调度 | 合并构建、31 轮、特化且合并。Metal 逐屏障等待与分段各为 891.875、272.000 µs，物理提交 4→1。通用 Vulkan 475.958→332.917 µs，提交 3→1 | M4 和 MoltenVK。新接口 `ag_metal_buffer_barrier` 只处理追踪的直接绑定缓冲。未执行 Windows D3D |
| Swift 调用 Aether 队列算术 | 标量 FFI、ThinLTO、Full LTO 分别为 2.320、1.372、1.364 ns/步 | 宿主微基准。先测批量处理，再考虑换链接方式 |
| CPU 工作队列 | C、LLVM 各一次 794 事件采集，测试轮询、阻塞、空唤醒和七个目标的策略选择 | 没有功率计数据。成本模型不能解释为实测瓦数或电量 |

[设备模板](../examples/systems/devices)涵盖控制台、计时器、输入、传感器、共享内存和简化的 GPU 命令设备。
建议对同一设备的回调串行化，先验证 `asdev_pci`、生成的 MMIO 分派、非法宽度、复位和
`asdev_suspend`。读取快照须核对布局和版本，恢复失败不能覆盖原状态。
[设备回归](../tests/systems/device.py)还验证生成物一致性、错误声明和静态分派。
这组设备提供可嵌入的参考逻辑，宿主仍需实现实际传输、客体驱动集成和隔离。

- [向量变换](SYS_VECTOR.md)面向已取得访问权的视图，按布局、能力和长度选择标量或 SIMD。
- [计算着色器](SYS_DX.md)只翻译有界 HLSL 子集。退出码 3 交回原后端。不要把已提交失败的工作自动重放。
  不接受任意 DXIL、DXBC、D3D11/12 设备接口。
- [数值块](SYS_BLOCKS.md)用于自写整数、控制流和浮点向量片段，具备解释、热缓存及 AOT 对照。
  目前不加载应用程序，不能执行任意 x86 操作系统。
- POSIX 下 APR1 提供本地及回环协议示例，QUIC 和 vsock 需要宿主回调。Windows 的套接字适配器
  明确返回 AP_UNSUPPORTED。Windows 采用 GNU 目标 ABI，本轮属于交叉编译和链接验证。
  [Linux 双架构](SYS_LINUX.md)在无盘 QEMU 客体中运行，图形 GPU 测试在 Mac 本机完成。

## 复验和后续顺序

在仓库根目录运行。下例使用独立开发工具链，标准库不依赖其他版本的安装。

~~~sh
K=$(aether04 --bin)
W=$(mktemp -d)
python3 -B scripts/engineering04.py systems --compiler "$K/aethc-native" --jxz "$K/jxz-native" \
  --systems-sdk "$K/systems" --graphics-sdk "$K/graphics" --hardware both --out "$W"
python3 -B tests/systems/results.py
~~~

1. 先固定头、归档、工具和数据布局。用真实队列验证前缀、中断合并和重置。
   仅当分布吻合时启用短记录特化，保留固定路径对照。
2. 在已稳定的映射表旁记录对象换代和栅栏。把 AVP 采样放在宿主事件边界，离线复算。
   先确认在途量和丢样，再试一个有明确收益的批量或唤醒策略。
3. 为已知设备模型接入生成代码，保存并恢复有未决事件的设备状态，检查真实中断。
4. 只把已验证的命令序列转入 GPU。对真实窗口、拖动、输入和长时切换分别检查尾延迟、
   等待、内存退还和异常退出。建议优先定位已观察到的呈现等待与交替行哈希。
