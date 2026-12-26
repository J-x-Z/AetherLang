# CPU 上的可跟踪 MPS 与开放系统

Core 标准库在主机上使用双精度复数。既可独立调用，也可显式提交到 vQPU。现有 `vq_chain`、`vq_planned` 和插件保持原有准入条件。[网页接口](WEB.md#量子任务与编辑器)支持显式路由和按预算申请密度矩阵。

## 复验

从源码根目录分别选择自举编译器和种子编译器。测试仅依赖 Python 标准库、Aether 编译器和已有的宿主 C 工具链。

```sh
python3 -B tests/mps04.py --compiler "$SDK/aethc-native" --work-dir "$WORK/mps-native" --legacy
python3 -B tests/mps04.py --compiler "$SDK/aethc" --work-dir "$WORK/mps-seed"
```

默认依次运行 LLVM 和 C。每个后端包含七个新程序，`--legacy` 另跑五个未经修改的 vQPU 回归。输出目录的 `quantum04.json` 记录编译器摘要、命令、耗时、体积、警告、结果与差分误差。完整数值、各步谱和振幅在 `*.run.txt` 中。

## 接入 QISA 任务

[可运行案例](../tests/regressions/mps04/tasks.aeth)通过 `qisa_circuit` 构造包含显式挂起、测量、重置和释放的任务。直接运行可使用以下命令。

```sh
"$SDK/aethc-native" build tests/regressions/mps04/tasks.aeth --backend llvm -O2 -o "$WORK/tasks"
"$WORK/tasks"
```

- `vq_routed(image,owner,seed,budget,steps,bond,approximate,trace,values)` 返回普通 vQPU 任务，表示编号为 `VQ_ROUTED`。QISA 的 31 线限制不变。`steps` 限制逻辑指令总数，恢复时已用燃料不退。`trace` 是包含路由 SWAP 的物理门记录数，`values` 是保存奇异值的标量容量。每个逻辑门及其路由一起提交，错误时查看 `t.frame.bank.route.reason`、`needed` 和 `available`。重置和测量消耗任务随机流，线路日志仅记录酉门。
- 暂停时可以按逻辑线序调用 `vq_observe_terms`、`qbank_expect` 和 `qbank_dense`。内存检查点深拷贝已提交的谱、映射和链，并按完整容量另行计费。恢复后重新申请句柄。完成时释放日志和链，保留 `final_chain`、`final_steps`、`final_swaps`。取消或销毁后原指针失效。精确态可在挂起点通过稠密中转迁往状态块，预算不足或有截断时拒绝。没有为该表示增加磁盘快照或跨设备传输格式。
- `vq_density_budgeted(image,owner,seed,budget,steps)` 使用下文的双矩阵预算，支持通道、测量和内存检查点。原 `VQ_DENSITY` 规划入口仍以 8 线为限。

两套编译器的 C 和 LLVM 输出均通过四线全部 256 个 Pauli 字测量对照、32 个随机流的恢复与迁移、五类预算回滚。12 线六对 Bell 态键维达到 64，核对全部 4,096 个复振幅，池峰值 2,806,912 字节。31 线首尾 Bell 对插入 29 次路由 SWAP，池峰值 14,160 字节。九线密度矩阵含检查点的峰值为 16 MiB，施加重置通道和恢复原态后的读数分别为 1 和 257。以上均为模拟器池内用量，未包含进程和任务元数据。

[`vq_sample_routed`](../stdlib/vq_sample.aeth) 在每次采样前创建一条新的精确轨迹。参数依次为实验描述、总字节数、键维上限、每次采样可用的物理操作数和谱元素数。先扣除直方图空间。任何一条轨迹超额都返回错误并销毁部分结果。采样接口使用模式号 8，与 Metal 的 6 和 Vulkan 的 7 分开。旧 `vq_sample` 的模式和值不变。`qp_density` 保留原本的 8 线限制。需要更大参考时用 `qp_density_budgeted(image,noise,bytes)` 指定两个矩阵的预算，另为短时的初态向量留出空间。

## MPS 的使用与预算

在 `use quantum::*;`、`use quantum_mps::*;`、`use quantum_mps_route::*;` 后使用以下接口。

- `qm_new(pool,n,cap,approximate)` 分配固定容量。每个站点的实际左右键维由 `bonds` 指定，链长 1 至 256。包含全部分解临时区的字节数为 `qm_bytes(n,cap) = 32(n+5)cap²`，超出单块上限或形状无效时返回 0。`qm_resize(s,0)` 按有效键维收紧。直接调用 `qm_apply` 仍要求双线门相邻。
- `qm_run_new(pool,n,limit,approximate,steps,values,verify)` 创建动态链。容量从 1 开始，仅在分解要求更高的秩时增长。精确模式 `false` 保留所有计算出的非零奇异值，`limit=0` 仅受存储限制。显式近似模式 `true` 要求正上限，只有超出指定上限时才截断并重新归一化。池不足时返回错误。精确模式仍受 FP64 舍入影响。
- `qm_run_apply(run,gate)` 将目标线向控制线移动，直到相邻。插入的 SWAP 同时调换站点标签，用户要求的 SWAP 只改变量子态。`logical[site]` 和 `position[wire]` 互为逆表。`qm_run_expect`、`qm_run_dense` 接受逻辑线序。请勿直接修改运行器拥有的链、参考态、日志或映射。成功提交后，旧链的借用指针失效。结束时调用 `qm_run_free`。
- `steps` 包含插入的 SWAP，`values` 是所有局部分解的非零奇异值总槽数。`qm_log_bytes` 含事件、谱和每一步的完整键维。一次逻辑门在副本上执行，成功后一起提交链、映射、参考态和记录。失败时只读 `count` 和 `used` 以内的已提交记录。池的历史峰值可能包含失败的尝试。
- 不校验时运行器需要日志、原链和试算链共三个池槽。`verify=true` 另需两个槽，各容纳一份 `16 × 2^n` 字节的稠密纯态。此时每个物理步骤都在逻辑线序下计算与独立稠密执行器的振幅向量 L2 距离。关闭校验后 `measured=false`，`error` 不代表测量结果。池计费包含各数据缓冲区与显式工作区，排除句柄、栈和分配器开销。调用方需串行访问池。

遇到 `Q_LIMIT` 时，运行器的 `reason` 给出 `needed` 与 `available` 的单位。

| reason | 限制 |
| --- | --- |
| `QM_STEPS`、`QM_SPECTRA` | 剩余物理步骤数、剩余奇异值槽数 |
| `QM_BOND` | 精确模式要求的秩与指定上限 |
| `QM_BYTES`、`QM_BLOCK` | 本次暂存所需的池字节、单块存储字节 |
| `QM_SLOTS` | 同时存活的池槽数 |

`steps[i]` 给出物理操作与逻辑线号、切口、容量和保留键维。`bonds[i*(n+1)+cut]` 保存各切口维度。`values[offset:offset+rank]` 是归一化之前按降序排列的非零奇异值，前 `bond` 项保留。`discarded` 为丢弃平方和占本步骤总平方和的比例。`sum_loss` 仅作诊断，不能据此推断全局误差上界。`scratch` 统计分解临时区，已含在 `staged` 的试算链内，`staged` 还包括启用校验时的参考副本。`peak_staged` 为成功步骤的最大暂存值，`pool_bytes` 含同池的其他分配。

分解保留复 Givens QR 和单边 Jacobi SVD。旋转由单位列的相关量和范数比决定，小列使用缩放范数。64 轮仍未收敛、归一化异常或被截断的非零值平方下溢时返回 `Q_NUMERIC`。

## 收缩路径与观测量

`qm_ising(s,h,j,path,workspace)` 计算物理链上的开边界 `h ΣXᵢ + j ΣZᵢZᵢ₊₁`。有过重排时相邻关系由当前 `logical` 表给出。`QM_PRODUCTS` 逐项收缩，`QM_MPO` 的三个通道分别传递恒等、待配对的 Z 与累计和。

`qm_ising_plan` 按实际左右维数 L、R 将一次转移计作 `2LR(L+R)` 次复乘加，MPO 每个有效转移另计 `R²` 次加权累加。`QM_AUTO` 选择活跃工作区预算内估计运算较少的路径。工作区从已计费的分解空间复用，`workspace=0` 不再额外限额。模型只比较这两种收缩顺序，不能预测设备耗时。

[增长测试](../tests/regressions/mps04/growth.aeth) 比较 96 线 GHZ 和跨切口的多对 Bell 态。前者键维为 2，后者 14 线达到 128。12 线保留 64 项时精确，限制为 32 项时最后一步丢弃权重为 0.5，实测振幅 L2 约 0.76537。[拒绝测试](../tests/regressions/mps04/rollback.aeth) 覆盖路由中途失败和资源释放后重试。独立 Python 参考逐前缀比较复振幅，并用偏迹纯度复核奇异值四次方和。

## 密度矩阵和开放系统

`quantum_density` 的 `qd_new` 和 `qd_from_dense` 保留 8 线入口。`qd_budgeted` 和 `qd_from_dense_budgeted` 按 `qd_bytes(n)=32 × 4^n` 计费，含状态矩阵和工作矩阵。9、10、11、12 线分别需要 8、32、128、512 MiB。单块上限 1 GiB，13 线已超出。本轮最大实跑 10 线。复制和偏迹另占池空间。`qd_valid` 检查迹和厄米残差，阈值为 1e−10，对厄米部分加 1e−10 I 后做带主元 LDL 检验正性。最坏时间随矩阵边长的三次方增长。

`quantum_open` 的 `QNoiseBin` 指定正时间间隔 `dt`、`wire`、`peer`、角频率 `omega` 和三个非负速率。每个时间箱使用恒定的 Lindblad 生成元，箱间允许换线和改参数。哈密顿量为 `omega Z/2`，跳跃算子如下。

| 参数 | 跳跃算子 | 作用 |
| --- | --- | --- |
| `relax` | `√relax · σ₋` | 激发态布居按 `exp(−relax·dt)` 衰减 |
| `dephase` | `√(dephase/2) · Z` | 非对角项额外乘 `exp(−dephase·dt)` |
| `pair` | `√pair · Z ⊗ Z_peer` | 一次共享相位翻转，保持同奇偶性的相干项 |

`qo_lindblad` 原地执行一个箱的解析解。`qo_timeline` 从借用的初态生成末态副本和每个右端点的 X、Y、Z 期望，失败不改变输入。用 `qo_series_free` 一起释放结果。该解只适用于表中的生成元。[独立参考](../tests/mps04.py) 对两线纠缠输入直接积分主方程，每箱做 128 个 RK4 子步。

`qo_batch` 从纯态出发，复用一个稠密向量运行随机轨迹。每箱固定三个计数器，末端 Z 测量与读出各占一个。相同 seed 按全局 `start` 分批可重放，超出 32 位计数空间时拒绝。抽样使用 32 位区间中点，低于该分辨率的稀有事件应以密度参考检查。`mean` 和 `m2` 是末端测量前每条轨迹上指定 Pauli 项的均值和离均差平方和。`true_ones` 是终测结果为 1 的次数，`reported_ones` 另受 `p01=P(报1|真0)`、`p10=P(报0|真1)` 影响。读出混淆只改记录。[统计测试](../tests/regressions/open04/trajectory.aeth) 对八个固定种子比较短、长批次的均方根误差及抽样标准误。

`qo_weak_z` 实现重复的有条件弱 Z 测量。每个间隔取 `m=√(1−exp(−2·rate·dt))`，结果 0 的 Kraus 矩阵为对角元 `√((1+m)/2)` 和 `√((1−m)/2)`，结果 1 交换二者。函数根据给定均匀数抽取结果，并更新整个条件态。忽略记录时相干项乘 `exp(−rate·dt)`。这是连续监测的离散时间模型。`qd_expect` 和时间序列中的观察没有测量反作用。
