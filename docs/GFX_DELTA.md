# 增量图像传输 ADL1

`stdlib/gfx_delta.aeth` 负责可逆更新、历史缓存和路径选择。`adelta_abi() == 1`，C 接口见 `runtime/surface/adelta.h`。默认静态库只依赖系统 C 运行库。示例在 [delta.c](../examples/surface/delta.c)。

```sh
cc -std=c11 -I "$SDK/include" examples/surface/delta.c \
  "$SDK/lib/libaether_delta.a" -o "$OUT/delta"
"$OUT/delta"
python3 -B tests/surface/delta.py --sdk "$SDK" --work-dir "$OUT/sdk-check" --quick
```

示例的 64×32 图像首次发送 8,304 字节，变动一个像素后发送 132 字节，静止时仅剩 112 字节头。

## 连接和缓存

每个资源配一对串行使用的 TX/RX，分别调用 `adelta_new` 和 `adelta_drop`。双方约定非零 64 位 session、object、generation、物理宽高、最终分块大小和支持的编码。尺寸或含义变化时更换 generation 并重建。每个上下文只缓存该资源最近一次确认的帧。多窗口使用独立上下文。

- 64 位小端主机，像素为双方约定格式的 4 字节原样值。宽高各 1 至 16,384，紧排最多 64 MiB。`words`、`offset`、`pitch` 均以 u32 为单位，像素首地址对齐，末行也必须落在实际映射内。填充区不参与比较和传输。调用方保证指针、声明长度和读写权限真实有效，各输出与输入和库内存互不重叠。
- `adelta_required` 给出上下文、历史、标记和预留缓冲的总字节数。每端预算不足会在分配前返回 `ADELTA_BUDGET`。外部图像、分配器及第三方压缩临时空间单独计算。仅共享模式用 `ADELTA_SHARE | ADELTA_ONLY_SHARED`，无须像素缓存。
- `adelta_encode` 接受严格递增的非零 sequence，一次只允许一帧待确认。得到的只读包借用到 `adelta_finish`，传输方若需更长生命周期须自行复制。普通源像素只在编码期间借用。
- `adelta_decode` 在提交前检查会话、代次、顺序、基帧、长度、校验值、解压结果及全部矩形。失败保留原帧和已提交统计。成功后调用 `adelta_view` 借用 RX 图像，至下次成功解码、释放共享引用或销毁为止。
- 发送端收到确认后调用 `adelta_finish(tx,sequence,1)`。拒绝或丢包用 0，保留旧缓存且不复用已发序号。若接收端已提交而确认丢失，下次用 `ADELTA_KEY` 发送新序号的独立全帧。双方不得在包交付期间修改包或同时调用同一上下文。

## 更新和共享

默认精确比较像素。垂直滚动通过多点探测选择候选，随后逐块核对重叠区并显式发送新露出的行。`scroll_y > 0` 表示新图第 y 行来自旧图第 y + scroll_y 行。允许给出滚动提示，错误提示仍会比较实际差异。变化稠密时回退全帧。

有可靠损伤信息时置 `ADELTA_DAMAGE`，传最多 256 个非空、界内矩形，可重叠。只检查命中块并收紧边界。**调用方必须覆盖所有变化**，空列表承诺整帧未变。不确定时清除此标记并传空列表。此模式与滚动提示互斥。

宿主已完成共享对象的权限、同步、导入与租约检查时，用 `ADELTA_SHARED` 和非零 resource、generation。接收端向 `adelta_decode` 传本地映射，核对这两个值和跨度。包中不含地址。两端跳过像素扫描、复制和压缩。共享内容在借用结束前必须保持不变，消费完成后可主动 `adelta_release_shared`，再按宿主协议解除映射。共享后的首个普通包自动使用全帧。

## 场景与可选路径

`adelta_policy` 给出可检查的先验参数。scale 取 1 或 2，乘到默认块边长及搜索范围，物理尺寸保持不变。搜索最多半屏。tile 可显式设为 16、32、64 或 128，mbps 为非零时覆盖表中链路假设。

|场景|块边长|滚动搜索行|全帧阈值 %|压缩起点 B|链路 Mbit/s|
|---|---:|---:|---:|---:|---:|
|桌面|32|0|82|2048|1000|
|编辑器|16|48|85|512|1000|
|终端|16|32|90|256|1000|
|浏览器|32|128|76|1024|1000|
|视频|64|0|32|32768|2500|
|游戏|64|0|24|65536|5000|
|多窗口|32|32|68|4096|1000|
|HiDPI|64|64|60|8192|2000|
|低带宽|16|128|96|128|12|

双方先用 `adelta_capabilities` 协商可用编码。低于或等于 180 Mbit/s 时优先 Zstd，其余优先尝试 LZ4。仅当实际减小的包长按链路折算能覆盖压缩成本先验时才发送压缩包。模型假定 LZ4 6,400 Mbit/s、Zstd 1,600 Mbit/s。收益不足时退避三次符合条件的尝试。`ADELTA_PLAIN` 可禁用当次压缩。

