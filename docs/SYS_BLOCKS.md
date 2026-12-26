# 有限 x86-64 数值块实验

[解释器与块缓存](../stdlib/sys_blocks.aeth)、[指令语义](../stdlib/sys_blocks_ops.aeth) 和[离线编译入口](../tools/blocks/main.aeth) 用于对照自写整数循环和浮点向量程序。ASX1 接受有限的用户态指令序列。没有可执行文件装载器、系统调用、特权指令、宿主地址访问或动态代码页。适用范围为小端、64 位宿主。

## 使用

在开发包或仓库根目录运行。下面使用当前自举编译器，`SYS` 指向独立 Systems SDK。

~~~sh
work=$(mktemp -d "${TMPDIR:-/tmp}/blocks.XXXXXXXX")
ex="$PWD/examples/systems/blocks"
"$SYS/bin/aether-blocks" inspect "$ex/words.asx"
"$SYS/bin/aether-blocks" emit "$ex/words.asx" --name words --out "$work/words.aeth"
"$AETHC" build "$work/words.aeth" --sysroot "$PWD" --backend llvm -O2 \
  --emit-obj -o "$work/words.o"
clang -std=c11 -O2 -I "$SYS/include" "$ex/host.c" \
  "$SYS/lib/libaether_blocks.a" -o "$work/host"
"$work/host"
~~~

[最小 C 宿主](../examples/systems/blocks/host.c) 只使用静态库。结果为 `2147483648`，有符号溢出标志为 1，提交三条指令。生成的独立对象导出 `asys_blocks_aot_words`，函数签名见 [ABCompiled](../runtime/systems/asys_blocks.h)。可将该对象与自己的宿主直接链接。只在构建 AOT 对象时需要 Aether 编译器。

ASX1 第一行为 `ASX1`，随后按字节书写十六进制，每字节两位，允许空格、换行和以 `#` 开始的行尾注释。最多 512 字节指令，正文少于 16 KiB。输出文件须不存在。`--name` 接受 1 至 40 个 ASCII 字母、数字或下划线。

## 状态、分支和边界

1. 调用 `asys_blocks_new` 时传入已解码的字节数组。加载器复制字节、逐条确定长度和边界，检查所有跳转及顺序后继。失败不覆盖原输出指针。每个成功取得的程序用 `asys_blocks_drop` 释放一次。
2. 将 `ABState` 清零，按 RAX、RCX、RDX、RBX、RSP、RBP、RSI、RDI 顺序准备八个寄存器。XMM0 至 XMM7 各有四个连续的 32 位通道。PC 为字节偏移。用 `asys_blocks_instruction` 读取操作和操作数，`src=8` 表示立即数。块以半开区间表示，缺失后继为 `AB_DONE`。
3. 向 `asys_blocks_run` 提供独立、可读写、最大 16 MiB 的宿主数据区和本次最多提交的指令数。同一程序串行使用。预算耗尽返回 `AB_YIELD`，从当前 PC 可继续。出错时保留故障指令 PC 和全部先前提交。修正数据或寄存器后可重试，已提交的存储不会回滚。RET 提交一次并置 PC 为 `AB_DONE`，不读取任何返回地址。
4. `AB_INTERPRET` 直接解码。选择 `AB_CACHED` 时，同一块入口第三次到达后把解码结果放入八槽直接映射缓存。每槽最多 16 条操作，长块会切分。冷块及从中间指令恢复的执行沿用单步解释。程序持有自己的缓存，冲突时替换对应槽。统计访问、翻译、逐条解释、缓存执行和淘汰次数。`asys_blocks_reset` 仅清空缓存及计数器。AOT 直接生成常量操作数和确定的后继条件，保留逐条预算和异常检查，物理寄存器分配由编译后端完成。

