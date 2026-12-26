# 数学、量子与异构调度验收

自 0.3.1 起，桌面发行包包含原生请求、等价检查与状态向量调度。使用 0.3.3 可从[安装示例](../README.zh-CN.md)开始。下文保留各轮实测的版本和环境。原生运行无需 Python。macOS 和 Linux 的安装器、MCP、部分外部 SDK 及历史测试仍使用 Python。

`0.4.0-dev` 的[张量与线性求解](TENSOR04.md)、[训练和推理](LEARNING04.md)、[编译与推理性能](PROFILE04.md)和[异构计算](HETERO04.md)各有独立复验入口。下文 `native_math.sh` 的历史测量未覆盖这些新增接口。

## 在一个新目录复现

在 macOS 或 glibc Linux 上，用 `AETHC_SEED` 指定与检出版本匹配、含 LLVM 后端的种子编译器，默认从 `PATH` 查找 `aethc`。另备 Clang、系统 C 开发文件和 POSIX shell。测试断言另外使用 Git、jq、shasum 和常见系统工具。从源码仓库根目录执行，`$WORK` 应指向已有的可写目录。选择 quick 或 full 之一。这里用外置工作卷举例。

~~~sh
export WORK=/Volumes/WINDOWS/work/aetherlang-upgrade-work
sh tests/native_math.sh quick "$WORK/math-quick"
sh tests/native_math.sh full  "$WORK/math-full"
~~~

- **quick** 完成两代自举、C 与 LLVM 固定点、16 组拟合和 ABI 检查、等价反例、进程内量子请求、CPU 工作组故障注入、调度和独立 FileVeil 输入。完全不需要 GPU。默认不运行外部研究脚本。
- **full** 改为同进程 2,048 轮故障压力、分级校准、交叉区间加密、独立留出集和 22q FP64 对照。实际使用已构建且可用的设备。在 Apple Silicon 上使用 Metal，Vulkan 需 glslc、头文件与加载库，macOS 用 MoltenVK。设置 `AETHER_TEST_DEVICES="metal vulkan" AETHER_REQUIRE_DEVICES=1` 可要求两条路径均成功。只测 Metal 时设为 `metal`。代码和测试会明确报错或记录跳过原因。
- Linux NVIDIA 机可设 `AETHER_TEST_DEVICES="cuda vulkan"`，指定 `AETHER_CUDA_CLANG`（启用 NVPTX 的 Clang）、`CUDA_INCLUDE`（含 cuda.h）和必要的 `CUDA_LIBRARY`。指定 `VULKAN_INCLUDE`、`VULKAN_LIBRARY` 可覆盖 Vulkan 路径。配置 `CUDA_VISIBLE_DEVICES` 选择第一块可见卡。构建依赖与实际运行情况见[设备说明](DEVICE_KERNEL.md)。
- 外部消费者可加 `PLYRA_TREE=/path/to/plyra-mobile GODOT4=/path/to/godot` 验证公开的 ARM64 预览，或只加 `PLYRA_FIELD=/path/to/native/field` 和同一个 Godot 4.8 测试原生模块。只读访问源码和 SDK。
- 独立 FileVeil 实验用 `FV_TREE`、`AETHER_BIN` 和可选 `FV_METAL=1`，详见下文。只有显式选择这个外部实验才运行其中的历史 Python 脚本。
- **独立上限测试** 在至少有 512 MiB 可用内存和 100 MiB 可用磁盘空间的小端主机上执行 `sh tests/native_limits.sh "$WORK/math-quick/sdk/bin" "$WORK/math-limits"`。也可以将第一个参数替换为已解压的开发工具目录。它逐字节检查 22q 纯态、22q 终态计数和 8q 密度矩阵，再验证各自多一位时的拒绝与输出保护。

每次使用新目录。入口把源码提交、工具版本、种子和连续自举摘要记录在 `matrix.json`，并分别保存 `equivalence.jsonl`、`fit/`、`abi/`、`runtime.json`、`reference-*.jsonl`、`schedule/{raw,calibration.jsonl,holdout.jsonl,summary.json}` 和 `fileveil/fileveil.json`。失败时保留已有文件和分步日志。故障注入用编译生成的 CPU 工作组，和真实 GPU 测量分开。

## 直接使用

只构建工具时无需测试依赖。已有验收目录可以直接使用其 `sdk/bin`，省去重复构建。本地开发目录的 `bin/aethc` 指向同目录的 `aethc-native`，构建后无需保留种子。源码标准库和可选检查器仍链接到仓库，移动仓库后需要重新生成。POSIX 发行包的 `aethc` 仍为 Rust 种子。仅有 C 后端种子时，给下方构建命令加上 `AETHER_SEED_BACKEND=c`。不会切换用户原有的安装。

