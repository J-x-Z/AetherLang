# 本机模型服务与非阻塞客户端

服务与命令行客户端都是 AetherLang 程序。服务使用 CPU FP64 模型，混合模型的四线电路也在 CPU 上精确模拟。Metal 任务的独立入口见[设备任务](TASK_COMPUTE04.md)。[平台文件](../runtime/tasks/platform.c)提供套接字、单调时钟、通知、系统线程与同步原语。[启动入口](../examples/inference/server.aeth)、[事件循环](../examples/inference/reactor.aeth)、[协议](../examples/inference/protocol.aeth)、[批次与工作线程](../examples/inference/workers.aeth)、[客户端](../examples/inference/client.aeth)和[队列](../stdlib/task_queue.aeth)都能直接阅读和修改。

## 两个终端跑通一次服务

在源码根、解压后的 POSIX 开发包根目录或安装前缀的 `bin` 目录，设置 `AETHC` 指向对应的 `aethc-native` 绝对路径，`OUT` 指向包外新的可写绝对路径。为便于复现，示例固定端口 18132。若端口占用，指定 0 让系统分配，第二个终端使用首行 JSON 中的 `port`。

```sh
export AETHC AETHER_BACKEND=llvm
mkdir -p "$OUT"
"$AETHC" build examples/learning/train.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/train"
for k in 1 3; do
  "$OUT/train" fit 1 "$k" 11 32 "$OUT/$k.train"
  "$OUT/train" export "$OUT/$k.train" 1 "$OUT/$k.anm"
done
sh scripts/build_inference.sh "$OUT/server"
sh scripts/build_inference.sh --client "$OUT/query"
"$OUT/server" "$OUT/1.anm" "$OUT/3.anm" 18132 2 16 65536
```

每个模型路径在启动时只打开一次。所有工作线程从同一份字节快照构造各自的计算缓冲。就绪后替换路径不会改变正在服务的权重。需要换一组文件时先停机再启动。两个独立路径不保证跨文件的事务一致性。

第二个终端设置相同的 `OUT`，再运行以下命令。第一条推理使用经典 MLP。第二条强制执行混合模型。`switch` 只影响其后进入队列的 `infer`，已经提交的作业保留原版本。请求里不接收模型文件路径或程序。

```sh
"$OUT/query" 18132 '{"op":"infer","x":[[0.0,0.5],[0.0,-0.5]]}'
"$OUT/query" 18132 '{"op":"simulate","x":[[0.0,0.5]]}'
"$OUT/query" 18132 '{"op":"switch","version":2}'
"$OUT/query" 18132 '{"op":"status"}'
"$OUT/query" 18132 '{"op":"stop"}'
```

