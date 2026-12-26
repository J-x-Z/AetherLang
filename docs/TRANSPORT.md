# 传输选择与共享资源

[sys_transport.aeth](../stdlib/sys_transport.aeth) 实现成本模型、能力交集、引用编码和租期检查。[atransport.h](../runtime/surface/atransport.h) 提供 64 位平台 C ABI 1。每个上下文由一个事件循环串行操作，调用方负责通道的建立、身份验证和访问授权。

## 编译计划和执行

每端用 ATransportOffer 独立列出可用路径、操作、资源类型和功能。路径、操作、类型用 ATR_BIT 构造位图。功能值已是位图。由宿主通过已有握手传递能力，仅采纳本地也能验证的部分。尤其不能依据对端自述认定共享同一进程、同一对象或同一设备。

给 atr_compile 提供两个清单、请求和至多 32 条候选路线。固定环境可在构建阶段用 fixed_path 和 fixed_mode 锁定方案，零表示可选。此纯函数不连接设备，计划 epoch 为零。运行时可按计划调用具体原生操作，或以 atr_bind 注册可用通道后用 atr_select 选出已绑定的实际发送方。atr_send 接受该上下文当前 epoch 下的原始计划与已编码消息。替换、注销任何通道都会令旧计划失效，能力或对象状态变化也要重新协商。消息大小可以包含帧头，宿主仍须执行相应协议的长度和权限检查。

| 输入或输出 | 含义 |
|---|---|
| bytes、changed、encoded | 逻辑字节、实际变化字节和预估编码字节。上限 1 TiB。未知变化量或压缩量填 0，相应路线不参选 |
| limit、payload_bytes | 路线负载上限，0 表示无限制。借用、导入、映射和元数据按 16 字节引用估价，部分复制按 changed，压缩按 encoded，其余按 bytes |
| setup_ns、uses | 首次建立成本按预计使用次数向上取整分摊 |
| cost | 序列化与网络按负载计，每 KiB 若干 ns。复制、压缩、GPU 和能耗在压缩路径上按原始数据量计，其他路径按负载计。同步、唤醒与排队按单次 ns 计 |
| energy_nj、energy_weight | 能耗系数为 nJ/KiB，乘以每微焦耳的 ns 权重折算。零权重只报告估计量 |
| total_ns、cost_ns、rejected | 总分含分摊成本，各项分别向上取整。同分优先前项。拒绝位记录固定约束、本端、对端、类型、功能、大小、溢出、未绑定或已有更优项。全不满足时返回 ATR_UNAVAILABLE |

模型系数由宿主根据实测吞吐、等待、设备和工作负载提供。测试中的常数用于验算。模型不会自动压缩、提交 GPU 任务或测量能耗。

## 对象与所有权

- 线上引用固定为小端 u64 id 和 u64 generation，两者均非零。其他消息使用 u32 代次时零扩展，禁止截断。尺寸、类型、权限和拥有者由接收端根据本地授权独立指定。FD、Mach 端口名称、映射指针和客户机地址均为本地值。
- atr_open 最多记录 65,536 个不同 ID，含已回收对象的最高代次。复用 ID 先完成旧代回收，再增加代次。跨会话须由宿主隔离命名空间。atr_attach 仅登记已验证的本机视图，并在最终回收时调用一次退还回调，回调期间不重入。不同 ID 的宿主映射不得暗中别名同一存储。
- atr_acquire 独占固定一份视图。atr_release 校验完整视图、归还固定并指定下一拥有者。ready 非零时，宿主要在观察到实际完成后调用 atr_signal 推进本对象的有序时间线。多队列先合并成已连续完成的前缀。atr_revoke 立即拒绝新借用，但已固定的视图和异步任务要等归还与完成后才回收。atr_close 返回 ATR_BUSY 时原上下文仍有效。
- 撤销限制本地后续操作。已交付的原生能力或已建立的远端映射需要对端协作归还。授予 ATR_EXPORT 代表允许转交整个底层对象的原生权限，即使描述符只映射其前缀，或接收端用只读视图。只向可信端转交，映射期间所有参与者都必须保证底层尺寸和生命周期稳定。

## 可用路径

