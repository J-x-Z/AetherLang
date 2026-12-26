# LLVM IR 优化前后验证

工具检查同名函数的单向语义细化。对原函数有定义的调用，优化后允许的每个结果都必须能由原函数产生。交换两份输入会更改问题。若需要双向等价，应分别检查两个方向。

## 运行

需要 Python 3.10+、同一套 LLVM 的 `llvm-as` 和 `opt`。脚本和 [局部验证](VERIFY.md) 共用同目录的 `machine.py` 与 `kernel.py`。Python 的 `z3` 模块可提供位向量证明。验证过程不会运行输入模块，也不会下载依赖。

~~~sh
LLVM_BIN="$AETHER_LLVM_PREFIX/bin"
printf '%s\n' 'define i8 @inc(i8 %x) { %y = add i8 %x, 1 ret i8 %y }' > before.ll
printf '%s\n' 'define i8 @inc(i8 %x) { %y = add nsw i8 %x, 1 ret i8 %y }' > after.ll
python3 -B tools/verify/llvm_translation.py before.ll after.ll \
  --function inc --llvm-bin "$LLVM_BIN" --json > inc.json
~~~

该例预期退出 1。输入 `0x7f` 加一原本得到 `0x80`，擅自添加 `nsw` 后得到 poison。用 `--mode bounded` 可通过具体整数运算重放这个反例。对于真实优化，保留原文件，另用 `"$LLVM_BIN/opt" -S -verify-each -passes=instcombine before.ll -o after.ll` 生成候选文件。验证器本身不提前优化输入。

`--llvm-bin` 省略时依次查找 `AETHER_LLVM_PREFIX/bin` 和 PATH 中的 `opt` 所在目录。两个输入分别执行 LLVM 汇编验证和 `opt -verify-each -passes=verify`，再从规范化 IR 中选取函数。模块内的其他函数也必须通过 LLVM 验证。只接受拼写相同的未加引号的函数名。目标三元组和布局必须一致，二者同时缺失时仅验证目标无关的整数关系。

## 读取报告

JSON 的 `schema` 为 `aether.llvm.translation.1`。`inputs` 记录原始文件摘要、目标、假设与检查命令，`stages` 记录可用后端。反例在 `counterexample`，整数以固定位宽的十六进制位串表示。`added_assumptions` 是新增标志及属性的集合，不能仅凭该列表为空判定安全。检查器还会按指令和参数位置比较支持的语义。

| status | 含义 | 退出码 |
| --- | --- | --- |
| formally_verified | Z3 对报告限定的函数模型与输入域排除了反例 | 0 |
| bounded_verification | 完整枚举所列有限域，或 Alive2 给出有界验证结果 | 0 |
| differentially_tested | 指定样本未发现差异 | 0 |
| failed | LLVM 拒绝输入或发现细化反例，前者附验证器诊断 | 1 |
| unsupported | 工具或模型不支持该输入 | 2 |
| unverified | 未决、原函数没有可验证的有定义调用或验证器异常 | 2 |
| timeout | 验证预算耗尽 | 3 |

**要求形式证明的流水线必须检查 `verified == true` 和 `domain`。** 退出 0 也可能来自有界检查或抽样。未建模浮点误差，不会报告数值等价。

- `--mode auto` 默认优先使用 Z3。缺少求解器时，根据域大小选择完整有限枚举或抽样。`--mode smt` 显式要求 Z3。
- `--mode bounded` 最多枚举 65,536 种输入组合，超限报告不支持。`--mode differential --samples 1024 --seed 1` 覆盖边界和可重放的伪随机输入。两者在具体算术中复用 Core 参考机，并额外处理 LLVM 的 poison 规则。
- `--timeout 30` 限制整次校验的时间预算，单位为秒。预算包含工具启动时间。显式设为 0 可检查超时路径。
- 发现 `alive-tv` 或指定 `--alive-tv PATH` 时，先核对其声明的 LLVM 主次版本。匹配后经 `llvm-extract --func` 隔离函数，再运行 Alive2。缺失、版本不明、版本不匹配或无单函数结论均记录在 `stages.alive2`。独立 Z3 结论只覆盖本地模型，不代表 Alive2 已验证。Alive2 的成功结果保守归为有界验证。

## 模型边界

本地模型接受单基本块、无副作用、单返回值的整数函数。标量为 i1 至 i128，定长向量每个最多 16 个元素，参数合计最多 64 个元素。每个函数最多 256 条非返回指令，输入文件不超过 16 MiB。支持加、减、乘、按位逻辑、移位、整数比较、截断、符号或零扩展、`select`、`freeze`。加减乘默认按位宽回绕。模型按元素跟踪 `nsw`、`nuw`、右移 `exact`、`or disjoint` 和越界移位产生的 poison，`select` 只传播被选中的值及条件的 poison。

参数域包含具体位串，原参数没有 `noundef` 时还包含逐元素 poison。调用方传入的任意 `undef` 参数不在该域内。直接返回 `undef` 或 `freeze undef` 可以建模，任意未冻结 `undef` 参与运算会报告不支持。一次 `freeze` 的多次使用共享选择，不同指令独立选择。求解器检查是否有某个输入和目标选择，使所有源选择都无法解释该行为。返回 poison 与触发立即未定义行为分开处理。具体执行遇到需要不确定选择的状态会停止。无需选择的 SMT 反例会经参考机重放。

本地模型拒绝尚未建模的控制流、内存访问、指针算术、外部调用、LLVM 内建函数、原子操作、浮点和未知属性。报告会标出 `inbounds`、`noalias`、`nonnull`、`align`、内存属性、范围及别名元数据、生命周期和快速浮点标志等。对这些范围应保留原优化前后样本，另用适配的外部验证器或独立参考测试，不应把结构验证结果当作语义证明。

## 回归

~~~sh
python3 -B tests/engineering04/llvm_translation.py \
  --llvm-bin "$LLVM_BIN" --work-dir /path/to/new-dir --require-smt
~~~

工作目录必须为新目录。每例保留原始 IR、实际命令、JSON 报告与反例。省略 `--require-smt` 时，没有 Z3 的机器仍可运行有限域、差分、非法输入和能力边界用例，并明确报告跳过的 SMT 测试。
