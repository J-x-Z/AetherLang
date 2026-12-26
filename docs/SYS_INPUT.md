# 原生输入批处理和队列

`aether-input` 将 AIN1 路由表编译为 C/C++ 头文件。生成的静态计划和分派函数配合 ABI 1 的 `ainput.h`、`libaether_input.a` 使用。宿主把平台事件转换为定长记录，提供单调时钟时间戳、目标代次和回调。运行时只复制记录，无需访问系统输入设备、窗口系统或剪贴板。

## 离线集成

将 `SDK` 设为本机解压目录。以下示例用同一个处理函数接收七类路由，实际应用可以分别实现。

~~~sh
work="$(mktemp -d)"
src="$SDK/examples"
[ -f "$src/input.aip" ] || src="$SDK/examples/surface"
"$SDK/bin/aether-input" check "$src/input.aip"
"$SDK/bin/aether-input" emit "$src/input.aip" --name demo --out "$work/input.generated.h"
cc -std=c11 -O2 -I "$SDK/include" -I "$work" "$src/input.c" \
   "$SDK/lib/libaether_input.a" -o "$work/client"
"$work/client"
~~~

预期输出为 `focus=77 dx=7 key_down=0 packets=5 calls=4`。宿主可直接调用 `ain_batch` 处理已有数组，或用 `ain_plan` 和 `ain_take` 自行分派。AetherLang 入口是 `stdlib/sys_input.aeth`，库仅需 libc。工具源码在 `tools/input/main.aeth`，生成和运行都无需网络。

## 路由表和事件

第一行 `AIN1 1500000` 指定 1.5 ms 的最大合并跨度，允许 0 到 1,000,000,000 ns，0 禁用合并。之后每种事件必须恰好出现一次，每条规则依次为事件、接收函数名和策略，例如 `relative pointer sum`。使用空白分隔，`#` 至行末为注释，文件上限 16 KiB。接收函数名及 `--name` 使用 ASCII 字母开头，后接字母或数字，最多 30 个字符。输出路径必须是新文件，生成失败不会覆盖已有文件。

相同接收函数名共享路由号，按首次出现顺序从 1 编号。`demo` 生成 `ain_demo_plan`、`ain_demo_handlers` 和 `ain_demo_dispatch`。例如路由 `pointer` 要求一个 `on_pointer` 回调。分派前检查所有回调非空，即使本轮没有对应事件。每次调用只合并相邻同路由的包，回调在消费线程同步执行，按原始顺序接收连续片段。调用结束后可立即复用 scratch。回调如需留存数据，应复制记录，勿重入同一队列的消费端或修改本次分派的计划、处理表及缓冲。

表内阶段名对应 `AIN_` 前缀常量。所有类型支持 `keep`，其他允许的策略如下。

| 事件 | 阶段 | 字段使用示例和可选策略 |
| --- | --- | --- |
| motion | UPDATE | 绝对位置 x、y，允许 latest |
| relative | UPDATE | 相对位移 x、y 和未加速位移 z、w，允许 sum |
| button | DOWN、UP | 指针按钮 code |
| key | DOWN、UP、REPEAT | 键码 code 与修饰键快照 modifiers |
| touch | BEGIN、UPDATE、END、CANCEL | stream 为触点编号，支持多个同时活动的触点 |
| tablet | ENTER、LEAVE、DOWN、UP、UPDATE、CANCEL | 工具 stream、坐标、压力与倾斜 |
| gamepad | DOWN、UP、UPDATE | code 指按钮或轴，x 携带轴值 |
| scroll | BEGIN、UPDATE、END、CANCEL | 像素及刻度增量，UPDATE 允许 sum |
| gesture | BEGIN、UPDATE、END、CANCEL | stream 标识手势，x、y、z、w 可携带平移、缩放与旋转 |
| text | COMMIT | UTF-8 文本 |
| ime | BEGIN、PREEDIT、COMMIT、DELETE、DONE、END、CANCEL | stream 标识组合，x、y 可携带光标、选区或删除范围 |
| focus | ENTER、LEAVE | 目标 surface、generation |
| cursor | ENTER、LEAVE、UPDATE | code 指光标形状，x、y 表示热点 |
| frame | DONE | 显式输入帧边界 |

提交前清零每个 `AINEvent`。surface 和 generation 应同时非零，全局事件可同时为零。device 标识输入源，stream 用于区分同设备的独立序列，零是合法值。四个有符号 64 位分量的单位、定点精度、坐标系和键码表由宿主定义。单位或坐标系变化时换 stream 或插入屏障。宿主负责按代次检查目标是否仍有效，维护按键状态、焦点与组合状态，必要时显式发出取消和释放。运行时按提交顺序转交每个边界，不根据时间戳重排或推断缺失的阶段。

