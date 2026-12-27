# Aether vQPU 编程与执行契约

这是在经典机器上执行的模拟器。Core 的常规 C、LLVM、旧 Circuit、QuantumPool、compute 和 CUDA-Q API 继续可用。只有显式调用目标编译器才启用设备或量子子集。

~~~sh
AETHC="$SEED" sh scripts/build_qisa.sh "$OUT/qisa"
"$OUT/qisa/qisac" build examples/vqpu/parameterized.aeth "$OUT/program.aqi" 0.43 -0.85
"$OUT/qisa/qisac" dump "$OUT/program.aqi"
"$OUT/qisa/vqrun" "$OUT/program.aqi" 137
python3 -B tests/vqpu.py --compiler "$SEED" --selfhost "$NATIVE" --work-dir "$OUT/cpu"
~~~

0.3.3 与 `0.4.0-dev` 沿用 AQI1 格式。开发版的 [QISA 工具](QISA04.md)支持受限的 OpenQASM 3.0 读写、已绑定程序的 QIR 2.0 文本导出和本地模拟器单步。拓扑路由支持前向分支，拒绝回边和外部等待。本工具不提供通用 QIR 导入器，导出成功也无法保证目标设备接收。

## 源码和映像

入口为 kernel，f64 参数在生成映像时绑定。qalloc 或 qreg 分配唯一逻辑身份，init 恰好一次，take 更新代际。控制门用控制线在前的顺序。mz 产生经典 Bit，if 仅读已定义的 Bit，wait 在指定通道挂起，suspend 在下一条指令前让出。分支汇合必须保持相同生命周期。量子位经 reset 恢复零态后才能 qfree。测量、复位、外部请求及经典条件是可观察边界。例子见 [含相位的隐形传态](../examples/vqpu/teleport.aeth) 和 [按消息选择测量基](../examples/vqpu/bell_service.aeth)。

内部 QISA v1 和标准 QIR 独立。AQI1 为小端，头部 8 个 u32 依次是魔数、版本、总字节、线数、经典位数、指令数、常量数、保留零。随后是每条 16 字节的 op、a、b、c，f64 弧度常量表，再接每条的行列号各 u32。PC 从 0 按指令编号，最多 65,536 条、31 线、32 经典位。装载校验长度和所有操作数，拒绝未知版本、非有限参数、不可达代码及未定义数据流。

| op | 指令 | 含义 |
| --- | --- | --- |
| 1–4 | H X Y Z | a 为目标 |
| 5–7 | RX RY RZ | a 为目标，c 低 31 位引用常量，最高位表示取负。theta 与 -theta 共用一槽 |
| 8–10 | CX CZ SWAP | a 为目标，b 为相异的控制线或交换线 |
| 11–13 | ALLOC INIT MZ | 操作线 a，MZ 结果写 b |
| 14–15 | BRANCH JUMP | 位 a 等于 b 时到 c，无条件跳转到 a |
| 16–18 | RESET FREE YIELD | 重置或释放 a，或挂起 |
| 19–20 | WAIT END | 通道 a 回复写 b，或在线全部释放后完成 |
| 21–23 | SET XOR TAKE | 位 a 赋 b、异或位 b、线 a 更换句柄代际 |

振幅和概率下标的第 i 位对应逻辑线 i，门使用列向量，旋转为 exp(−i θ P / 2)。期望轴 0、1、2 分别为 Z、X、Y。每次 MZ 或 RESET 消耗一个计数器随机数，按归一化后的 P(0) 选择，边界相等时选 1，确定态不选零质量分支。测量投影整个联合块后分离被测线。保留相对相位，独立任务不共享振幅。CPU 的 VQFrame 保存 PC、经典寄存器、定义掩码、等待状态、种子和抽样次数。状态值 100 至 105 为就绪、让出、等待、完成、失败、取消。步数配额跨回滚单调消耗。

## 原生执行器

默认的 `vq_start` 按需合并 FP64 块。用 `vq_planned(..., VQ_AUTO)` 可在开跑前比较表示。规划器扫描所有分支，用双线门连接分量估算块峰值。Clifford 电路优先考虑能降低内存的 tableau，五线以下仅在块预算不足时考虑。其余电路比较稀疏态和相邻双线门的精确 MPS。H、RX、RY 最多各将支持集翻倍，含增长和回边时按全空间计算。跨切口的 CX、CZ 和 SWAP 分别按至多 2、2 和 4 倍估计键维，并受两侧空间维数限制。只有能通过预算与键维检查时才自动选择 MPS。选择理由见 `VQTask.reason`。显式模式保持用户指定的表示。实际合并、快照和工作区仍逐次扣除预算。

| 表示 | 执行和限制 | 转换或观测 |
| --- | --- | --- |
| VQ_BLOCKS | FP64。相关门前按需合并，两旧块与新块共存时仍受同一池限制 | 测量后分离。合并失败不改句柄、状态或所有权 |
| VQ_TABLEAU | 位打包的双基与稳定子，行表示 i^p X^x Z^z。独立 qt_new 最多 4096 线，qt_phase 另有 S 和 S†。拒绝一般旋转 | 约束和 Pauli 期望。qt_support_size 从 GF(2) 秩计算支持集，qt_sparse 可将至多 62 线直接导出到有容量限制的稀疏表。qt_dense 按池的稠密上限导出，最低非零项取正，未保存不可观察的整体相位 |
| VQ_SPARSE | 排序的基态键和 complex128 振幅。独立 qs_new 至多 62 线。成对合并后只消去精确零。工作区满时旧表仍可用 | qs_dense 和 qs_from_dense 双向，必须满足稠密态和容量限制 |
| VQ_DENSITY | 原有入口至多 8 线。`vq_density_budgeted` 按 `32 × 4^n` 字节申请两块矩阵，当前单块存储限制下至多 12 线。行优先 complex128，单线 Kraus 集先验证迹保持性。qd_valid 检查归一化、厄米性和正半定性 | qd_from_dense 构造外积，qd_partial 按给定线序保留子系统。混态无通用纯态逆转换 |
| VQ_MPS | 旧 QISA 入口键维 1–32。单线门与相邻 CX、CZ、SWAP。QR 移动正交中心，局部复 Jacobi SVD 分解两线张量 | qm_dense 使用池的稠密上限，qm_from_dense 至多 11 线且需容纳中间完整键。非相邻操作提前拒绝 |
| VQ_ROUTED | 显式 `vq_routed`，自适应键维、非相邻门、逐步谱和逻辑线映射。QISA 至多 31 线，独立 `qm_run_new` 至多 256 线 | 逻辑序观测、测量、重置、内存检查点。精确态可在挂起时迁出，发生截断后拒绝无损迁移 |

