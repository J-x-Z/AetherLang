# 在本地编译、互操作与调试 QISA

沿用 [AQI1 和 vQPU](VQPU.md) 的映像、校验器、所有权和执行器。新接口按需导入，既有 `qisac` 源码、映像版本和默认优化不变。以下操作从源码根目录运行，需要自举编译器、Python 3 和宿主 C 工具链。文件工具示例使用 POSIX 文件描述符。

```sh
C="$SDK/aethc-native"
OUT="$(mktemp -d)"
python3 -B tests/qisa04.py --compiler "$C" --work-dir "$OUT"
"$OUT/llvm/qasm_tool" run examples/quantum/qasm_feedback.qasm 1.5707963267948966
"$OUT/llvm/qasm_tool" adaptive examples/quantum/qasm_feedback.qasm 1.5707963267948966 > "$OUT/program.ll"
"$OUT/llvm/route_line"
"$OUT/llvm/debug_bell"
"$OUT/llvm/qec_memory"
```

默认用 LLVM -O2 跑 CPU 回归。`qisa04.json` 记录编译器、源码校验值、命令、预期拒绝、执行时间、可测的进程峰值内存、复数参考误差和统计记录。`route.txt`、`memory.txt` 和每个格式的样本保存在对应后端子目录。已按[现有说明](QUANTUM_PLUGINS.md)安装插件时，可以加测两个编译后端、本机 Clang、Stim、Aer 与 QDK。测试不会安装依赖。

```sh
python3 -B tests/qisa04.py --compiler "$C" --work-dir "$OUT/full" \
  --backends llvm c --bench 3 --clang "$(command -v clang)" \
  --env "$PLUGIN_DIR" --plugins stim aer qdk
```

`--bench 3` 在一次预热后再启动三次同样的纠错实验。记录的是单线程进程墙钟时间，含启动和输出。独立工具或 Python 进程的耗时还包括导入和初始化。池峰值仅统计池内存，不能替代进程峰值。

## 从线路到目标拓扑

- `qisa_verify` 在入口和变换后校验每个可达 PC。每根线依次分配、初始化、使用、复位并释放。脏线不可直接释放。经典位在所有到达路径上定义后才能用于条件。`MZ`、`RESET`、所有权变化和经典控制都截断酉块。
- 在 `quantum_transform` 中先通过 `qu_region`、`qu_template` 或 `qu_literal` 得到酉块。`qu_controlled` 可添加不与操作数重叠的 0 或 1 控制，`qu_adjoint` 反序取伴随。`qu_decompose(u, values, count, limit)` 对具体绑定生成基本门和 `global_phase`。原算符等于 `exp(i * global_phase)` 乘输出线路。后续若再加相干控制，须先对原酉块加控制再分解，不能遗失条件相位。控制数增加时门数可能指数增长，受显式上限约束。精度不足会失败。使用完调用 `quantum_free(result.circuit)` 和 `qu_free`。
- `qisa_fuse_bound` 使用 TwoSum 检查两个相邻同轴、同线旋转的和能否无损表示。若第二条是跳转目标则不融合。保留原槽表，追加已绑定常量，重写跳转并沿用第一条的源码位置。仅用于固定参数，重新绑定或求导应保留原图。`qisa_fold_bound` 仍只处理前缀。
- [五线示例](../examples/quantum/route_line.aeth) 用 `qroute_topology(n)` 和 `qroute_connect` 建无向图。`placement[logical]` 给初始物理线。可选的 `qroute_layout` 用成对换位减少所有双线门的超额跳数。它忽略动态换位复用，无法保证最优。`qroute_compile(im, graph, limit, bad)` 用已初始化线上的最短路搬移控制线，在连续酉块中复用换位，在分支目标和非酉指令前逆向恢复。CZ 和 SWAP 最终只用单线门与相邻 CX。若借道后有线缺少清理，仍返回 `QA_DIRTY`，不会擅自多做测量。
- `QRoute.steps[pc]` 记录原 PC、层、开始时间、时长和移动标记。标记 1 或 2 位于一次路由 SWAP 或逆向恢复的最后一个 CX。逻辑 SWAP 独立计入 CX，未计为路由移动。`depth` 是门并行层数，`ticks` 按静态顺序保守地计入分支各段和清理。默认单线、双线、测量、复位、反馈耗时为 1、3、5、5、1，可设为 1 至 65535 的整数。支持前向分支，拒绝等待外部事件、回边、断路、非法布局与超出指令数预算的计划。没有设备校准或脉冲级时序。`qroute_free` 同时释放输出映像和步骤表。