这是**仅供可信单用户开发环境**使用的 IPv4 回环服务。能访问本机端口的进程也能取消作业、切换版本或关闭服务。无 TLS、身份认证、多租户隔离、持久队列或崩溃后的请求重放。`epoch` 用于区分进程实例，不能作为凭证。普通入口按 ANM1 结构和尺寸检查模型，不校验发布者。处理私有资产时请选用[受保护服务](PROTECTED_RELEASES.md#受保护的本机推理)，它复用同一事件循环。不要向此示例发送密钥。

## 请求、背压和退出

- 每个全双工连接接收一个 UTF-8 JSON 对象和一个 LF，合计不超过 2048 字节。发送后保留写端，半关闭也会触发断开处理。读取上限 1 秒，答复的写入上限每次 1.5 秒。服务最多同时管理 64 个连接，一轮最多接收 8 个新连接，每个就绪连接处理一次读或写。
- `x` 有 1 至 16 行，每行两个有限数值，各自绝对值不超过一百万。可选 `timeout_ms` 范围 1 至 5000，默认 1500。`delay_ms` 范围 0 至 5000，默认 0，等待时间也计入期限。非法字段、重复键、错误结构与超范围数值会被拒绝。
- `queued` 返回 `epoch,id,slot,version`。同一连接随后返回一行终态。`ok` 携带概率数组 `p` 和按输入顺序铺平的特征 `z`。每行有 `width` 个特征，混合模型中它们是 Pauli Z 期望。其他终态包括 `cancelled`、`timeout`、`failed`。计数 `completed` 表示已经完成的行数。
- 另开连接发送 `{"op":"cancel","epoch":E,"id":I,"slot":S}`，将 E、I、S 替换成票据的十进制整数。演示时在推理请求里同时加入 `"delay_ms":3000,"timeout_ms":5000`，收到 `queued` 后在延迟期间发出取消。省略 `timeout_ms` 时，取消窗口受默认的 1500 毫秒期限限制。`cancelling` 确认取消请求，原连接才收到终态。过期、复用或已终结的票据返回 `stale`。
- 命令行客户端的第三个参数是自己的总等待毫秒数，默认 6000，最大 30000。它处理分片、部分写入和在挂断时仍可读取的数据。退出 0 表示成功，2 表示服务拒绝或任务未成功，64 表示本地参数或请求格式错误，65 表示回复不完整、不匹配或格式错误，69 表示未连接，74 表示传输错误，75 表示客户端期限已到。
- 服务启动参数为 `MLP HYBRID [PORT [WORKERS [QUEUE [BUDGET]]]]`。工作线程为 1 至 4 个，默认 2。队列为 1 至 32 项，默认 16。预算默认 65536 字节，最大 1048576。每项经典作业预留 1024 字节，混合作业预留 4096 字节。槽位或预留不足返回 `busy`。预留是准入计量，另有固定连接表、线程栈和每线程两份模型，不能把它当进程总内存上限。
- `stop` 或系统停机信号停止接收连接，给已有作业 2 秒排空，超过时间请求协作取消。线程退出并汇合后关闭套接字和模型。正常退出要求 `submitted == released == terminal`，且 `bytes == 0`。重启时重新加载模型并生成新的进程标识。

## 库接口与并发约束

[task_net](../stdlib/task_net.aeth) 的 `net_dial` 只连接到本机。对槽 0 等待可写后调用一次 `net_connected` 检查连接结果，所有路径都须 `net_close`。`net_poll` 的兴趣位 1、2 表示可读和可写，结果位 4 表示出错或挂断。`net_recv` 和 `net_send` 返回 -2 时等待下一轮。只需网络与时钟时使用 `-DAETHER_TASK_NET_ONLY` 编译宿主文件。POSIX 走 poll 和非阻塞管道通知。Windows 使用 WinSock、WSAPoll 和有界超时回退，链接 `ws2_32`。这轮在 macOS 实机和 Linux 两种架构的 QEMU 客户机中实跑。Windows x64 验证到生成和链接。

[task_host](../stdlib/task_host.aeth) 继续导出网络接口，并提供线程组、互斥锁和条件变量。程序定义 `#[no_mangle] fn aether_task_worker(ctx:*void,id:u32)`。必须在同一锁下检查谓词并循环等待，启动部分失败也必须通知和汇合已启动线程。任务队列与[有界 FIFO](../stdlib/bounded_channel.aeth)由一个线程独占，或由调用者使用同一把锁串行化。通道只传递可复制的值，满和空均返回显式错误，关闭后可读完余项。

队列按槽位轮转，跳过尚未到时的任务。公平性针对已经就绪的槽位，不保证不同工作线程得到相同 CPU 时间。运行中的槽只能请求取消，工作方在批次行之间检查进度并确认完成后才能释放。任务组 0 表示关闭队列。不可自动重放已经发生的测量或其他副作用。异步语言约束见[挂起与取消](ASYNC04.md)。

## 复验与驻留结果

```sh
python3 -B tests/engineering04/service.py --compiler "$AETHC" --work-dir "$OUT/llvm" --backend llvm
python3 -B tests/engineering04/service.py --compiler "$AETHC" --work-dir "$OUT/c" --backend c
python3 -B tests/engineering04/service.py --compiler "$AETHC" --work-dir "$OUT/long" --soak-seconds 3600
```

短测有确定性队列、满载、慢连接、错误输入、切换、控制信号、重启及 31 项 macOS 客户端检查。长测额外需要 psutil，记录服务 RSS、打开的描述符、各状态计数和逐次延迟。首轮 3600.016 秒驻留在 M4 上提交 63,445 项，全部到达终态并释放。62,401 次普通推理及模拟的回环延迟 p50/p95/p99 为 655/1375/1493 微秒，采样 RSS 峰值 2,293,760 字节，描述符 6 个。该轮为双工作线程 CPU FP64 服务，使用独立 Python 驱动发请求，无 GPU 分配。新客户端另做短测。

第二轮在 M4 上连续运行 3,600.003 秒，接收、结束、回收均为 62,153。61,131 条普通请求的 p50/p95/p99 为 1,007/1,228/1,337 微秒，RSS 峰值 2,342,912 字节，描述符 6 个。独立的[受保护服务驻留测试](PROTECTED_RELEASES.md#受保护的本机推理)使用另一进程。两个结果都包含客户端和本地调度开销，不能把差值归因于加密。

## 离线 Linux 客户机

本节仅适用于源码树。使用 Python 3.11 或更高版本，设置 `JXZ` 指向对应的 `jxz` 绝对路径。

`linux` 使用已安装的 QEMU TCG、Clang 和 Zig，依次启动 x86-64 与 ARM64，每次 768 MiB、两个虚拟 CPU。客户机只用内存文件系统和回环网络。启动器不挂载宿主目录，不附加磁盘。下面是本次使用的[Debian 13 内核](https://packages.debian.org/trixie/linux-image-cloud-amd64)、[ARM64 内核](https://packages.debian.org/trixie/linux-image-cloud-arm64)、[静态 BusyBox](https://packages.debian.org/trixie/busybox-static) 和 libc6。六个摘要来自已通过 [Debian 签名](https://ftp-master.debian.org/keys.html)校验的 13.8 软件包索引。测试不联网，首次准备可在另一台机器完成。

```sh
set -eu
G="$OUT/linux-inputs"
mkdir -p "$G"
while read -r arch sha url; do
    file="$G/${url##*/}"
    test -f "$file" || curl --fail --location "$url" -o "$file"
    printf '%s  %s\n' "$sha" "$file" | shasum -a 256 -c -
    mkdir -p "$G/$arch"
    case "$file" in
        */linux-image-*) part=./boot ;;
        *) part=./usr ;;
    esac
    bsdtar -xOf "$file" data.tar.xz | bsdtar -xf - -C "$G/$arch" "$part"
done <tests/engineering04/linux_packages.tsv
export AETHER_DEBUG_CC="${AETHER_DEBUG_CC:-$(command -v clang)}"
python3 -B scripts/engineering04.py linux --compiler "$AETHC" --jxz "$JXZ" \
  --linux-dir "$G" --zig zig --out "$OUT/guests"
```

也可指定已有的受信任文件树。每个架构目录含 `boot/vmlinuz*` 一个内核、`usr/bin/busybox` 和 `usr/lib/{x86_64,aarch64}-linux-gnu` 下对应的 glibc 与动态加载器。单独重放某个架构可以用 `python3 -B tests/engineering04/linux_guest.py --arches arm64 --compiler "$AETHC" --work-dir "$OUT/arm64-only" --linux-dir "$G"`。

宿主交叉链接编译器、JXZ 和训练及服务程序。客户机从源码重新生成编译器的 C 和 JXZ 的 LLVM IR，显式目标与宿主交叉结果逐字节相同，原生 IR 的三元组保留未指定 libc 的语义。运行 `jxz workspace --all check --frozen`，训练、保存并载入两种模型，同架构 C 与 LLVM 的模型文件逐字节相同。两个后端交换客户端与服务端，验证批量预测、强制模拟、版本切换、错误输入、超时、取消及过期票据。四个进程各接收五项，均到达终态且释放。概率和特征与独立 FP64 参考的最大绝对误差为 5.56×10⁻¹⁷ 以内。客户机内没有 Clang，未进行本机最终链接。该测试不代表物理 Linux 机器的速度。