~~~sh
sh scripts/build_native_sdk.sh "$WORK/math-sdk"
export PATH="$WORK/math-sdk/bin:$PATH"
aethc-native build examples/math/fit.aeth --sysroot "$PWD" --backend llvm -O2 -o "$WORK/fit"
"$WORK/fit"

jxz qisa build examples/math/phase.aeth "$WORK/phase.aqi" 0.7 0.2
jxz qisa observe cpu "$WORK/phase.aqi" examples/math/phase.json
jxz qisa fold-bound "$WORK/phase.aqi" "$WORK/folded.aqi"
jxz equiv unitary "$WORK/phase.aqi" "$WORK/folded.aqi" absolute
jxz equiv process "$WORK/phase.aqi" "$WORK/folded.aqi"
jxz qisa schedule run auto "$WORK/folded.aqi" fp32 "$WORK/state.f32" --checksum sha256
aether-qplugins run native examples/math/native.json --binary "$WORK/feedback.u64"
~~~

上例首次运行没有校准表，预期选 CPU 并返回 `uncalibrated_cpu`。下文说明如何让程序在已测设备之间选择。

`jxz` 和原生设备打包器先采用明确的 `AETHER_*` 工具设置，再查实际安装目录里的同版本程序，独立安装时才查 PATH。可执行文件路径允许空格。第三方量子框架的包管理、环境与调用协议见[插件接口](QUANTUM_PLUGINS.md)。

## 数学和观察边界

[类型、形状和所有权表](MATH.md)对应编译器和标准库落点。经典拟合通过 `tensor` 和 `autodiff` 计算平方损失，每步分别对照 `20(w−2)` 和 `10(b+0.5)` 两个偏导。没有量子输入、队列或运行时依赖。稀疏扩散、量化推理和矩阵乘法参见[计算负载](../tests/regressions/compute/applications.aeth)。

相位程序从零态开始，顺序施加 RY(θ)、CX、RZ(φ)、RZ(0.125)，在首次挂起前定义可观察量。量子位 0 是基索引最低位。XX 期望等于 `sin(θ) cos(φ+0.125)`，参数平移结果逐项对照解析导数。[张量网络](../examples/math/network.aeth)显式构造 COPY 张量，检查全部四个复振幅，单个中间张量占 64 字节。测量随机样本没有路径导数。这里对实参数上的实值期望求导，复数收缩的共轭由调用者明确选择，不提供通用复变量反向传播。

`fold-bound` 只处理已绑定的静态前缀。必须有显式挂起边界，连续同轴同目标旋转的角度和可精确表示，折叠前后均须通过 QISA 校验。保留旧参数槽、追加合并常量、迁移后续跳转，拒绝重新进入被改写前缀的路径。结果仅在该组绑定下成立。对原图求导或重新绑定后重新折叠。FP32 和 FP64 的门矩阵与归约可能有各自的舍入误差。

## 可重放的等价检查

~~~sh
jxz equiv poly 'x 1 + x 1 - *' 'x x * 1 -'
jxz equiv int -12 12 'x x +' '2 x *'
# 这条应返回 1。在 x 为 0 时，x / x 没有定义。
jxz equiv rational -1 1 3 'x x /' 1
jxz equiv field 5 'x x * x * x * x *' x
jxz equiv tensor '[1,2]' '[1,2.000000001]' approx 1e-12 1e-9
jxz equiv histogram '[500000,500000]' '[500300,499700]' 1000000 0.02 0.99 731
~~~

命令的退出码 0 表示在所声明范围内通过，1 表示找到反例，2 表示证据不足或请求无效。JSON 含域、假设、方法、误差、范围、种子、重放参数和反例。回归目录保存触发输入。运行相对路径重放命令时应进入对应输出目录。ABI 预言机单独检查 C 字段偏移、双向按值传递和可见事件顺序。把两次外部写入颠倒，即使返回值不变也应失败。

