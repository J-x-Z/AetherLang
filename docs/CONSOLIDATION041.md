# AetherLang 0.4.1 巩固结果

2026-12-27 UTC · `work/aetherlang-04` · 起点 `f85e930` · macOS arm64 `83fd9e4` / LLVM 23.1.8 · Windows x64 `17acd15` / LLVM-MinGW Clang 21.1.8

**Mac mini M4 和 CachyOS x86_64 日用版本为 0.4.1。** 两套独立 SDK 的产品源码固定在 `3df66b8`，切换后在普通登录环境重跑了编译、运行和设备采样。工作区后续提交补充 CI、测量记录和文档。本文用 D9、`17acd15` 标注版本号仍为 `0.4.0-dev` 的历史开发包。下文的 D9 性能数据来自原始测量，没有更换标签。详见[日用验收](#日用验收)和[安全报告](SECURITY041.md)。

**[Windows 追加验证](#windows-x64-实测)**。独立 SDK 完成双后端自举、工具、Win64 ABI 和实际 Vulkan 执行。RTX 3060 Laptop 用更大窗口读回 32 MiB，六对进程的耗时中位降幅为 LLVM 56.9%、C 58.2%，队列峰值多约 3 MiB。Radeon 核显默认堆有两项双 22q 任务超出预算，显式共享堆全部通过。首轮枚举物理设备约需 14 秒，频繁启动子进程的应用仍受影响。两项内存优化都保留为显式选项。下文未另行指定平台的旧对照数据均为 M4。

[复现与回滚](#使用与复验) · [数据与复核方法](results/consolidation041/README.md) · [逐个消费者的更新方式](CONSUMERS041.md) · [安全、保护成本和平台矩阵](SECURITY041.md)

## 先回答五个问题

**1. 哪些原有程序会变快？** 换成包含新版标准库的 SDK 并重编，M4 上 22q FP64 深档稠密计算 P50 从 94.55 降到 78.49 ms，12q 逐帧模拟从 241 降到 199 µs。完整状态导出的改善比只读观测更大。2q 短任务、10q Pauli 组合没有稳定收益。换编译器却保留旧库的交叉对照没有复现主要收益。旧原生代码与旧 WASM 调用方都已在副本上原样重建。内嵌网页须重打包，原有静态程序须重新链接，已部署版本不会自动变化。

**2. 量子模拟的三个主要成本在哪里？**

- **状态遍历和完整展开**。12q 的单线分布从 11.13 降到 1.28 µs，12q GHZ 稳定子完整导出从 56.13 降到 0.71 µs。Web 标量、SIMD 和 Worker 也有收益。并非所有线路都需要展开。
- **重复准备、验证和重新建态**。8q 线路建计划从 804 降到 602 ns。4q、8q 的 128 条轨迹复用已校验映像后，配对吞吐分别提高约 61%、51%。另对固定角度的 16q 同轴旋转样本[显式合并相邻门](#显式合并相邻旋转)，同版 CPU 热耗时下降约 47%，但单次离线处理约需 6 ms。变参、外部资源、错误状态和随机流仍按原契约处理。
- **设备同步与排队**。12q 上传复用减少 592 B，Metal 与 Vulkan 的配对延迟分别下降约 9% 和 14%，但同一版的 CPU 仍快得多。100 个小任务轮转时约 99% 的准入到释放时间用于等待。GPU 版本间速度和多租户端到端加速均无充分证据。

**3. 谁赢了后端选择？** 最终 5 次 u32 标签图校准均选常规 LLVM，相对通用路径 P50 比值中位为 0.848。早一轮 5 次有 1 次选 Direct LLVM IR。Direct ISA 确实跑过机器指令、边界和 ABI 校验，未赢得这项选择。60 个留出量子请求均选 CPU，59 个与最快强制臂一致。两个选择实验的候选空间不同，切勿把标签核结果套到完整线路。

**4. 开发本身改善了多少？** 编译器自检约 286 → 78 ms，生成 LLVM IR 约 632 → 311 ms，整次 LLVM 自编译约 3 s，未稳定变快。自举工程的热增量与热整包约 681 对 2,761 ms。JXZ 两作业探测优化的配对耗时下降 18.34%。工程补全约 10.62 → 0.38 ms。JSON 成本表解析 151 → 89 µs。LLVM 张量反传、四宽 MLP 评分吞吐分别提高 55.6%、48.5%，同一 MLP 训练下降 1.6%。库收益需要重编，工具侧收益需要更新对应的 JXZ、LSP 或驱动。

**5. 采用与否如何决定？** 默认保留精确遍历、紧凑梯度、解释一致的 JSON 和模块扫描、可失效的编辑器复用、失效结果拒绝。设备驻留、检查点重算、性能档案和大文件接口按场景启用。未启用近似替代、强制 GPU、跨设备复用性能档案或普遍套用 Direct ISA。撤回造成短任务退化的循环试验。正式发行仍要完成原生平台验收、处置工具包中保留的上游路径标记、签署可信发布清单并复核分发物。没有测得可信的能耗收益。

## 日用验收

| 平台 | 包清单 SHA-256 前缀 | 实际执行范围 |
|---|---|---|
| Mac mini M4 | `9bb1725ac9b8` | LLVM 23.1.8 随包，C、LLVM、Metal、MoltenVK、MCP 和四个 SDK，旧 0.3.3 可回滚 |
| CachyOS x86_64 | `7345eec520da` | Ryzen 7 5800H，系统 LLVM 23.1.5，RTX 3060 Laptop 的 CUDA 与 Vulkan、Radeon 核显的 Vulkan，旧 0.3.2 可回滚 |
| Windows x64 | `950742e27d5d` | 最终包两次构建的 657 个文件相同。下方实机结果属于 `17acd15`。新版 Windows 安装待验证 |
| Web | `f24092c79093` | 50 项清单。44 个在线与离线页面文件与三浏览器实测版本逐字节一致。本机对照程序另验 |

[完整清单与测试记录](results/consolidation041/daily.json)保存两轮包指纹。[离线复核方法](results/consolidation041/README.md#041-日用实测)列出每个数据表的口径。macOS 上游 compiler-rt 有已核对的构建路径标记，未做正式签发。Linux 包依赖本机 LLVM 动态库及驱动。切换只更新 AetherLang 前缀，保留旧版目录及系统默认 Rust、Clang 配置。

**日常命令。** 两台主机都在独立前缀中演练旧→新→旧，再更新默认工具链。使用普通终端的 `aethc`、`aethc-native`、`jxz` 与 `aether04`，把包内 `examples/language04/circuit` 的 Core 和 Script 文件拷到源码树以外，用 C、LLVM 两后端构建并逐字节比较输出，另与 Rust 种子编译结果对照。两台主机的 JXZ 分支采样各跑 4,096 次，固定种子 731，计数 `[2098, 0, 0, 1998]`，计量残留 0 B。M4 同时复制 SDK 和打包时 MCP 首次探测 LLVM 超过 5 秒，错开后连续三次 0.13 秒，原超时设置下通过。Systems、Surface、Composite 和项目查询在两机都通过。

**本轮修正。** 原生 CUDA 的直方图过去返回 Vulkan 的模式编号。现在 `jxz qisa sample --json` 和 `jxz qisa observe` 都能选择原生 CUDA。新增模式 15–18，依次为普通、奇偶、共享和分支，旧编号与 ABI 不变。设备与镜像不匹配时终止。五个设备与提供程序组合各通过 177 项采样检查和 22q 观测、梯度与清理检查。这条路径使用 ADK1，不依赖 Python 或 CUDA-Q。张量求和回归也改用补偿求和契约，`1e16 + 1 − 1e16` 返回 1，并保留顺序累加得到 0 的独立反例。

**Linux 量子规模。** `bc40dba` 先验三路设备，每路 80 项，包含 CPU 对照及 11+11q 合并与回滚。C、LLVM 及三路设备共 [54 次 22q 独立对照](results/consolidation041/linux-reference.csv)，每次比较 4,194,304 个复振幅。最大分量误差 5.38e−8 以内，范数误差 4.44e−7 以内，概率 L1 误差 4.73e−7 以内。修改设备选择后，`3df66b8` 对每路重验 44 项，包括最深 384 门的七层对照、跨高位交换、1×22q、64×16q、256×14q、1024×12q 和取消恢复。所有任务组均得到服务。三条路径在预估后还分别完成了 24、26、28q 的解析参考压力档。28q 预估 2,494,693,376 B，每路一次，不能据此给设备排名。

**读回有条件地变快。** 在 Linux/Vulkan 上读回 32 MiB，每次比较 1 MiB 和 4 MiB 窗口。RTX 的 48 MiB 上限下，LLVM 合并样本中位数从 60.46 降到 28.38 ms，C 从 59.02 降到 28.58 ms。六对进程的降幅中位数分别为 52.43% 和 51.42%。收紧到 35 MiB 后只剩约 2%–3%（各一次）。Radeon 走映射路径，两档都约 163 ms，未见收益。大暂存窗口继续按需申请。

**自动调度。** 两机各校准 162 条记录并执行 60 个留出请求，全部选择 CPU。M4 本轮 60 次与最快强制路径一致。CachyOS 有一次 `test-deep-17-1-warm-throughput` 选慢，CPU 0.752 ms、CUDA 0.593 ms，相差 26.76%。不要将这组短任务结论套用到长驻 GPU、改变量子规模或不同负载的机器。

**Web。** Chromium 160 和 WebKit 27.2 各 68 项 SDK 检查，使用 Apple GPU。Firefox 162 走无 GPU 的显式回退，46 项。三者各覆盖 9 个页面与打开方式组合。Node 复核 180 次本机和 138 次 Web 调用、108 项负例，另对 Mote 的 13 组输入分别核对标量与 SIMD。设备丢失走模拟测试，未据此宣称移动端实测。

## 优先看代价和退化

| 受影响场景 | 观测 | 如何使用 |
|---|---|---|
| Windows 短任务、内存紧张的应用 | 首次枚举耗时远大于一轮热执行。Radeon 共享堆的进程峰值工作集配对增加 44.67%。35 MiB 下大窗口的 C 组单次配对慢 2.65%，两个后端方向不一致 | 复用会话。保持默认预留，在真实硬件上分别校准完整读回与只取摘要的工作负载 |
| 即时启动与小工程 | 首次增量有建缓存成本。小工程热增量 299.81 ms，热整包 167.38 ms。冷调度最差是固定最快的 2.117 倍 | 小工程用整包。已知单一执行域时可直接固定。两项均为同版策略对照 |
| 编译受保护任务 | 相同保护下 LLVM 冷编译 726.45 → 775.85 ms。C 产物增长约 16 KiB。候选每次重新认证比普通任务多约 94 µs | 区分启动一次验真和每次装载验真。不能靠取消认证换取运行收益 |
| 固定模型常驻服务 | 普通与受保护候选都处理了 62,508 个任务。启动就绪 2.675 → 6.605 ms，编译峰值中位数增加 11.5%，运行 RSS 采样峰值高 3.70 MiB | [三组长测](SECURITY041.md#三组常驻服务)观察的是一次认证后的模型复用。版本切换、逐次授权和新对象都需重新校验 |
| 训练和分块文件 | 检查点留存下降约 79%，耗时增加约 38%。128 MiB 文件轮换的进程峰值降至约 16 MiB，耗时增加约 1.8% | 对内存和时延分别预算。轮换还需事务日志和新旧记录共存空间 |
| WebGPU 与 Metal | 8 行 WebGPU 批量首轮吞吐 −4.84%，P99 上升约 15%。Metal 短轮有明显负值，增加对照后方向改变 | 保留两个方向的数据。没有背书通用 GPU 加速，不改变故障或精度检查 |
| 输入分布变化 | 历史 MMIO PGO 重放，反转分布时 536 → 669 µs，慢约 25% | 只在可代表部署输入的档案上调优，保留通用回退 |

曾经越线的张量反传、17 键 JSON、稠密小线路与浏览器尾部观测在各节列明。表中跨版本、同版两种策略、历史重放各自比较，没有混合平均。

## 对照组与测量边界

- 主机为 16 GiB Mac mini M4，macOS 27.3.1，接交流电。Apple Metal 和 MoltenVK 共用硬件。Rust 1.100.0 的编译器内置 LLVM 23.1.5，AetherLang 编译工具用 LLVM 23.1.8。未改全局 Rust。桌面有其他工作，未锁频。采集时未报告热告警，无可归因的持续芯温、功率或硬件唤醒序列。
- **A/B** 为 0.3.3 和冻结 0.4 编译相同兼容输入。**C/D** 为冻结的 0.4 和候选的完整工具链。**E** 为新编译器加旧库，**F** 为旧编译器加新库。下文“C 后端”专指生成 C 的方式。服务和专门试验另列配置。
- 冻结 0.4 的包来自 `38887b5`。D1 至 D4 的分段验证对应 `9ec695e`、`85534e1`、`6e6e703`、`9ae3d72`。D5 至 D9 依次对应 `52f9746`、`95020f5`、`02e618e`、`af89242`、`83fd9e4`。[各包凭据](results/consolidation041/receipts.jsonl)记录实际清单与工具摘要。自举驱动在 D5–D9 逐字节一致。D9 相比 D8 [只变了两个文件](results/consolidation041/d9-changes-D8.json)，分别是 `aether-schedule` 和 `runtime/compute/metrics.c`。Web 清单相同。重用未受影响的结果，保留原轮次归属。
- [预先固定的规则](../tests/consolidation041/protocol.json)采用交替次序、去预热和至少 5 对独立重复。延迟降幅按旧值减新值后除以旧值，吞吐变化按新吞吐除以旧吞吐再减一。配对中位与合并样本的分位之比通常不同。P95 至少 100 个样本，P99 至少 500 个。P95 增加超过 5%、吞吐降低超过 5% 或峰值增加超过 10% 触发调查。长测、单次功能试验、压力验收和历史记录另列。
- 固定后端及浮点选项，保持 FP64 累加次序、相位、符号零和有种子回放结果。分布试验另以 Hoeffding 并合界控制全组错误概率 10⁻⁶。FP32 用独立参考和原有容差。未启用快速数学、删减输出或按程序、样例及种子跳过计算。

## CPU 量子路径

### 先剥离工具链的影响

[A/B 同源](results/consolidation041/d5-history-v2.csv)共 25 项 × 2 个后端、每项 8 对。旧版本 C 路径默认构建在 `field.6` 的最后一位曾有差异。相同源码的反汇编显示一边合并成 `sincos`，另一边分开调用。保留这次原始记录。控制组用 [strict-cc](../tests/consolidation041/strict-cc) 统一数学调用和浮点约定。A 与 B 的产物逐字节相同，LLVM 摘要开头为 `05f222aaecfa`，C 为 `7742f0894b6a`。两组各有尾延迟越线的计时，无法据此把收益归给生成代码。

再看冻结 0.4 对候选。相同 [CPU 程序](../tests/consolidation041/kernel.aeth)的 C 组和 E 组逐字节相同，D5 和 F 也逐字节相同。LLVM 可执行文件 84,488 → 84,440 B，C 后端 67,816 → 67,928 B。这里调用者只需使用新标准库重建，单独换编译器、保留原运行时不会得到下表的收益。

### 热点与贡献

下表为 [D5 的 LLVM 配对](results/consolidation041/d5-paired.csv)，M4、FP64、单线程、O2。表内耗时是每次调用的合并样本中位数，吞吐按每对去预热后的平均耗时比计算再取中位数。不同调用包含的工作不同，百分比不可相加。

| 既有调用 | 0.4 → 候选 | 配对吞吐 | 变化来源 |
|---|---:|---:|---|
| 12q，单线边缘分布 | 11.13 → 1.28 µs | +770% | 按位跨度成对遍历，保持各输出桶累加次序 |
| 12q，三次期望 | 7.58 → 6.53 µs | +15% | 先选观测轴，避免在循环里同时求多组量 |
| 12q，高低位 CX | 1.13 → 0.52 µs | +117% | 只访问匹配控制掩码的振幅对 |
| 12q，Ry、Rz | 2.23 → 1.64、2.21 → 1.56 µs | +36%、+43% | 连续跨度和进位，单对走有界路径 |
| 12q，Rx | 3.70 → 3.57 µs | +4% | 相同遍历，计算占比更高 |
| 8q，参数位移梯度 | 6.00 → 4.70 µs | +28% | 复用临时状态工作区 |
| 8q，校验、读入、建计划并释放 | 508 → 303、570 → 383、804 → 602 ns | +65%、+50%、+34% | 直线程序使用常量额外校验空间，保留跳转检查 |
| 4q / 8q，128 条轨迹 | 141 → 93、231 → 151 µs | +61%、+51% | 在完整运行结束后复用任务内部的已验证映像，每次重置种子和预算 |
| 6q / 12q，逐帧旋转与读出 | 1.88 → 1.67、241 → 199 µs | +12%、+21% | 共享库改善，多项运算共同作用 |
| 2q，短模拟 | 78.12 → 77.96 ns | −0.37% | 接近计时粒度，不能判定变快 |
| 10q，Pauli 组合 | 2.14 → 2.15 µs | +0.39% | 未观察到稳定收益 |

[逐门核对](../tests/consolidation041/ordered.aeth)使用独立标量枚举检查掩码、非相邻控制、相位、振幅和有符号零，12 格各 5,439 次，另验[分支边界](../tests/consolidation041/flow.aeth)。动态轨迹验证逐次测量、复位、经典反馈和状态清理。共享的是校验结果或计划结构，实例仍独占可变状态。没有把测量、噪声或外部回调移到融合区外。受保护输入沿用认证完成后才可访问的顺序。

| 稠密模拟规模 | 加 5 门的 0.4 → 候选 | 加 36 门的 0.4 → 候选 | 加 36 门吞吐 |
|---|---:|---:|---:|
| 6q | 0.369 → 0.324 µs | 1.43 → 1.28 µs | +9.9% |
| 12q | 19.30 → 15.57 µs | 87.98 → 66.84 µs | +32.2% |
| 16q | 307 → 240 µs | 1.394 → 1.072 ms | +30.6% |
| 18q | 1.22 → 0.94 ms | 5.57 → 4.31 ms | +29.4% |
| 20q | 5.08 → 4.12 ms | 22.95 → 17.89 ms | +27.4% |
| 22q | 21.31 → 17.73 ms | 94.55 → 78.49 ms | +21.4% |

[分步对照](results/consolidation041/web-ablation.csv)另在 FP32 12q 混合例中比较三种实现，同一编译器、执行顺序、输入和完整状态约束。按有效位进位遍历相对原版的配对延迟下降 10.82%，在此基础上改用交错元素步进又下降 8.79%。首尾直接配对下降 18.65%。后续推进方式在同一类带采样的程序中，C 后端一轮慢 6.31%，没有据此强制选择该变体。

每次含设置角度、建态、执行、期望、结果观察和释放。6 对中重负载的样本数不足以估计 P95，详见 CSV 空列。22q 的 C 后端同样约 95.3 → 78.4 ms。这里的深度标签为附加门数，不表示所有线路均有此速度。

**撤回与复测**。初版地址推进使 2q 模拟吞吐下降 6.7%，若干拆函数版本再慢 15%–45%。采用按有效长度终止的循环并重测，保留通用回退。最初的小样本 `bind.8.56` P95 增加 159%，约 1.6 ns 的数值来自 16,384 次设置折算，慢样本集中在两对。独立复测 P95 +2.19%，吞吐 −1.19%。`field.2.0` P95 +12.46% → −7.16%，`init_free.16.12` 吞吐 −12.98% → −1.54%。原值和补测分开保留在[热点审查表](results/consolidation041/d5-cpu-representation.csv)。

### 大状态的单项成本

22q、LLVM、同一执行方式，分项[单独计时](results/consolidation041/d5-paired.csv)各 8 对。单位为 ms。这里按单项 P50 比较，表中各项没有规定在同一条线路中出现几次。

| 操作 | 冻结版 | 候选 |
|---|---:|---:|
| 创建并释放 | 3.153 | 3.253 |
| 单线边缘分布 | 12.363 | 1.404 |
| 三轴期望 | 8.448 | 7.416 |
| 非相邻 CX | 1.139 | 0.708 |
| Rx / Ry / Rz | 3.817 / 2.285 / 2.281 | 3.677 / 1.705 / 1.617 |

创建和释放另有 36 对追测，3.288 → 3.235 ms，配对吞吐 +0.37%。不据此宣称加速。降低观测代价后，建态和其他算术密集的门占比会发生变化。

## 结构化模拟和多实例

### 恢复稠密态时的成本

[选择表](results/consolidation041/d5-choices.csv)记录执行、只观测和物化输出的差异。[状态变换表](results/consolidation041/d5-transitions.csv)包含固定模式的转换、预算及拒绝原因。首轮每个编译后端比较 85 个组合，69 个合法，16 个按原规则拒绝。新旧选择、输出语义和内存池记账一致。以 [16 对追测](results/consolidation041/d5-cpu-representation.csv)的 LLVM 版为例，单位为 µs。

| 自动表示和输入 | 准备至释放 P50 | 其中完整导出 P50 | 执行 P50 |
|---|---:|---:|---:|
| 12q GHZ，稳定子表 | 57.458 → 1.750 | 56.125 → 0.708 | 0.292 → 0.292 |
| 12q 乘积态，分块 | 57.417 → 6.792 | 55.709 → 5.333 | 0.500 → 0.500 |
| 10q 展开，MPS | 68.104 → 9.083 | 65.521 → 6.750 | 1.000 → 0.958 |
| 12q 低支持集，稀疏 | 1.916 → 1.834 | 0.667 → 0.709 | 0.208 → 0.208 |

前三项各 16 对全部变快。稳定子表用 Gray 顺序枚举非零振幅，MPS 共用收缩前缀，分块路径在已计费的目标缓冲中展开因子并保持复乘顺序。原有调用方重新链接即可受益。只读局部观测未必导出稠密态。稀疏例甚至在导出阶段慢了 42 ns。`425f208` 处理了用不到的观测轴也参与运算的问题，原来 12 µs 左右的稀疏转分块观测复测约 6 µs。

**自动选择仍有代价。** 展开样例的 MPS 只用 1,920 B 执行池，分块用 24,608 B。这次分块约 7.29 µs，比自动 MPS 的 9.08 µs 快。不能为这个样例固定全局策略。原有限制照常生效，包括默认密度矩阵预算、非 Clifford 门、精确键维、非相邻门和不支持的转换。保留显式拒绝，未将不可用方案计为零成本。没有新增通用跨表示、跨 GPU 迁移，也没有启用无误差合同的近似算法。

D5 的 4q 强制稠密模式个别短测吞吐下降 15%–17%，GHZ 和乘积态的 Lindblad 模式也有负值。[追测](results/consolidation041/d6-paired.csv)采用每格 512 个样本、12 对，三项强制稠密及两项 Lindblad 均未重复越线。短任务作为首格运行时，GHZ4 和 low12 自动模式 P95 仍出现 +21.7% 和 +27.6%。保留原记录，并轮换它们在进程内的位置，24 对各 256 样本后分别为 −9.5% 和 −8.2%。这是测试次序敏感性，不能算一次额外的运行时提速。

### 任务争用与回收

下表是 [单 CPU 队列](../tests/consolidation041/queue_cpu.aeth) LLVM 版的[实测](results/consolidation041/d5-queue.csv)。每种规模创建 10 批，每任务有私有状态、所有者和随机流。每次派发只处理一个切片。等待包括重新排队。单位为 µs，分位各自统计。

| 并存任务 | 票据签发且归还 | 两次派发间其他任务上限实测 | 累计等待 P50 | 执行 P50 | 准入到释放 P50 / P95 |
|---:|---:|---:|---:|---:|---:|
| 1 | 160 | 0 | 0 | 9 | 10 / 样本不足 |
| 10 | 1,600 | 9 | 88 | 8 | 96.5 / 149 |
| 50 | 8,000 | 49 | 499 | 9 | 508.5 / 782 |
| 100 | 16,000 | 99 | 988.5 | 9 | 998 / 1,358 |

两后端所有规模终态未归还字节均为 0。100 个并存任务的预留峰值 409,600 B。单个任务耗时的约 99% 用于等待。因此减小一个门的耗时无法直接预测多租户尾部时延。这里只验证现有轮转、公平性和释放行为。没有对比旧版相同压力，不能声称多实例吞吐提高，也没有测真实并行线程的公平性。

## 量子设备的边界与实测

### 设备参与了什么

[同一输入的 CPU 和设备对照](results/consolidation041/d6-host-device.csv)在 Mac mini 的 Apple M4 上运行。Vulkan 通过 MoltenVK 到同一块 GPU。在 GPU 上读取状态和在 GPU 上画图分开计量。

- FP32 CPU 的 22q 单状态约 20.46 → 18.16 ms，两个状态 41.25 → 36.94 ms，18q 深线路 33.10 → 29.26 ms。小型 6q 的 8 条批处理 82.4 → 83.6 µs 略慢。改动落在振幅对遍历，不改累积顺序。
- **Metal 未证明稳定提速。** 同一套内核和提供程序，16q 单状态两轮从 581 → 661、444 → 557 µs。增加到 16 对、每样本 19 次后为 568 → 553 µs。以相同版本作对照仍有 436 → 453 µs 的差异。等待阶段和同时运行的主机工作影响分位。保留实际慢轮，没有据此强制选 GPU。
- [同版本参数扫描](results/consolidation041/d5-sweep.csv)直接比较每次准备和复用绑定。12q LLVM 向设备上传 1,104 → 512 B，读回均 768 B。Metal 总耗时中位 301 → 280 µs，Vulkan 762 → 681 µs，配对中位降幅 9.3%、13.5%。CPU 两组均约 36 µs。驻留组 Metal、Vulkan 的等待中位分别约 269 和 628 µs，单次小更新仍由同步主导。没有把两个模式的差异记为版本间收益。

### 规模与精度

[规模记录](results/consolidation041/d6-scale.jsonl)包含 Metal 套件 40 例（含 CPU 参考、联合块和紧凑表示）、Vulkan 设备子集 22 例，另加三次按资源预算单独运行的压力测试。正式稠密档覆盖 1–8、12、16、17、20、22q。高位、远距离受控门、交换、深层检查点和概率归约均有独立检查。下面是[22q 额外对照](results/consolidation041/d6-full-state.csv)的全组最大值。每条记录比较 4,194,304 个复振幅，包含 10、22、48 门三档、C 和 LLVM、两种设备接口。36 条记录中 12 条是 CPU 路径，24 条是设备路径。

| 与 CPU FP64 的差异 | 最大值 | 验收上限 |
|---|---:|---:|
| 复振幅分量 | 5.38×10⁻⁸ | 2×10⁻⁶ |
| 范数 | 4.44×10⁻⁷ | 10⁻⁵ |
| 概率 L1 | 4.73×10⁻⁷ | 5×10⁻⁶ |
| X / Z 期望 | 4.45×10⁻⁷ / 2.99×10⁻⁸ | 各 5×10⁻⁶ |
| 单线概率归约 | 2.23×10⁻⁷ | 5×10⁻⁶ |

相同 FP32 状态字节的并发回归还需要调度、控制和快照缓冲。下表是单轮验收，含检查动作，不能用作吞吐排名。设备提交和同步次数相同，终态保留量均为 0。

| 任务 | Metal / Vulkan 墙钟 ms | 各自提交次数 | Metal / Vulkan 运行时峰值 B |
|---|---:|---:|---:|
| 1 × 22q | 83.26 / 101.71 | 13 | 69,910,528 / 69,878,512 |
| 64 × 16q | 72.27 / 62.71 | 10 | 67,338,240 / 67,296,880 |
| 256 × 14q | 61.21 / 55.14 | 10 | 67,846,144 / 67,812,592 |
| 1,024 × 12q | 52.55 / 48.48 | 10 | 69,910,528 / 69,876,592 |

- 11q + 11q 的 CPU 联合状态在 CZ 后拒绝非法拆分和释放，测量后可分离。2 次回滚，最终剩余 0 B。没有把这个能力归给独立的 GPU 稠密轨迹。
- CPU 紧凑表示另测 1,024、2,048q 稳定子表，62q 稀疏支持集 4,096 项，256q MPS。MPS 的显式截断例记录损失 0.25 和 Z 偏差 0.5。高位数不描述任意稠密态容量。
- Metal 压力档 24、26、28q 用解析对照，分别需 128、512、2,048 MiB 状态。28q 预估总量 2,494,693,376 B，运行时计费峰值 2,150,285,312 B，进程 RSS 2,168,307,712 B，7 次提交、42 个 pass，单次进程约 1.84 s。未将压力档当作日常上限，也未在 8 GiB 设备或 32q 上试跑。

### 只要观测量时的传输

[D8 的观测与采样](results/consolidation041/d8-qtools.json)给出两种降低数据流动的方式。`observe` 的 22q 额外档只在 Metal 运行。另一组[全态对照](results/consolidation041/d6-full-state.csv)两种设备接口都有 22q。

- 22q 全部 FP32 振幅占 32 MiB。在已驻留状态上只求 8 个 Pauli 项，一次提交、两次设备遍历、98,304 B 临时空间，读回 36 B。C 和 LLVM 的最大绝对误差均约 1.05×10⁻⁷。带参的 JXZ 任务另用 7 次执行、8 次矩阵更新和 15 次提交，上传 6,864 B、读回 172 B，结束时保留 0 B。这是不同的输出请求，不能把字节比当作加速倍数。
- [1,024q GHZ 采样](../examples/quantum/parity_ghz.aeth)先在 CPU 构建稳定子与投影计划，再由设备计算小型直方图。每种设备接口各 3 种模式、每种 8 批、每批 1,048,576 次抽样。X 和 Z 的奇校验计数为 0，带噪 X 为 2,097,205 / 8,388,608，符合预设概率 0.25 的验收界。每组总计 24 次提交、24 次同步、768 B 读回。相同计数流不能当成两套独立随机源。

### 显式合并相邻旋转

用 [fold_bound.py](../tests/consolidation041/fold_bound.py) 调用候选包的 `jxz qisa build`、`fold-bound` 和 `schedule`。在每根线上放两个同轴旋转，穿插不同轴和远距离控制与交换。只允许在挂起前合并相邻且角度加法无残差的两门。交错次序和无法精确相加的对照映像均逐字节保留。挂起后的指令和源码位置原样保留。这是固定参数的可选变换，不允许对结果再次绑定、做参数求导或冒充严格浮点逐位等价。

4q、12q、16q 的前缀门数分别从 15、39、51 降到 11、27、35。每个设备样本为一次提交，含初始化的设备 pass 分别由 16、40、52 降到 12、28、36。单个 CPU 门操作按掩码访问相应振幅对，门数不表示相同比例的实际访存。状态大小和每次下载不变。4q 另验全部 512 个实数分量和闭合观测树。三种规模均逐振幅对照独立 FP64 参考，FP32 最大分量差 1.4e-07，原始与合并结果之间最大分量差 1.19e-07，未消去全局相位。

[八轮对照](results/consolidation041/d9-fold.json)固定 FP32、单状态、完整读回、每次启动后首调用单列。[原始计时](results/consolidation041/d9-fold.csv)每臂 8 × 21 个热样本，轮换执行顺序。单位为 µs 和 B。正降幅表示耗时变少。首次结果含选择、编译计划与设备准备，不含外部进程装载或离线变换。队列峰值和主机计划可能有不同的分配与对齐成本。

| 规模与执行域 | 热 P50 | 热 P95 | 配对降幅 | 合并更快的轮次 | 首次结果 P50 | 主机计划 B | 队列峰值 B |
|---|---:|---:|---:|---:|---:|---:|---:|
| 4q CPU | 0.125 → 0.083 | 0.208 → 0.167 | +28.36% | 8/8 | 95.19 → 90.73 | 11,468 | 0 |
| 4q Metal | 286.96 → 265.25 | 678.12 → 658.83 | +6.98% | 6/8 | 33,544.56 → 32,344.62 | 11,468 | 98,304 |
| 4q Vulkan | 623.54 → 494.92 | 1,082.62 → 909.38 | +25.35% | 7/8 | 16,845.52 → 17,043.79 | 11,468 | 848 → 672 |
| 12q CPU | 58.08 → 31.96 | 65.92 → 36.29 | +45.62% | 8/8 | 158.48 → 132.08 | 44,480 | 0 |
| 12q Metal | 459.52 → 376.65 | 832.58 → 736.46 | +6.55% | 6/8 | 31,534.17 → 31,599.19 | 44,480 | 114,688 |
| 12q Vulkan | 1,156.69 → 899.35 | 1,939.71 → 1,635.88 | +22.70% | 8/8 | 17,903.31 → 17,517.48 | 44,480 | 34,916 → 34,388 |
| 16q CPU | 1,298.67 → 691.77 | 1,421.33 → 717.83 | +46.92% | 8/8 | 1,349.38 → 771.87 | 541,760 | 0 |
| 16q Metal | 1,075.10 → 791.42 | 1,555.33 → 1,285.92 | +20.06% | 7/8 | 32,914.23 → 32,113.44 | 541,760 | 606,208 |
| 16q Vulkan | 1,495.65 → 1,154.92 | 2,316.29 → 1,689.88 | +25.47% | 8/8 | 18,501.29 → 17,734.90 | 541,760 | 532,724 → 532,020 |

**何时值得合并。** 这里隔离的是 D9 内同一条线路的处理方式，不计入相对 0.4 的升级收益。4q、12q 和 16q 各运行 8 次独立的 `jxz qisa fold-bound` 计时，中位数约为 5.95、5.73 和 5.98 ms，包含启动及文件读写。对 16q，按每对热样本均值之差的中位数，CPU、Metal、Vulkan 每次约少用 611、207、387 µs。只为摊回这次离线命令，约要重复 10、29、16 次。这是当前线路的估算，不含首次设备准备差异。4q CPU 每次差距约为一个计时刻度，不适合借此设通用阈值。没有合适相邻门、需要重新绑定或要求逐位相同的调用应保持原路径。

16q 三种执行域的配对耗时降幅分别约为 47%、20% 和 25%。与其对每次互动请求启动一个子进程，更适合在参数固定并确认可接受误差后预先构建一次，复用已验证的映像。主机计划和 Metal 队列峰值未变。Vulkan 队列节约的是较短的指令与参数数据，16q 仍要下载相同的 524,288 B 状态。每次提交的工作量下降，没有减少提交次数。

## 调度、跨后端选择和负结果

### 先看选错的那一次

[最终调度样本](results/consolidation041/d9-decisions.csv)有 60 个留出请求、30 份不同的 AQI 摘要，与 27 份校准输入不重叠。强制 CPU、Metal、Vulkan 后另外运行自动选择。自动选 CPU 60 次，有 59 次与三路强制执行的最小实测时间一致。独立重放得到了全部 60 个原决策。**决策可复现、决策是否最优、再跑一次花多少时间是三个不同问题。**

- 例外是 `test-single-16-7-cold-latency`。[原始阶段](results/consolidation041/d9-selection-phases.csv)中固定 CPU 跑了 18.562 ms，其中 18.397 ms 在计划阶段。固定 Vulkan 17.851 ms，比所选固定臂快约 4%。另起进程自动选择 CPU 得到 0.281 ms。随后 24 对固定 CPU 的最长计划阶段只有 30 µs，最长首次结果 179 µs。没有把首次异常替换成追测结果，也没有证据定位那一次主机停顿的成因。
- 12 个冷请求里，自动实测相对固定最快时间的比值中位数为 1.182，最差 2.117，6 个超过 1.05。48 个热请求中位 0.998，最差 1.506，后者是 125 对 83 ns，仅约一个计时步长。简单相加会被单次停顿误导。
- [8 轮驻留追测](results/consolidation041/d9-resident.csv)中，17q 和 19q 的 CPU 热执行中位分别约 7.60、28.67 µs，自动约 7.35、28.71 µs，Metal 约 551、1,106 µs，Vulkan 约 782、1,185 µs。此处是特定线路和输出需求，设备端同步比小型 CPU 工作本身贵。不能据此将 CPU 固定成所有场景的首选。

### 冷路径的两次改动

同一条 16q 留出线路，`bench` 每个样本起新进程，21 次热执行另计，四臂轮换位置与相邻顺序，24 个配对。每个版本用自己的 162 点成本表。检查可执行文件和 AQI 摘要、结果范数、选项、实际选择、没有回退及 CPU 没有设备提交。计时是调度器内建的首次结果口径，不含进程载入、JXZ 转发和终端显示。

| [前一对照](results/consolidation041/d78-cold.csv)与[最终对照](results/consolidation041/d89-cold.csv) | 读取成本表 P50 µs | 核对身份 P50 µs | 首次结果 P50 µs | 首次结果配对耗时变化 |
|---|---:|---:|---:|---:|
| D7 → D8，自动 | 224 → 151 | 254 → 290 | 523 → 490 | −4.75% |
| D7 → D8，固定 CPU | 无 | 247 → 296 | 302 → 349 | **+14.86%** |
| D8 → D9，自动 | 165 → 165 | 309 → 81 | 523 → 295 | −44.37% |
| D8 → D9，固定 CPU | 无 | 310 → 83 | 370 → 141 | −63.41% |

D8 加快了 JSON，调度器的 `__text` 多出 512 B，`__TEXT` 从 65,536 跨到 81,920 B。身份检查要读完整文件。D9 在 Apple 平台调用系统的 [CommonCrypto 流式接口](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man3/CC_SHA256.3cc.html)。[同源关闭本机接口](results/consolidation041/d8-profile-pilot.csv)也复现了身份计算的差异。没有删减输入、复用未核对的代次或降级到非密码摘要。非 Apple 目标沿用原实现。读取或摘要失败就返回错误，独立审查还会拒绝不匹配的旧回执。D9 两种请求均在 24/24 对中更快，进程峰值中位分别增加 32 KiB。两次 D8 来自不同区组，应各看自己的配对。

新版仍有读取和解析成本表的代价。固定 CPU 的普通运行在不需要校验和且未提供成本表时已有免构造性能身份的路径，不能把上表的百分比套到这种调用上。升级调度程序时应重新校准，不能直接移植旧性能签名。

### 复合后端的真实覆盖

[固定计算图](results/consolidation041/d8-graphs.json)和[实跑结果](results/consolidation041/d8-direct.csv)只覆盖 FP32、u32 逐元素核。Hadamard 的拆分运算、缩放和整数标签三图总共接纳 54 个、拒绝 8 个候选。拒绝的是不能满足严格浮点契约的设备候选。AC1 的 ABI 为 1。CPU 按符号调用、设备按实际 pass 核对。实测范围有以下区别。

- C、常规 LLVM、Direct IR 和 ARM64 Direct ISA 的纯本机及混合方案，共 2,460 次计划执行、944,435 个输出字。非 NaN 数值的最大差为 0 ULP，另有 192 个 NaN 载荷不同。不能宣称全部逐位一致。独立 ABI 检查覆盖 7 个内核、9,464 次调用，另做 WebAssembly 对照。
- u32 标签图确实在 Metal 与 Vulkan 上执行过。两个节点同一设备上传 32,776 B，读回 16,388 B。跨接口两次数据流转分别增至 65,552 和 32,776 B。只算单个算子会漏掉跨域代价。
- 4,097 个标签、每轮预热 5 次和正式 101 次、5 次独立校准。[D9](results/consolidation041/d9-calibration.csv)五次均选常规 LLVM，已链接结果相对通用版本的 P50 比值中位 0.848，P95 比值中位 0.828。[D5](results/consolidation041/d5-direct.csv)曾有一次选 Direct IR，其余四次选 LLVM。Direct ISA 和 GPU 没有赢得这组选择。没有把 AC1 当作任意 FP64 或完整量子程序的自主后端。
- [历史记录重放](results/consolidation041/d9-policy.jsonl)在 M4 和 Linux 各复现 60 个决策，Linux 的 CUDA 只属历史记录。历史 MMIO PGO 的同分布输入中位 953 → 767 µs，反转分布 536 → 669 µs。PGO 和专用执行计划仍按适用条件使用，没有启用跨设备通用档案。

## Web、原生消费者与图形

D8 与 D9 Web 的 50 项文件清单相同。新功能是否可用必须按载入的包核实。AetherGlass 的嵌入版用标量 WASM 计算，使用 WebGL 显示不表示量子门在 GPU 上执行。

### 浏览器与服务器端 JavaScript

[浏览器 15 项](results/consolidation041/d8-browser.csv)和 Node 14 项共 [29 项](results/consolidation041/web-d8-extra.csv)。M4，Chromium 160.0.8195.19、Node 26.10.0。每项交替 C/D、D/C 共 6 对。Lab 每轮预热 16 次、正式 180 次，每臂 1,080 次。吞吐取各对平均耗时 C/D 减一的中位数，时延按每臂全部正式观测取分位。表内时延单位为 ms。小任务计时呈约 0.1 ms 台阶。

| 任务 | 配对吞吐变化 | D8 较快对数 | P95 C→D8 | P99 C→D8 |
| --- | ---: | ---: | ---: | ---: |
| Node 标量全振幅 | +31.38% | 6 | 0.599→0.463 | 0.657→0.500 |
| Chromium 标量固定角度 | +49.67% | 6 | 0.3→0.3 | 2.0→0.3 |
| Chromium SIMD 变参扫描 | +43.14% | 6 | 0.3→0.3 | 0.4→0.3 |
| 双 SIMD Worker，12q × 8 | +17.96% | 6 | 0.4→0.3 | 0.4→0.4 |
| WebGPU 固定角度 | +15.34% | 6 | 1.8→1.6 | 2.1→1.9 |
| WebGPU 批量，12q × 8 | −4.84% | 1 | 0.8→0.8 | 1.3→1.5 |
| WebGPU 全振幅 | −0.57% | 2 | 1.1→1.1 | 1.7→1.5 |
| WebGPU 分段恢复 | +1.27% | 5 | 5.0→4.8 | 5.7→5.5 |

**如何看尾部。** [D5 记录](results/consolidation041/web-d5-extra.csv)中 Node 标量全振幅的 P95 曾增加 67.76%。D8 对当轮基线的 P95 下降 22.74%。两轮包和测量时段都不同。不能把这两个百分比相减作为一项改动的贡献。双 Worker 加载加首调中位数 14.00 → 13.45 ms，仅 6 次新建实例，复用进程和页面。

**WebGPU 批处理仍不确定。** D8 实测两臂各 1,080 次计划命中，记录的每臂上传为 0 B，读回 2,211,840 B。队列等待平均 0.469 → 0.509 ms。D9 对同一份 Web 包补做[换序和同版本对照](results/consolidation041/d9-batch.csv)，四组各 6 对，每臂每轮 400 次。19,200 次全部使用 WebGPU，没有回退，输出摘要对应一致。始终按新版相对旧版算吞吐，C/D 和 D/C 两组分别为 +3.70% 和 +9.47%。相同版本 C/C 和 D/D 按左右顺序比较则为 +4.96% 和 −6.82%。目前不能把方向变化归给着色器。

### 状态、恢复与兼容性

- [Chromium、Firefox 162、WebKit 27.2](results/consolidation041/d8-replay-three.jsonl) 各重放 192 步 SIMD FP64，跨引擎最大漂移和计数不符项均为 0。Chromium 另跑 48 步 WebGPU。UI 验证含 HTTP 和离线文件。Node 的[独立量子用例](results/consolidation041/d8-web-quantum-D.json)含原生对照 180、Web 138、拒绝 108。
- [连续 FP32 对照](results/consolidation041/d8-drift.json)在真实 Chromium / Apple Metal 适配器上，两版都在该 16q 输入的第 50 次演化返回 `NUMERIC`，保留上次成功的第 49 步，检查点可重开。分段测试每 12 步重置，不证明无限连续演化的精度。不能以放宽容差或切换设备隐藏错误。
- [Worker 状态](results/consolidation041/d8-web-state-D.json)覆盖 20 个线程、104 次无效快照调用与 12 次过期回复拒绝。另有 [18 次模拟设备故障](results/consolidation041/d8-web-loss-D.json)。真机测到浏览器 GPU 计算，设备丢失采用注入。
- [独立 WAMR](results/consolidation041/d8-wamr.jsonl)在 macOS arm64、Rosetta x86_64 和 Fold6 Android 17 各通过 11 个标量 CPU 字节对照，预算拒绝状态 402。移动浏览器和手机 GPU 未验证。
- [旧 AetherGlass 调用方](results/consolidation041/d8-web-checks.json)从 0.3.2 起，经 0.3.3、C、D8 再回滚。每版 18 帧摘要相同，活动分配清零。C → D8 的标量 WASM 为 50,912 → 51,419 B，嵌入版 HTML 为 193,164 → 195,535 B。四项 Node 帧调用的吞吐变化约 −0.76% 至 +3.12%。未计渲染。原生 field、Grover 和旧 Mote 的重建细节见[消费清单](CONSUMERS041.md)。

### 系统与下游显示

D8 的[独立 Systems SDK](results/consolidation041/d8-systems.json) 运行 6 个 MMIO 用例，拒绝 7 种不支持的描述。源码侧在大小端、1/2/4/8 字节、O0/O3 和两后端上核对读写行为。资源租约样例覆盖分段、目标长度和两个句柄回收。[跨平台构建](results/consolidation041/d8-cross.json)记录 116 条命令、8 次模拟 ABI 执行和 12 项服务及客户端链接。托管 Linux、PE 和硬件边界见[平台矩阵](SECURITY041.md)。

Cocoa-Way 合作方在其独立分支反馈，M4 VZ 上的 Linux Firefox 分开复用两种尺寸的图像后，读取平均约 483 → 233 µs，复用输出后次缺页约 356,410 → 95,360，按块比较边界后扫描平均约 254 → 161 µs。没有单独缩短实际显示延迟的证据。以上是下游内存复用与调度工作，未计入 AetherLang 提速。没有改动其工作树、强制换包或将虚拟机数据当作物理输入到屏幕的结果。

另据 Cocoa-Way 的 G2 169–172 轮对照，640×360 的 vkcube 采用独立共享缓冲后，客体发送至确认 P50 由 1.334 降至 0.221 ms，P99 仍为 26.412 ms，呈现计数为 177/192 与 178/192。像素通道字节减少不代表客体写入或宿主快照消失。后续 191–194 轮的 1080p 实测中，主机收到响应 P50 由 42.71 降至 37.46 ms，Metal 呈现 P95 却从 70.87 升至 73.31 ms。两组结果文件在本机的修改时间为 07:28 和 07:55–07:56 UTC，落在本轮 Metal 长测窗口内。没有同时在本工程运行另一组计时，整机并非独占。长测只用于检查正确性、隔离和资源回收。

## 长时间运行

D9 先对 C、D、G 三组回环服务做一小时[共同驻留与保护成本验收](SECURITY041.md#三组常驻服务)，再用单个 Metal 测试进程做一小时混合运行。本工程的其它性能测试与这两项错开。[Metal 数据](results/consolidation041/d9-mixed.json)绑定驱动、程序、设备库、ADK 和原始日志的内容摘要。服务长测与 GPU 长测的任务及计数口径不同。

- **反馈批次**。连续 3,600.220 s，75,430 个[执行循环](results/consolidation041/d9-mixed-soak.csv)，603,440 条轨迹，33,792,640 次反馈，75,430 次恢复和 75,430 次取消。窗口内部共提交 452,580 次，上传 185,256,080 B，读回 111,938,120 B。窗口的进程 RSS 采样最高 19,857,408 B。
- **独立任务**。每个会话另测 1、10、50、100 条并存任务，共 12,880 条。[这些组](results/consolidation041/d9-mixed-group.csv)另外提交 1,280 次，恢复 320 份票据，检查 319 份失效标识。[隔离测试](results/consolidation041/d9-mixed-isolation.csv)轮换四种故障条件，所有批次释放后任务字节为 0。会话丢失为主动注入，无物理设备断连试验。
- **关闭后仍需看设备缓存**。共 80 个会话，重开 79 次。[关闭后读数](results/consolidation041/d9-mixed-rebuild.csv)按起点、终点、最大、热身后末五次中位减首五次中位排列。进程 RSS 为 16,695,296 / 17,743,872 / 19,677,184 / -1,654,784 B，Metal 计量为 475,136 / 475,136 / 475,136 / 0 B。趋势剔除最初四轮。关闭后框架占用不等于任务泄漏，进程计量与 Metal 计量也不能相加充当物理内存。

## 编译器、自举、JXZ 和编辑器

**兼容性。** [完整复验](../tests/consolidation041/bootstrap.py)在 D7 运行 237 条命令。C 种子和 LLVM 种子各 144 项，另走 LLVM 多代路径 123 项，覆盖 IR、语义、两种种子和自举驱动的新旧源码交叉构建。第 4 代 C 输出的编译器和已安装 `aethc-core` 摘要相同。后续安装包逐项核对编译器摘要，D8 又在带空格和非 ASCII 字符的独立安装目录检查生成物和诊断。这里的自举范围是现有 Core 编译链。打包仍需要 Rust 种子及平台工具，不表示所有工具都用 AetherLang 编写。

- `60eb193` 校准 Core 和 Script 错误位置、UTF-8 非法字符及重复声明。旧 9 项差异的最小输入、修复前后位置都在[自举记录](results/consolidation041/d7-bootstrap.json)。检查 72 个 CLI 结果、52 个预期拒绝、18 次编辑，另有 132 个闭包记录检查、96 个执行及 96 个返回值用例。泛型局部记录依据具体字段解析直接闭包和数字字面量，保留捕获限制。
- `shared Vec` 仍受类型规则约束。容器短借用与共享所有权有不同契约。资源的提前返回、重复消费、失效票据、异步推理参数与文件关闭分别见[安全报告](SECURITY041.md)。
- 自举速度分阶段实测。D7 从 C 种子生成第一代约 6.34 s，LLVM 种子约 4.60 s。单独 LLVM 链四次构建约 3.10、2.67、2.44、2.46 s。不同过程没有充分配对，不将它们换算成版本间百分比。

### 对相同源码重建

`aee40b6` 限制模块查找范围，`4919cfd` 以有界扫描处理 IR 行及签名。下表为自举驱动的[分阶段测量](results/consolidation041/d5-compiler.csv)，单位 ms。其中 IR 计时使用 [--emit-llvm -O0](../tests/consolidation041/frontend.py)，各列为单独启动的整次命令，不相加。

| 输入 | 检查 | 生成 LLVM IR（O0） | 生成 C | LLVM 构建 |
|---|---:|---:|---:|---:|
| 编译器自身 | 286.46 → 78.19 | 632.14 → 311.49 | 398.87 → 227.83 | 2,946.87 → 2,983.65 |
| JXZ，D7 同一份源码 | 26.50 → 22.60 | 45.53 → 41.84 | 43.76 → 39.93 | 801.18 → 788.55 |

LLVM 构建还包含后端处理与链接，前端改善没有等量传递。自编译 LLVM 的合并中位数反而略慢，配对统计方向相反，结论为没有稳定改善。小程序的检查、IR、C、LLVM 四组配对耗时变化约 −0.6%、+3.5%、+1.5%、−0.2%。

### 构建缓存

[D7 实测](results/consolidation041/d7-compiler.csv)是同版本下的两种编译方法。下表单位 ms，热路径取 5 次中位数，冷增量还要生成分模块缓存。

| 工程 | 首次增量 | 热整包 | 热增量 | 私有实现变动命中 | 公共接口变动命中 |
|---|---:|---:|---:|---:|---:|
| 小工程 | 737.79 | 167.38 | 299.81 | 9/10 | 8/10 |
| JXZ | 3,011.86 | 772.78 | 411.85 | 55/56 | 53/56 |
| 自举编译器 | 3,842.30 | 2,760.76 | 680.70 | 63/64 | 63/64 |

自举工程热构建的峰值 RSS 中位数由整包的 256.49 MB 降至增量的 61.60 MB。小工程优先整包。切换 LLVM 23.1.8、21.1.8、22.1.8、23.1.8 时分别检查重编，随后无改动重建 10/10 命中。

`c0faa9b` 将 Darwin 同目录工具的独立查询并行化。固定编译器、项目和缓存输入，D6 对 D7 用两个作业，热增量 359.84 → 293.76 ms，12 对中 11 对更快，配对耗时下降 18.34%。峰值约 56.6 → 56.5 MB。[单作业对照](results/consolidation041/d7-jxz.csv)约 357 → 358 ms，没有收益。显式其他编译器与异常边界保留顺序路径。58 个探测行为检查通过。用户更新 JXZ 即可获得这一项收益。

### 编辑器

项目 LSP 复用分析前逐字节对比输入，重新核对导入搜索结果。D7 的 6 对工程会话里，打开 11.38 → 9.97 ms，96 个增量事件 10.97 → 9.80 ms，补全 10.62 → 0.38 ms，跳转定义 10.73 → 0.44 ms，进程峰值中位约 6.67 → 6.65 MB。D5 项目首开和增量的收益小得多，重复查询收益方向一致。更新并重启语言服务后生效。测试包括编辑、损坏后恢复、缓冲关闭、磁盘变动和导入失效，不包含编辑器 UI 绘制时间。

## 数学、张量、模型和基础库

### 单次评分与训练不是同一个工作量

[D7 的四臂数据](results/consolidation041/d7-paired.csv)每项 10 对，每臂 240 个去预热样本。下表耗时为 LLVM 的 P50，单位 µs，吞吐列为各自后端的配对中位数。

| 现有调用 | LLVM，C 组 → D7 | LLVM 吞吐 | C 后端吞吐 |
|---|---:|---:|---:|
| 张量反向传播 | 11.036 → 7.031 | +55.60% | +41.72% |
| 四宽 MLP，8 行评分 | 0.255 → 0.174 | +48.48% | +58.34% |
| 四宽 MLP，训练 | 0.595 → 0.624 | −1.62% | +1.68% |
| 跨步访问 | 10.703 → 11.052 | −1.36% | +0.06% |
| 混合模型评分 | 4.016 → 3.836 | +4.83% | +0.07% |
| 混合模型训练 | 15.760 → 14.948 | +4.66% | +2.18% |

**实际修复过的回退。** D5 反向传播曾在 36/36 对中都变慢，配对吞吐 −27.34%。`95020f5` 让形状紧凑的梯度操作数走顺序访问，广播和跨步保留原路径，维持舍入和累积顺序。D6、D7 的两后端各 10 对全部快于基线。另将末轮的跨步程序按原摘要固定，追加[32 个配对](results/consolidation041/d7-strided.csv)，旧版对新版吞吐 +0.62%，P95 −5.01%，无足够证据称其稳定变快。两种交叉组合的 P95 偏高，仍保留原记录。

**评分改善来自库。** `02e618e` 合并已校验的 FP64 评分路径，保留预测次序和错误优先级。隐藏宽度 1、2、4、8、12 的 LLVM 吞吐增幅约为 85%、96%、48%、24%、19%。固定库的两个编译器分别得到相同的程序摘要。反传与宽 4 评分的分配跟踪峰值分别为 159,904 与 6,512 B，释放后为零。LLVM 反传进程峰值中位约 1.74 MB，评分约 1.51 → 1.52 MB。用户需一起更新标准库，重新编译。未把评分收益当成训练收益。

**峰值与重算。** 保留图、重放与分段的 LLVM 耗时分别由 37.71、83.13、96.29 降至 29.23、70.33、76.90 µs。这是同模式跨版本。单独在[检查点场景](../tests/engineering04/checkpoint.py)比较同一候选两种策略，自举 LLVM 留存 13,009,480 B → 2,739,624 B，耗时 14.83 → 20.43 ms。按需要显式使用重算，不能把节省的留存量当作进程 RSS。两前端和两后端均核对参考梯度和检查点。没有更改默认精度。

### JSON 的常用小对象

`af89242` 在解码后短键不超过 16 个、每键不超过 64 字节时直接比较已经解码的同级键，超出任一限制转入完整映射。纯文本前缀不再复制回同一位置。对代理对、转义后重名、内嵌 NUL、首个长键、分配失败和错误偏移均保留检查。[246 个输入](../tests/json_values.py)由两个驱动分别执行。

同一编译器、[D7 对 D8 库的 24 对对照](results/consolidation041/d8-parser.csv)中，162 个点的成本表解析中位从 150.58 → 89.15 µs，C 版 168.38 → 102.15 µs。小推理请求的解析约 232 → 167 ns。此处未包括模型推理、文件读取或设备发现。LLVM 每行 32 键约 101 → 102 µs，256 键约 112 → 110 µs，映射路径没有普遍收益。17 键的 LLVM P95 首轮增加了 33.5%，配对吞吐约 +0.1%。固定输入和程序摘要[追加 40 对](results/consolidation041/d9-json-17.json)后，P95 下降 12.07%，配对吞吐增加 0.64%。未观察到持续退化，也不足以声称有稳定收益。

## Windows x64 实测

[原生结果](results/consolidation041/windows-native.json) · [逐例资源和时间](results/consolidation041/windows-scale.csv) · [完整状态](results/consolidation041/windows-states.json) · [窗口对照](results/consolidation041/windows-readback.json) · [调度](results/consolidation041/windows-schedule.json) · [安全结果](SECURITY041.md#windows-原生复验)

Windows build 26300，x86-64，独显 NVIDIA GeForce RTX 3060 Laptop 和 AMD Radeon 核显。使用安装在测试机上的 LLVM-MinGW Clang 21.1.8 与本轮隔离包。这里的设备执行路径为 Vulkan。没有在这台机器上验证 LLVM 23、原生 CUDA 或 CUDA-Q，也没有重跑 M4 的整套时延比赛。

### 编译器和工具

同一源码 `17acd159b506d8a3097a0dd00d16441af041e848` 在 M4 上两次独立交叉构建。Windows 已在独立目录执行，保留打包时生成的 `pending` 字段作为历史步骤。后续的 `candidate` 记录以相同清单摘要对应实机运行。

- **可复现性**。固定 Windows 链接时间戳和打包测试的源位置后，两个目录的 657 个文件全部一致，含 655 个清单条目、清单和校验表。检查编译器与 JXZ 两套 C/LLVM、O0/O2 交叉产物的摘要。最终 `manifest.json` 的 SHA-256 为 `f8057d691a389113d630c283d53ff3d23de9921ecb3a04111c2243204afa1cda`。
- **原生测试**。15 个阶段通过，含 49 个编译器步骤、47 个 JXZ 步骤、28 个 LSP 用例、8 个 MCP 协议用例、4 个进程和 10 个 CSV 用例。阶段间有嵌套。C 和 LLVM 各自自举下一代，比较固定点输出，并与独立 C 调用方和被调方互测 Win64 ABI。首轮 LSP 测试期待错误位置落在 `return`。实测两个前端都标记类型错误的 `true`，改为同时断言 CLI 字节区间 [41,45) 和 LSP 的 UTF-16 区间 [38,42)。
- **复用边界**。本轮将 Windows 的 GPU 测试改为能直接用独立 SDK 的标准库、提供程序、镜像及加载器构建。编译器和脚本彼此分离。测试编排使用 Python，设备程序用 AetherLang。默认日用安装和外部消费者未改动。

### 量子与预算

[分档数据](results/consolidation041/windows-quantum.json)按构建记录，不能把不同修订的次数相加当成同一版的一次测试。

| 实际执行 | 来源 | 结果 |
|---|---|---|
| CPU 参考、深度、联合块与紧凑表示 | `b8381db` | C 和 LLVM 共 36/36 |
| RTX 3060 Laptop，默认 | `b507ed4` | 44/44 |
| Radeon，默认 | `b8381db` | 42 通过，2 个双 22q 任务在分配前拒绝 |
| Radeon，显式共享 | `90dffcd` | 44/44，含原来受限的两个任务 |
| 两张卡，24q 解析解 | `90dffcd` | LLVM 各 1 次，均核对 16,777,216 个复振幅。最大分量误差 1.66×10⁻⁹ 以内 |
| 两张卡，26q / 28q 压力档 | `90dffcd` | 估算各需 883,818,496 B 和 2,494,693,376 B，超过 512 MiB 测试上限，未分配、未执行 |

正式矩阵含 1–8、12、16、17、20 和 22q，等状态内存组含 1×22、64×16、256×14 和 1,024×12。384 门线路在 29、63、64、65、128、257、384 门各核对一次。末层两卡最大分量误差均低于 4.14×10⁻⁹。24q 的队列峰值 RTX 137,514,256 B、Radeon 136,989,968 B，进程峰值分别为 227,590,144 B 和 221,589,504 B。映射内存可能重叠，不能直接相加。该组无任务残留。早期独立 ABI、矩阵、16q 和错误路径冒烟测试每张卡 14 项，保留对应 DLL 摘要。

**最终 SDK 的全态复验**。每张卡各用 C 和 LLVM 运行 10、22 和 48 门线路，每条线路有一条 CPU FP32 和两条 GPU FP32 记录。所有 36 条都与 CPU FP64 参考逐个比较 4,194,304 个复振幅。GPU 两次分别使用默认和大窗口，误差统计完全一致。检查高位、远距离、密集输入、分组归约、采样及 64 路小批次。错配计划、越序提交和释放拒绝符合预期。下表仅统计 24 条 GPU 记录的最差值，逐项向上取三位有效数字。

| GPU | 实部或虚部 | 范数偏差 | 概率 L1 | X 期望 | Z 期望 | 分组归约 |
|---|---:|---:|---:|---:|---:|---:|
| RTX | 5.38e-8 | 4.44e-7 | 4.69e-7 | 4.44e-7 | 2.99e-8 | 2.23e-7 |
| Radeon 共享 | 5.88e-9 | 4.44e-7 | 4.73e-7 | 4.45e-7 | 2.99e-8 | 2.23e-7 |
| 预定上限（严格小于） | 2e-6 | 1e-5 | 5e-6 | 5e-6 | 5e-6 | 5e-6 |

### 读回与调度

RTX 的成对试验按同一进程、同一缓冲执行。每种后端各 6 个独立进程，进程顺序和先读窗口交替。预热用 28 B 偏移、8 MiB + 28 B 长度。之后每个进程交错测 8 对完整 32 MiB 读回。计时不包括建会话、填充、逐字节对照及两端哨兵检查。表中先对每个窗口在每个进程取中位数，再跨进程汇总。降幅使用逐进程配对比值。

| 48 MiB 队列 | 1 MiB 窗口 | 4 MiB 窗口 | 配对降幅中位 | 范围 |
|---|---:|---:|---:|---:|
| LLVM | 184.02 ms | 79.27 ms | 56.93% | 53.88–66.54% |
| C | 182.08 ms | 77.37 ms | 58.20% | 56.07–60.73% |

宽窗把 32 次复制降到 8 次，读回字节数相同。常驻 33,554,464 B，按窗口大小分别需 34,603,040 和 37,748,768 B。试验前后 RTX 利用率 92% / 94%，约 77–78 °C，有其它负载。只比较同进程下的相对变化。没有单独的功耗测量或端到端应用收益结论。

35 MiB 下，4 MiB 请求先用 30 个 1 MiB 分段，再用一个可容纳的 2 MiB 尾段，共 31 次。偏移测试同理为 7 次，最后包含额外 28 字节。最初测试误以为会固定使用 32 次和 8 次。已由常驻字节、实际余量和末段规则独立计算预期，保留逐字节检查。峰值 35,651,648 B。每种后端仅一次进程对照，LLVM 快 2.01%，C 慢 2.65%，不据此调高默认预留。示例与回退契约见[设备文档](DEVICE_KERNEL.md)。

**核显读回和工作集的权衡**。对同一条 22q、48 门 FP32 线路固定输入与种子，强制 Vulkan，重新分配并返回完整状态。每个进程初次运行后再取 3 次热运行的中位数。默认堆和共享堆各 6 个进程，顺序 ABBA 重复 3 次。下表为 6 个进程中位数，降幅先逐对算再取中位数。初始化、传输、等待存在重叠，不能把分项直接相加。

| Radeon | 默认 | `AETHER_VK_HEAP=shared` | 逐对变化 |
|---|---:|---:|---|
| 热运行 | 1,543.32 ms | 155.39 ms | 降 90.01%，6/6 同向 |
| 读回 | 1,409.72 ms | 20.31 ms | 降 98.58%，6/6 同向 |
| GPU 内核 | 124.55 ms | 122.05 ms | 3/6 同向，最差慢 5.40%，无稳定改善 |
| 含初始化和首次执行 | 16.32 s | 14.82 s | 降 9.72%，6/6 同向 |
| 进程峰值工作集 | 124.74 MiB | 178.83 MiB | **增加 44.67%**，6/6 同向 |

每次上传 6,224 B、取回 33,554,432 B，设备队列峰值均 33,568,880 B。共享堆使用有主机缓存的映射，工作集变化不能直接视作泄漏。上述走势支持在需要全态且物理内存充裕时选择共享堆，不能推及摘要请求或低内存机器。两种内存路径的设备签名分别为 `239919524082697`、`162085768773553`。默认堆 256 MiB，预算约 243 MiB，两个并发任务的计划超过可用预算的一半。共享堆报告约 7,219 MiB 可用，通过相同检查。没有调低预留。

**调度回执**。旧检查器把一次计算等同于一次提交，导致 RTX 真实的 1 次计算和 32 次暂存复制被误判。现在按绑定的 FP32 布局复核上传量、下载量和计算/传输提交。Radeon 的映射读回没有额外提交。13 个进程各导入一份正确的成本表，再分别修改 5 个字段，65 次错误输入全部拒绝，原表内容摘要保持不变。保留旧记录格式。这里固定了 GPU，无法推断自动选择会胜过 CPU。

**启动**。在另一个加计时的提供程序上，两个独立进程第一次枚举物理设备分别约 14.16 s、14.25 s，在相同实例内再次枚举约 2.53 ms、3.16 ms。首次枚举发生于按厂商筛选之前，不能将其归给某张卡。没有定位到具体驱动或系统服务。建议批处理程序复用会话。单次命令、GPU 内核和显示延迟仍需分开报告。

### Windows 构建和复验

在外置卷使用已验证的 D9 原生种子。`VKH` 指含 `vulkan/vulkan.h` 的目录，`VKL` 指 x64 Windows 的 Vulkan 导入库，需有 Zig 和 `glslc`。`W` 为新的输出目录。只构建一份时可跳过第二轮和比较。`windows_repro.py` 还逐项复核清单、校验表和交叉链接结果。

~~~sh
for id in a b; do
  python3 -B scripts/package_windows.py --revision 17acd159b506d8a3097a0dd00d16441af041e848 \
    --compiler "$SEED" --vulkan-include "$VKH" --vulkan-library "$VKL" \
    --work-dir "$W/build-$id" --output "$W/sdk-$id" || exit 1
done
python3 -B tests/consolidation041/windows_repro.py "$W/sdk-a" "$W/sdk-b"
~~~

在 Windows 的新 PowerShell 进程从检出根目录运行。`$Kit` 指解包目录，`$Clang` 是包含 Windows 运行库的 LLVM-MinGW x64 Clang 绝对路径。`$Out` 为独立新目录。使用已固定清单的 SDK、64 位 Python 3 和本机 Vulkan 驱动。独立重建时须先核对本次构建的版本、工具、清单和差异，下面的摘要只适用于本次固定的二进制。每步检查退出码，遇错停止。使用普通 PowerShell 进程环境变量，无需编辑全局 PATH。

~~~powershell
$env:CC = $Clang
$env:PATH = "$Kit;$(Split-Path $Clang);$env:PATH"
$env:PYTHONUTF8 = "1"
$env:JXZ_OFFLINE = "1"
$env:OMP_NUM_THREADS = "1"
$env:AETHER_VK_HEAP = $null
$pin = (Get-FileHash -Algorithm SHA256 "$Kit\manifest.json").Hash
if ($pin -ne "f8057d691a389113d630c283d53ff3d23de9921ecb3a04111c2243204afa1cda") { throw "Check the independently recorded kit pin" }
python -B "$Kit\scripts\validate_windows.py" --package "$Kit" --cc "$Clang" --work-dir "$Out\native"
if ($LASTEXITCODE) { throw "Windows SDK" }
python -B tests\windows_vulkan.py native --kit "$Kit" --cc "$Clang" --dir "$Out\gpu" --scale
python -B tests\windows_vulkan.py native --kit "$Kit" --cc "$Clang" --dir "$Out\states" --states
python -B tests\quantum_scale.py --bin-dir "$Kit" --only core --backends llvm c --cap-mib 512 --work-dir "$Out\cpu"
~~~

在有对应硬件的机器按行选择 `$V`、`$PathKind` 和堆策略。这里的 `staged` / `mapped` 是对已知设备读回行为的断言。给定厂商并不保证所有型号使用同一路径。系统可用内存不足时停止试验。每次复跑选新输出目录。

~~~powershell
$V = "10de"
$PathKind = "staged"
$env:AETHER_VK_HEAP = $null
# Radeon 共享堆测试时改用以下三行。默认堆清除该变量。
# $V = "1002"
# $PathKind = "mapped"
# $env:AETHER_VK_HEAP = "shared"
$R = "$Out\$V-$($env:AETHER_VK_HEAP)"
python -B tests\windows_vulkan.py run --dir "$Out\gpu" --vendor $V --report "$R\smoke.json"
python -B tests\windows_vulkan.py run --dir "$Out\states" --vendor $V --states --report "$R\states.json"
$gpu = @("--prebuilt","$Out\gpu","--device","vulkan","--provider","$Kit\runtime\device\vulkan.dll","--vulkan-vendor",$V,"--cap-mib","512")
python -B tests\quantum_scale.py @gpu --only dense tasks --backends llvm c --work-dir "$R\scale"
python -B tests\quantum_scale.py @gpu --mode stress --only pressure --backends llvm --work-dir "$R\pressure"
python -IB tests\consolidation041\windows_schedule.py --kit "$Kit" --cc "$Clang" --vendor $V --readback $PathKind --out "$R\cost"
~~~

独显读回对照使用两次执行的相同二进制。测试程序及脚本均需包含 `held` 记账字段（`cc10069` 或更新版本）。

~~~powershell
$env:AETHER_VK_HEAP = $null
$vk = @("--kit","$Kit","--vendor","10de","--readback","staged")
python -IB tests\consolidation041\vulkan_readback.py @vk --cc "$Clang" --tight --sessions 1 --work-dir "$Out\cap"
python -IB tests\consolidation041\vulkan_readback.py @vk --prebuilt "$Out\cap" --sessions 6 --work-dir "$Out\pairs"
~~~

## 使用与复验

### 复验日用包

在 0.4.1 源码根目录用 POSIX shell 运行。`OUT` 指向新的绝对路径，建议放在工程盘。`aether04` 位于安装前缀的 `bin` 下。没有现成 SDK 时，先按[打包步骤](ENGINEERING04.md)构建与宿主匹配的版本。Linux 这次使用系统 Clang 和 LLVM 23.1.5、CUDA 13.4 及 Vulkan 头文件，`scripts/package.py` 同时启用了 `--llvm-feature llvm23 --bundle-vulkan --bundle-cuda --bundle-graphics --bundle-systems --bundle-composite --bundle-surface`。

~~~sh
set -eu
KIT=$(aether04 --bin)
export KIT AETHC="$KIT/aethc-native" PATH="$KIT:$PATH"
export CC="$KIT/aether-cc"
mkdir "${OUT:?set OUT to a fresh directory}"
aether04 --toolchain
python3 -B tests/consolidation041/daily_receipts.py
sh tests/consolidation041/run.sh ordered "$KIT" "$OUT"
sh tests/consolidation041/run.sh edges "$KIT" "$OUT"
# 设置匹配的 OPENSSL 和 LIBCRYPTO，见安全报告
sh tests/consolidation041/run.sh security "$KIT" "$OUT"
~~~

以下 Linux 命令要求本次两家显卡、提供程序及对应镜像齐备。单设备环境可分别运行。压力档在评估后另开工作目录，追加 `--mode stress --only pressure --cap-mib 2560 --backends llvm`，替换原有同名选项。压力档被跳过时不计为通过。

~~~sh
export CC=/usr/bin/clang
for card in cuda 10de 1002; do
  unset AETHER_VK_VENDOR
  set --
  case "$card" in
    cuda) engine=cuda ;;
    *) engine=vulkan; export AETHER_VK_VENDOR="$card"; set -- --vulkan-vendor "$card" ;;
  esac
  python3 -B tests/quantum_scale.py --bin-dir "$KIT" --device "$engine" "$@" \
    --work-dir "$OUT/scale-$card" --cap-mib 512 --backends llvm c
  for op in sample observe; do
    python3 -B "tests/quantum_$op.py" --compiler "$AETHC" --bin-dir "$KIT" \
      --device "$engine" --wide --work-dir "$OUT/$op-$card"
  done
done
unset AETHER_VK_VENDOR
python3 -B tests/consolidation041/vulkan_readback.py --kit "$KIT" --cc "$CC" \
  --vendor 10de --readback staged --work-dir "$OUT/staged"
python3 -B tests/consolidation041/vulkan_readback.py --kit "$KIT" --cc "$CC" \
  --vendor 1002 --readback mapped --work-dir "$OUT/mapped"
AETHER_VK_VENDOR=10de AETHER_REQUIRE_DEVICES=1 sh tests/schedule/run.sh full "$KIT" "$OUT/schedule"
~~~

安装器接受已固定清单的旧目录。回滚时先确认实际安装前缀和旧清单 SHA-256，再用该包切换同一前缀。不要将新旧版本的标准库与设备镜像混用。

~~~sh
PREFIX=$(aether04 --prefix)
OLD="$PREFIX/.aether-releases/${OLD_SHA256:?set the previous manifest SHA-256}"
sh "$KIT/install.sh" --package "$OLD" --prefix "$PREFIX" --manifest-sha256 "$OLD_SHA256"
"$PREFIX/bin/aethc-native" --version
~~~

### 固定 D9 对照包

以下命令在本机外置卷的 zsh 中分段执行。先开一个新 shell，运行本节的环境设置。下文的单项复验都沿用它。使用已完成的隔离安装，只给当前 shell 选择 SDK。关闭它即可回到原来的日用环境。SDK 安装目录和生成 Web 的目录分开。

~~~sh
set -e
A=/Volumes/WINDOWS/work/AetherLang
T=tests/consolidation041
W=/Volumes/WINDOWS/work/aetherlang-upgrade-work
G="$W/engineering-04-20261226/work/graphics-04"
BASE="$W/consolidation-041-20261227"
R="$BASE/integrated"
KIT="$R/候选 Ω/bin"
OLD="$G/daily-review7e/aether-0.4.0-dev-macos-arm64"
PIN=58dfb22843c0ef387642dfc0239c9864b039dfc460c2b11b0f691bfc18f8b83e
WEBPIN=94be45acc825b23a7937dc4013dbd4f1f5163e2ad2a6f739c494cc82866ffb67
OUT=$(mktemp -d "$W/verify041.XXXXXXXX")
cd "$A"
unset AETHC AETHER_PATH AETHER_SYSROOT AETHER_BACKEND AETHER_LLVM_PREFIX AETHER_LLVM_VERSION AETHER_LLVM_CPU
unset AETHER_DEBUG_CC AETHER_DEBUG_LD PYTHONOPTIMIZE
export PATH="$KIT:$PATH" TMPDIR="$OUT" CC="$KIT/aether-cc"
export CLANG_MODULE_CACHE_PATH="$OUT/modules" SWIFT_MODULE_CACHE_PATH="$OUT/swiftmodules"
export MVK_CONFIG_LOG_LEVEL=1 PYTHONDONTWRITEBYTECODE=1
export PYTHON=/usr/local/bin/python3
export OPENSSL=/opt/homebrew/opt/openssl@4/bin/openssl
export LIBCRYPTO=/opt/homebrew/opt/openssl@4/lib/libcrypto.dylib
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
export AETHER_WEB_CC="$G/llvm-modern/toolchains/llvm/23.1.8/bin/clang"
export AETHER_WEB_LD="$G/llvm-modern/toolchains/lld/23.1.8/bin/wasm-ld"
test "$(shasum -a 256 "$KIT/manifest.json" | awk '{print $1}')" = "$PIN"
test "$(shasum -a 256 "$R/web-D/SHA256SUMS" | awk '{print $1}')" = "$WEBPIN"
"$KIT/aethc-native" --version
"$KIT/aethc-native" --llvm-version
sh scripts/build_web.sh verify "$R/web-D"
~~~

源包位于 `$R/dist/aether-0.4.0-dev-macos-arm64`。需要另一份隔离安装时，在上述 shell 里指定未用过的前缀。核对清单摘要只固定清单。安装器还要逐文件核对内容。

~~~sh
SRC="$R/dist/aether-0.4.0-dev-macos-arm64"
"$SRC/install.sh" --package "$SRC" --prefix "$OUT/second" --manifest-sha256 "$PIN"
(
  cd "$OUT"
  export PATH="$OUT/second/bin:$PATH" CC="$OUT/second/bin/aether-cc"
  "$OUT/second/bin/aethc-native" build "$OUT/second/bin/examples/vqpu/grover.aeth" \
    --backend llvm -O2 -o "$OUT/grover"
  "$OUT/grover" "$OUT/example.aqi"
)
~~~

### 快速和单项检查

使用[统一入口](../tests/consolidation041/run.sh)，各项按需执行，脚本自动生成新子目录。CPU 四臂对照依赖冻结的 0.4 清单。安全检查需要与库匹配的 OpenSSL CLI，服务还需带 `psutil` 的 Python。使用本机归档以外的路径时替换开头的变量。不能将同名的另一份 `0.4.0-dev` 视为已固定的基线。

~~~sh
sh "$T/run.sh" quick "$KIT" "$OUT" "$OLD"
sh "$T/run.sh" ordered "$KIT" "$OUT"
sh "$T/run.sh" edges "$KIT" "$OUT"
sh "$T/run.sh" cpu "$KIT" "$OUT" "$OLD"
sh "$T/run.sh" security "$KIT" "$OUT"
sh "$T/run.sh" web "$KIT" "$OUT"
python3 -B tests/json_values.py --compiler "$KIT/aethc-native" --sysroot "$KIT" --work-dir "$OUT/json"
python3 -B tests/schedule/profile_hash.py --work-dir "$OUT" --cc "$CC"
~~~

### 设备、留出线路与 22q 全态

在可用的 M4 环境串行执行。设备矩阵使用 512 MiB 的规模测试预算。指定 Metal 和 Vulkan 为必需设备，缺失应报告失败。`jq` 核对下列独立全态检查的每一行。

~~~sh
sh "$T/run.sh" hardware "$KIT" "$OUT"
python3 -B "$T/fold_bound.py" --kit "$KIT" --work-dir "$OUT" --devices cpu metal vulkan --bench
SV_TEST_VARIANT=4 AETHER_REQUIRE_DEVICES=1 AETHER_TEST_DEVICES="metal vulkan" \
  AETHC="$KIT/aethc-native" sh tests/schedule/run.sh full "$KIT" "$OUT/schedule-D"
python3 -B "$T/schedule.py" --repo "$KIT" --kit "$KIT" --input "$OUT/schedule-D" \
  --out "$OUT/new-decisions" --match-runtime --require-match
python3 -B "$T/resident_schedule.py" --input "$OUT/schedule-D" --kit "$KIT" \
  --work-dir "$OUT" --rounds 8
p="$OUT/reference-D"
mkdir "$p"
"$CC" -std=c11 -Wall -Wextra -Werror -O2 -c "$KIT/runtime/compute/loader.c" -o "$p/loader.o"
for be in llvm c
do
  "$KIT/aethc-native" build "$A/tests/regressions/math/sv_cases.aeth" --sysroot "$KIT" \
    --backend "$be" -O2 --link-object "$p/loader.o" -o "$p/sv-$be"
  for dev in metal vulkan
  do
    lib=metal.dylib
    if [ "$dev" = vulkan ]; then lib=vulkan.so; fi
    "$p/sv-$be" "$dev" "$KIT/runtime/device/$lib" "$KIT/runtime/device/statevector-$dev.adk" \
      large > "$p/$be-$dev.log"
    grep '^{' "$p/$be-$dev.log" > "$p/$be-$dev.jsonl"
    jq -se 'length==9 and all(.[]; .amplitudes==4194304 and .component<2e-6
      and .norm<1e-5 and .probability_l1<5e-6 and .x_error<5e-6
      and .z_error<5e-6 and .p1_reduction<5e-6)' "$p/$be-$dev.jsonl"
  done
done
~~~

24–28q 只用于有足够余量的独立压力试验。需要重新评估实时可用内存。原始 16 GiB 主机使用 `tests/quantum_scale.py` 的 `--mode stress --only pressure --cap-mib 2500`，只在 Metal 跑这一档。不要在资源紧张的主机上照搬压力预算。

[仅观测量](../tests/quantum_observe.py)和[终端抽样](../tests/quantum_sample.py)的额外入口如下。宽档会再检查主机余量。要只做合并的语义验证，省略上面命令中的 `--bench`。

~~~sh
for test in observe sample
do
  python3 -B "tests/quantum_$test.py" --compiler "$KIT/aethc-native" --bin-dir "$KIT" \
    --device metal --work-dir "$OUT/$test-metal" --wide
  python3 -B "tests/quantum_$test.py" --compiler "$KIT/aethc-native" --bin-dir "$KIT" \
    --device vulkan --work-dir "$OUT/$test-vulkan"
done
~~~

### 逐项重建与长测

保留 `OUT` 用于新增结果。下面第一个命令在已有的本地包构建目录上重播自举检查。后两个命令各运行一小时，须与其他性能试验错开。为严格复现此轮 Metal 参数，使用原始长测命令。`run.sh mixed` 是同类测试的另一组循环参数。

~~~sh
python3 -B "$T/bootstrap.py" --repo "$A" --sdk "$KIT" --old "$OLD" \
  --package-work "$R/package" --work-dir "$OUT" --steps emit diff changes llvm cross \
  --cross-native --execute-records
caffeinate -i sh "$T/run.sh" service "$KIT" "$OUT" "$OLD"
caffeinate -i python3 -B tests/quantum_soak.py --compiler "$KIT/aethc-native" \
  --device metal --mixed --bin-dir "$KIT" --work-dir "$OUT/mixed-D" --backends llvm --seconds 3600
~~~

本机从干净源码重建时，使用原先固定的项目环境和外置 vendor，先核对当前源码提交。要精确复原本包须使用 `83fd9e4` 的独立检出，下面展示相同配方，不重写分支。文档、时间戳和打包提交也会影响清单摘要。Web 的可部署文件在生成目录的 `public` 内，`native` 用于测试。

~~~sh
(
  checkout="$A"
  . "$BASE/env.sh"
  export A="$checkout" CC="$checkout/scripts/aether-cc" AETHER_IR_CC="$checkout/scripts/aether-cc"
  cd "$A"
  export CARGO_TARGET_DIR="$OUT/cargo" TMPDIR="$OUT"
  unset WEB_COMPILER AETHER_DEBUG_CC AETHER_DEBUG_LD
  NEW="$OUT/aether-0.4.0-dev-macos-arm64"
  python3 -B scripts/package.py --rust-vendor "$L/features/vendor" \
    --output "$NEW" --work-dir "$OUT/package" --bundle-macos-runtime \
    --bundle-vulkan --bundle-graphics --llvm-feature llvm23 --bundle-clang \
    --lld-prefix "$LD23" --bundle-composite --bundle-systems --bundle-surface \
    --vulkan-include /opt/homebrew/opt/vulkan-headers/include \
    --vulkan-library /opt/homebrew/opt/molten-vk/lib/libMoltenVK.dylib
  PATH="$NEW:$PATH" WEB_COMPILER="$NEW/aethc-native" sh scripts/build_web.sh bundle "$OUT/web"
  sh scripts/build_web.sh verify "$OUT/web"
)
~~~

### 其它设备的下一次验收

以下保留的是复验入口。D9 的 macOS 产物不能复制到 Linux 或 Windows 当作该平台编译器。以下命令在对应目标的检出目录里运行，`KIT` 指向由同一产品源码为目标构建的独立 SDK，`OUT` 是目标上的新工作目录。测试需要本机工具链、支持该设备的提供程序和对应 ADK。硬件未通过的项目不填入本机结果。

- **MacBook Air M4** 用同一套 macOS 命令，重新校准调度表。硬件计时应注明供电和热状态，不沿用 Mac mini 的成本表。
- **CachyOS / RTX 3060** 先按[设备文档](DEVICE_KERNEL.md)准备原生 CUDA 和 Vulkan 提供程序。命令中的 CUDA 为 ADK1 设备路径，不能用来证明 CUDA-Q 可用。**ARM64 Linux** 在提供程序就绪后用 Vulkan 子集，保留每个任务的实际选择与失败阶段。

~~~sh
# CachyOS
AETHC="$KIT/aethc-native" AETHER_REQUIRE_DEVICES=1 AETHER_TEST_DEVICES="cuda vulkan" \
  sh tests/schedule/run.sh full "$KIT" "$OUT/schedule-linux"
# ARM64 Linux
python3 -B tests/quantum_scale.py --compiler "$KIT/aethc-native" --bin-dir "$KIT" \
  --qisac "$KIT/qisac" --device vulkan --backends llvm --cap-mib 512 --work-dir "$OUT/scale-linux"
python3 -B tests/consolidation041/oskeys.py --work-dir "$OUT"
~~~

- **Windows x64** 已完成[本机验收](#windows-x64-实测)。另见[系统密钥、公开向量及流式文件复验](SECURITY041.md#windows-复验)。

- **Fold6 浏览器** 在有授权的测试窗口再用 `sh scripts/build_web.sh preview "$R/web-D" 8032` 从 Mac 回环口提供静态站点，经指定设备的本地端口转发访问 `http://127.0.0.1:8032/lab/`。按 [Web 说明](WEB.md)记录实际适配器、回退原因、同一线路的标量与 GPU 输出、暂停、恢复、失效重试。关闭预览并只撤去本次建立的转发。WAMR 的结果没有替代这项检查。
