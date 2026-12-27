# 局部验证和可执行语义 · 0.4.0-dev

## 运行

将 `BIN` 设为安装前缀的 bin 目录，将 `OUT` 设为新建的可写绝对路径。现有发布版不包含此命令。自举编译器和 JXZ 本身不需要 Python。可选的 `jxz verify` 在 POSIX 上另需 Python 3.10+ 标准库。开发脚本会链接检查器，单独编译 JXZ 时设置 `AETHER_VERIFY="$PWD/tools/verify/aether-verify"`。

```sh
export AETHC="$BIN/aethc-native" AETHER_BACKEND=llvm
cd examples/verified/app
"$BIN/jxz" run --frozen
"$BIN/jxz" verify --strict --json --certificate "$OUT/ring.proof"
"$BIN/jxz" verify --strict --replay "$OUT/ring.proof"
"$BIN/jxz" verify --module queue --strict
"$BIN/jxz" verify --function fill --execute '[29]'
"$BIN/jxz" proof-ir --frozen > "$OUT/program.json"
```

默认只选择带契约的具体函数。`--all` 也列出未标注的函数，`--function NAME` 要求唯一。`--module` 使用源码文件名，约定的 src/lib.aeth 和 src/main.aeth 则使用包目录名。工程及文件必须可信，检查器不用于隔离敌意代码。选项 `-O0` 至 `-O3`、`AETHER_BACKEND` 和目标选项进入上下文。目标必须同时受 JXZ 和自举前端支持。请用全新路径写证书，已有文件不覆盖。

## 只读窗口

在上面的 app 目录中运行以下命令。例子用定长数组的共享引用和半开区间 `[start,end)` 表示窗口，偏移量从零算起。

```sh
view=../../../tests/regressions/verify04/views.aeth
"$BIN/jxz" verify "$view" --strict --json
"$BIN/jxz" verify "$view" --function slice_value --execute '[[3,14,1,59,2,65,35,89],4,8,3]'
```

六个带契约的函数均应为 `checked`，第二条命令取到 89。前端在参数上记录数组长度与元素类型。检查器只有在当前路径已经排除减法回绕时才把求出的长度当作数学差。例如 `start<=end`、`end<=8`、`i<end-start` 对无符号数蕴含 `start+i<end`。已知常量偏移量、先比较长度再检查起止顺序、跨只读函数传参都适用。去掉起止顺序约束可能产生回绕。调用前提、局部写入后在同一位置读取及下标范围分别生成义务。复用的是同一路径上的不可变值，重新赋值与循环入口的任意值不会继承旧位置。

这一片段支持对一维定长整数数组取共享引用，依赖前端的借用规则。可变引用、动态分配、裸指针和一般切片别名仍不在此证明范围内。解释器为每个外部输入单独分配数组，`--execute` 最多接受 4,096 个元素。证书版本为 `zone-4`，请用新版工具重新生成本地证书。

对无符号区间 `[x,y]` 和 `[u,v]`，只有能证明 `u>0` 才推导商和余数的范围。商位于 `[x/v,y/u]`，余数最多为 `min(y,v-1)`。若 `y<u`，余数保持原区间。仅计算两个端点的余数会漏掉跨过整倍数时出现的中间值。带符号的除法保留原有规则，无法排除除零和 `MIN/-1` 时不签发证明。

运行 `python3 -B tests/consolidation041/library_contracts.py --kit "$BIN" --work-dir "$OUT"` 可在 SDK 中原地验证资源准入谓词。其余测试从同一 SDK 提取函数体，只给测试副本添加条件并代入分块常量。覆盖 64 项环形队列的索引、Pauli 标签、稳定子内存上界和文件块数。C 和 LLVM 另执行未添加条件的原函数体。结论仅适用于这些标量函数及给定前提，不覆盖并发顺序、设备或密码库。

## 从契约定位错误

在仓库根目录或包含测试的开发包根目录运行。这个小测试从现有的 `views.aeth` 和 `examples/verified/queue/src/lib.aeth` 提取函数，在独立目录生成对照。`contract-language.json` 记录原始报告目录、位置、见证、执行值和原生程序返回值。

```sh
python3 -B tests/engineering04/contract_language.py \
  --compiler "$BIN/aethc-native" --jxz "$BIN/jxz" --work-dir "$OUT/contracts"
```

