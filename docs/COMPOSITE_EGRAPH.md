# 有界等价图与计算 DAG 提取

`stdlib/comp_egraph.aeth` 接受 [comp_ir](../stdlib/comp_ir.aeth) 的纯计算图。输入最多 128 个按拓扑排列的节点，只从 `root` 收集可达子图。根节点可以位于中间。整个输入，包括不可达节点，都须通过 `ac_valid`。两个输入变量为 X、Y，常量为原始 32 位位串。移位右操作数必须直接引用数值在 0 到 31 的常量。

## 调用

~~~aeth
use comp_ir::*;
use comp_egraph::*;

fn choose(input:*ACProgram,out:*ACProgram)->bool {
    let mut stats:ACRewriteStats=ac_rewrite_stats();
    ac_saturate(input,out,&mut stats as *ACRewriteStats)
}

fn cheap_mul(input:*ACProgram,out:*ACProgram,stats:*ACRewriteStats)->bool {
    let mut limits:ACRewriteLimits=ac_rewrite_limits();
    limits.mul_cost=1;
    limits.shift_cost=8;
    ac_saturate_with(input,out,stats,&mut limits as *ACRewriteLimits)
}
~~~

两个函数返回 `false` 表示空指针、无效输入图或非法预算。此时不会改写输出和统计。有效输入即使遇到预算限制也可返回 `true`。调用方读取 `stats.limited` 判断是否触发限制。允许 `out == input`，其他存储区域必须互不重叠，调用期间由当前调用方独占。每次调用使用独立工作区。模块需要 `comp_ir.aeth`、目标的 `c_abi.aeth` 和 C 运行库的 `clock`。

## 等价范围与成本

只在 `AC_U32` 上使用模 2³² 的加、减、乘，按位与、或、异或及常量逻辑移位。引擎为每个 E-Node 记录操作和子等价类，以代表元为键进行结构去重。合并使用并查集和路径压缩，重建阶段重复扫描直到等价子节点对应的父节点也已合并。每轮先做恒等化简、常量折叠和乘法替代，再从两个子等价类匹配抵消、吸收、公共因子、同类常量重结合和移位链。原候选继续保留。同向移位总量达到 32 时结果为零，反向等量移位只能转换为对应掩码。

例如 `3*X + 5*X` 能提取共享的 X，将 `3+5` 折叠成 8，再选取 `X << 3`。默认成本从 11 降至 2。若乘法成本为 1、移位成本为 8，同一个 `X*8` 等价类会保留乘法。

提取器迭代松弛每个等价类的最短关键路径，操作的路径成本等于自身权重加最长子路径。正权重确保沿提取边严格下降，等价环无法无限展开。按等价类缓存已输出的节点，并使用 `ac_intern` 共享公共子图。候选再次通过拓扑和移位约束检查，随后对可达 DAG 每个节点只计费一次。如果总代价增加，或总代价不变但节点更多，保留输入。静态权重只用于筛选，实际吞吐量仍需在目标机器测量。

`AC_F32` 逐字保留输入图。不会交换操作数、重结合、折叠浮点常量、引入 FMA 或改变 NaN、无穷和有符号零的位模式。饱和运算、具有副作用的内存访问、原子、MMIO、布局和并发次序超出该 IR 的表达范围。向量宽度、指令调度及 CPU/GPU 部署由后续后端选择。

## 预算与统计

| ACRewriteLimits 字段 | 默认值 | 允许范围及含义 |
| --- | ---: | --- |
| nodes | 256 | 1 至 256 个 E-Node |
| rounds | 6 | 1 至 16 个调度轮次 |
| steps | 250000 | 1 至 1000000 个工作单位，覆盖候选插入、规则扫描、重建和提取 |
| ticks | 0 | 0 至 2147483647，0 关闭计时以保持输出可复现 |
| mul_cost | 4 | 1 至 65535 |
| shift_cost | 1 | 1 至 65535 |

X、Y 权重为 0，常量及其余整数操作为 1。时间按目标 C 运行库 `clock()` 的计数衡量，调用方须按目标的 `CLOCKS_PER_SEC` 换算。启用计时后每 32 个工作单位、每轮开始时和发布前检查。超过预算时可能已经多执行少量有界工作，不提供实时截止保证。工作区固定容量，数组与统计约占 11 KiB，另需临时输入映射、输出图和最多 128 层提取调用栈。无逐节点堆分配和进程级结果缓存。

`ACRewriteStats.nodes` 为已分配 E-Node 数。`rounds`、`unions`、`steps` 记录实际工作，`before`、`after` 为原图与返回图的总节点数，`before_cost`、`after_cost` 为可达 DAG 静态成本。严格浮点旁路的 `nodes`、`rounds` 和 `unions` 均为零。

| limited 位 | 行为 |
| --- | --- |
| AC_E_NODES = 1 | 节点用尽，返回原图 |
| AC_E_ROUNDS = 2 | 达到轮次上限，从已建立的等价类提取，仍执行最终成本检查 |
| AC_E_STEPS = 4 | 工作量超限，返回原图 |
| AC_E_TIME = 8 | 时钟不可用或超限，返回原图 |
| AC_E_OUTPUT = 16 | 输出不可表示或无效，返回原图 |
| AC_E_COST = 32 | 静态成本检查未通过，返回原图 |
| AC_E_CONFLICT = 64 | 同一等价类出现矛盾常量，拒绝候选并返回原图 |

## 复验

~~~sh
python3 -B tests/composite/egraph.py --compiler "$AETHC" \
  --work-dir /path/to/new-dir --require-smt
~~~

测试在本机分别构建 LLVM 与 C 动态库，经指针接口调用真实优化器，并用独立 Python 无符号整数解释器比较每笔输入。默认随机种子 493，生成 512 个随机 DAG，另有 23 个定向图和 7 个严格浮点位型。定向整数图再用 Z3 检查所有 32 位 X、Y 的不等式是否不可满足。随机图只作差分，两个后端共用优化器，不能从二者相同推出规则完备性。还检查成本反转、原地调用、预算限制及非法输入不发布。每个后端保留 `commands.json`、`build.log` 与 `directed.json`，工作目录根的 `summary.json` 汇总结果。省略 `--require-smt` 且未安装 Z3 时，报告会标注 SMT 不可用。
