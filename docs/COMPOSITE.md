# 从同一份 Core 到可调用的复合内核

AC1 的输入是一个独立 Core 模块和一张逐元素计算图。Aether 自举编译器先检查模块并导出带类型的表达式。原生 `aether-codegen` 做受限等式饱和、融合和指令选择。`aether-opt` 在构建机上生成并验证多个实现，测量每种输入规模下的内核、传输和整图，调用 Aether 写的规划器，最后把选中的实现、调度表和通用实现一起链接。宿主只需要原生库及所选设备驱动。Python 3 用于离线编排和独立参考，不参与应用运行。整个过程可离线完成。

## 第一次运行

从独立 SDK 根目录执行。使用与本机匹配的 LLVM 21、22 或 23，含 clang、opt、llvm-objdump 和 llvm-ar。可通过 `AETHER_LLVM_PREFIX` 指定前缀。选一个新的、可写的工作目录。日用开发包中的对应目录为 `composite/`。

~~~sh
set -e
work=$(mktemp -d)
bin/aether-opt hardware-info --json
bin/aether-opt backends --json
bin/aether-opt tune examples/composite/pixels.aeth --functions swizzle,blend \
  --sizes 17,4097 --symbol demo --backends llvm,c,direct-llvm,isa \
  --rounds 7 --warmup 2 --cache "$work/cache" --database "$work/trials" \
  -o "$work/model"
bin/aether-opt explain "$work/model" --shape 4097
extra=
if [ "$(uname -s)" = Linux ]; then extra=-ldl; fi
bin/aether-cc -std=c11 -O2 -I include -I "$work/model" examples/composite/client.c \
  "$work/model/libdemo.a" lib/libaether_composite.a -lm $extra -o "$work/client"
"$work/client"
~~~

示例先对调像素的红蓝字节，再逐字节求向下取整的均值。独立 C 调用方按通道重算并检查 4097 个像素，包括原地写回。`report.json` 保存候选、淘汰原因、表达式图、编译器身份、验证结果、原始样本和最终执行对照。`commands.jsonl` 是本机命令记录，分享前留意本机路径。生成目录还含优化前后 IR、指令文本、反汇编及实际入选的目标库。`inspect-ir` 只生成图，`verify` 做编译和差分，`tune` 和 `build` 均产生完整模型。可用 `--json` 读取结果。

## 表达式与图的边界

- 每个入口接受两个相同类型的标量，产生一个同类型标量。`u32` 使用模 2³² 加减乘、位运算、常量 0 至 31 的移位。`f32` 使用逐操作舍入的加减乘。禁用隐式快速数学。位运算不适用于浮点。当前不接收调用、可见副作用、可变状态、外部模块、任意控制流或用户指针。
- `--functions f,g` 表示 `g(f(x,y),y)`。`--graph examples/composite/fanout.json` 展示分叉和汇合。每个节点的 `x` 和 `y` 可引用外部同名数组或更早节点的零起始下标。最后一个结果为唯一输出。孤立节点、前向引用和未知字段报错。最多 128 个节点。`no_fuse` 可阻止融合。
- `llvm` 与 `c` 走常规自举后端。`direct-llvm` 走专用 LLVM IR。`isa` 使用自主指令选择、寄存器分配和平台汇编器。`clang`、`rust` 是同图的原生对照。`wasm` 需要 wasm-ld 和 Node，单独执行差分，不进入本机函数指针表。参考解释器读原始检查树，不复用优化后的表达式。
- `metal`、`vulkan` 需要包含设备编译器和驱动的开发包，独立 SDK 可加 `--bin-dir /path/to/kit`。U32 精确比较，浮点设备候选须显式提供 `--ulp N`，且仍需通过相应误差检查。差分通过仅表明已测输入满足契约。查阅 [设备边界](COMPOSITE_DEVICE.md)、[ARM64](COMPOSITE_ARM.md)、[x86-64](COMPOSITE_X86.md) 和 [代数规则](COMPOSITE_EGRAPH.md)。

## 选型、复验与回退

`--require-all` 要求指定的各后端分别具备通过验证的单节点实现。`--pin metal,vulkan,isa,llvm` 可配合上述四节点图固定每个节点，并关闭跨节点融合。须将所列后端加入 `--backends`。指定不存在或未验证的实现会失败。LLVM 单节点回退始终需要通过验证。`--search` 扩展向量宽度等候选，`--budget` 限制试编译数。`--level O2` 可调整普通优化等级。`--offset 1` 覆盖非自然对齐的主机输入。

