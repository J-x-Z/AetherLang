# APR1 二进制协议编译器

[原生工具](../tools/protocol/main.aeth) 从一个文本协议生成五种语言的类型、
编解码入口、共享布局和文档。[核心库](../stdlib/sys_protocol.aeth) 使用 Aether
实现固定宽度字段、协商、分帧、流顺序和共享环。[C ABI](../runtime/systems/asys_protocol.h)
的版本由 `ap_abi() == 1` 标识。收发接口单独链接，核心不打开套接字。

## 从 SDK 使用

`SDK` 指向本机 Systems SDK 根目录。生成器只接受新目录，父目录须已存在。
以下命令生成 Guest 参考包，让 C 产生一帧带二进制尾部的音频数据，经 C++ 修改后检查。

~~~sh
work=$(mktemp -d)
src="$SDK/examples/protocol"
pkg="$work/guest"
tool="$SDK/bin/aether-protocol"
"$tool" check "$src/guest.ap"
"$tool" generate "$src/guest.ap" --out "$pkg"
cc -std=c11 -O2 -I "$pkg" -I "$SDK/include" "$src/relay.c" \
  "$SDK/lib/libaether_protocol.a" -o "$work/c"
c++ -std=c++17 -O2 -I "$pkg" -I "$SDK/include" "$src/relay.cpp" \
  "$SDK/lib/libaether_protocol.a" -o "$work/cpp"
"$work/c" "$work/seed.apr"
"$work/cpp" "$work/seed.apr" "$work/cpp.apr"
"$tool" inspect "$pkg/schema.ap" "$work/cpp.apr"
~~~

Rust 包使用 2021 edition，无第三方 crate。Swift 包使用生成的 Clang 模块和
值类型扩展。两者都链接与目标架构匹配的静态库。以下命令接续上一步。

~~~sh
rustc --edition=2021 -O --crate-name ap_guest --crate-type rlib \
  -L "native=$SDK/lib" "$pkg/protocol.rs" -o "$work/libap_guest.rlib"
rustc --edition=2021 -O --extern "ap_guest=$work/libap_guest.rlib" \
  "$src/relay.rs" -o "$work/rust"
swiftc -O -I "$pkg" -I "$SDK/include" "$pkg/Protocol.swift" "$src/relay.swift" \
  "$SDK/lib/libaether_protocol.a" -o "$work/swift"
"$work/rust" "$work/cpp.apr" "$work/rust.apr"
"$work/swift" "$work/rust.apr" "$work/swift.apr"
~~~

Aether 客户端需要带 `sys_protocol.aeth` 的 0.4 工具链。`AETHER_ROOT` 指向
含此标准库的源码根目录或配套 sysroot。编译时将 `protocol.aeth` 与入口并排放置。
编译器会直接编入所需的 Aether 模块。

~~~sh
cp "$src/relay.aeth" "$pkg/relay.aeth"
"$AETHC" build "$pkg/relay.aeth" --sysroot "$AETHER_ROOT" --backend llvm -O2 -o "$work/aether"
"$work/aether" "$work/swift.apr" "$work/aether.apr"
"$work/c" "$work/aether.apr" "$work/returned.apr"
"$tool" inspect "$pkg/schema.ap" "$work/returned.apr"
~~~

各端只将时间戳增加 1 ns。最终 `time_ns` 为 4294967301，帧长 96 字节。
生成包中的 `layout.json` 描述字段类型、偏移、长度和引入版本，`PROTOCOL.md`
列出消息和错误码。`inspect` 校验一帧并输出 JSON，默认省略二进制尾部内容。

## 定义和演进

[独立 Guest 参考协议](../examples/systems/protocol/guest.ap) 包含窗口、输入、
剪贴板、应用启动及响应、表面元数据、GPU 命令、资源句柄、栅栏完成和音频。
这些记录使用独立编号，不执行载荷中的操作。部署前由宿主映射实际协议和权限。

~~~text
protocol demo 7001 1 2
feature launch 1
error denied 1
message launch 1 request 1 1
field flags u32 1
bytes application_id 4096
end
message result 2 response 1 1 1
field process_id u64 1
field elapsed_ns u64 2
end
~~~

- 首行为 `protocol 名称 ID 最低版本 当前版本`。名称为小写 ASCII 字母开头的
  1 到 40 个小写字母、数字和单下划线，不能以下划线结尾。以 `#` 开始注释。
  数字为十进制，协议和消息使用非零 u32 ID，版本范围为 1 到 65535。
- `feature 名称 单个位值` 声明功能位，`error 名称 正整数` 声明应用状态。
  应用状态 0 表示成功。运行时错误使用 `ap_error`，应用状态使用生成的
  `ap_协议名_error_name`。每类最多 64 项。
- `message 名称 ID 类别 起始版本 功能掩码 [请求ID]` 定义一条消息。
  类别为 `request`、`response`、`event` 或 `stream`。响应须引用同一
  起始版本和功能要求的请求。每个请求至少有一种响应。
- `field 名称 类型 起始版本` 按非递减版本追加字段。支持 8、16、32、64 位的
  i/u 整数和 `handle`。第一个字段与消息同时引入。可选的最后一行
  `bytes 名称 上限` 添加一段有界二进制尾部，随后用 `end` 结束。
  每个文件最多 256 KiB、128 条消息，每条 1 到 64 个固定字段。