五线链上从 0 到 4 建 Bell 对，固定布局用 19 个 CX、6 次移动、20 层和 108 ticks。先优化布局后用 1 个 CX、0 次移动、2 层和 54 ticks。两个计划都由现有精确 MPS 执行。另测 32 组线形和网格拓扑，每组 6 线 32 个原始门。独立 Python 参考按输入门矩阵展开其中 8 组，比较物理输出的全部 64 个复振幅和保真度，容差为 1e-12。相干控制与伴随另按计算基逐列比较，包含全局相位。

## OpenQASM 与 QIR 边界

[文件示例](../examples/quantum/qasm_tool.aeth) 支持 `qasm` 保留参数、`bound` 固化参数、`image` 输出 AQI1、`run` 执行一次 CPU 模拟、`base` 和 `adaptive` 导出 LLVM IR。CLI 只接受按声明顺序传入的有限数值。标准输出只写结果，错误输出含诊断。`qasm_read` 失败时填写从 1 开始的行列，写出函数遇到不支持的操作时返回对应 PC。成功的映像用 `qisa_free`，文本为带终止零的 `Vec<u8>`，长度不计终止零，用 `vec_free` 释放。

原生读写器遵循 [OpenQASM 3.0 语法](https://openqasm.com/versions/3.0/grammar/index.html) 的下列子集，示例见[带测量反馈的程序](../examples/quantum/qasm_feedback.qasm)。

| 项目 | 可往返范围 |
| --- | --- |
| 文件 | 最多 8 MiB 的 ASCII，允许 `//` 注释。严格要求 `OPENQASM 3.0;` 和 `include "stdgates.inc";`，不会读取外部包含文件 |
| 声明 | 可选的 `input float[64] p0;` 至 `p31`，必须从 0 连续声明且被使用。其后一个 `qubit[N] q;` 和可选的 `bit[B] c;`，两种寄存器顺序不限。最多 31 线、32 经典位、65536 条含清理的 QISA 指令 |
| 门 | `h x y z rx ry rz cx cz swap`，只接收常量下标。角度为十进制数、`pi`、`pi/N` 或参数，可加前置负号。十进制可带指数，最长 64 字节，分母为 1 到 65536 的整数 |
| 非酉指令 | [测量与复位](https://openqasm.com/versions/3.0/language/insts.html) 使用 `c[i] = measure q[j];` 及 `reset q[j];`。条件可用 `if (c[i])`、`if (!c[i])` 或与 0、1 比较，要求非空大括号块，最多 32 层 |

读入时绑定角度并保留槽号和取负标记。`qasm_write(im, slots, bad)` 将前 `slots` 个槽导出为输入，传零则导出数值。规范化会改动空白、数值拼写与条件写法。读入时添加分配、初始化和结尾清理，合成的结尾位置为 0。清理在本地 vQPU 上仍消耗步骤和抽样。只导出这种静态资源形式与结构化前向条件。跨块跳转、隐式等待、所有权转移、任意经典程序、`else`、循环、自定义门、`barrier` 与时长语义均拒绝。没有静默删门或把控制流藏在注释中的降级路径。

| 路径 | 实际执行与限制 |
| --- | --- |
| 原生 `qir_write` | 从已绑定映像单向生成 QIR 2.0 文本。固定 qubit/result 编号、`ptr`、二进制双精度十六进制角度、`aether_entry` 入口和 `c0` 起的输出标签。每个输出位须有无条件测量 |
| [Base](https://github.com/qir-alliance/qir-spec/blob/main/specification/profiles/Base_Profile.md) | `QIR_BASE` 仅接受末尾连续测量，每根被测线和每个输出位只测一次。拒绝反馈和显式复位 |
| [Adaptive](https://github.com/qir-alliance/qir-spec/blob/main/specification/profiles/Adaptive_Profile.md) | `QIR_ADAPTIVE` 可读结果、嵌套前向分支、复位和后续门，要求目标支持相应 QIS。无动态资源或循环 |
| 可选独立检查 | Clang 将导出的 IR 与[三线标量测试运行库](../tests/regressions/qisa04/qir_reference.c)链接，实际执行两个分支和十种门。PyQIR 验证 LLVM 模块、版本和入口。两者不能保证任意设备接收，未实现通用 QIR 导入器或硬件运行库 |
| 现有 SDK 路径 | `qdk.qir.v1` 单独生成 QIR 1.0 Base。`aer.qasm3.v1` 验证静态示例往返。直接用 Qiskit 导入符号及绑定反馈程序，Aer 以双精度 CPU 各跑 4096 shots，检查输出支持集与一半概率的偏差不超过 0.05 |

组合回归把反馈样例读入、按三线链路由、重新导出并读回，再将 256 个同种子 MPS 结果与原始 FP64 分块模拟逐次核对。还覆盖缺少参数、非法字符、未知门、未定义经典位、越界、别名、不可表示的控制流与配置拒绝。

## 多轮纠错

[内存实验](../examples/quantum/qec_memory.aeth) 使用本地稳定子引擎，每轮复用一个测量后复位的辅助位。`qec_shot` 接收 1 至 64 轮 `QECFault{x,z,readout}`。X 和 Z 数据错误施加在每轮检查之前，读出掩码翻转上报的校验位。末轮数据读出理想。`QECRecord` 保存每轮 syndrome、首轮已知校验、相邻轮异或和末端边界事件，以及最终数据和观测到的逻辑位。

| 模式 | 数据与校验 |
| --- | --- |
| `QEC_REPEAT` | 三数据位重复码，Z 校验 01 和 12，读数据位 2 的 Z |
| `QEC_SURFACE_Z` | 距离三旋转表面码，九个数据位按行编号。Z 检查在低四位，支撑掩码 27、36、72、432。逻辑 Z 为顶行 |
| `QEC_SURFACE_X` | 同一布局，X 检查在高四位，支撑掩码 3、54、216、384。逻辑 X 为左列 |

`qec_decode(code, events, rounds+1)` 只读事件。按当前记忆基投影，动态规划比较两种逻辑翻转的最少单位代价错误数，平局返回 0 并置 `tied`。`qec_trials` 在各数据位独立采样 X、Z，在各检查位独立采样读出翻转。`raw_errors` 计逻辑观测错误，`logical_errors` 计与预测异或后的错误，平局样本也计入。模型没有门级传播噪声，解码器未按不等故障概率加权，结果不用于外推阈值。

[独立检查](../tests/qec04.py) 在三轮事件图上枚举最短路，复核单个数据错误、Y、读出翻转、无故障和故意注入的逻辑串。可选的 Stim 适配器跑独立测量电路，[Stim 生成器](https://github.com/quantumlib/Stim/blob/main/src/stim/gen/gen_surface_code.cc) 另用多辅助位电路验证 270 个样本的检测事件及逻辑读出。Stim 仅作模拟参考，未使用外部解码器。

## 单步与误差定位

[调试示例](../examples/quantum/debug_bell.aeth) 和[传态回归](../tests/regressions/qisa04/debug.aeth) 在本地 CPU 模拟器上运行。

1. 用 `qdebug_open` 指定已校验映像、所有者、种子、池预算、指令额度、模式、日志容量。`qdebug_break_line` 按行列设置断点，列为 0 时选中该行所有指令。`qdebug_break_pc` 精确选择 PC。`qdebug_continue` 在执行断点指令前返回 `QDEBUG_BREAK`，再次继续或 `qdebug_step` 执行该条。
2. `qdebug_checkpoint` 和 `qdebug_restore` 使用 vQPU 的检查点和外部事件边界。恢复会回退日志位置、更新 epoch，已消耗的额度不返还。日志只记录显式 MZ 的源码、线、位、结果、抽样序号、已用额度和 epoch。容量最多 65536 条，满时在下一次 MZ 之前返回 `QDEBUG_FULL`，不覆盖旧值。日志和断点表是额外的宿主内存。
3. 暂停时用 `qdebug_observe` 求 Pauli 期望，`qdebug_reduced` 对指定顺序的 1 至 3 根线计算 `4^k` 项 Pauli 展开。先用 `qd_free` 释放约化态，再用 `qdebug_free` 结束会话。
4. `qdebug_first_difference` 对齐两个新建、输入相同的任务逐条执行，返回首个可见的控制差异或局部矩阵差异及源码位置。额度截断和外部等待会报错。选定的局部态可能看不到其他线上的差异，整个过程不能证明程序等价。

不坍缩地读取内部状态、恢复快照与锁步比对都依赖模拟器特权，无法直接迁移到量子硬件。