`adelta_route` 结合宿主提交的耗时估计和变化率比较普通路径、GPU 差分和视频路径，优先已就绪的共享映射。宿主显式调用 `ADeltaGpuDiff`，其参考图须对应最后确认帧。成功后通过损伤列表输入 ADL1，溢出或失败时重新扫描全图。示例 [delta_gpu.aeth](../examples/surface/delta_gpu.aeth) 用 devicec 为每个 8×8 块计算逐位差异，接入见 [delta_metal.c](../tests/surface/delta_metal.c)。

`ADeltaVideoEncode` 为外部视频编码回调约定，仅在宿主允许且视频或游戏变化率较高时参与选择。宿主另行约定码流、同步和解码，回到 ADL1 时强制关键帧。库内不含视频编码器。

## 线格式

固定 112 字节小端头。前 48 字节依次为 ADL1 魔数、头长、模式、编码、宽、高、块边长、矩形数、有符号滚动量、原始体长度、封装体长度、扩展标记（默认零），各 32 位。随后八个 64 位字段依次为 session、object、generation、sequence、base、resource、lease generation、checksum。校验覆盖前 104 字节和实际传输体，用于传输误码检查。身份认证与保密由外层通道提供。

全帧体为紧排行。局部体先放滚动新露出的行，再按行优先块序排列每块最多一个矩形，四个 u32 的 x、y、w、h 后紧接该矩形像素。复用及共享体为空。局部与复用包必须指向接收端最近提交的普通帧。压缩作用于整个体。

## 可选连续行批量

双方的 `adelta_capabilities()` 都含 `ADELTA_BATCH`（16）时，才可在两端的 `cfg.caps` 中加该位。未协商、对端未知或只需旧格式时保持关闭。开启后仍能接收原格式。未开启的接收端拒绝带扩展标记的包，原图不变。若需回退，双方用原能力重建上下文并从新关键帧开始。`ADELTA_PLAIN` 只关闭压缩。

- 扩展标记位 0 选择并行误码校验。封装体至少 256 字节时，头校验结果初始化八条独立的 64 位计算链。每轮顺序处理 64 字节，再从头校验结果依次折入八个终值，尾部沿用旧算法。独立的 C 参考实现见 [delta_rows.c](../tests/surface/delta_rows.c)。
- 标记位 1 允许一个横跨整图宽度的矩形。只有没有滚动的局部包能使用。接收端检查矩形数量、宽高、边界和精确体长度。按行排列、无缺口的损伤矩形可合并，覆盖率过高或看起来稀疏时保留原有选择。带行尾填充的源仍逐行读可见像素。其余标记位必须为零。

复验用 `python3 -B tests/surface/delta_rows.py --compiler "$AETHC" --work-dir "$OUT/rows"`。也可用 `--sdk "$SDK"`。另传 `--legacy-lib /path/to/old/libaether_delta.a` 可将当前默认字节流与旧静态库逐字节比较，并验证旧接收端拒绝未协商的扩展。每条回放流 28,083 帧，含预热、全帧、脏 16 行和静止帧。计时单独运行，256×256、块边长 16、16 次预热后交替测 200 对默认与批量路径，包括确认。静止组每次 128 帧并读提交计数。计时外逐批核对像素，原始样本在 `samples.csv`，摘要在 `rows.json`。

## 重建与复验

```sh
"$AETHC" build stdlib/gfx_delta.aeth --sysroot "$PWD" --backend llvm -O2 \
  --emit-obj -o "$OUT/delta.o"
cc -O2 -std=c11 -I runtime/surface -DADELTA_WITH_LZ4 -DADELTA_WITH_ZSTD \
  -c runtime/surface/delta_codec.c -o "$OUT/codec.o"
ar rcs "$OUT/libaether_delta.a" "$OUT/delta.o" "$OUT/codec.o"
python3 -B tests/surface/delta.py --compiler "$AETHC" --work-dir "$OUT/base"
python3 -B tests/surface/delta.py --compiler "$AETHC" --codecs both \
  --work-dir "$OUT/optional" --samples 101 --soak 8192
```

按需保留编译宏并在最终链接时加 `-llz4`、`-lzstd`。非默认安装位置可传 `--codec-include`、`--codec-lib`。可选 `--metal-sdk` 指向带 devicec 和 Metal 的 Graphics SDK。测试目录须为空。源码模式验证 LLVM、C 两后端，计时取 LLVM。SDK 模式直接链接指定包。测试用 C 主机计时依赖 POSIX。

`delta.json` 汇总各场景最近秩 P50/P95/P99，`samples.csv` 保存原始值。每组独立进程，预热一帧。计时覆盖编码、解码、确认，多窗口为四个各占四分之一像素的串行窗口之和。输入生成、逐像素核对及持续测试每 32 帧一次的上下文重建在计时外。对照为一次本地整图 memcpy。复制计数含显式像素复制与滚动搬移，排除头、矩形描述和压缩器内部复制。比较字节为请求跨度，含提前结束的比较。`adelta_stats` 读取 TX 提交后的完整计数。

进程峰值包含测试图像和对照缓冲。Darwin 的中断唤醒计数覆盖整次样本，缺失时汇总为 null。每秒 60 帧带宽由包长折算。场景是本地合成输入，低预算检查覆盖 4K 申请拒绝和共享模式，均未测量真实网络、移动设备或硬件视频编码。