| 机制 | 宿主接入与限制 |
|---|---|
| 进程内 | atr_bind 注册同步函数或本机引用回调。回调只能在调用期间借用消息。直接调用或引用必须确认同一进程。仅传元数据须确认两端能解析同一引用 |
| POSIX 共享内存 | atr_create 创建零初始化的共享对象。atr_import_fd 复制传入的可映射描述符，atr_export_fd 返回由调用方关闭的副本。atr_send_fd 与 atr_receive_fd 用专用已连接的 AF_UNIX 通道发送一份 SCM_RIGHTS 和引用，推荐 SOCK_DGRAM。流上遇到部分传输需关闭重建。Windows 的这些入口返回 ATR_UNAVAILABLE |
| Darwin IOSurface | atr_import_surface 保留单平面 IOSurface，访问时锁定，归还时解锁。用专用 Mach 端口收发引用和 [IOSurface 发送权](https://developer.apple.com/documentation/iosurface/iosurfacecreatemachport%28_%3A%29)。[从端口解析表面](https://developer.apple.com/documentation/iosurface/iosurfacelookupfrommachport%28_%3A%29) 后仍需释放收到的权利，接收器负责此步。CPU 锁不能代替 GPU 完成信号 |
| APR1 | [atransport_apr.h](../runtime/surface/atransport_apr.h) 注册单生产者共享环或有序流。每条绑定使用独立零初始化适配器，生命周期覆盖绑定。环满返回 ATR_AGAIN。流部分写后须保留原帧，重试同一地址与长度直至完成，再切换路径。流出错后关闭通道、解除绑定并重置适配器。接收后仍需 ap_unpack 或 ap_validate 执行协议校验 |
| 宿主区域与图像 | [atransport_region.h](../runtime/surface/atransport_region.h) 仅借用匹配对象和代次的 AS_HOST 只读视图。令牌存活到最终归还，检查 release_status。[atransport_pixels.h](../runtime/surface/atransport_pixels.h) 对已固定的独立视图做 [实际局部复制或 RGBA/BGRA 交换](GFX_TRANSFER.md)，保留未损伤区域 |
| 已有宿主后端 | VirtIO、vsock、QUIC、远端流及外部 GPU 资源可描述并由宿主注册真实通道。APR1 可接入现成的 vsock 或单条可靠 QUIC 流。这里未实现虚拟设备、QUIC 栈、DMA-BUF 或 Vulkan 驱动导入。跨地址空间必须通过有效的原生共享机制或复制路径 |

## 编译和复验

将 sys_transport.aeth 编为目标对象，与 runtime/surface 下的 transport.c、transport_posix.c 和 Darwin 上的 transport_mach.c 分别作为成员归入 libaether_transport.a。三个可选适配器 transport_apr.c、transport_region.c、transport_pixels.c 也各自独立入库，使用者只需链接实际调用的依赖。Mach 另加 -framework IOSurface -framework CoreFoundation，APR1 依次加 libaether_protocol_io.a 和 libaether_protocol.a，区域加 libaether_region.a 和 libaether_pool.a，图像加由 gfx_transfer.aeth 生成的 libaether_transfer.a 或完整 libaether_graphics.a。

~~~sh
cc -std=c11 -O2 -UNDEBUG -I "$SDK/include" "$SDK/examples/transport.c" \
  "$SDK/lib/libaether_transport.a" -o check-transport
./check-transport 128
python3 -B tests/surface/transport.py --compiler "$AETHC" --work-dir "$NEW" --rounds 128
python3 -B tests/surface/transport.py --sdk "$SDK" --work-dir "$OTHER"
~~~

脚本在 POSIX 上分别构建 LLVM、C 两套库，或仅使用指定完整 SDK。每次使用独立空目录。transport.json 记录库摘要、回环、借用与真实进程传输结果。示例在 fork 后逐轮新建对象，生产方从本机内存复制一次 256 KiB，接收方直接校验每字节并回送完成引用。分位数从创建计至确认后回收，吞吐另含源数据生成。映射计时围绕 mmap，等待计时覆盖实际接收及 IOSurface 锁调用，包含系统调用自身开销。复制量只计本库显式复制，不能推断内核搬运、硬件唤醒或端到端零复制。Darwin 另用独立进程双向写读验证同一 IOSurface。
