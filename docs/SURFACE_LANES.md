# Linux 客户机与宿主的三通道传输验证

[lanes.py](../tests/surface/lanes.py) 用一台无磁盘、无网卡的 QEMU TCG ARM64 客户机和一个独立宿主进程验证以下行为。图像等待释放期间，输入事件仍能往返。宿主接收的增量图像须与提交一致，旧代次和重复提交会被拒绝。两端各自统计应用读写的字节数。

## 复验

从仓库根目录执行。需要本机可运行的 Surface SDK、Linux arm64 Surface SDK、C 编译器、Zig、qemu-system-aarch64 和现有离线 Linux 资产目录。两个 SDK 须包含相同的 commit.ap、APR1 C 绑定和输入分派计划。

~~~sh
python3 -B tests/surface/lanes.py \
  --host-sdk "$HOST_SDK" --guest-sdk "$GUEST_SDK" \
  --assets "$LINUX04" --work-dir "$NEW" \
  --frames 256 --hold-us 2000
~~~

工作目录必须尚不存在。--frames 可取 16 至 512，默认 128。--hold-us 指定宿主在验收后延迟释放的最短微秒数，可取 0 至 50,000，默认 2,000。使用与 [Linux 自举验证](../tests/engineering04/linux_guest.py) 相同的 arm64 目录结构，包括内核与配置、静态 BusyBox 和对应的 glibc。内核需内建 PCI 通用主桥、VirtIO PCI 和 VirtIO Console。脚本生成临时 initramfs，禁用默认设备、网络和图形输出，不挂载宿主文件系统。客户机启动后核对每个端口的 sysfs 名称。

## 数据链路

三条 virtserialport 挂在同一个 virtio-serial-pci 控制器。宿主进程通过三个独立的本地 socketpair 连接 QEMU，客户机程序直接读写 /dev/vport0p1 至 /dev/vport0p3。测试分别链接两个 SDK 的本地目标库。

| 端口 | 内容与检查 |
|---|---|
| aether.control | [aether-transport](TRANSPORT_COMPILER.md) 按 [固定 VirtIO 策略](../tests/surface/lanes.atr) 为 commit.ap 生成发送器。双方显式注册已打开的端口，APR1 传递 SurfaceCommitV1 与 release。宿主用 asc_prepare、asc_finish 验收，重复完成和重复提交都须返回 ASC_ORDER |
| aether.pixels | 客户机发送 ADL1 全帧、局部补丁或重复帧。宿主仅读取有界长度，再由 adelta_decode 校验。按帧号与位置独立计算每个像素的预期值。每 16 帧切换代次，再向新解码器提交前一代的末包，须返回 ADELTA_STALE |
| aether.input | 宿主使用 [guest.ap](../examples/systems/protocol/guest.ap) 生成的 input_event 发送合成指针移动。客户机检查对象代次和事件顺序，将事件放入 AInput 队列，经 SDK 生成的输入处理器分派后再回送。宿主检查时间戳、坐标、序号和对象 |

每次提交后，客户机尝试编码下一帧，预期收到 ADELTA_STATE。它继续轮询控制和输入端口。宿主按顺序完成两次输入往返，并等待到最短持有时间后才发 release。客户机验证会话、提交序号、缓冲区代次和完成时间线，随后用 adelta_finish 推进历史。这里刻意把输入确认作为测试门槛，实际应用可在资源使用结束时独立释放。

图像在接收端重建，传输策略不声明跨域共享映射。没有向客户机传递宿主 FD、地址或端口名作为资源授权。

## 记录与一次本机实测

lanes.json 保存环境、SDK 和二进制摘要、双向计数、全帧等价字节数及分位数。host.jsonl 保存逐帧记录，console.log 保存客户机样本与退出状态，commands.json 保存实际命令。每个分位数按样本升序的向上取整排名计算。宿主输入往返从发起输入到验收回送，客户机释放往返从编码完毕开始写图像到收到并验证 release。两段各用本端单调时钟，避免跨机器相减。

macOS arm64 宿主与 Linux 6.12.117 arm64 TCG 客户机在 256 帧、64×32 像素及 2 ms 最短持有时间下，得到如下样本。

| 测量 | 样本量 | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| 宿主输入往返 | 512 | 150 µs | 236 µs | 344 µs |
| 宿主持有 | 256 | 2.430 ms | 2.445 ms | 2.449 ms |
| 客户机释放往返 | 256 | 2.692 ms | 2.894 ms | 3.105 ms |

共核对 524,288 个像素，覆盖 16 个代次、16 个全帧、176 个局部补丁和 64 个重复帧。256 次编码背压期间得到 512 次输入回送。15 个旧代次包及 256 次重复提交均被拒绝。客户机发送 258,560 字节，宿主发送 75,776 字节，三条通道逐项核对一致。ADL1 占 173,824 字节，逐帧完整发送同尺寸图像需 2,097,152 字节。测试图像以小区域更新为主，字节数仅统计应用数据，不含 VirtIO 和系统协议开销。这些延迟只反映本机 TCG、合成输入和人为背压条件，不包含物理输入、GPU 绘制或显示器呈现。