按 `--metric p50`、`p95` 或 `p99` 计算成本。默认按串行总延迟，计入复制、读回和同步。可选内存、吞吐、组合、实时或确定性目标。实时需要 `--deadline` 纳秒。默认滞回为 30000 ppm。`--memory` 约束校准规模与图缓冲，不包括驱动、编译器进程和宿主运行时开销。小图精确枚举，大图限宽搜索。`execution` 是实际链接后整图与通用版的计时，区别于 `plan.totals` 估计。设备频率、温度、能耗与物理呈现均不能由这些计时推断。细节见[规划器](COMPOSITE_PLAN.md)及[宿主能力](COMPOSITE_HOST.md)。

~~~sh
bin/aether-opt profiles --database "$work/trials" --export "$work/times.json"
bin/aether-opt profiles --database "$work/restored" --import "$work/times.json"
bin/aether-opt build examples/composite/pixels.aeth --functions swizzle,blend \
  --sizes 17,4097 --symbol demo --backends llvm,c,direct-llvm,isa \
  --rounds 7 --warmup 2 --cache "$work/cache" --database "$work/restored" \
  --offline-match -o "$work/replay"
~~~

只导入可信的测量数据。导入时复核条件摘要、原始计时与分位。可执行对象缓存独立存放，仅限可信本地目录。硬件、工具及其版本、源码、图、精度、布局和校准条件必须匹配。`--offline-match` 缺测即停，仍验证候选和链接结果。`--refresh` 重新测量，保留历史观察值。设备负载变化后建议重测。

[ac_bundle.h](../runtime/composite/ac_bundle.h) 定义固定形状句柄。`acb_open` 选择计划并申请工作缓冲，`acb_run` 同步运行，`acb_stats` 返回计数。每个会话串行使用，静态表应持续有效。`acb_selection` 返回 1 起始的选中表项，0 代表通用实现并附原因。未知形状、主机不符或设备不可用时允许回退。禁用设备用 `ACB_CPU_ONLY`，强制基线用 `ACB_PORTABLE`，禁止回退用 `ACB_REQUIRE_MATCH`。不同时设置后两者。最后调用 `acb_close`。模型和通用实现均面向构建目标 ABI。跨架构使用须重新编译。

## 字节重排的验证和成本

`direct-llvm` 对纯 `u32` 图逐位追踪来源。若每个结果字节的八个位都来自同一输入的完整字节且顺序不变，向量段可降为 `shufflevector`。允许重复通道。跨输入拼接、未知进位、改变单个位的表达式仍走原路径。字节序由目标布局决定，尾部使用原标量表达式，保持单字节对齐及精确原地操作契约。

在 M4 上用 LLVM 23.1.8 运行 `pixels.aeth` 的 `swizzle`，4 路生成 `tbl.16b`。同一个链接库交错比较通用与所选整图，预热 8 轮、采样 51 轮，以下为每次调用的 P50 纳秒。单像素时保留通用代码。该测量只覆盖主机内存，不含图形提交、回传或最终显示。

| 像素 | 1 | 15 | 17 | 250 | 4096 | 4097 | 62500 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 通用 | 5.10 | 8.46 | 6.28 | 29.74 | 489.56 | 491.67 | 7708 |
| 选中 | 5.10 | 6.98 | 6.27 | 23.38 | 333.31 | 322.20 | 5042 |

~~~sh
bin/aether-opt tune examples/composite/pixels.aeth --functions swizzle \
  --sizes 1,15,17,250,4096,4097,62500 --symbol convert \
  --backends llvm,direct-llvm,isa --budget 4 --require-all \
  --rounds 51 --warmup 8 -o "$work/words"
~~~

仓库内 `python3 -B tests/composite/permutation.py --sdk "$sdk" --work-dir "$work/perm"` 独立计算两个输入各 24 种排列、重复通道和反例，比较前后哨兵、偏移、尾部与原地写入。M4 上 LLVM 21.1.8、22.1.8、23.1.8 各自的 O0/O2/O3 均通过，每个优化等级 5700 次非空调用。大端仅验证掩码。

Cocoa-Way 的独立客户端按旧、新、新、旧的次序复测原地转换。每批 64 次、每次 62500 像素，旧 AC1 与同轮 C/NEON 的批次中位数为 434125 和 248958 纳秒。两轮新 AC1 为 248875、248917 纳秒，对应 C 为 248917、249000 纳秒。新 ACB 中位耗时仍高约 1%。热缓存下两种内核已接近，未观察到稳定反超。
