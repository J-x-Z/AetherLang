# Wayland Rust 原生后端互操作

[测试入口](../tests/surface/wayland_rs.py) 启动两个进程，经匿名 Unix 域流式套接字对连接。Aether 端由 XML 生成的协议表、`sys_wayland.aeth` 对象运行时和 `wayland_io.c` 的 SCM_RIGHTS 适配器组成。Rust 端使用 `wayland-client 0.31.15`、`wayland-server 0.31.14` 及 `wayland-backend 0.3.17`。测试检查 Cargo 功能树，关闭系统后端和动态加载。macOS 还核对链接库。

## 复验

需要 Python 3.11 或更新版本、Rust 工具链、C 编译器和已有的 crates.io 稀疏缓存。仓库内的 [Cargo.lock](../tests/surface/wayland_rs/Cargo.lock) 固定测试依赖。脚本从 `--cargo-home` 指定的只读缓存复制相关记录和包，在空工作目录内校验并离线构建。默认先查 `CARGO_HOME`，没有索引时查 `~/.cargo`。无需安装 Rust 依赖到日用 SDK。

```sh
python3 -B tests/surface/wayland_rs.py --compiler "$AETHC" \
    --tool "$PROTOCOL" --work-dir "$OUT/rs-source"
python3 -B tests/surface/wayland_rs.py --sdk "$SDK" --work-dir "$OUT/rs-sdk"
```

源码模式用 `aether-protocol wayland generate` 读取核心 XML，分别编译 Aether 的 LLVM 和 C 后端。SDK 模式读取 Surface 包的 `protocols/wayland/protocol.h`，链接 `libaether_wayland_protocol.a` 和 `libaether_wayland.a`。两种模式都不连接桌面、窗口系统或网络。

## 负载和边界

- Rust 客户端先发现全局对象，把公布版本 5 的 wl_compositor 绑定到版本 4，再绑定 wl_shm 版本 1，接收 XRGB8888 格式事件。Aether 客户端反向连接 Rust 服务端也执行同一对象序列。
- 每帧创建一个匿名化的 64×32 像素文件，发送描述符后立即关闭原件。客户端创建缓冲区、销毁池、绑定表面、提交损伤和帧回调。服务端在池销毁后读取保留的文件描述符，核对全部 2,048 个像素，发送回调及释放事件。客户端随后销毁缓冲区。测试检查 delete_id、对象编号复用及 Aether 代次，断开前仅保留 display、registry、compositor 和 shm。
- 性能对照始终使用同一个 Rust 客户端二进制，服务端按轮次轮换。默认 6 轮，每轮 16 帧。帧计时从请求已入队到同步往返结束，包含服务端收包、读取与像素核对，排除文件创建、请求入队及之后的缓冲区销毁。空同步另预热 16 次后测 128 次。进程启动、Rust 编译和协议生成均在计时外。
- `samples.csv` 记录每轮顺序、指标和纳秒数。`wayland_rs.json` 记录最近秩 P50/P95/P99、版本与摘要。结果包含进程调度、事件循环及各自适配代码开销，无法单独归因于语言或编译器。覆盖核心协议子集，不涉及真实桌面、扩展协议或 Smithay 合成器。

## 本地对照记录

macOS ARM64 上用 LLVM 编译的运行库和四份 XML 生成的协议库按 Surface SDK 目录布局组装，运行 `--rounds 12 --frames 32 --syncs 128`。下表为同一个 Rust 客户端观测到的微秒数，每格按 P50 / P95 / P99 排列。

|负载|每个服务端样本数|Aether 服务端|wayland-server Rust 后端|
|---|---:|---:|---:|
|帧请求入队后的同步往返|384|24.459 / 65.042 / 95.334|56.125 / 107.125 / 150.708|
|空同步往返|1,536|11.458 / 25.458 / 35.209|25.375 / 44.334 / 74.375|

反向 32 帧全部通过，Aether 客户端确认 31 次同编号缓冲区的代次变化。单独从源码构建的 LLVM、C 两个后端也通过双向检查。源码 LLVM 组 96 次帧测量中有 5 次超过 1 毫秒，集中在同一轮，未剔除。两次运行的采样长度和机器负载不同，数据只描述本机这组测试。