| 入口 | 库函数和判断范围 |
| --- | --- |
| poly | `equiv_exact::eq_polynomial` 规范化单变量整数多项式，最高 16 次。系数完全一致才返回 proved。溢出或不能支持的除法给出 insufficient。 |
| int、rational、field | `eq_enumerate` 按后缀表达式求值，比较数值与可观察错误。含端点的区间最多 4,096 项。有理数分母固定。素域枚举全部剩余类。成功为 exhaustive。 |
| tensor | `equivalence::eq_tensor` 按逻辑行序比较至多四维的实张量。strict 和 replay 比较 IEEE 位，包括零的符号与 NaN 载荷。replay 依赖调用者提供相同算法、输入和随机流。approx 使用绝对误差加相对误差乘较大模长。成对 NaN 的近似距离不可判定，同号无穷大相等。成功为 numerical。 |
| histogram | `eq_histograms` 按事前声明的每组样本数、分类和总变差界检查。假设各组内部独立同分布。两组每个桶使用同时覆盖的 Hoeffding 区间。置信上界严格小于界值才是 statistical，下界超过界值为 counterexample，交叠为 insufficient。 |
| unitary | `equiv_quantum::eq_unitary` 以计算基演化逐列比较。默认全列，显式列数仅覆盖选中输入。absolute 保留相位，phase 只对孤立算子允许整个矩阵共用一个全局相位，controlled 另加高位控制。RZ(2π) 加控制后相位差可见。最多 22 个参与比较的比特，另受列数和工作量限制。 |
| process | `equiv_process::eq_process` 枚举闭合零态程序的可达分支，比较测量顺序、位、条件与联合概率、反馈和挂起时刻。复位对隐藏结果取迹。最多 6q，超过步数、外部等待或主机所有权转移时返回 insufficient。 |
| channel | `eq_channel` 比较单量子位 Kraus 通道的归一化 Choi 矩阵。只有对角统计一致的去相干通道仍可被区分。 |

以上能力都在 AetherLang 标准库中，没有通用证明器依赖。数值结果的证据范围只覆盖所给输入和容差。

## 校准与自动选择

只在打算使用加速器时构建对应的可选驱动。以下示例校准同一个无测量前缀的完整状态读回。需要真机支持，CPU 用法省略 Metal 两行即可。先为常用负载各自测量，再用原生工具合成表。

~~~sh
bin="$WORK/math-sdk/bin"
sh scripts/build_device_provider.sh metal "$bin" "$WORK/build-metal"
jxz qisa schedule bench cpu "$WORK/folded.aqi" fp32 --repeat 21 >"$WORK/cpu.json"
jxz qisa schedule bench metal "$WORK/folded.aqi" fp32 --repeat 21 >"$WORK/metal.json"
jxz qisa schedule cache "$WORK/costs.json" "$WORK/cpu.json" "$WORK/metal.json"
jxz qisa schedule run auto "$WORK/folded.aqi" fp32 "$WORK/selected.f32" --cache "$WORK/costs.json" --checksum sha256
~~~