- 发版前运行 `aether-protocol compat OLD.ap NEW.ap`。已有字段保持名称、类型、
  版本和偏移。新消息和追加字段只在高于旧版最高版本时启用。新端以旧版编码时
  忽略其余字段，解码时补零。宿主须确保此降级符合业务语义，尤其不可把缺失的权限
  或句柄解释为已授权。协议 ID 和版本不能证明远端采用了相同的业务规则。

## 帧与生命周期

通过 `ap_offer_write/read` 交换 40 字节 APO1 能力记录，再调用 `ap_negotiate`
选择共同最高版本、功能交集和较小的帧上限。双方必需的功能都须满足。
同一连接使用协商出的 `APProfile`。帧总长介于 64 字节和 16 MiB 之间。
APR1 固定帧头为小端格式，以下偏移均为字节。

|偏移|内容|
|---|---|
|0、4、8|四字节 APR1、总长 u32、协议 ID u32|
|12、14、15|版本 u16、类别 u8、标记 u8|
|16、20|消息 ID u32、固定字段区长度 u32|
|24、32、40|消息要求的功能掩码、关联号、序号，均为 u64|
|48、52|应用状态 u32、响应对应的请求 ID u32|

固定字段区从第 56 字节开始，各字段按自身宽度自然对齐，末尾补齐到 8 字节。
所有填充字节均为零。字节尾部紧接其后，长度由总长减去帧头和固定区得到。
`ap_measure` 计算协商版本的实际长度，布局文件列出当前版本的完整长度。
`ap_inspect` 仅检查帧结构，访问字段前须使用生成的解码器或 `ap_validate`。

请求与响应使用同一非零关联号，调用 `ap_match` 校验。事件可以独立发送。
每条流使用独立的零初始化 `APStream`，以非零关联号、从零开始的连续序号和
`AP_FINAL` 收尾。`ap_stream_accept` 控制顺序与累计载荷上限。宿主管理多流、
超时和重试。错误后不得假设发送进度已归零。

`ap_handle(slot,generation)` 将非零代次和槽位编码为 u64。借用资源前用
`ap_resolve` 对照宿主自己的对象表、当前代次和已授予权限。句柄不携带地址、
文件描述符或授权。共享区必须由双方建立一致映射并约定所有权。

## 传输选择

- 进程内可直接调用编解码器。`ap_choose` 按优先列表、可用和允许掩码返回
  首个传输类型，位值为 `1u << 类型`。未匹配时返回 0。
- 共享内存可直接在目标区编码。若尾部数据已经在最终地址，传入该地址可省去
  载荷拷贝。`ap_borrow` 只接受 8 字节对齐的小端完整布局和有效的只读稳定租约。
  宿主必须实际保证租约不被撤回。跨信任边界不能保证稳定时，先将整帧复制到
  受控内存并校验。生成的普通解码器复制固定字段，`APFrame` 中的指针仍借用原帧。
- 单生产者、单消费者环使用 `ap_ring_bytes` 计算 64 字节对齐的共享区。
  创建者调用一次 `ap_ring_init`，两端分别调用 `ap_ring_open`，各保留私有
  `APRing`。生产者用 `ap_reserve` 和 `ap_publish` 直接写入并发布，也可用
  `ap_release` 取消。消费者用 `ap_acquire` 获得已发布帧，用完后调用
  `ap_release`。槽内借用在归还后失效。票据仅在本次打开的本地端点内有效。
  环满返回 `AP_AGAIN`，空环返回 `AP_EMPTY`。损坏的帧头会丢弃当前槽并报告
  `AP_FORMAT`。环需要相同本机字节序、可见性一致的内存和可跨进程的 64 位原子操作。
- 增量字节流使用调用者提供的 `APReader` 缓冲。每次 `ap_feed` 返回实际消费量，
  满一帧即停。先处理当前帧，再 `ap_reader_reset`，剩余字节交给下一次调用。
  `ap_reader_finish` 区分干净结束和半帧截断。
- 套接字适配按顺序链接 `libaether_protocol_io.a`、`libaether_protocol.a`。
  `ap_socket_transport` 借用已连接的 Unix 域、TCP 或平台支持的 vsock 流套接字。
  `ap_transport_init` 可接有序、可靠的 QUIC 字节流回调。回调返回正的传输量、
  0 表示 EOF、-2 表示稍后继续、-1 表示失败。`ap_send_frame` 的 sent 从 0
  开始，重试时保留原值和原帧。`ap_receive_frame` 保留部分读取状态。
  建连、身份验证、加密、关闭和 QUIC 多路复用由宿主负责。

## 复验边界

从源码根目录运行。SDK 模式无需 Aether 编译器，省去 Aether 客户端。缺少 Rust
或 Swift 工具链时，报告中的 `omitted` 列出缺测端。

~~~sh
out=$(mktemp -d)
python3 -B tests/systems/protocol.py --compiler "$AETHC" --work-dir "$out/source"
python3 -B tests/systems/protocol.py --sdk "$SDK" --work-dir "$out/package"
~~~

测试用独立字节参考检查五种语言的接力帧，在本机真实执行 Unix 域和 TCP 回环、
两个进程之间的共享环。20,000 帧样本的耗时包含创建和等待子进程。
vsock 和 QUIC 只测试了短读写、重试与截断的回调夹具。未采集虚拟机、
实际网络或外部应用的运行数据。