`0.4.0-dev` 新增两种须显式选择的原生入口 [`vq_routed` 和 `vq_density_budgeted`](QUANTUM04.md#接入-qisa-任务)。`VQ_AUTO` 与[插件](QUANTUM_PLUGINS.md)仍用原有准入规则。开发版的 [Web 任务](WEB.md#量子任务与编辑器)单独支持精确路由 MPS 和至多 10 线的密度矩阵，均受内存和工作量限制。原生密度矩阵的 12 线是存储上限，本轮最大实测为 10 线。

在同一队列中提交 QISA 和矩阵乘法的示例见[计算任务与票据](TASK_COMPUTE04.md)。`task_compute_submit_qisa` 使用 CPU 参考执行器，只有 `TASK_OK` 表示完整成功。

通过 quantum_engine_pool 给独立紧凑引擎授权，普通 quantum_pool_new 的 24 线限制不变。所有状态、工作区和副本占用同一策略下的字节和对象额度，peak_bytes 不包括小型句柄、堆管理和进程 RSS。释放池所有者后禁止新分配，已有对象仍可读和释放。任务内的紧凑表示把所有已初始化线视作一个保守联合块。部分移交会失败。禁止根据幅度大小猜测可分性，不提供任意纯态到 tableau 的自动识别。独立导出接口创建副本。任务整体迁移见下文。

vq_chain 的最后一个布尔参数显式启用截断。精确模式不主动丢弃非零奇异值，舍入残余也可能导致保守的 Q_LIMIT。近似模式按平方奇异值保留最大项，报告 peak_bond、truncations、last_loss、sum_loss 和 distance_bound。每次损失是丢弃权重除以操作前总权重。纯态迹距离上界累加各次损失平方根，最多 1，条件投影后保守放宽到 1。近似值不能用作精确导出或自动回退的依据。qd_phase_damping 将相干项乘以 sqrt(1-p)，完全振幅阻尼和按一次随机结果投影具有不同的混态语义。

### 在运行中换表示和设备

| 调用 | 时机与代价 | 成功后的行为 |
| --- | --- | --- |
| [`vq_migrate(task, owner, target, capacity)`](../stdlib/vq_migrate.aeth) | CPU 任务在 YIELD，全部线已初始化，未保留快照，未执行过近似截断。新旧状态和转换工作区必须同时装入预算 | 保留 PC、随机流、事件与执行预算。换表示后重新获取块句柄。AUTO 无收益可原样返回 |
| [`vq_offload(task, owner, session)`](../stdlib/vq_transfer.aeth) | 同样的暂停条件，源为 VQ_BLOCKS。两个 YIELD 间为 1–255 个酉门。整块按本段的连接分量重排，逐个送到 GPU | 显式 FP64 → FP32 → FP64，在第二个 YIELD 交还 CPU。未完成全部分量时保留原块与原位置 |
| [`vqd_relocate(batch, caller, destination, staging_bytes)`](../stdlib/vq_device.aeth) | 两个空闲、有不同上下文编号且布局兼容的 QRG2 会话。调用方串行访问。目标须容纳全部五个绑定，分段中转窗口最少 4 KiB，最多使用 1 MiB | 携带活跃态、检查点、燃料、轨迹和已接收的回复。不重放，未回复的 WAIT 须重新获取票据。目标分配或复制失败时释放暂存，源绑定不换 |

块与稀疏表可直接互转。tableau 可以按带相位的稳定子轨道导出到稀疏表。更一般的转换可能需要完整稠密临时量。转入精确 MPS 要求至多 11 线且余下双线门相邻，转入密度矩阵至多 8 线。拒绝任意混态回转纯态和任意纯态导入 tableau。源设备丢失时仍需从有效检查点恢复。

`vq_migrate(t, owner, VQ_AUTO, 0)` 对非链表示估计余下支持集，适合时收紧或转入稀疏态。对 MPS，结合当前各切口的秩、后续相邻门和回边保守缩容。独立调用 `qm_resize(chain, 0)` 只收紧到当前最大秩。预算不足或要求丢弃非零列时不更改原链。这里利用的是可验证的结构和实际分解结果，不按小振幅猜测纠缠消失。

### 从测量结果继续计算

[`QDInstrument`](../stdlib/quantum_density.aeth) 在一条线上接受最多 16 个二阶复 Kraus 算子。等标签合并为可见结果，先将同标签的条件密度贡献相加，再按该结果的总概率归一化。用 `qd_distribution` 查看分布，`qd_instrument` 按给定随机数采样，`qd_postselect` 指定结果。零概率事件和非法完备关系不改变状态。暂停的 VQ_DENSITY 任务可以调用 `vq_instrument`，成功消耗一次随机数，快照连同条件状态和流位置一起恢复。

### 跨进程与跨物理 GPU 的检查点

[`vq_exchange`](../stdlib/vq_exchange.aeth) 针对交互式 QRG2 稠密轨迹。发送端在空闲边界向二进制流调用 `vqd_export`，传入所有者、非零序列号与暂存窗口，成功后得到 `VQDReceipt`。接收端向 `vqd_import` 传入自己的设备会话、同一 AQI、流、独立可信的回执及预期序列。两端工作组数量可以不同。窗口至少 4 KiB 且能容纳每条轨迹 4 字节的种子，最大使用 1 MiB。控制行和哈希状态另占固定空间。

AQX1 采用小端序。每条轨迹传输一行控制寄存器、历史环、注入的随机字、峰值误差、FP32 振幅与有效快照。载入时重建各工作组副本，重绑定待处理回复并加一代号。载入失败回收暂存绑定。AQI、回执与摘要校验通过前不会派发收到的数据。发送方确认接收成功后再销毁源会话。

回执须由调度者通过可信通道交付。摘要只做完整性比对。调用方负责二进制流的开闭、保密、持久化已接受的序列号与保证同一时刻仅有一个执行者。重复提交同一个可信回执和预期号可以克隆检查点，运行库没有全局重放数据库。

运行 `tests/vqpu_device.py --device metal --peer vulkan --transfer-qubits 22` 时加上编译器和工作目录参数即可复验。同一台机器的两个后端只能证明跨会话能力。实际跨机测试由 [vq_handoff.aeth](../tests/regressions/compute/vq_handoff.aeth) 分别执行 `send`、`relay`、`finish`，依次传递 `out.aqx` 和 `out.receipt` 为下一端的 `in.aqx` 和 `in.receipt`。

### 从矩阵或真值表生成电路

[`quantum_synthesize(n, matrix, length, limit)`](../stdlib/quantum_synthesis.aeth) 接受 1–6 线的行优先 Complex64 数组，逻辑线 0 为最低位。`length` 按复数个数计。`quantum_diagonal` 接受 1–14 线的实数相位表（弧度），`quantum_phase_oracle` 接受 1–14 线的 0/1 真值表，置位的基态乘以 −1。三者都在优化前执行门数上限检查，最多 65536 门。

结果满足 `U = exp(i * global_phase) C`。需要与其他分支相干叠加时，使用 `quantum_synthesis_control(result, when)` 保留相对相位。由调用方分别用 `quantum_free` 和 `qu_free` 释放电路与受控模板。`quantum_optimize` 和 `qu_optimize` 只在有限窗口内穿越作用域不交的门消去可证的逆门。见 [Grover 示例](../examples/vqpu/grover.aeth)。

## 受控、伴随和梯度

[quantum_transform](../stdlib/quantum_transform.aeth) 提供 qu_template 和 qu_region。后者只接受已验证映像中明确的半开门区间，按常量表索引绑定参数。不可将 MZ、RESET、I/O、等待、跳转或信道纳入求逆区间。qu_then 串接相同参数空间，qu_controlled 检查外层正或负控制不与任何操作线别名，qu_adjoint 逆序并翻转旋转符号。受控 RZ(2π) 在命中子空间乘以 −1，该符号不能化成整个电路的整体相位。

qu_gradient_adjoint 用两份状态反向传播 Pauli 观测量，累加同槽各次出现的贡献。qu_gradient_shift 按出现位置另加旋转，大角度也保留位移。带外层控制时除 ±π/2 外还需要 ±π，覆盖生成元差谱中的半频项。两者只对显式幺正子程序定义。结果用 qu_gradient_free 释放。见 [梯度及受控相位用例](../tests/regressions/vqpu/transform.aeth)。

更多细节见 [设备内核和代理](DEVICE_KERNEL.md) 与 [可选 SDK](QUANTUM_PLUGINS.md)。

## 0.3 参数扫描与可观测量

以下命令从 0.3.0 起可用。将对应版本的工具目录加入 `PATH`，在源码根目录或已安装的包目录执行。默认 CPU 执行不依赖 GPU。GPU 命令需要对应提供方和驱动。

~~~sh
work=$(mktemp -d)
jxz qisa build examples/vqpu/two_spin.aeth "$work/two.aqi" 0.1 0.3
jxz qisa dump "$work/two.aqi"
jxz qisa observe cpu "$work/two.aqi" examples/vqpu/two_spin.json
jxz qisa observe metal "$work/two.aqi" examples/vqpu/two_spin.json
jxz qisa observe --budget-mib 96 vulkan "$work/two.aqi" examples/vqpu/two_spin.json
~~~

[双自旋电路](../examples/vqpu/two_spin.aeth) 在纠缠和旋转后通过 `suspend()` 标记观测点。[任务文件](../examples/vqpu/two_spin.json) 指定 5 个 Pauli 乘积、2 个活动参数和 4 组取值。第一行制备零态，依次得到 `[0,0,0,1,1]`，加权能量为 `-0.25`。命令返回一个 JSON 文档，按输入行顺序输出 `results`，每行的 `terms` 未乘权重，`energy` 为加权和，`gradient` 为该和对各活动参数的导数。

| 任务字段 | 约定 |
| --- | --- |
| `terms` | 必填非空数组。每项的 `pauli` 由 I、X、Y、Z 组成，最右字符表示 0 号线，长度必须与电路线数一致。`weight` 为有限实数，默认 1。 |
| `slots` | 顺序指定互异的常量表下标。参数在前，旋转字面量也可占槽。省略时选择整个表。未选槽固定为映像原值。 |
| `bindings` | 每行按 `slots` 顺序提供弧度值。省略时按映像原值执行一次。 |
| `gradient` | 默认 false。为 true 时须至少选择一槽。共享参数每次出现均贡献梯度，负角度按链式法则取符号。 |

命令在执行前检查全部输入。只计算首个暂停之前、所有线均已初始化的幺正前缀。该前缀若含测量、分支、重置或等待会报错。映像和暂停后的逻辑保持原样。任务最多 4096 行、65,536 项，并受 [JSON 输入及输出规模](LANGUAGE.md#44-json-文件管道与所有权030) 约束。GPU 和紧凑表示每条命令最多运行 65,536 次电路，梯度每个活动旋转位置额外运行两次。错误诊断写到标准错误，计算失败时不输出部分行。

| 执行器 | 数值与资源行为 |
| --- | --- |
| `cpu` | 稠密复数 FP64。期望值需一份状态，整组梯度通过伴随法共用两份状态，另需每槽 8 字节。22 位单状态 64 MiB，求两个导数至少需 128 MiB 加 16 字节，命令可用 `--budget-mib 129`。 |
| `metal`、`vulkan`、`cuda` | 复数 FP32 常驻设备。重放时复用门拓扑，更新变化的矩阵。按块计算配对振幅并归约，仅回读各项及状态信息。梯度复用电路和观测计划。 |
| `blocks`、`sparse`、`mps`、`density`、`tableau` | 在对应表示内直接计算。MPS 双线门需要相邻线和不超过 32 的保守键维上界，超限报错。密度矩阵上限 8 线。稳定子路径不接受旋转门。 |

预算默认为 64 MiB，约束状态池或设备队列。进程、驱动、JSON 和文件缓冲另占内存。报告中 `runs` 是电路运行次数，`matrix_updates` 为重放时更新的矩阵数，`submits` 和 `passes` 分别计主机提交和设备派发。`uploaded`、`downloaded` 是运行时计数的传输字节，`peak_bytes` 是池或队列计费峰值，`retained` 是任务结束后超出初始占用的计费字节。

源码构建可在任务文件之后显式传入 `PROVIDER VQPU.adk PAULI.adk`，用 `jxz device runtime/device/pauli.aeth --target metal -o "$work/pauli.adk"` 生成 Metal 的观测内核。已安装的命令从可执行文件所在的包中查找默认提供方和内核。指定设备不可用时返回错误。

库调用见 [FP64 观测和梯度](../tests/regressions/quantum/observables.aeth)、[多种状态表示](../tests/regressions/vqpu/products.aeth) 和 [设备重放](../tests/regressions/compute/observe.aeth)。`quantum_observe` 可借用调用方的输出区。`vqd_observer_new` 所用会话须活到观察器释放完毕。提交中的命令须先结束，再释放观察器和设备会话。

## 跨进程恢复

`vq_checkpoint` 用于进程内回滚。单独的 `vq_snapshot` 模块让可信监督进程在 `suspend()` 处保存精确联合态。调用方保管原始 QISA 和私有快照，并在恢复时按所有者单调分配新 epoch。旧句柄不能使用，恢复不退还已消耗的指令额度。磁盘格式 AQS1 只接收不含 WAIT、没有外部副作用且没有未决检查点的 CPU blocks 任务。设备会话、第三方句柄及任意设备内存不进入文件。

```sh
sh scripts/build_qisa.sh "$out/bin"
"$out/bin/qisac" build examples/vqpu/teleport.aeth "$out/t.aqi" 1.325 -0.812
"$out/bin/qresume" save "$out/t.aqi" "$out/s.aqs" 2
"$out/bin/qresume" resume "$out/t.aqi" "$out/s.aqs"
python3 -B tests/quantum_isolation.py --seed "$(command -v aethc)" --work-dir "$out/iso"
```

示例程序使用固定所有者及恢复代次来比较独立实验。服务端应将代次和已消费记录持久化，防止重复提交。存储按小端编码，包含 1600 字节定长头、按零轴代表排序的 FP64 联合态以及 32 字节摘要。头记录映像 SHA-256、轴置换与代数、活跃位、随机流、轨迹环及预算。恢复时先检查映像与摘要、所有权、额度、轴和归一化，再返回新任务。摘要能发现损坏，无法证明来源。禁止加载不可信快照。

隔离测试用新的临时目录、精简源码、独立 HOME 与 PATH 自举，对照两级生成结果、可执行文件链接表及 C/LLVM 在测量两侧的跨进程结果。可重复加 `--cudaq /path/to/bridge`，通过临时入口逐个挂接真实提供者，移除后验证显式调用失败、核心哈希和快照不变、原生任务仍能继续。`--device metal` 或 `--device vulkan` 强制再跑无量子 SDK 的设备服务。

## 独立差分与缩减

~~~sh
sh scripts/test.sh quantum --compiler "$SEED" --work-dir "$OUT/quick"
sh scripts/test.sh quantum --compiler "$SEED" --work-dir "$OUT/subset" --env "$QENV" --plugins aer stim
sh scripts/test.sh quantum --compiler "$SEED" --work-dir "$OUT/local" --all-installed --env "$QENV"
sh scripts/test.sh quantum --compiler "$SEED" --work-dir "$OUT/full" --mode full --backends llvm c \
  --device metal --env "$QENV" --strict --cudaq "$QPP16" --cudaq "$QPP17" \
  --cases 44 --width 8 --depth 60 --seed 308119 --plugin-cases 3 --shots 4096 --bench 15
~~~

默认只使用 CPU。指定设备后，必须加载真实设备并确认放置。`--mode full` 还运行轨迹与恢复、控制流、设备编译与调度、已选插件传输和故障注入。可加 `--selfhost /path/to/aethc-native` 复核同一批轨迹。安装目录仅从 `--env` 或 AETHER_QENV 读取，原生库始终显式列出。指定插件缺失即失败，严格模式要求六类都在。所有命令都不安装 SDK。

生成器按种子构造合法及故意非法输入。从源码编译和执行，参考程序则按每列非零项独立演化，并以六个解析案例校验。不同前端或封装共享的引擎不计为独立投票。纯态按内积对齐一个整体相位，检查每项、二范数和归一化。全幺正密度矩阵按纯态迹距离和逐元素误差对照，并检查迹、厄米性及纯度。两种带噪单线密度矩阵另求差矩阵特征值的绝对值之和的一半。采样采用双侧 Hoeffding 界，按预先确定的总箱数上界作 Bonferroni 校正，整轮错误概率上界为 10⁻⁶。仅要求分布一致。梯度每个参数分别记录绝对与相对误差，精确零点的相对误差记为空。

`diff.json` 给出逐项覆盖、失败、未安装和跳过原因。确定性偏差按相同实现和错误类别删减门、缩小角度、重新编号，再逐前缀定位。随机统计偏差只记录样本，避免重复抽样使显著性失效。`--inject-control` 仅改变测试用的字节码副本，预期以非零状态退出。使用 `failure-llvm-blocks/failure.json` 中的命令，或给原命令追加 `--replay 路径`。重放读取受限数据，不执行文件中的命令。

`qbank_dense` 仅供受信任监督进程导出完整、就绪、同属一个所有者的纯态，返回独立、占用池配额的 lease。逻辑位序不受合并顺序影响。所有采样与测量行为由被测执行器承担，参考程序不替执行器选择分支。

## 从终端批量运行含反馈的电路

~~~sh
sh scripts/build_device.sh "$OUT/bin"
sh scripts/build_qisa.sh "$OUT/bin"
AETHC="$SEED" sh jxz/build.sh "$OUT/bin/jxz"
export PATH="$OUT/bin:$PATH"
jxz qisa build examples/vqpu/bell_service.aeth "$OUT/bell.aqi"
jxz qisa run "$OUT/bell.aqi" 731 1
jxz qisa sample auto "$OUT/bell.aqi" 4096 731 6 7 1
~~~

单次 run 原样转交 vqrun，打印指令轨迹。sample 使用独立的 vqsample 命令。参数为执行器、映像、实验次数、初始种子、经典结果掩码，最后可附多组通道号和应答位。第 i 次使用初始种子加 i 对 2³² 取模。每次从初态开始。掩码 6 按低位在先选择经典位 1 和 2，通道 7 的应答 1 选择 X 基。CPU 可选 auto、blocks、tableau、sparse、mps 和 density，分别按 vq_planned 规划。结果包含实际执行器、选择原因和非零计数。最多选择 16 个输出位、1,048,576 个实验、64 个应答。掩码非零，应答的顺序、通道和数量必须与每次执行的 WAIT 匹配。未定义的输出、一次越界或错误均取消整份结果。

~~~sh
cc -O2 -fobjc-arc -dynamiclib runtime/metal/provider.m runtime/metal/bridge.m \
  -framework Foundation -framework Metal -o "$OUT/metal.dylib"
jxz device runtime/device/vqpu.aeth --target metal -o "$OUT/vqpu.adk"
jxz device runtime/device/sample.aeth --target metal -o "$OUT/sample.adk"
jxz qisa sample metal "$OUT/bell.aqi" 4096 731 6 \
  "$OUT/metal.dylib" "$OUT/vqpu.adk" "$OUT/sample.adk" 1023 7 1
~~~

GPU 命令在掩码后加提供方、同目标的 vQPU 和归约工件、并行批大小。Vulkan 使用对应库及两个 vulkan 目标工件。主机只发送固定的实验参数和消息。设备分配各工作组的随机流，执行 QISA、校验 WAIT、填写回复，再按掩码原子累加。每批对每条消息先执行再回复，另有初始化、最后一次运行和归约。宽网格的大工作量可拆为多条命令。在两次外部消息之间无内部循环时，除能力探针外，整轮只有末尾读取直方图和四个错误计数，驱动另有每次提交 4 字节的故障检查。无逐条轨迹或振幅读回。任一消息未按预期消费时不交付部分分布。

批大小可填 1 到 4096 的整数或 auto。整数指定并发上限，按这一次实验的总 shots 截断。超出预算时报错。auto 调用 vqd_sample_auto，按队列余量、字索引、单缓冲限制、直方图和控制行的成本选择只保留活跃态的批大小。对已报告的显存堆和余量至多取一半，另外预留 128 KiB 对齐及元数据空间。默认队列预算为 64 MiB。设备没有报告的物理内存不能靠队列上限推断。parallel 为所选容量，末批可更小。采样种子跟随实验编号，批大小不改变随机流。任何设备或分配错误均直接返回。

整轮采样可在设备上自动恢复 YIELD，交互调用仍在每次暂停时返回。把 WAIT 视作外部消息边界后，若两次消息之间没有环，则按程序长度除以 256 向上取整再加暂停点数安排派发。内部有环时用新版 sample 工件检查整批进度。每次探测返回 8 字节计数，直到全部轨迹暂停、结束或确实耗尽指令预算。不读回逐轨迹分支、PC 或测量结果。仅支持旧归约协议的工件无法执行该内部循环路径。交互式调用可直接用 `vqd_run`、`vqd_ticket` 和 `vqd_reply`。

### 采样设备与结果编号

Linux x86-64 的 CUDA 工具包需在构建时启用 [`--bundle-cuda`](DEVICE_KERNEL.md#可选-cuda-工作组)。显式请求的设备缺驱动、内核、资源或收到错误目标的 ADK 时，命令以非零状态结束。使用上文 Bell 映像即可复验。

~~~sh
jxz qisa sample --json cuda "$OUT/bell.aqi" 4096 731 6 --batch 256 7 1
jxz qisa sample --json cuda-branch "$OUT/bell.aqi" 4096 731 6 7 1
~~~

两条命令都应输出 `counts=[2098,0,0,1998]`。第一条用 16 个批次，第二条按分支共享。将 `cuda` 换成 `metal` 或 `vulkan` 即可选择对应设备。JSON 的 `mode` 与库中 `VQHistogram.mode` 对应，由实际执行的队列和算法确定。设备编号与采样模式是两个字段。

| 后端 | 队列编号 | 默认采样 | `-parity` | `-shared` | `-branch` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Metal | 2 | 6 | 9 | 11 | 13 |
| Vulkan | 3 | 7 | 10 | 12 | 14 |
| CUDA | 4 | 15 | 16 | 17 | 18 |

旧编号保持不变。直接使用设备库的调用者若曾把所有非 Metal 队列归入 Vulkan，应改为匹配实际模式。CUDA 此处使用 AetherLang 自有 ADK1 工作组，执行与取回结果均无需 Python 或 CUDA-Q。

### 两种共享策略

#### 在 GPU 上共享带反馈的轨迹

```sh
jxz qisa build examples/vqpu/bell_service.aeth "$OUT/bell.aqi"
jxz qisa sample --json metal-branch "$OUT/bell.aqi" 4096 731 6 7 1
jxz qisa sample --json vulkan-branch "$OUT/bell.aqi" 4096 731 6 7 1
```

[`vq_branch`](../stdlib/vq_branch.aeth) 以所有双线门建立保守的连通分量，把最多 32 次采样编为一组。每个分量先保存一份状态和一个成员掩码。只有部分成员执行门，或测量与复位产生不同结果时，才拆分该分量。未读出的复位结果也会投影纠缠的另一端。每个样本有独立的计数器随机序列和消息游标。所有分支、振幅和中途测量保留在 GPU 内，主机按预算分批，最后读取直方图和五个状态字。

仅接受前向控制流、最多 1024 条指令和每个连通分量最多 10 线。支持预先提供的 WAIT 输入、条件跳转、经典寄存器、RESET 与 YIELD。循环、外部实时回复和宽纠缠块仍用常规 vQPU。超限时返回错误。此模式显式选择，短任务和频繁分叉的程序未必更快。JSON 中 `forks` 是实际追加的分量状态数，`state_bytes` 是这一批为振幅预留的字节，`peak_bytes` 包括分配器对齐、控制区和直方图。

#### 末端测量共享

若所有门都在测量之前，可以显式启用 [共享采样](../stdlib/vq_shared.aeth)。日用包可自动找到同一后端的 vQPU 和 [born 内核](../runtime/device/born.aeth)。

~~~sh
jxz qisa build examples/vqpu/four_banks.aeth "$OUT/four.aqi" 1.0471975511965976
jxz qisa sample --json blocks "$OUT/four.aqi" 1021 4294967280 255
jxz qisa sample --json metal-shared "$OUT/four.aqi" 1021 4294967280 255
jxz qisa sample --json vulkan-shared "$OUT/four.aqi" 1021 4294967280 255
~~~

`components` 为分量数，`widest` 为最大分量线数。按门关系分块，逐个生成 FP32 纯态和条件概率树。每次采样占 4 字节累积结果，随机数按原 MZ、RESET 顺序取用。设备保留联合概率，不能用各线边缘概率独立抽样。手动指定时在掩码后依次给出提供方、vqpu.adk、born.adk。

该模式拒绝反馈、事件、重复测量同一线和覆盖同一经典目标。概率阈值附近不同精度可能产生不同单次结果。交互程序和一般采样继续使用 `metal` 或 `vulkan`，各条并行轨迹持有各自的完整活跃态。

### 从采样结果到 Script

~~~sh
work=$(mktemp -d)
jxz qisa build examples/vqpu/bell_service.aeth "$work/bell.aqi"
aethc build examples/vqpu/shot_parity.ath -O2 -o "$work/parity"
jxz qisa sample --json blocks "$work/bell.aqi" 4096 731 6 7 1 | "$work/parity"
jxz qisa sample --json metal "$work/bell.aqi" 4096 731 6 7 1 | "$work/parity"
~~~

两次应输出 1。JSON 的 `counts` 按选中的经典位压紧索引，从低位到高位排列，零计数也保留。脚本拒绝非法掩码、缺失槽、负数和总和错误，再以偶数个 1 的计数减去奇数个 1 的计数，最后除以总实验次数。GPU 包可直接按目标名运行，通道与回复值的写法和 CPU 相同。省略 `--batch` 时自动选择批量，也可以在通道前指定 `--batch 64`。旧版显式库与工件路径仍有效。

## 批量稳定子与奇偶观测

对于末端测量的 Clifford 子集，可显式选择 parity。它借用量子表，把每个生成元的 X 支持投影到至多 16 个输出位，在 GF(2) 上消元。再对副本顺序测量，取一个合法的起点以保留符号。每次采样从这个仿射空间均匀取一点。这个性质来自[稳定子态的二进制表示](https://arxiv.org/abs/quant-ph/0304125)。输出分布等价，随机序列与逐门模拟各自独立。

```sh
jxz qisa build examples/vqpu/noisy_clifford.aeth "$OUT/n.aqi"
jxz qisa sample parity "$OUT/n.aqi" 4096 731 7 0.25
jxz device runtime/device/parity.aeth --target metal -o "$OUT/parity.adk"
jxz qisa sample metal-parity "$OUT/n.aqi" 4096 731 7 0.25 "$OUT/metal.dylib" "$OUT/parity.adk"
```

最后一个数字给出每个 X 门后独立翻转的概率。经典位按掩码由低到高压紧。编译时逆序传播 Pauli 影响，一个事件可同时改变多个输出位。0 和 1 精确处理，其余概率按 2⁻³² 量化，若舍入后变成确定事件则拒绝。最多 256 个影响结果的随机故障。拒绝旋转、反馈、外部消息和对已重置位的再次测量。需要这些操作时选通用执行器。Vulkan 可换用 vulkan-parity 和对应工件。

从 Aether 调用 qf_project 可直接传入各物理位对多个奇偶量的贡献掩码，qf_flip 可附加相关输出翻转。examples/quantum/parity_ghz.aeth 在 1024 位 GHZ 上联合观察两端和全局奇偶。CPU 生成稳定子与采样方案，GPU 只接收方案和计数参数。至多八箱时，大批次每线程先在寄存器打包至多 15 个结果再合并。每批一次提交，回读直方图和驱动错误标志。qf_counts 和 qfd_counts 共享计数器规则与内存配额，调用方分别用 vq_histogram_free、qf_free 释放结果和方案。没有稠密展开、振幅读回或任意测量后的状态恢复。

## 稠密态规模与验收

QISA v1 的逻辑线数现可达 31，受活跃掩码限制。线数与联合块规模分开计算。CPU 显式使用 quantum_dense_pool 可给宽联合态分配 FP64 预算，旧 quantum_pool_new、无池构造器和 AQS1 磁盘快照仍以 24 线为界。AQS1 在保存与恢复两端拒绝更宽的任务。旧版装载器会拒绝超过 24 线的新版映像。

CPU 从全零态开始运行电路时，记录尚未参与任何门的轴，只遍历满足零位、目标和控制条件的振幅对。SWAP 会同时使两条轴离开未使用集合。直接更新既有状态的 quantum_apply 和 quantum_apply_if 不假设输入状态有零位。掩码控制可同时指定正控制和负控制。这里仍保留完整向量，内存预算和索引不变。

设备通过 vqd_layout 先计算五个缓冲的长度和所需字节。u64 检查通过后才收窄到 ADK1 的 u32 字索引。vqd_open 和 vqd_evolve 预留与活跃状态等大的恢复区。vqd_open_live 和 vqd_evolve_live 只分配活跃向量，拒绝快照。vqd_read_amplitudes 以复振幅为偏移和元素数，以 f32 个数为目标容量，禁止跨行、跨快照读取。设备缓冲还受单次分配上限、驱动对齐和剩余队列预算限制。vqd_layout 不承诺一定能分配。

小向量保留单工作组的动态执行，短的直线前缀可平行分片。更大向量每条轨迹按预算分配多个工作组。每个工作组维护私有游标，读取同一个不可变程序。设备根据已知零位给当前门的振幅对索引计算上界。SWAP 即使只有低位输入非零，也必须把另一个轴可能为 1 的位置纳入上界。8、16 和 22 位用例分别检查普通工作组、直线前缀和合作网格。量子门、投影局部和、全局折叠及坍缩分派之间由设备队列保证可见性。每 64 门检查一次范数再缩放。所有分片按相同顺序归约和取样，独立执行同一分支。工作组之间无需忙等。每个逻辑时间片以 GPU 派发次数为上界。无回边且不能跳过暂停点时，可按段缩短上界。恢复后重用通用上界。一次提交至多 256 次派发，大向量还按每条命令最多 16 GiB 活跃状态遍历量分批。该计数用于安排工作量，实际内存流量由操作决定。

更新设备程序请重新执行 jxz device。宽状态和单份状态会先通过 4 字节能力探针拒绝旧控制器。默认队列或 CPU 池预算为 64 MiB，run 和 sample 都可指定正整数上限。各引擎独立计费，预算不包括运行库、SDK、普通堆内存或驻留集。硬件、层级和严格模式均须显式选择。

~~~sh
jxz qisa build examples/vqpu/scale_feedback.aeth "$OUT/grid.aqi"
jxz qisa run --budget-mib 128 "$OUT/grid.aqi" 731
jxz qisa sample --budget-mib 80 metal "$OUT/grid.aqi" 5 731 3 \
  "$OUT/metal.dylib" "$OUT/vqpu.adk" "$OUT/sample.adk" auto

sh scripts/test.sh quantum-scale --compiler "$NATIVE" --work-dir "$OUT/core"
sh scripts/test.sh quantum-scale --compiler "$NATIVE" --work-dir "$OUT/metal" --device metal --repeat 3
sh scripts/test.sh quantum-scale --compiler "$NATIVE" --work-dir "$OUT/vulkan" --device vulkan --mode stress --repeat 3
sh scripts/test.sh quantum-scale --compiler "$NATIVE" --work-dir "$OUT/pressure" --device vulkan \
  --mode stress --only pressure --pressure-qubits 28 --strict-stress
~~~

直接入口为 python3 -B tests/quantum_scale.py。可附 --provider 指定驱动库，--devicec 和 --qisac 指定已构建的工具。无设备参数仅运行 CPU，含 16 位 384 门、20 位 160 门和 22 位 128 门的附加全态对照。cpu-depth 的参考为独立 FP64 向量，解析乘积只适用于初始制备，未使用时 analytic_l1 为 −1。设备验收要求 1–8、12、16、17、20、22 位逐振幅比对。22 位每个采样层对照单独实现的 FP64 参考，联合验证范数、保真度、逐项概率、总变差、高位 X/Y/Z 与多位边缘分布。深度覆盖初始 29 门及 63、64、65、128、257、384 门。误差门槛在 grid_scale.aeth 中固定。四种并发组合均保留 32 MiB 状态和 32 MiB 快照区。额外的 4×17 验证多个合作网格并行。公平性按每个就绪任务在同一轮内完成一个等额时间片检验，不保证物理执行顺序。

stress 追加 24、26、28 位单份向量。使用同一非均匀复数制备、长跨度控制和置换电路。高位分块读取每个复数，与独立的解析乘积和逆置换比对。解析方法先在 3–22 位的验收尺寸与完整向量交叉验证。压力组不运行深层参考或全态快照。29 和 30 位仅可按 --pressure-qubits 明确请求，是否能运行取决于设备。

scale.json 记录每个进程的内存预估、余量、运行结果和耗时，results.json 保留命令及输出。预检计算两份状态、执行器控制行、队列余量、工作窗口、参考态和运行库预留，按实际用到的项收费。每次执行前重新探测宿主物理内存，排除交换区，并核对 GPU 的最大缓冲和可用堆信息。--cap-mib 只能进一步压低预算。正式用例因预算不足会非零退出，压力组记录跳过原因，--strict-stress 要求每项都运行。

### 选择 Vulkan 物理设备

适配器按设备类型、计算队列、缓冲区限制和可映射内存等能力运行。会排除 CPU 软件设备。可用 `AETHER_VK_VENDOR=10de` 等十六进制厂商号筛选，`AETHER_VK_DEVICE` 指定十六进制 deviceID，再用 `AETHER_VK_INDEX` 选择匹配设备中的十进制序号，从 0 开始。计数单位是物理设备，不随单卡的队列数量变化。筛选失败时不会换到另一块卡。序号随枚举顺序变化，运行记录应保留实际设备和驱动。

默认优先使用设备本地、可映射且主机一致的内存。部分核显另有较大的系统内存堆。仅对此类设备，可在启动进程前指定 `AETHER_VK_HEAP=shared`，将分配限定在同一个非设备本地、可映射、一致且有主机缓存的堆。独显、无兼容堆、不匹配的缓冲区类型或无效设置都会让显式 Vulkan 作业失败。清空此变量恢复默认。两种选择分开校准，队列限额和宿主物理内存预检仍然生效。旧版提供程序可能忽略该变量，复验时核对提供程序摘要和实际报告的堆容量。

调度样本 `submits` 包含计算和中转读回。新记录分别提供 `compute_submits`、`transfer_submits`、`transfer_bytes`，其中最后一项是 `bytes_down` 中通过中转缓冲区传回的部分。直接映射读取也会产生主机读取字节。缓存仍接受整份缺少这三个字段的旧记录，拒绝部分缺失或互相矛盾的新计数。

同一 Vulkan 程序可在多个厂商和代际间复用。每台设备的驱动、可用堆、最大缓冲和内核正确性需要分别验收。通用 Vulkan 路径不依赖 CUDA-Q。厂商插件的 SDK 和设备要求单独核验。

### 大块读回

`device_read` 和 `sv_read` 保留 1 MiB 的中转上限。有余量的调用方可用 `device_read_window(s,key,offset,count,dst,DEVICE_STAGE_LARGE)` 或 `sv_read_window(binding,host,true,DEVICE_STAGE_LARGE)` 显式申请 4 MiB 的上限。偏移和数量仍以 32 位元素计，窗口以字节计。只接受 `DEVICE_STAGE_WINDOW` 和 `DEVICE_STAGE_LARGE`。前者维持原行为。

中转只用于需要它的 Vulkan 独显缓冲区。使用大窗口时为队列额外预留 3 MiB，现有预算放不下时先尝试原有 1 MiB 窗口。提供程序可以在尚未发出复制命令时选择一致映射。提交失败、设备丢失或同步失败均返回错误。已提交的中转数据要等待成功才复制给调用者。整个读取返回错误时不得使用部分结果。内存上限较紧或任务只取少量采样值时，保留默认读取。

### Android arm64 日用工具

在已安装 NDK、glslc 和 SPIR-V Tools 的构建机上，`BIN` 指向本机 LLVM 种子及 devicec，`OUT` 指向可写外置目录。

```sh
python3 -B scripts/package_android.py --compiler "$BIN/aethc" --devicec "$BIN/devicec" \
    --cc "$NDK_BIN/aarch64-linux-android29-clang" --work-dir "$OUT/adk" --output "$OUT/phone-core"
```

保存构建输出的清单摘要。将目录传入设备的私有可执行存储，在 Termux 以应用自己的身份进入该目录。已安装 Clang 时可本机构建 Core、运行 JXZ、编译 QISA、执行 Vulkan 采样与观测。包内含自举 Core 编译器，Rust 种子的完整 Script 前端和跨目标工具仍需在桌面运行。

```sh
sh android_daily.sh full
sh install_android.sh "$PREFIX" "$MANIFEST_SHA256"
```

没有 Clang 的 Android shell 可以设置私有 `TMPDIR` 运行 `sh android_daily.sh emit`，此项只验证检查、C 和 LLVM 文本输出、JXZ 和量子工具。安装采用独立的 `opt/aetherlang/releases/<摘要>` 和相对命令链接，保留旧包。在旧目录用旧摘要重新执行安装命令即可切回。安装器只接受带源提交的包，遇到既有同名命令会停止。

### 不在目标机安装编译器的验证

用启用 LLVM 的种子、Zig、可信的 x86-64 Linux 内核与 QEMU 可在宿主运行 Linux 检查。来宾只有 512 MiB 内存，无网络、宿主挂载或交换设备，工作进程切换为 UID 65534，地址空间限制为 256 MiB。验收涵盖索引、16 和 22 位全态、块合并、稳定子、稀疏态与 MPS。模拟 CPU 的计时不能代表物理机器。

```sh
python3 -B tests/quantum_scale_cross.py --compiler "$SEED" --work-dir "$OUT/guest" \
    --linux "$BZIMAGE" --backends llvm c
python3 -B tests/quantum_scale_cross.py --compiler "$SEED" --work-dir "$OUT/kit" \
    --windows --cc "$MINGW_CC" --include "$VK_HEADERS" --library "$VK_IMPORT_LIB" --backends llvm c --with-observe
python3 -B tests/quantum_scale_cross.py --compiler "$SEED" --work-dir "$OUT/phone" \
    --android --cc "$NDK_BIN/aarch64-linux-android29-clang" --backends llvm c --with-observe
python3 -B tests/quantum_scale_cross.py --compiler "$SEED" --work-dir "$OUT/arm" \
    --linux-arm64 --cc "$ARM_CC" --include "$VK_HEADERS" --library "$ARM_LIBVULKAN" --backends llvm c --with-observe
```

第四条命令的编译驱动须接受 `--target=aarch64-linux-gnu`，例如配置好目标库的 Clang 或调用 `zig cc "$@"` 的脚本。`ARM_LIBVULKAN` 指向目标的 `libvulkan.so.1`。复制生成的 `linux-arm64-*` 目录并保留执行位，进入目标机目录按下列顺序验收。示例指定高通，换卡时同时替换两处厂商号。

```sh
python3 -B portable_quantum.py
python3 -B portable_quantum.py --vendor 5143
AETHER_VK_VENDOR=5143 python3 -B quantum_scale.py --prebuilt . --work-dir results \
    --device vulkan --provider ./vulkan.so --backends llvm c
```

Windows 和 GNU/Linux 的 `--with-observe` 测试包需要 Python 3.10 或更高版本。先运行 `portable_quantum.py` 校验清单和 CPU 管道，再用 `--vendor` 指定显卡验证观测、梯度、采样和 22 位读取。Windows 可用 `py -3 -B portable_quantum.py --vendor 10de` 或换成 AMD 的 `1002`。执行结果保存在 `results-*.json`。多个厂商分开运行规模测试时，请分别设置环境变量 `AETHER_VK_VENDOR` 和独立的输出目录。

第二条命令还需要 glslc、支持 --target 的 MinGW Clang 或 zig cc 包装器、Vulkan 头文件和 x64 导入库。精简的导入库也须包含 vkCmdCopyBuffer。输出目录含 SHA256SUMS、SPIR-V、预编译 QISA 和 C、LLVM 两组程序。复制整个目录到受信任的 Windows x64 测试机，使用 Python 3 和机器已有的 Vulkan 驱动运行 run.cmd。可附 --backends llvm c。无设备时仅测 CPU 可执行 `py -3 -B quantum_scale.py --prebuilt . --work-dir cpu`。查看 results/scale.json 里的设备、二进制哈希、内存预检与逐项结果。仅交叉链接无法证明 Windows 驱动执行成功。

第三条命令需 glslc、SPIR-V 工具和 Android NDK。NDK_BIN 指向宿主的 LLVM 工具目录。把命令输出的整个 android-arm64-* 目录复制到手机上允许执行程序的独立目录，保留可执行位。可通过设备 MCP 或 adb 传输。以 Android shell 身份进入该目录后执行以下命令。手机不需要 Python 或编译器。`--with-observe` 增加 `features` 组，检查观测与梯度、分块采样、随机噪声、迁移回滚和反馈调度。传回的每份日志都要用同一构建目录验证。

```sh
set -e
for b in llvm c; do
    for group in core dense tasks pressure features; do
        sh run.sh "$b" "$group" > "$b-$group.log"
    done
done
```

将日志原样传回宿主的 LOGS 目录，KIT 指向原始构建目录。在仓库根目录运行下面的校验。程序核对清单、每个测试的预算、退出状态、误差和资源回收。正式项阻塞会失败，压力项允许带原因跳过。只执行 `sh run.sh llvm` 会依次执行前三组，可用同一工具核验这一份日志。

```sh
set -e
for b in llvm c; do
    for group in core dense tasks pressure features; do
        python3 -B tests/quantum_scale_android.py --kit "$KIT" \
            --log "$LOGS/$b-$group.log" --output "$LOGS/$b-$group.json"
    done
done
```

手机每个用例开始前都重读 MemAvailable，预留系统余量，整组最高预算 1 GiB，不计入交换空间。对照驱动的最大缓冲区及堆限额后才启动工作负载。构建时对可执行文件和提供方库都设置了 [16 KiB ELF 对齐](https://developer.android.com/guide/practices/page-sizes)。Fold6 实测为 4 KiB 页，尚无 16 KiB 页设备的运行记录。