- **切片**。`requires start<=end` 确保长度减法不回绕。`requires end<=8` 限制物理上界，`requires i<end-start` 限制相对索引。三条分别写明便于查找遗漏。窗口 `[4,8)` 的第 3 号元素为 89。把 `<` 放宽为 `<=` 后，输入 `start=0, end=8, i=8` 触发越界。报告位置在 `data[start+i]` 的左方括号，根因在上一行的调用前提。
- **环形队列计数**。`fill(29)` 返回 29。`requires n<=32` 约束调用者，`invariant i<=n` 说明每次回到循环头必须继续满足的条件，`ensures result==n` 描述退出值。把步长改为 2 时，`n=1` 在回到循环头时破坏不变量。这里验证的是计数关系，完整的队列收发另见 `relay`。
- **入口值**。原函数不改写 `n`，直接写 `result==n` 即可。对照版把 `n` 改为可变参数，并在返回前清零。此时 `result==old(n)` 才表达入口值。换回 `result==n` 时，`n=1` 触发后置条件错误。`old(n+1)` 在前端被拒绝，未生成可供证明的程序。

两个案例都另用一个没有契约的纯函数传递原值。具体执行仍返回 89 和 29，但检查器无法证明调用，严格模式报告 `unknown` 并退出 2。空窗口或 `fill(33)` 在入口被排除，和函数体内的反例分开报告。这里每个反例均按验证器给出的实参交给 `--execute` 重放。C、LLVM 的 O0 和 O2 则运行三个通过检查的版本，直接核验返回值。没有添加假设或关闭运行时契约。

## 有限输入域

`--exhaustive` 选择独立的执行语义，要求唯一指定带契约或不变量的函数。不与 `--all`、`--strict` 和 `--execute` 混用。支持布尔值、定宽整数及其一维非空定长数组，整个输入域至多 16 位。按参数顺序从最小值开始，最后一个元素变化最快。逐个输入重置燃料，整个命令仍受 `--timeout` 约束。以下命令在上述 `examples/verified/app` 目录运行。

```sh
casefile=../../../tests/regressions/verify04/finite.aeth
"$BIN/jxz" verify "$casefile" --function swap --exhaustive --json --certificate "$OUT/finite.proof"
"$BIN/jxz" verify "$casefile" --function swap --exhaustive --replay "$OUT/finite.proof"
"$BIN/jxz" verify "$casefile" --function hole --exhaustive --json
"$BIN/jxz" verify "$casefile" --function hole --execute '[117]'
```

前两条验证 4,096 组输入，其中 4,032 组不满足调用要求，64 组正常返回。后两条预期退出码为 1。`hole` 的最小反例是 117。重放时重算整个输入域及返回值、清理事件和排除情况的摘要。改变方法、燃料或任何证据字段都会被拒绝。结果 `exhaustive` 只说明列出的有限输入域已遍历，计数 `checked` 仍为零。域过大、无有效输入、耗尽燃料、遇到不支持的语义或超时都得到 `unknown` 和退出码 2。

## 语义

`fn grow(x:mut u32)->u32 [requires x<100, ensures result==old(x)+1] pure {x+=1;x}` 在两个编译器中都先保存参数入口值。允许的旧值为标量按值参数。前置条件在进入函数体之前求值。返回值只求一次，所有正常出口检查后置条件，包含 `?` 的提前返回。谓词必须无副作用。函数的 `pure` 或 `effect[read, write]` 声明仍限制传递效果，IR 用位 1、2、4、8、16 表示外部读、写、I/O、分配、panic。外部函数的效果声明需要调用方核实。

`while [invariant i<=n] i<n {i+=1;}` 在每次条件求值前检查，包括第一次、continue 后及不进入循环时。break 和 return 不再访问循环头。O0 和优化构建都保留检查，失败 trap，无展开保证。异步挂起不在该归纳片段内。没有根据证书删除运行时检查。

`aether.checked.1` 是类型检查、专门化、契约和所有权清理展开后，C 与 LLVM 分流前的只读投影。节点号、声明引用、操作码和类型来自 [model.aeth](../src_aether/core/model.aeth)。单个函数的序列化缓冲上限为 16 MiB。它不是可执行字节码，也不能反向导入编译器。整数加减乘按宽度回绕，移位量模位宽，除数为零和有符号 MIN/-1 除余触发 trap。布尔短路，实参从左至右，复合赋值先保存目标和旧值。局部数组按值拷贝，前缀视图用存储数组与实际长度表示。下标先检查物理边界，逻辑前缀长度是调用者前置条件。`tools/verify/machine.py` 以独立存储格解释词法借用和移动，按前端产生的存活位和清理边执行析构，禁止裸指针解引用。它依赖前端的类型、别名与生命周期判断。燃料不足、未知外部调用和未建模表达式明确返回未知。