- **输入** 只执行第一个显式挂起点之前的已验证静态幺正前缀。后续反馈和测量交给 `jxz qisa sample` 或原生请求接口。需要 FP64 时使用已有 CPU 模拟器。这里必须显式选择 fp32，门矩阵在计划构建时舍入到单精度。独立任务从 `item mod 2^n` 对应的基态开始，批次之间无共享量子态。
- **输出** 默认为按任务和基索引排列的实虚交错 f32。指定 `--shots 4096 --axis 0 --seed 731` 切换为每个任务两个 u64 计数，省略轴时取最高位。二进制是宿主字节序。本轮设备均为小端。采样路径读回部分概率，在主机以相同顺序求和，检查归一化并使用同一计数器随机流。只有 bench 在计时后额外下载和比较最终状态。CPU FP64、原生请求和设备采样各有独立的精度及随机流契约。
- **预算** `--budget-mib` 默认 512，上限 4096。主机副本、设备数组、部分概率、控制字、对齐和可选暂存进入估算。bench 为参考结果另留空间。实际分配还受队列和实时余量约束。可用量未知和已耗尽分别记录。设备驱动内部缓存不在队列计量中。计划最多 254 个门、1024 个批项和 16,777,216 次合计采样。32 位字节偏移和工作组分块会限制并发规模。22q 是常规验收点。28q 单份状态就需要 2 GiB，能生成计划并不保证设备或预算能运行。
- **缓存** `schedule cache` 只接收成功的、固定后端的 bench JSON，复算 p50、p95、冷启动、样本数和提交计数，核对工作量与设备指纹，不接受自动选择产生的记录。相同设备和负载的重复项会报错。使用可信的本机测量。摘要与一致性检查不能认证任意外部数据。未通过检查时保留旧表。
- **选择** 只比较匹配算法版本、精度、层数、旋转和受控门计数、批大小、驻留方式、读出轴与采样数的点。精确规模缺失时，仅在两侧各不超过两比特的实测点之间按振幅数线性插值。设备、驱动、主机、可执行文件、提供程序和 ADK1 哈希参与指纹。先看缓存中的最低估计，仅对可能胜出的设备付出初始化费用，最终必须核对实际指纹。未校准时优先 CPU，设备不可用或内存不足会给出原因。运行后失败不会换设备重放。
- **目标** `--prefer latency` 以热态 p95 估计延迟，`--prefer throughput` 用 p50。冷态包含第一次分配、执行及设备初始化。bench 的 `--scope warm` 排除初始化，`--work resident` 重用缓冲区和系数，每轮仍从规定基态开始。可用 `--previous metal` 保留在最快估值 10% 以内的上次选择。负载是调用者通过 `--cpu-load`、`--metal-load`、`--vulkan-load`、`--cuda-load` 提供的繁忙百分比，默认 0。100 表示不可用。这里没有常驻采集器。
- **计时** `samples[0]` 为首次执行，其余为热态。端到端时间覆盖分配、上传、提交、等待、读回和必要的采样。初始化、计划、设备编译、读表、身份核验、探测、选择、销毁、校验与输出另计。队列和 GPU 时间可能与等待重叠，不能相加。缺少可靠的驱动计时或每任务能耗时写 null。传输量是 API 读写的逻辑字节，统一内存的页面调度未折算成物理带宽。Metal 使用 [命令缓冲区时间戳](https://developer.apple.com/documentation/metal/mtlcommandbuffer/gpustarttime)，Vulkan 在支持时使用 [timestamp queries](https://docs.vulkan.org/samples/latest/samples/api/timestamp_queries/README.html)，CUDA 使用 [驱动事件](https://docs.nvidia.com/cuda/cuda-driver-api/group__CUDA__EVENT.html)。

## 外部验证与可移植输入

`tests/fileveil/run.sh` 默认生成拟合的 LLVM IR、编译清单、期望结果、原生 SHA-256 和可选 OpenSSL FFI 已知答案、编号容量与噪声计算。用 `FV_WORKFLOW` 指向本次 schedule 目录时，检查实际传入的 AQI、执行器写出的状态摘要、全分量比较和原始程序的一致性。没有发行键、隐式注入或常驻 GPU 服务。

~~~sh
AETHER_BIN="$WORK/math-quick/sdk/bin" FV_WORKFLOW="$WORK/math-quick/schedule" sh tests/fileveil/run.sh "$WORK/independent"
~~~

完整外部实验依赖原始的 `work/aether-ip-20261215` 归档、对应日用 SDK、FileVeil 二进制与 LLVM pass。提供 `FV_TREE` 和 `AETHER_BIN` 后按[固定摘要](../tests/fileveil/reference.sh)校验并复制到隔离目录复验，`FV_OTHER_BINS` 以冒号分隔其他可信 SDK。可选 `FV_METAL=1` 启用实机成本测量。缺少环境时只交付独立输入，外部归属列为未核验。编号、签名、纠错和读出策略均由外部项目持有。

公开消费者可独立运行以下检查。最后一个可选参数指向公开预览器已生成的同版本对照目录。带上它时五个文件都须逐字节相同。默认只启动 Godot 无界面加载器。设置 `PLYRA_SCENE=1` 还会从生成的启动脚本运行主场景，120 帧后退出。测试使用独立 HOME，不验证真实触屏或外部桌面服务。

~~~sh
PLYRA_SCENE=1 AETHC=/path/to/released/aethc sh tests/plyra_preview.sh /path/to/plyra-mobile /path/to/godot "$WORK/mobile-test"
~~~

## 2026-12-16 实测

本轮从已发布源码 `3559747` 升级，在干净的 `6bc4cb893f0d1c0867cb2382a9da7402d61b8cf0` 完成首次完整验收。宿主为 Apple M4、Darwin 27.2 arm64、Apple Clang 21.0.0、Aether 0.3.0 种子，生成 PTX 使用带 NVPTX 的 LLVM 21。默认种子 731。[本轮结果摘要](results/math-2026-12-16.json)保留工具摘要、原始驱动标识及固定的实验参数。

### 编译、故障和应用

- 0.3.0 已可直接用 `jxz qisa` 运行模拟。其设备打包和附加框架入口仍使用 Python。开发树用 Aether 生成 ADK1、执行本地 JSON 请求、验证和调度计算。在专用目录里放置遇调用就报错的 SDK 适配器，验证原生反馈、纯态、密度矩阵和 22 种非法输入均未调用它。4,096 次反馈的桶计数为 `[2098,1998,0,0]`，与独立运行编译后 AQI 一致。
- 连续两代自举输出 C 和 LLVM IR 各自逐字节相同。Rust 种子与自举编译器 × 两个后端 × O0 至 O3 的 16 组拟合逐位一致。48 步后斜率 2，截距 −0.49999999999999822，损失 1.58×10⁻²⁹。每组 ABI 对照独立 C11 实现，逐一检查 11 项布局和 17 个输入。交换事件顺序能触发反例，只提供 9 个输入的预算得到证据不足。精确计算另测 6,084 对有理数和 250 个逆元。
- 相位程序用 θ=0.7、φ=0.2，XX=0.61049335928007054，梯度为 (0.724803254372842, −0.20570436753947227)。AQI 从 18 条、488 字节变成 17 条、472 字节。FP64 全算子和事件树最大绝对差分别为 6.94×10⁻¹⁸ 和 2.50×10⁻¹⁶。FP32 八个实分量的最大差为 1.20×10⁻⁷ 以内。张量网络最大复振幅差平方在折叠前为 4.82×10⁻³⁵ 以内，折叠后为 0。控制 RZ(2π) 使差值从约 2.45×10⁻¹⁶ 变为 2。只比最终计数无法发现两个测量顺序或时间分箱的反例。
- 102 项记录包含 1 项精确证明、19 项穷举、24 项数值和 1 项统计通过，另有 30 项反例与 27 项证据不足。两类非通过结果均按预期逐一断言。没有从部分列、抽样或超预算结果推导全域等价。
- 修复两个等待者可能重复收割同一事件的问题，重复释放、过期取消和越界取消均拒绝。设备出错后保留首个状态，收割后可回收资源，不自动重放。第 64 个门触发范数错误时，有效门数停在 63。1q 和 17q 案例分别计费 67 和 99 个指令周期，和各自成功路径一致。同进程 CPU 参考工作组 61.536 秒内完成 6,144 次、取消 2,048 次、恢复 2,047 次，无重复完成。队列峰值 5,024 字节，进程峰值 RSS 4,653,056 字节，稳定期最小和最大 RSS 均为 3,342,336 字节。这次故障注入不证明实机驱动数日运行稳定。
- 22q、64 MiB 队列、68 MiB 余量、64 条指令、一次采样和两个桶时，预检及执行均选 512 条带。队列峰值 34,946,180 字节。Metal 与 Vulkan 的稀疏扩散等应用各提交 125 次，退出前队列均无保留分配。
- [Plyra Mobile 的公开预览器](https://github.com/J-x-Z/plyra-mobile/blob/081e47e274e47f098aa0c5f3c9ef5e1f475bbdf2/tools/mobile/preview.py#L44-L79)用 Python 编排构建。[壁纸采样](https://github.com/J-x-Z/plyra-mobile/blob/081e47e274e47f098aa0c5f3c9ef5e1f475bbdf2/prototypes/mobile-shell/native/field/veil.aeth#L130)由 Aether 编译为 CPU 本机代码。使用同版已发布 SDK、Apple 工具链和 Godot 4.8，限制 PATH 的替代构建与原命令生成的五个文件逐字节相同。196 个文件的 PCK 能加载原扩展，4 至 14q 共 87 次观测，3 和 15 被拒绝。此范围来自该应用。另用解压后的开发包启动 120 帧无界面主场景，得到 `MOBILE_SHELL_READY`。PCK 仍包含 Linux 系统服务脚本，未验收整套 Linux 桌面或触屏。

### 打包器开销

用 0.3.0 的同一个 `devicec` 把 `examples/device/add.aeth` 打为 Metal ADK1。比较已发布的 Python 3.14.8 脚本和解压出的 Aether 可执行文件。两边先各运行一次，再交替测量各 11 次空缓存和 11 次缓存命中。时钟从启动打包进程前到等待其退出为止。所有 1,432 字节的工件逐字节一致。

| 计时范围 | 已发布 p50 / p95 | 原生 p50 / p95 |
| --- | ---: | ---: |
| 新缓存目录 | 42.219 / 50.456 ms | 5.249 / 8.309 ms |
| 已有缓存命中 | 41.633 / 43.009 ms | 5.158 / 6.128 ms |

另用 `/usr/bin/time -l` 各采一次缓存命中，最大 RSS 从 25,100,288 降至 1,884,160 字节。入口文件从 5,662 字节的脚本变为 69,288 字节的可执行文件，脚本大小没有计入解释器。此结果只覆盖短内核编译打包，不反映 GPU 执行或整套桌面帧率。

### 同机 FP32 调度

Metal 与 MoltenVK 共用 M4 GPU。每个测量运行相同输入、门序和读出，固定后端无回退。6 至 22q 先按偶数扫描 6 类负载，围绕交叉区间补测 8 个组合，共 186 个固定后端记录。下表为单项浅电路 12 门、全状态读回的热态 p50 / p95，单位毫秒。6 和 16q 重复 21 次，22q 重复 9 次，另各有一次冷测。

| 规模 | CPU | Metal | Vulkan |
| --- | ---: | ---: | ---: |
| 6q | 0.000583 / 0.000625 | 0.522 / 0.779 | 0.781 / 1.017 |
| 16q | 0.567 / 0.586 | 0.747 / 1.047 | 0.807 / 1.203 |
| 22q | 36.583 / 37.162 | 9.789 / 10.330 | 11.497 / 12.000 |

本轮单项首次交叉区间在 16 至 18q，批量、深电路和混合门在 14 至 16q。22q 热态每秒约 27、102、87 个状态，含初始化和选择的冷测分别为 38.07、45.61、27.43 ms。每次 GPU 提交一批指令，逻辑上传 4,640 字节，读回 33,554,432 字节。Metal 和 Vulkan 队列峰值分别为 33,636,352 和 33,567,296 字节，进程 RSS 峰值分别为 118,226,944 和 126,517,248 字节。没有可靠的逐任务能耗数据。实测区间随设备和工作负载变化，未固化为策略阈值。

留出集使用不同的电路参数。60 项中 CPU、Metal、Vulkan 各选 34、16、10 次。固定测量中，所选后端比最优慢的有 9 项，全部出现在 42 项热吞吐中。6 项热延迟、12 项含初始化的冷延迟均选择了该次固定测量最优后端。自动路径重跑时 30/60 慢于各自最佳固定实测，包含运行波动。汇总时按目标分组，不把独立测量的差当成策略本身的损耗。

- 7q 单项选择 CPU，热态自动 1.125 µs，固定 CPU 1.208 µs。19q 单项选择 Metal，热态自动 0.985 ms，固定 Metal 1.059 ms，固定 CPU 4.629 ms。后者第一次调用含初始化要 34.98 ms，远高于固定 CPU 的 4.94 ms。
- 选错最严重的是驻留 19q，固定 Metal 1.721 ms 对 Vulkan 1.006 ms，慢 70.98%。自动重跑用了 1.174 ms。实际重跑最差是冷态 16q 采样，即使都选 CPU，自动路径仍多花了 33.85%。
- 单独选择耗时中位数为 292 ns，身份校验、加载成本表和设备探测的中位数分别为 239、249、3.125 µs。选择 GPU 可能额外花几十毫秒初始化。短任务应复用测量或固定 CPU。
- 单独的 22q FP64 参考检查覆盖全部 4,194,304 个复振幅。10 门稀疏电路、22 与 48 门全非零电路分层比较，每个设备各跑两次。跨设备最坏实虚分量差分别为 5.38×10⁻⁸、4.76×10⁻¹⁰、5.58×10⁻¹⁰ 以内。48 门时范数偏差 ≤4.44×10⁻⁷，概率 L1 ≤4.69×10⁻⁷，X、Z 期望差分别 ≤4.44×10⁻⁷ 和 1.69×10⁻⁹，部分概率归约误差 ≤2.23×10⁻⁷。各层均使用相同的[预设误差检查](../tests/regressions/math/sv_cases.aeth)。

### 解压后重测

本机打包复现命令如下。它额外需要仓库固定的 Rust、Python 3、LLVM 21、glslc 和 MoltenVK，使用已提交的源码。仅测试开发树的原生量子工具时可以用上面的 shell 构建入口。

~~~sh
python3 -B scripts/package.py --output "$WORK/math-posix" --work-dir "$WORK/math-package-build" \
  --bundle-vulkan --vulkan-include /opt/homebrew/include --vulkan-library /opt/homebrew/lib/libMoltenVK.dylib
AETHER_TEST_DEVICES="metal vulkan" AETHER_REQUIRE_DEVICES=1 SV_TEST_VARIANT=4 \
  AETHC="$WORK/math-posix/aethc-native" sh tests/schedule/run.sh full "$WORK/math-posix" "$WORK/math-package-run"
AETHER_BIN="$WORK/math-posix" FV_WORKFLOW="$WORK/math-package-run" \
  sh tests/fileveil/run.sh "$WORK/math-package-results"
~~~

`727e1f6` 将实测选择接到消费者验证入口，同时保留未校准回归。macOS arm64 本地包的 C 后端和 LLVM 后端各通过 144 项自举检查。解压到带空格和非 ASCII 字符的路径，239 个文件的 SHA-256 均匹配。该包沿用开发分支的版本号 0.3.0，可用 `manifest.json` 的 `source_commit` 与已发布包区分。种子依赖 Homebrew LLVM 21，打包的 Vulkan 适配器使用 MoltenVK。验证未改日用安装。

在找不到 python 和 python3 的 PATH 中重跑同一批 60 个留出输入。独立校准有 183 个点。CPU、Metal、Vulkan 分别选中 34、13、13 次。两项选择落后于固定实测最快后端，最差慢 69.17%。自动路径独立复测 31/60 慢于各自的固定最优，最差慢 54.64%。两轮没有修改调度算法，交叉区间和计时有波动，不能把两次错选率之差解释成优化收益。

实际交给消费者的 2q 电路另做校准，每条路径首跑一次再重复 11 次。测得的初始化加首次计算代价分别为 CPU 333 ns、Metal 71.718 ms、Vulkan 54.340 ms，因此自动选择 CPU。该次自动运行计入读表、身份核验和选择等开销后为 277.876 µs，输出写入另计。校准记录单独保存，不进入留出评估。原始 AQI、折叠 AQI 和 32 字节读回均与首次 FileVeil 实验逐字节相同。消费者重新解析读回，原始和折叠状态与独立解析解的最大分量误差为 9.74×10⁻⁸ 以内。换用其他电路的证明、空表、改动分量、同步改动分量和比较输入，均拒绝。

### FileVeil 独立复验

对照来自原始的 2026-12-15 研究归档。123 个摘要检查通过，使用其指定的 Aether 0.3.0 `f99a867` 工具集、FileVeil 0.7.0-beta.1 和独立实验键。下表是相同宿主上的完整复验，另加当前开发树的交接数据。这里不判断任何真实发行者身份。

| 对象 | 原报告 | 复验 |
| --- | --- | --- |
| 原生、去符号、量子优化 | 各 64/64 | 各 64/64，零错号。QISA 4,096 项标量对照最大差 8.89×10⁻¹⁶ 以内。 |
| 统一门序 | 0/64 | 64 份合并为一个与未标记基线字节相同的程序。计算保持，明确拒识 64，错号 0。 |
| SDK 九个电路 | 支持 0/9 | 0/9，最宽松的上界也只有 14 对。相位示例唯一的相邻候选使用同一根线。折叠后、张量拟合和普通程序也都没有可用载荷。 |
| 独立翻转 10%，半径 10 | 理论约 94.84% | 理论 94.8432%。16,384 次中恢复 15,510，拒绝 874，错号 0。恢复率 Wilson 95% 区间 94.31% 至 95.00%。 |
| 均匀随机输入落入任一编号 | 每百万 0.639，实测 0/1,048,576 | 64 个编号合计每百万约 0.638879。重放仍为 0/1,048,576，单侧精确 95% 上界每百万约 2.857 次。 |
| LLVM、版本链和替换 | 108 项、2 版、7 次 | 108 项功能对照完成。两版各验六个文件，七次替换均被完整性检查拦截，原清单的签名仍有效。 |
| 6q 驻留模拟 | CPU 8.91 / 10.39 µs，Metal 1,715.50 / 1,758.75 µs | 两次实测的中位数分别是 CPU 8.957 / 7.922 µs 和 Metal 1,010.5 / 839.813 µs。已解掩码整数提取从报告的 141 ns 到本轮 138.967 / 123.367 ns。 |
| 载荷嵌入 | 应用 +0 字节，两轮 −0.18% / −0.12% | 同一程序仍为 34,328 字节。首轮复测 −0.618% / +0.265%，完整复验 +0.527% / +0.940%。最后实验的第一组 95% 自举区间为 −0.407% 至 +1.184%。未证实加速。 |

- 特定 8q 研究电路有 120 个相邻候选，排除 8 个类型或槽不匹配和 48 个重叠后剩 64 个独立位置。该码表只有 64 个可选编号，净载荷 6 位，冗余 58 位。对容量不足的输入保持原程序，不能据此作归属判断。
- 相同 10% 边际翻转率下，若有 20% 概率翻转随机起点的连续 32 位，其余无错，编号 37 的 64 个起点里有 22 个会错号。混合后的错误归属率为 6.875%。独立噪声下的恢复率不能外推到相关错误或编译变换。
- 实际 4、8、16 线的未标记对照均被拒绝，标记对照均读对。来自 0.2.0、0.2.1、0.3.0 的 24 个不同未标记原生产物均未命中。它们并非独立随机样本，Wilson 95% 上界 13.80% 仅作描述。
- 另测拟合、相位、Grover，覆盖 O2、O3、LTO 与去符号前后。36 个成品各检查 10 次程序输出，标记件识别 18/18，对照未检出 18/18。此 LLVM 路径的成品增量为 144 至 16,960 字节，中位总耗时范围 1.64 至 8.39 ms，含进程启动与输出。原报告的 0 字节只适用于特定载体。编号 37 的六文件 tar 从 196,608 字节增加到附清单与证据的 204,288 字节。清单 4,276 字节，证据 1,553 字节。
- 原 6q 程序含 113 门和 64 个 Z 观测量。计时排除会话创建和预言机编译。完整复验使用 CPU FP64 和 Metal FP32，Metal 共提交 320 次，最大观测误差 7.75×10⁻⁷ 以内，队列退出时保留 0 字节。比较的是不同精度的完整模拟。整数计时只覆盖局部读数。以上数据都没有进入同精度调度器。
- SHA-256 的 abc 向量分别通过原生实现和 OpenSSL。Ed25519 的 RFC 8032 向量使用 OpenSSL 4.0.3 FFI，拒绝 3 个无效输入，未知摘要算法保留错误码 71。16 个模拟快照可被复制。密钥、签名和归属仍须在外部管理。

### 该轮交付边界

Plyra 可以继续用编译后的原生扩展，或用小端二进制接口接收本地状态、计数和小密度矩阵。FileVeil 可以消费独立的 LLVM IR、AQI、预期输出、计时、约束和反例。下游应核对发行身份和签名链，语义通过本身不能证明编号仍可恢复。

FP32 自动调度仍需逐机校准。跨机、跨驱动应重新测量。Windows 的等价检查器与 JXZ 只交叉链接了 PE，没有本轮真机验收。

### CachyOS 实机验收

2026-12-16，源码 `d069579` 在 Ryzen 7 5800H 和 RTX 3060 Laptop 6 GiB 上运行完整矩阵。[测试记录](results/math-cachyos-2026-12-16.json)包含工具链版本、精度、内存、传输量和调度选择。Clang 23.1.5 提示 CUDA 13.4 超过其支持的 13.2。八个 PTX 文件均通过 sm_86 汇编，状态向量内核通过 CUDA 驱动实际执行。Vulkan 使用同一张显卡。

22q 用 10、22、48 门电路各跑两遍。每遍逐一对照 CPU FP64 参考的 4,194,304 个复振幅，另核对范数、概率、期望值及归约。CUDA 和 Vulkan 的 FP32 最大分量绝对误差分别为 5.88×10⁻⁹ 和 5.38×10⁻⁸ 以内。下表单独比较同精度 FP32 的 22q、12 门、整态读回，单位为毫秒。

| 后端 | 含初始化首次运行 | 预热后 9 次中位数 |
| --- | ---: | ---: |
| CPU | 72.11 | 70.07 |
| CUDA | 219.28 | 37.73 |
| Vulkan | 218.36 | 65.39 |

186 个校准点与 60 个留出程序互不重叠。CPU、CUDA、Vulkan 分别选中 37、20、3 次，均与当轮固定测量最快者相符，零回退。自动路径独立计时仍有 29/60 比固定最优慢，最差慢 29.78%。跨 Mac 与 Linux 对照的输入摘要、拟合、反馈直方图及相位程序输出一致。Linux 另以 OpenSSL 3.5.10 补测 SHA-256、Ed25519 和错误路径。此前的外部 FileVeil 实验没有在 Linux 重跑。

在源码根目录执行，`WORK` 指向可写的绝对路径。将 `VULKAN_INCLUDE` 指向包含 `vulkan/vulkan.h` 的目录。本机使用 1.4.363 头文件。补测的 Linux 库路径可在主测试前一并指定。

~~~sh
export AETHER_TEST_DEVICES="cuda vulkan" AETHER_REQUIRE_DEVICES=1 SV_TEST_VARIANT=4
export CC=/usr/bin/clang CUDA_INCLUDE=/opt/cuda/include AETHER_CUDA_CLANG=/usr/bin/clang
export PATH="/opt/cuda/bin:$PATH" AETHC_SEED="$(readlink -f "$(command -v aethc)")"
export VULKAN_INCLUDE="${VULKAN_INCLUDE:-/usr/include}" VULKAN_LIBRARY=/usr/lib/libvulkan.so.1
export VK_DRIVER_FILES=/usr/share/vulkan/icd.d/nvidia_icd.json LIBCRYPTO=/usr/lib/libcrypto.so.3
sh tests/native_math.sh full "$WORK/math-rtx3060"
~~~
