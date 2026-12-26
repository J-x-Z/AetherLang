# 从 APR1 协议生成传输绑定

[aether-transport](../tools/transport/main.aeth) 读取 [APR1 模式](SYS_PROTOCOL.md) 和路由表，沿用协议编译器的解析器、Protocol IR 和 C 编码器。它为每条消息生成带类型的发送函数，并将 [传输选择](TRANSPORT.md) 连接到已经注册的真实通道。生成物不依赖编译器、解释器或现场配置文件。

## 运行示例

~~~sh
"$SDK/bin/aether-transport" check "$SDK/examples/commit.ap" "$SDK/examples/routes.atr"
"$SDK/bin/aether-transport" generate "$SDK/examples/commit.ap" \
    "$SDK/examples/routes.atr" --out "$NEW"
cc -std=c11 -O2 -UNDEBUG -I "$NEW" -I "$SDK/include" "$SDK/examples/routes.c" \
    "$SDK/lib/libaether_transport.a" "$SDK/lib/libaether_protocol_io.a" \
    "$SDK/lib/libaether_protocol.a" -o routes
./routes
~~~

输出目录必须尚不存在。protocol.h 与同一版本 aether-protocol 生成的 C 头一致。transport.h 包含发送状态、每条消息的类型签名和选路代码。transport.json 记录成本输入、能力上限、消息特性、最小和最大帧长下的估算与拒绝位，固定模式另有从零开始的 selected 路线索引。

[示例](../examples/surface/routes.c) 在 fork 后创建共享环和图像，用独立 Unix 数据报套接字通过 SCM_RIGHTS 授予对端映射。接收方确认两个对象可用后，同一个 SurfaceCommitV1 先经环传送，确认消费后再撤下环绑定并经 Unix 流传送。接收进程逐字节核对 256 字节图像与两份 144 字节完整帧。重复发送只用于传输比对，不能将相同提交序号在 Surface 上应用两次。

## 路由文件

[动态示例](../examples/surface/routes.atr) 与 [固定示例](../examples/surface/routes-fixed.atr) 使用相同的演示系数。生产环境应提供实测系数。文件上限 64 KiB，每行最多 512 字节，空白分列，井号之后为注释，数值为无符号十进制。

~~~text
transport surface 826495809
policy dynamic
local 24 2
peer 24 2
price 8 100
resource commit buffer_id buffer_generation optional
route ring 0 256 80 4 12 0 0 5 8 0 0 4
route unix 0 1152 0 8 0 100 0 100 12 0 32 7
~~~

前五行顺序固定，其后可为每条消息声明至多一组资源字段，并列出 1 至 32 条候选路线。

| 声明 | 约束 |
|---|---|
| transport | 协议名称和 ID 均须与 .ap 相同 |
| policy | dynamic 按实际长度选路。fixed 按每条消息最大合法帧长固定最优路线。fixed 后可指定单一路径 |
| local、peer | 路径位图和功能位图上限。24 是环与 Unix，2 是 ATR_SAME_OBJECT。运行时还要与实际双方能力、已注册的通道取交集 |
| price | 正整数预计使用次数、每微焦耳折算的 ns 权重 |
| resource | 消息名、u64 ID 字段、u32 或 u64 代次字段。两字段自消息首版起就必须存在。optional 允许两者同为零，拒绝半零。非空引用每次发送前都须通过本机表的代次、所有者与读取权限检查 |
| route | 路径、额外所需功能位、完整 APR1 字节限额、建立成本 ns，然后按顺序填写序列化、复制、同步、压缩、唤醒、排队、GPU、网络和能耗九项费率。限额 0 表示仅受 APR1 与宿主限制，其余取值为 64 至 16,777,216 |

路径名称支持 direct、reference、shared、ring、unix、mach、virtio、vsock、tcp、quic、stream。此编译器处理完整 APR1 字节帧，按 ATR_BUFFER 和 ATR_STAGE 估价，长度包含 56 字节帧头。atr_bind_ring 和 atr_bind_apr 可直接注册真实共享环和有序流。其他路径须由宿主通过 atr_bind 注册有效发送函数。声明路径不会创建后端、获得访问权或开启压缩。

## 调用约定

1. 在零初始化的 at_surface_tx 上调用 at_surface_init，提供 ATransport、非零拥有者、已协商的 APProfile、两个 ATransportOffer 和独占帧存储。保证存储、适配器、注册上下文在操作期间存活。同一有序通道串行使用一个发送状态。
2. 调用 at_surface_send_commit 等生成的函数。参数始终包含 APMeta 和相应的 ap_surface_msg_* 类型。仅有 bytes 尾部的消息接收尾部地址与长度。先用 ap_measure 检查版本、特性及容量，再选路，最后复用 ap_*_encode_* 编码一次。
3. 固定模式用 atr_compile 在生成阶段选出每条消息唯一的候选行。执行时以该单行调用 atr_select 校验当前绑定、取得有效 epoch，无法使用时拒绝发送。动态模式使用实际帧长评估所有候选。示例的 commit 最长 1,152 字节，固定模式选 Unix。动态模式允许 256 字节以内的提交优先走环。
4. 选路后 tx.route 是原表行号，tx.plan 含实际路径、估算和拒绝掩码，固定模式的计划只含一行。函数返回 ATR_*，协议层失败另保留 tx.apr_status，适配器的 last 和 progress 可诊断实际发送状态。
5. 若 pending 且返回 ATR_AGAIN 或 ATR_BUSY，仅调用 at_surface_retry。重试复用相同计划、帧地址与字节，不重新编码。禁止就地修改帧或发送状态。新请求和重新初始化均返回 ATR_BUSY。通道重新绑定或引用撤销会使重试失败。若 pending 且状态为负数，须拆除原通道并废弃发送状态后才可复用存储，禁止把可能只送出一部分的帧换路重发。

声明 resource 或协议含 handle 时要求双方确认 ATR_SAME_OBJECT。宿主仍负责实际共享机制、引用解析、同步栅栏、资源保活、接收端授权和业务结构校验。发送成功只表示该通道接收了完整帧，跨通道顺序和远端释放需要额外确认。Wayland 的外置描述符请使用 [Wayland IO](WAYLAND_IO.md)。

## 源码构建与复验

~~~sh
"$AETHC" build tools/transport/main.aeth --sysroot "$PWD" \
    -I "$PWD/tools/protocol" --backend llvm -O2 -o "$BIN/aether-transport"
python3 -B tests/surface/routes.py --compiler "$AETHC" --work-dir "$WORK"
python3 -B tests/surface/routes.py --sdk "$SDK" --work-dir "$OTHER"
~~~

两条测试使用独立空目录。源码模式编译 LLVM 和 C 两套工具并比对生成文件，SDK 模式只使用包内工具、示例、头文件和库。两者都在 POSIX 上验证共享环、跨进程 Unix 流、7 字节处暂停的短写、队列背压、授权撤销、错误配置、旧计划拒绝与帧保持。结果见 routes.json。