## 如何阅读结果

- `checked` 是逐条列出的局部性质，在入口条件下成立。差分约束矩阵保存整数变量差值上界。仅在数学区间能排除回绕时保留仿射关系，否则恢复机器整数的完整值域。乘积以相同操作数的符号身份复用。循环先查初始条件，再为可变绑定引入任意同类型值，假定显式不变量，分别检查保持性和退出条件。不证明终止、前置条件满足性或所有调用者。
- 根函数的 `requires` 是调用者条件。遇到带契约、显式声明为纯或只读、返回标量的直接调用，检查器先在调用处证明每条前置条件，再以实参重查函数体。按各个可达出口中最弱的差值界合并返回值，不把后置条件当公理。调用深度最多八层。递归、未声明效果、无契约体、外部调用和未知别名保持未决。证书中 `via` 记录调用链。
- 按值数组与共享引用分开建模。每次读写都要证明下标范围，只有能证明同一下标时才使用上一次直接写入的值。后续写操作或进入可能改写该数组的循环会丢弃旧记录。多包示例的 `relay` 在容量 1 到 8 的环形队列中写入并取回一个前缀。证明覆盖数组边界、跨调用的容量约束和两个循环的头部不变量。`replace_slot` 证明返回数组的目标槽是写入值。完整出队次序另用一个固定内容数组枚举 240 组容量、起始位置和长度验证。
- `counterexample` 给出参数列表、位置和故障，可直接传给同函数的 `--execute`。边界输入搜索最多 512 个实例。没有搜到反例时保留 `unknown`。所有未知、超时、选择为空、重放不一致均不得用作证明。发现反例返回 1。严格模式含未知返回 2，普通模式允许报告部分已证结果，全部未知仍返回 2。
- 证书记录声明位置、约束结论、IR 和源文件内容摘要、依赖清单与锁、编译器、JXZ、目标和检查器版本。重放重新导出 IR，并由独立的 [kernel.py](../tools/verify/kernel.py) 重算每一项和路径，逐字节比对规范化记录。改写记录并重算文件摘要无法绕过重放。证书绑定绝对路径，搬迁后需重建。它不签署作者身份。
- `--fold-identities` 是显式选择的整数化简。仅删除右侧为定宽恒等字面量的运算，保留左值求值次数。运行 `python3 tools/verify/check_rewrite.py "$AETHC" tests/regressions/verify04/identity.aeth` 可核对变换前后具体函数树、参数次序和差异处的恒等式。未证明通用优化器、浮点变换或机器码。
- 直接执行、穷举的 65,536 对 i8 输入、原生差分、浮点误差和统计试验分开报告。没有外部求解器。unsafe 需要调用者保证地址、对齐、初始化、别名和释放，FFI 还需要匹配 ABI、效果及外部实现。源解析、类型检查、IR 投影、清理展开、Python 解释器、Clang/LLVM、系统、驱动和硬件仍受信。

[测试](../tests/engineering04/verify.py) 从正确源码生成错误版本和无法判定版本，另用独立样本检查分支合并、数组别名与归纳时的状态更新。十五个反例各自生成可执行源码，在 C 和 LLVM 的 O2 下分别触发 trap。数值容差、统计置信区间不会转换成 `checked`。本设计参考 [Rattle 研究预览](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle) 的契约与[信任模型](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL.md)。参考版本固定为 3237c149，仓库采用 [Apache-2.0](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/LICENSE)。Aether 的检查器独立实现，未引入该项目的证明或工具链。

## 比较普通检查和验证耗时

在源码或解开的 POSIX 开发包根目录运行。`BIN` 指向自举编译器和 JXZ 所在目录。这里只用 Python 标准库。`scripts/engineering04.py references` 也包含这项对照。

```sh
python3 -B tests/engineering04/verification_cost.py \
  --compiler "$BIN/aethc-native" --jxz "$BIN/jxz" --work-dir "$OUT/proof-timing"
```

程序复制三包工作区，先生成证书，再预热一轮、轮换顺序运行八轮。每轮分四个独立进程运行 `check --frozen`、`proof-ir --frozen`、`verify --strict` 及严格重放。它核对独立导出的 IR 摘要，并检查每次返回的依赖、声明和义务与首份证书一致。`verification-cost.json` 保留进程总时间、可用时的最大驻留内存及验证器内部计时。`median_added_ms` 是同轮相对普通类型检查的耗时差中位数，包含进程启动与摘要计算。重放会重新导出 IR 并从头核对证明。这里没有测量关闭运行时断言的程序。
