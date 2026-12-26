# Wayland 的 POSIX 流与描述符

[awayland_io.h](../runtime/surface/awayland_io.h) 将 [Wayland ABI 1](../runtime/surface/awayland.h) 接到已连接的 AF_UNIX、SOCK_STREAM 套接字。调用方持有 AWConnection、套接字和生成的协议表，直至 aws_close 后再分别调用 aw_close 和 close。每条连接只用一个事件循环串行驱动，禁止另一读写者和附加控制消息。不要对同一连接混用直接 aw_encode、aw_decode 和流适配器。

## 用法与背压

1. aws_open(conn, fd) 借用双方，返回空指针表示初始化失败。借用期间开启 O_NONBLOCK，同一打开文件描述的其他副本也受影响。aws_close 恢复原阻塞位。适配器不负责连接、鉴权或创建显示服务器。
2. aws_send(stream, schema, index, sender, args, count) 只入队。成功时已推进本地对象状态，复制消息和每个描述符，调用方此后可以关闭自己的副本。参数错误、复制失败或队列背压都不会推进注册表。AW_AGAIN 表示尚未入队，先刷新再重试这条消息。
3. aws_flush 发送已入队内容，返回 AW_AGAIN 时订阅可写事件再继续刷新。不要重复入队。每组描述符只附在对应消息第一次成功写出的字节上，短写后只续送剩余字节。需要等待回复前应先刷新。
4. 可读或挂断时调用 aws_dispatch(stream, limit, visitor, user, &consumed)，limit 至少为 1。消费到上限时应再次驱动分派，内部可能还有完整报文。使用边沿触发时应持续处理到 AW_AGAIN 或终止状态。生成的回复也需要刷新。

| 结果 | 处理方式 |
|---|---|
| AW_OK | 至少消费了一条完整消息。consumed 含已退役代理的迟到事件，后者不会调用 visitor |
| AW_AGAIN | 本次尚未消费完整消息，先前到达的字节和描述符继续保存 |
| AW_CLOSED | 输入正常结束。若回调主动调用 aws_close，销毁会推迟到回调返回，本次同样返回 AW_CLOSED，此后流已失效 |
| visitor 返回非零 | 先消费当前事件，再停止这一批并原样返回回调结果。建议应用使用独立返回码 |
| 格式、容量、协议或 I/O 致命错误 | 分派或刷新返回对应错误，释放未交付的描述符，后续调用保持失败。关闭流和连接，丢弃剩余状态。已解码的显示错误交给回调一次，之后返回 AW_PROTOCOL |

回调中的 AWEvent、动态参数和 FD 都只借到回调结束。需要长期使用时在回调内复制数据或用 F_DUPFD_CLOEXEC 复制描述符。也可直接调用 [atr_import_fd](TRANSPORT.md)，成功后传输上下文保存独立副本。回调可发送和刷新回复，递归分派返回 AW_BUSY。

## 固定消息和批量编码

生成器只为参数全是 int、uint、fixed 或无参数且不改变对象表的消息设置 `AW_WORDS`。删除确认、错误、析构、对象、新对象、动态数据和 FD 消息保持完整检查。旧协议表不带此标志时，逐条收发继续有效。

同一发送对象可把 1 到 256 条符合条件的消息交给 `aw_encode_words` 或 `aws_send_words`。每个 `AWWordSpan` 提供生成的消息索引、参数数量和原生 32 位字数组。先核对整批的方向、版本、代次、布局、容量与别名，再顺序写入各自的消息头和参数。任一错误都不发布前缀。未协商额外的线上格式，接收方逐条解码。批次只保证本地编码或入队的原子性，断线后无法推断远端已处理多少条。

~~~c
const uint32_t rect[] = {0, 16, 640, 16};
const AWWordSpan batch[] = {
    {AWP_wayland_wl_surface_request_damage_buffer, 4, rect},
    {AWP_wayland_wl_surface_request_commit, 0, NULL}
};
int rc = aws_send_words(stream, awp_wayland_schema(), &surface, batch, 2);
~~~

Rust 对应 `WordSpan::new` 与 `Connection::encode_words`。用 `tests/surface/words.py` 比较关闭特化、逐条特化和批量编码。它同时覆盖真实流背压、完整前缀、额外描述符、重叠存储和低版本对象。

## 边界

入站字节和 SCM_RIGHTS 独立按序排队。描述符可随前一条、当前或后续消息的任意字节到达。只有解码器确认首条消息及其全部所需描述符后才一起消费，忽略的消息也会归还描述符。EOF 时遗留半包、缺少或多出描述符、控制消息截断均属于 AW_FORMAT。未知控制消息也会拒收。

每方向最多缓存 131,064 字节和 128 个描述符。单条消息最长 65,532 字节，最多 32 个参数。入队前为一条最大长度消息预留空间。输入端等待缺失描述符时若缓存已满，返回 AW_LIMIT。内核资源和进程描述符限额仍可能更低。支持 MSG_CMSG_CLOEXEC 的系统在接收时原子设置关闭标志，其他系统立即用 fcntl 设置。宿主若同时启动子进程，应协调这段借用期，避免子进程继承刚收到的描述符。

## 构建和验证

将 runtime/surface/wayland_io.c 按 C11 编译为独立成员，与 stdlib/sys_wayland.aeth 的目标文件归入 libaether_wayland.a。编译时需要同目录私有头 transport_rights.h。使用者只需 awayland.h、awayland_io.h 和静态库。仅使用这层收发时无需额外链接传输库或 libwayland。

~~~sh
python3 -B tests/surface/wayland_io.py --compiler "$AETHC" --work-dir "$NEW"
python3 -B tests/surface/wayland_io.py --sdk "$SDK" --work-dir "$OTHER"
~~~

脚本使用独立空目录和真实 socketpair，以小型固定协议验证 36 个相邻字节位置、同组和跨组描述符、部分写入、回复、迟到消息、队列容量、提前关闭及取消。源代码模式分别编译 LLVM 和 C 后端，并注入一次收发中断和截断控制头。SDK 模式只消费已安装头文件和静态库。结果见 wayland_io.json。此处的本机套接字检查独立于 Linux 上的 libwayland 客户端与服务端互操作验收。
