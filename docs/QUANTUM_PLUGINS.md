# 可选量子引擎

默认构建、QISA 执行器和设备调度不启动 Python，也不搜索系统 SDK。调用者显式传入可信的本地 broker 和插件的绝对路径，进程隔离用于分开不兼容的依赖和回收资源。可信插件仍继承调用者的系统权限。

## 本地原生请求

自 0.3.1 起，桌面包提供原生请求入口。使用 0.3.3 时在解压目录执行 `aether-qplugins run native examples/math/native.json --binary counts.u64` 即可。外部 SDK 客户端仅随 macOS 和 Linux 包提供。

在 macOS 或 Linux 源码目录可运行以下命令自行构建。只需已有的 Aether 编译器、C 工具链和 sh。请求和输出均可放在含空格的目录中。

~~~sh
export AETHC=aethc-native
sh scripts/build_qhost.sh "$OUT/bin"
sh scripts/build_qisa.sh "$OUT/bin"
"$OUT/bin/aether-qplugins" query native
"$OUT/bin/aether-qplugins" run native examples/math/native.json --binary "$OUT/counts.u64"
od -An -t u8 "$OUT/counts.u64"
~~~

`native` 在进程内验证 JSON、生成 QISA、执行并原子写出小端数据。stdout 给出格式、形状、实际算法、字节数与 SHA-256。失败返回非零并保留已有文件。请求最多 1 MiB，拒绝未知字段、重复键、未用参数、未定义的反馈位和重复的测量目标。此通道只在小端主机发布二进制。

| extension | 附加字段 | 结果和边界 |
|---|---|---|
| `aether.image.v1` | 无 | 经过校验的 AQI1，至多 31 根线，可交给 `jxz qisa` |
| `aether.state.v1` | 无 | 仅酉门，至多 22q，按幅度索引排列的实部和虚部 f64 对 |
| `aether.density.v1` | 可选 `channels` | 酉门之后按序应用至多 128 个振幅或相位阻尼通道，至多 8q，行主序复数矩阵 |
| `aether.measure.v1` | `shots` 1 到 1048576，`seed` 可选，默认 1 | 至多 22q，按位串整数值排列的 u64 计数。反馈至多 16 个经典位，计算工作量另有限制 |

