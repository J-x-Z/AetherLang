# Aether Surface SDK · ABI 1

供独立宿主使用的 64 位静态库和原生协议生成器。开发包同时提供一套可直接链接的 Wayland 核心、XDG Shell、viewporter 和 fractional-scale-v1 描述表，以及 APR1、SurfaceCommitV1、输入队列和传输策略示例。宿主保留窗口策略、身份认证、资源授权、设备驱动与最终呈现的控制权。

## 从独立包开始

将 `SDK` 指向 Surface 目录，将 `EXPECTED` 设为从交付方另行取得的 sdk.json SHA-256。原生包在 macOS 或 Linux 执行以下命令，交叉包使用同版主机生成器并省略 `--native`。输出路径应为新目录。

~~~sh
python3 -B "$SDK/verify.py" --native --sha256 "$EXPECTED"
"$SDK/bin/aether-protocol" wayland check "$SDK/examples/xml/wayland.xml"
"$SDK/bin/aether-protocol" wayland generate "$SDK/examples/xml/wayland.xml" \
  "$SDK/examples/xml/xdg-shell.xml" --out my-wayland
"$SDK/bin/aether-protocol" generate "$SDK/examples/commit.ap" --out my-commit
"$SDK/bin/aether-transport" generate "$SDK/examples/commit.ap" \
  "$SDK/examples/routes.atr" --out my-routes
"$SDK/bin/aether-input" emit "$SDK/examples/input.aip" --name demo --out my-input.h
cc -std=c11 -O2 -UNDEBUG -I "$SDK/include" "$SDK/examples/transport.c" \
  "$SDK/lib/libaether_transport.a" -o transport
./transport 128
~~~

`protocols/wayland` 对应 `libaether_wayland_protocol.a`。自定义 XML 时改为编译自己生成的 `protocol.c`，两种方式都链接 `libaether_wayland.a`。同进程只用一份同名描述表。`protocols/commit` 是另一种协议，单独指定头文件搜索路径，避免两个 `protocol.h` 冲突。Rust 绑定的底层库在 `rust/wayland`，Swift 使用 `include/module.modulemap`，Aether 客户端可使用 `--sysroot "$SDK"`。

~~~cmake
# Requires CMake 3.19+ and an installed, verified SDK.
include("${SDK}/cmake/AetherSurface.cmake")
target_link_libraries(host PRIVATE AetherSurface::wayland_protocol
  AetherSurface::commit AetherSurface::surface_plan AetherSurface::transport
  AetherSurface::input AetherSurface::delta)
~~~

生成器保留每个接口内独立的请求、事件操作码和版本门限。先用 `wayland check` 确认 `unresolved_references` 为零，升级协议时可用 `wayland compat old.xml new.xml`。以下两个例子在主机上真实建立客户端和服务端对象表，无需运行桌面环境。

~~~sh
c++ -std=c++17 -O2 -UNDEBUG -I "$SDK/include" -I "$SDK/protocols/wayland" \
  "$SDK/examples/wayland.cpp" "$SDK/lib/libaether_wayland_protocol.a" \
  "$SDK/lib/libaether_wayland.a" -o sync-cpp
./sync-cpp
cc -std=c11 -I "$SDK/include" -c "$SDK/protocols/wayland/protocol.c" -o registry.o
"$AETHC" build "$SDK/examples/wayland.aeth" -I "$SDK/protocols/wayland" \
  --sysroot "$SDK" --backend llvm --link-object registry.o -o sync-aether
./sync-aether
~~~