仅 COMMIT 和 PREEDIT 可以携带文本。`length` 指示内联 UTF-8 字节数，最大 128，允许空串和内嵌 NUL。越界返回 AIN_RANGE，非法编码返回 AIN_FORMAT。长文本由宿主在完整 Unicode 标量之间切分，除末段外的非空分片标记 `AIN_MORE`。同一目标、设备、stream 和阶段的分片由一个生产者依序提交，接收方跨批次拼接后再生效。焦点变化或取消时由宿主结束相应组合。队列不会截断文本，也不会合并文本事件。

## 合并和回压

计划允许合并时，仍须为每条可合并事件显式设置 `AIN_MERGEABLE`。只处理同一次消费中相邻的 UPDATE，kind、surface、generation、device、stream、code 和 modifiers 必须完全相同。时间戳不得倒退，跨度从包内第一条计算。设置 `AIN_BARRIER` 可以让一条事件独立成包并阻断两侧合并。latest 保留最后一个完整样本，sum 逐分量精确相加，任一分量会溢出时另起新包。包中 first_ns 和 event.time_ns 是首尾时间戳，sources 为原始条数。窗口仅限制合并跨度，分派不会等待窗口结束。

- `ain_new` 在创建时分配队列和全部槽位，容量为 1 到 65536 的二次幂。每槽一个 224 字节事件，MPSC 另有 8 字节发布序号。消费缓冲由调用方提供，每个包 240 字节。入队、出队、合并与生成的分派代码没有逐事件堆分配。调用方负责回调自身的资源使用。
- `AIN_SERIAL` 用于同一线程，`AIN_SPSC` 为单生产者单消费者，`AIN_MPSC` 支持多生产者单消费者。不同队列独立。并发按成功预留的先后排序，MPSC 先复制再逆序发布，消费者不会越过尚未发布的预留。应让同一条有因果顺序的键盘或 IME 序列由同一生产者提交。跨生产者按键和焦点变化需由宿主协调。
- `ain_push` 只校验能放入队列的前缀。已经放入的数量由 accepted 返回。AIN_FULL 表示剩余事件需要稍后重试，保留未接收的尾部，不要重复提交已接收部分。AIN_BUSY 表示竞争导致本次没有前进。遇到非法记录返回负值，本次未接收任何记录。序号即将回绕时返回 AIN_LIMIT，排空后重建。
- `ain_take` 一次最多消费 max_input 条，输出数组必须至少有一个槽。AIN_EMPTY 表示当前为空，AIN_BUSY 表示队首先前预留尚未发布。AIN_FULL 表示已处理非空前缀，但下一个包放不下。生成的分派函数会先交付该前缀再返回 AIN_FULL，后续调用继续消费。按 consumed、packets、groups、merged 分别统计原始事件、包、连续路由段和省下的包数。直接调用 `ain_batch` 时先校验整个输入数组，遇到 AIN_FULL 用 consumed 推进源指针。
- 调用期间输入、输出、计数器和计划不得重叠或被其他线程修改。应在生产者与消费者均停下后调用 `ain_stats` 和 `ain_drop`。reserved_bytes 是逻辑队列存储大小，不含分配器开销和对齐余量。未排空时销毁返回 AIN_BUSY 并保留队列。

## 验收与测量

在仓库根目录运行，工作目录应为空且位于 SDK 外。测试需要 Python 3、C/C++ 编译器、POSIX 线程和单调时钟。源码模式还需要自举编译器和 ar。

~~~sh
python3 -B tests/surface/input.py --compiler "$AETHC" --work-dir "$work/source"
python3 -B tests/surface/input.py --sdk "$SDK" --work-dir "$work/sdk"
~~~

源码模式用 C 和 LLVM 后端分别编译库与工具，并检查生成文件逐字节一致。SDK 模式直接使用包内工具、示例、头文件和库。默认每个生产者提交 524288 个事件，`--events` 可指定 4096 到 16777216 之间的 128 的倍数，`--quick` 使用 4096。每种队列都分别运行全 keep 路由和示例路由，SPSC 和 MPSC 在消费开始前刻意填满队列。MPSC 使用 4 条生产线程。每个源序列都核对按键顺序、定位、相对累计和帧边界。

`commands.json` 记录实际命令，`input.json` 汇总吞吐、回压、竞争、峰值进程驻留内存和延迟。每 128 条事件轮换一个采样位置，原始单调时间戳保存在各后端目录中的 CSV。macOS 使用 CLOCK_UPTIME_RAW，其他 POSIX 测试主机使用 CLOCK_MONOTONIC。从构造一批 16 条事件之前计到回调检查采样包时，包含排队、重试、调度和校验开销。使用可复现的合成输入与真实 CPU 线程，测量范围止于宿主回调，不包括硬件采样、系统事件转发和屏幕显示。