| 指令类别 | 实现范围和精度 |
| --- | --- |
| MOV，ADD，SUB，CMP，AND，OR，XOR，TEST | 32 位或 REX.W 64 位寄存器，支持 MOV 立即数及 81/83 算术立即数子集。按宽度回绕，32 位写回清零高半部。CMP、TEST 不写结果 |
| 算术标志 | ADD、SUB、CMP 更新 CF、PF、AF、ZF、SF、OF。逻辑运算清零 CF、OF，AF 未定义。PF 取结果低字节的偶校验。无符号进位或借位与有符号溢出分开记录 |
| IMUL，DIV | 双寄存器 32 位有符号乘法保留低字，乘积超出有符号 32 位时同时置 CF、OF，其余标志未定义。无符号除法用 EDX:EAX 除以 32 位寄存器，除零和商溢出均在写回前报告，成功时所有算术标志未定义 |
| MOV，MOVUPS，MOVSS 访存 | 基址只能为 RSI 或 RDI 的字节偏移，可加有符号 8 位位移。先检查整个访问及回绕，再读写 4、8 或 16 字节。允许非对齐。越界报告 `fault_address` 和 `fault_size`。从内存加载 MOVSS 清零高三通道 |
| ADDSS，SUBSS，MULSS，ADDPS，SUBPS，MULPS | 单精度标量只写低通道，打包操作覆盖四个通道。按宿主默认 IEEE 舍入逐步计算，不做乘加融合。非有限输入或结果触发 `AB_FLOAT`，整条不写回。未模拟 MXCSR、非默认舍入、异常屏蔽或非正规数刷新模式 |
| PADDD，PSUBD | 四个独立的 32 位整数通道，各自回绕，不更新算术标志 |
| 短 JMP 和 16 种短 Jcc，UD2 | 相对下一条指令的有符号 8 位位移，目标必须是已验证的指令起点。读取未定义标志返回 `AB_FLAGS`，UD2 返回 `AB_TRAP`。未知编码在加载时拒绝 |

## 复验与结果

~~~sh
python3 -B tests/systems/blocks.py --compiler "$AETHC" --work-dir "$work/source" --x86
python3 -B tests/systems/blocks.py --sdk "$SYS" --work-dir "$work/standalone"
~~~

`--x86` 仅适用于 x86-64 主机或已装 Rosetta 的 Apple Silicon。它静态编译两个[自写汇编函数](../tests/systems/blocks_x86.S)，验证其机器码与数值夹具逐字节一致，并比较执行结果。省略该参数仍会运行独立 C 对照。仅用 SDK 时验证解释器、缓存、源码生成和 C 宿主，跳过 AOT 编译。结果在 `blocks.json`、`commands.json` 和 `timing-*.csv` 中。

Apple M4 上，LLVM 和 C 两种后端生成的 AOT 源码逐字节一致。各通过 4,241 组整数、512 种条件标志组合、97 组分段恢复、97 组浮点向量及整数向量回绕、访存、除法、陷阱和缓存冲突检查。经 Rosetta 运行的 x86-64 汇编得到整数反馈 2802394583、整批校验 2340984683、向量校验 3347447808。解释器、缓存及原生 AOT 均与相应参考值一致。

[整数反馈循环](../examples/systems/blocks/words.asx) 有 11 条指令、3 个块和 4 条边。每轮连续处理 6 批，每批 8,191 个字，共提交 344,046 条客体指令。轮前清空缓存，缓存模式解释 22 条并复用解码结果 344,024 次。表中为一次预热、九轮轮换顺序后的中位数，单位为纳秒每字。

| Aether 后端 | 逐条解释 | 块缓存 | AOT | 同轮原生 C 算法 |
| --- | ---: | ---: | ---: | ---: |
| LLVM | 70.24 | 32.05 | 6.78 | 0.71 |
| C | 65.34 | 31.17 | 6.74 | 0.63 |

原生算法只更新数组和反馈值。前三列还维护客体状态、控制流、预算和故障边界。表中排除源码生成、编译、装载和末尾结果检查，包含首次热块翻译。Rosetta 只用于正确性对照。以上数据只描述这个小循环。