`examples/wayland.rs` 还会收发一个自定义扩展的共享图像消息，运行这个示例时须在四份 XML 后追加 `examples/paint.xml` 再生成协议表。它在内存中验证绑定，实际 FD 和共享内存往返另见 WAYLAND_RS。生成器由 Aether 实现，XML 语法解析使用 Expat，运行时不需要 libwayland。与 [wayland-rs 扫描器](https://docs.rs/wayland-scanner/latest/wayland_scanner/) 和 [Rust 后端](https://docs.rs/wayland-backend/latest/wayland_backend/) 的互操作发生在线协议层。[Smithay 合成器](https://smithay.github.io/smithay/smithay/wayland/index.html) 中的桌面策略仍由宿主维护。

## 接入顺序

1. 每条连接单独创建对象表并串行操作。按 [Wayland 线格式](https://wayland.freedesktop.org/docs/book/Protocol.html) 将本机字节序消息和有序 FD 队列配对。`wayland check` 可以检查含外部引用的片段，生成时须补齐依赖。使用 [核心协议](https://wayland.freedesktop.org/docs/html/apa.html) 规定的版本门限、销毁与 delete_id 确认。生成器处理线格式及对象寿命，窗口角色、配置确认和权限由宿主实现。
2. 只在适配边界使用 SurfaceCommitV1。小端头部 72 字节，四个 u64 依次为 session、serial、surface_id、buffer_id，后跟十个 u32，依次为 generation、buffer_generation、logical_width、logical_height、pixel_width、pixel_height、scale_120、transform、damage_count、flags。随后是最多 64 个物理像素矩形，每项为 i32 x/y 和 u32 w/h。普通提交可无损伤，FULL=1 不带矩形，DETACH=2 清零缓冲及几何字段。session 重连时更换，serial 在通道内严格递增，允许跳号，与 APR1 序号独立。
3. 用 `asc_prepare` 写未发布的私有槽。核对本地拥有者、代次、访问权和实际缓冲尺寸，取得队列容量后再 `asc_finish` 并发布同一槽。背压时保留重试机会。不要跨会话复用回执。外部资源只传可解析的身份与代次，原生 FD 和 Mach 发送权可授予**整个底层资源**，元数据限制无法收窄这份权限。
4. 将缓冲映射、提交、呈现确认、读者完成和释放分开记账。保留平台扩展，不能表达时转交宿主。可选 `asurface_plan_graphics.h` 另需 Graphics SDK ABI 1。仅在目标确实持有同一份基准内容时局部绘制。丢失基准时重绘或返回回退，完成回调后才能复用引用。跳过绘制也要处理协议回调。
5. 输入、资源和控制通道独立推进。只合并明确允许合并的连续运动。协商增量能力后才启用 `ADELTA_BATCH`，收到 ACK 后推进基准。内置原始无损路径，构建时可选 LZ4、Zstd。Darwin 的 VideoToolbox 是独立的有损选项。共享表面可直达时不必经过增量编码。

## 平台边界

POSIX 提供 Unix FD 与套接字适配。Darwin 增加 Mach、IOSurface 和视频适配。Windows 交叉包提供可移植协议和运行时，缺少 POSIX FD 传送。VirtIO、vsock、QUIC 及设备专有共享由宿主绑定实际通道，能力声明本身不会打开它们。独立 SDK 不包含合成器、虚拟机或图形驱动。只有构建主机的 XML 工具使用 Expat。

## 构建与验证

以下命令从源码仓库根目录运行。使用新输出目录。验证器校验固定的清单及各文件内容，清单的可信来源由调用者确认。

~~~sh
python3 -B scripts/build_surface.py --compiler "$AETHC" --out "$SDK"
python3 -B tests/surface/check.py --compiler "$AETHC" --sdk "$SDK" \
  --sha256 "$EXPECTED" --work-dir "$WORK" --quick --require-hosts
~~~

快速模式保留独立进程测试、协议往返和旧帧重放。去掉 `--quick` 添加分辨率与长序列测试。在 macOS 加 `--hardware metal --graphics-sdk "$GRAPHICS"` 验证增量差分、离屏绘制和视频适配。在安装包内用 `aether04 --surface-sdk` 查询实际路径。构建和验证脚本使用 Python，生成器、静态库和程序执行无需 Python。

文档集中的 WAYLAND_IO、TRANSPORT、TRANSPORT_COMPILER、SURFACE、SURFACE_PLAN、GFX_DELTA 和 SYS_INPUT 分别列出具体接口与复验命令。