`0.4.0-dev` 保留上表的请求格式和上限。更宽的密度矩阵与非相邻门 MPS 需另用[原生 vQPU 入口](QUANTUM04.md#接入-qisa-任务)或[浏览器任务](WEB.md#量子任务与编辑器)。31 线是 AQI1 映像的上限，各执行器仍须单独检查预算。

`program` 包含 `qubits`、有序 `gates` 和可选的 `parameters`、`bits`。见[反馈示例](../examples/math/native.json)。位 0 为最低位。门为 h、x、y、z、rx、ry、rz、cx、cz、swap、mz、reset。双线顺序为控制位、目标位。旋转的 `angle` 为弧度或指向 `parameters` 的参数名 p0 至 p999。每个声明的经典位由 mz 写一次。普通酉门可带 `"when":[位号,值]`。未指定结果位时，结束时按线号读出全部量子位。阻尼条目含 `name`（amplitude_damping 或 phase_damping）、`q` 和 `probability`。

只含末端全量读出的线路走 `terminal_cdf32`。复用一份 FP64 前缀并用 `vq_random(seed,shot)` 的 32 位中点分位抽样。含显式测量或复位时使用 `vqpu_blocks`，每条轨迹采用 `seed+shot` 和按测量顺序推进的 vQPU 随机流。相同输入、算法与种子可复验。不同算法或外部 SDK 的逐次随机结果没有对应保证。CPU 参考限制约 2²⁹ 次振幅更新，动态线路按最坏情况预估。预算不足明确返回错误，另可将 image 交给单独选择的执行器。

## 可选第三方 SDK 复验

发行包中的 `aether-qplugins --env DIR ...` 为已有外部工作流保留。只有显式请求外部引擎时才转给同目录的 `aether-qplugins-sdk`。单独构建的原生工具无需携带此脚本。以下为外部引擎自己的环境配置。

在仓库根目录设置 OUT 为独立输出目录，SEED 为 Aether 编译器绝对路径。名称可选 aer、cirq、stim、qdk、pennylane。prepare 默认使用 uv 与 Python 3.13，创建独立环境，已有环境使用 --existing。版本清单见 [locks](../runtime/quantum/locks)，只锁发行包版本，平台与 Python ABI 仍需匹配。找不到对应轮子时可能需要本地构建工具。测试本身不会安装 SDK。

~~~sh
export QENV="$OUT/engines"
python3 -B scripts/qplugins.py --env "$QENV" prepare
python3 -B scripts/qplugins.py --env "$QENV" query
AETHC="$SEED" sh scripts/build_qhost.sh "$OUT/tools"
AETHC="$SEED" sh scripts/build_qisa.sh "$OUT/tools"
"$OUT/tools/aqprobe" "$QENV/aer/bin/aether-qworker" "$PWD/runtime/quantum/plugins/aer.json"
"$OUT/tools/qisac" build examples/vqpu/parameterized.aeth "$OUT/params.aqi" 0.43 -0.85
"$SEED" build examples/quantum/crosscheck.aeth --sysroot "$PWD" --backend llvm -O2 -o "$OUT/cross"
"$OUT/cross" "$QENV/qdk/bin/aether-qworker" "$PWD/runtime/quantum/plugins/qdk.json" "$OUT/params.aqi"
python3 -B tests/quantum_plugins.py --compiler "$SEED" --work-dir "$OUT/plugins-test" --env "$QENV" --only aer cirq stim qdk pennylane
python3 -B tests/quantum_plugins.py --compiler "$SEED" --work-dir "$OUT/all" --env "$QENV" --cudaq "$QPP16" --cudaq "$QPP17" --strict
~~~

CUDA-Q 的库独立构建，见 [构建与验证](QUANTUM.md#isolated-cuda-q-providers)。使用两个版本时启动不同 broker 进程。程序 [crosscheck.aeth](../examples/quantum/crosscheck.aeth) 在第一个显式 suspend 处导出可移植幺正前缀，前缀内若出现测量、重置、控制流或所有权移交即拒绝。外部纯态对比允许一个整体相位，原生 QISA 另对照每线三轴期望值，继续在原生执行器上运行测量与条件段。外部结果不替换中途状态。

## 能力及上游边界

以下是本轮锁定的软件包和适配器子集。许可证栏来自对应版本包元数据或源码，指主项目。驱动、CUDA 库和间接依赖有各自的许可。新版本只在单独目录验证后显式更新清单。当前所有插件均不接受外部状态导入或恢复。

| 引擎和依据 | 本地接口 | 保留在适配器的内容 | 主项目许可 |
| --- | --- | --- | --- |
| [CUDA-Q 0.16 与 0.17](https://github.com/NVIDIA/cuda-quantum/releases/tag/0.17.0) | QPP FP64、Quake 模板、[Stim 和 cuStabilizer 目标](https://nvidia.github.io/cuda-quantum/latest/using/backends/sims/noisy.html) | Mac 验证 QPP 和 Stim。CachyOS 上的 0.17 另用 CUPTI 确认 RTX 3060 Laptop 执行 cuStateVec FP64 和 cuStabilizer。均为可选本地 SDK | Apache-2.0 |
| [Qiskit 2.6.3 和 Aer 0.18.4](https://qiskit.github.io/qiskit-aer/stubs/qiskit_aer.AerSimulator.html) | CPU FP64、采样、中测、条件、重置、密度矩阵、OpenQASM 3 | 外部语法转换，信道另用原生矩阵对照 | Apache-2.0 |
| [Cirq 1.7.0](https://quantumai.google/cirq/simulate/simulation) | 独立 CPU complex128、显式矩、参数解析、按键测量 | Cirq 模拟器分步执行，与 stimcirq 的 Clifford 互转单列 | Apache-2.0 |
| [Stim 1.16.0](https://github.com/quantumlib/Stim) | 精确 Clifford 约束、记录、重置、直方图、重复码检测 | 批量故障检测，独立 tableau 仅提供稳定子表示。拒绝 T 和所有旋转 | Apache-2.0 |
| [QDK 1.35.0](https://learn.microsoft.com/en-us/azure/quantum/simulators-overview-qdk) 和 [PyQIR 0.12.9](https://github.com/qir-alliance/pyqir) | Q# 本地 sparse、测量反馈、Controlled 和 Adjoint、[Base 配置](https://learn.microsoft.com/en-us/azure/quantum/quantum-computing-target-profiles) | Q# 编译和标准 QIR 1.0 由 SDK 生成。只编译受检操作，未做任意 Q# 反向翻译 | MIT |
| [PennyLane 0.45.1](https://docs.pennylane.ai/en/stable/code/api/pennylane.QNode.html) | default.qubit FP64、QNode、[参数移位](https://docs.pennylane.ai/en/stable/code/api/pennylane.gradients.param_shift.html)和伴随梯度 | 外部微分对照。未使用 Lightning GPU。该路线与 NVIDIA 模拟可能共享 cuQuantum，不能重复计算独立证据 | Apache-2.0 |

## 传输和语义

AQP1 保留 [C 头文件](../runtime/cudaq/provider.h) 的 64 字节请求、24 字节门和 392 字节回复。查询、状态、采样分别用 0、1、2。1、2 的 entries 为基态总数，负载为小端复数 FP64 的实部虚部对或 u64 计数。检查请求编号、目标、布局、精度、长度、范数和 shots 总和。语言调用从 [quantum_provider](../stdlib/quantum_provider.aeth) 的 aq_probe、aq_state、aq_samples、aq_clifford 和 aq_extension 进入。在一个请求结束前，调用者独占其 provider 和 report。独立实例可并发。显式引擎和扩展失败直接返回错误。自动纯态策略只对未执行且未指定目标的缺失、ABI 不匹配或能力不足回退，保留原因。超时、异常退出、错误结果不重放。

Python worker 在相同协议增加操作 3，原有 C broker 会拒绝。count 是 JSON 输入字节数，最多 1 MiB，capacity 是回复上限，最多 16 MiB。AQX1 回复包含 4 字节魔数、版本 1、JSON 长度和二进制长度三个小端 u32，紧随两段数据。名称、类型和返回形状见 [清单](../runtime/quantum/plugins)。例如 [Aether 检测器](../examples/quantum/detectors.aeth) 只认版本化扩展及返回协议。新的插件操作通过更新其清单和 worker 添加，语言核心不链接对应 SDK。CLI 也可执行下例。

~~~sh
echo '{"extension":"stim.detectors.v1","shots":4096,"probability":0.25,"wire":1,"seed":42}' > "$OUT/request.json"
python3 -B scripts/qplugins.py --env "$QENV" run stim "$OUT/request.json" --binary "$OUT/events.u8"
~~~

程序对象包含 qubits、gates、可选 bits 和 parameters。q 数组从零编号，控制线在前，角度为弧度。基态索引第 i 位对应逻辑线 i。测量目标 bit 只可写一次，when 只读已定义位。明确测量时直方图按目标位编号，否则按所有量子线末态测量。密度矩阵使用行优先的基态下标。Cirq 和 PennyLane 反向设置线序，QDK 显式反转 StateDump 下标。整体相位只在最后一次纯态比较时对齐。以下共享参数输入在 PennyLane 返回每批的 Z 期望以及按参数名排序的两组梯度。

~~~json
{"extension":"pennylane.gradient.v1","wire":0,"program":{"qubits":2,"parameters":{"p0":0.43,"p1":-0.85},"gates":[{"op":"ry","q":[0],"angle":"p0"},{"op":"rx","q":[1],"angle":"p1"},{"op":"cx","q":[0,1]},{"op":"ry","q":[0],"angle":"p0"}]}}
~~~

aer.qasm3.v1 接受 program 或 text。仅允许标准头、stdgates.inc、一个 q 数组、可选 c 数组、十种基础门及 s、sdg、十进制角、单线测量和重置、单比特控制单门。按规范换行。导出后通过 SDK 导入并要求语义对象一致。参数名、符号表达式、循环、其他 include、复合门、定时、别名和任意宿主调用均拒绝。空白、注释和自定义名称没有往返保真承诺。`qdk.qir.v1` 仅接受幺正电路再追加末态测量，生成 QIR 1.0 Base，检查 PyQIR 模块、版本和入口，未提交硬件。

`0.4.0-dev` 另有[原生 OpenQASM 与 QIR 工具](QISA04.md#openqasm-与-qir-边界)，无需启动插件。原生读写器支持 OpenQASM 3.0 子集。`qir_write` 从已绑定的 AQI1 映像单向导出 QIR 2.0 Base 或 Adaptive 文本。Adaptive 可保留前向反馈和复位，仍不支持循环或动态分配。
