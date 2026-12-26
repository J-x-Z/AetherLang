# Linux Systems SDK 离线验收

在源码根目录为每种架构指定对应的已解压 SDK、[离线 Linux 文件树](TASKS04.md#离线-linux-客户机)和独立空目录。宿主需要 Python 3、Zig 及对应的 `qemu-system-aarch64` 或 `qemu-system-x86_64`。可用 `--zig` 指定 Zig 路径。

```sh
python3 -B tests/systems/linux_guest.py --arch arm64 --sdk "$SDK_ARM64" \
  --linux-dir "$GUESTS" --work-dir "$OUT/linux-arm64"
python3 -B tests/systems/linux_guest.py --arch amd64 --sdk "$SDK_AMD64" \
  --linux-dir "$GUESTS" --work-dir "$OUT/linux-amd64"
```

[测试脚本](../tests/systems/linux_guest.py) 用 `zig cc` 将仓库中的 C 客户端与 SDK 的 `include/`、`examples/protocol/generated/protocol.h`、`lib/libaether_*.a` 交叉编译链接。每次只启动一台 QEMU TCG 客户机，分配两个虚拟 CPU 和 768 MiB 内存。程序和 glibc 放在临时内存文件系统中，客户机只启用回环接口，无磁盘、外接网卡和宿主目录挂载。

| 客户端 | 客户机内检查 |
| --- | --- |
| ir、region | 4,096 次字段试验、优化前后可见效果、预算决策、双进程共享映射和所有权转移 |
| device | 六种设备模型分别走生成的分派代码与通用表，检查 MMIO、事件和快照 |
| endpoint、vector、input | 内存窗口及 AGC1 命令计划、向量描述符、两种环上跨回绕的批量写入 |
| queue、schedule、threads | split 与 packed 描述符向量、各 256 批随机调度、SPSC、四生产者 MPSC、双工作线程异步完成 |
| protocol | 三个版本的 28 个消息往返、UNIX 套接字、TCP 回环、双进程共享环的 20,000 帧。QUIC 与 vsock 只测回调 |
| blocks、profile、dx | 三条算术示例指令的结果和溢出标志、事件采样和策略校验、计算命令的屏障及失败回滚 |

`commands.json` 记录宿主链接命令，`console.log` 保留串口输出，`linux.json` 汇总内核、库和客户程序的 SHA-256 及逐项结果。脚本要求目标架构匹配、十三个程序全部正常退出并通过结果核对。客户机内计时只用于诊断。这里验证的是 Linux 用户态 CPU 行为，未覆盖物理设备、原生 GPU、外部网络或 SDK 命令行工具。
