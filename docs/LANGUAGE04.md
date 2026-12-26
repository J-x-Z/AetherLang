# 0.4 开发版 Core 与 Script 简明规范

0.4 沿用现有语言版本。没有新增保留字、项目 Edition 或锁文件字段。以下范例从同一个模块调用同一份实现。开发包内可直接运行，本文中 `tests/` 下未打包的回归链接指向同提交的源码树。

## 同一条线路，两种入口

把 `BIN` 设为含 `aether04` 的 POSIX 开发包目录。把 `AETHER_WORK` 设为已存在的可写工作盘目录。

~~~sh
OUT="$(mktemp -d "${AETHER_WORK:?}/aether-lang.XXXXXX")"
for ext in aeth ath; do
  "$BIN/aether04" build "$BIN/examples/language04/circuit.$ext" --backend llvm -O2 -o "$OUT/bell-$ext"
  "$OUT/bell-$ext" > "$OUT/$ext.jsonl"
done
cmp "$OUT/aeth.jsonl" "$OUT/ath.jsonl"
cat "$OUT/aeth.jsonl"
~~~

在 [Core](../examples/language04/circuit.aeth) 中，`let plan: BellPlan = bell(1.0471975511965976);` 明确写出返回类型。在 [Script](../examples/language04/circuit.ath) 中，只需导入实际使用的函数。

~~~python
from circuit_ops import bell, sample_bell, show_bell

def main():
    plan = bell(1.0471975511965976)
    first = sample_bell(plan, 11, 64)
    code = show_bell(first)
    if code != 0:
        return code
    return show_bell(sample_bell(plan, 42, 64))
~~~

`bell` 只构造描述。`sample_bell` 在 CPU 上申请两个量子位，制备 Bell 态，按 q0 控制 q1 的旋转，读取 P(01)，再施加伴随。q0 是最低位。角度 π/3 时，旋转后 P(01) 为 1/8，恢复后为 0，允许浮点舍入。`qd_pauli` 和 `qd_expect` 读取期望值，`qd_measure` 使用显式随机数并改变状态。每次采样先读 q0，若为 1 则翻转 q1，再读 q1。一轮消费两个随机数。两个种子各运行 64 次，保持 q0 的测量结果并检查 q1 校正为 0。状态租约归还后检查池计数，再关闭池。[共享实现](../examples/language04/circuit_ops.aeth)

## 选用哪种入口

| 用途 | 共同规则和写法 |
| --- | --- |
| 导入 | Script 可从公开函数签名保留返回类型的模块身份，包括嵌套泛型。无需把每个中间类型都引入本地作用域。按名字构造或写类型时仍须导入该名字。两个模块中的同名记录保持不同身份，私有类型不会因此公开。|
| 局部变量 | Core 写 `let base:i32=if ok{11}else{31};`。Rust 种子允许部分先声明、后赋值，自举要求初值。可用 `let add:_=\|x:i32\|x+base;` 表示具体闭包，`let mut task:_=outer(p,false);` 接收具体任务。`let x:_=1;` 和 `let x=1;` 都不合法。Script 局部直接赋值，函数参数写类型。|
| 错误 | Core 里用 `match` 处理错误或用 `?` 沿相容的返回类型传播。`(await leaf(g,fail))?` 先等待再传播。Script 可把整个 `Result` 交给已导入的 Core 函数，像 `show_bell(first)` 这样在边界转换成退出状态。|
| 资源 | `own T` 搭配 `@drop`，移动后原变量不能再读。裸句柄和视图不自动取得所有权。[Core 配置入口](../examples/language04/config.aeth)和 [Script 配置入口](../examples/language04/config.ath)都在 `config_totals` 返回后调用 `json_free(data.doc)`。指针、C 布局和资源接管集中在 Core。|
| 工程选项 | 换用 `--backend c` 不改变调用端源码。LLVM 版本、设备偏好、调优和回退由工具与执行策略选择。算法本身需要规定元素类型、容差、视图可写性、随机流和资源寿命。|

## 运算和副作用

两种写法的二元运算在同一优先级从左结合。按下列顺序从弱到强分组。赋值按语句处理。将位掩码和比较混写时建议明确加括号。

~~~text
Core     ||  &&  |  ^  &  (== !=)  (< <= > >=)  (<< >>)  (+ -)  (* / %)  as
Script   or  and  not  (== !=)  (< <= > >=)  |  ^  &  (<< >>)  (+ -)  (* / %)
~~~

Script 的 `not` 是前缀。`True == 2 < 3` 等于 `True == (2 < 3)`。`1 < x < 3` 无效，写成 `1 < x and x < 3`，若 `x` 是带副作用的调用，先保存到局部。两端都可对整数用 `~`，布尔取反在 Script 用 `not`。自举 Script 接受历史前缀 `+`，可移植代码直接写操作数。`and`、`or` 与 Core 的 `&&`、`||` 短路。换行续写 Script 语句需放在配对的括号或方括号内，缩进用空格。

同时支持 0.3.3 的 Script 工程，混用相等和排序比较时请给排序部分加括号。例如 `True == (2 < 3)` 在两个版本的自举器都能运行。省略括号时，旧自举器会先尝试比较 `True` 和 `2` 并报类型错误。布尔值不支持排序。

Core 的实参和数组元素按源码顺序求值。`a[i()] += rhs()` 先确定目标并取旧值，再求右侧，只调用一次 `i`。嵌套类型的 `>>` 或 `>>=` 可包含结束定界符。表达式中的右移和右移赋值保持原义。格式化器保留有歧义的角括号间距、注释和字符串。见[求值顺序](../tests/regressions/language04/evaluation.aeth)和 [Script 优先级](../tests/regressions/script04/precedence.ath)。

## 数值、训练和异步

- [张量](../examples/language04/math_ops.aeth)的 `tv_slice(tv_swap(x, 0, 1)?, 0, 0, 3, 2)?` 组合两层视图，写入会改变原数组。`tv_copy` 显式复制到独立 FP32 缓冲，此时 16777217 舍入到 16777216。广播视图禁止写入。`tv_matmul` 写向调用方分配的目标。反向传播的带子另持有值、临时量及梯度，`ad_free` 统一释放。`ad_backward` 重新计算，`ad_vjp(..., true)` 累加，`ad_stop_gradient` 截断指定路径。此例无设备迁移。
- [训练](../examples/language04/learning_ops.aeth)对普通层和混合层都用 13 个标量槽位。`nn_evaluate` 按样本写入梯度，两个样本求均值后只调用一次 `nn_step`。冻结模式更新 5 个头部参数。预测用 `nn_predict`。可复现输入、精度与随机数规则见[训练工作负载](LEARNING04.md)。
- [类型组合](../tests/regressions/language04/typed.aeth)把关联类型、常量维度、闭包快照、挂起和提前退出放在一起。持有资源的任务可以被取消。受检查的借用必须满足[跨挂起点限制](ASYNC04.md)。实际例子见[受保护模型的一次推理](PROTECTED_RELEASES.md)。

## 声明与布局

对外公开的记录和符号推荐写 `#[repr(C)]`、`#[no_mangle]`。裸标记不带括号。两种前端都保留 `@repr(C)`、`@no_mangle` 等价拼写，格式化器保留原拼写与注释。0.4 没有为这些拼写安排废弃期限。

裸机入口也应显式写 `#[naked] #[no_mangle] pub fn raw_entry()`。在带 `#![no_main]` 的根模块里，自举端保留了为公开裸函数自动导出的旧行为，种子仍可能改写未标记的符号名。链接脚本不要依赖隐式导出。

| 标记 | 目标及含义 |
| --- | --- |
| `repr(C)`、`repr(packed)` | 结构体或联合体。一个记录至多一项布局，重复相同布局也报错。 |
| `repr(transparent)` | 单字段结构体。与字段同大小、同对齐且偏移为零。调用仍按记录 ABI，不能据此将参数当作标量传入 C。 |
| `no_mangle` | 普通函数或静态定义。重复裸标记保持幂等。导出仍受泛型、类型和目标 ABI 检查。 |
| `@drop`、`@naked`、`@interrupt`、`@volatile`、`@simd` | 每种至多一次，只用于相应普通函数。兼容方括号写法。目标和函数体须通过后续检查。SIMD 提示不改变浮点语义。 |
| `@pure`、`@read`、`@write`、`@io`、`@alloc`、`@panic` | 写在 `extern "C"` 内的函数声明前。保留 `@reads`、`@writes`、`@allocs`、`@panics`。外部函数的实际效果由提供者负责。 |

早期 Rust 种子会忽略某些未知标记和错误参数，甚至为 `#[no_mangle(bad)]` 导出符号。现在两端都拒绝。要用源码中的名字导出，写 `#[no_mangle]`。多字段记录若要求 C 布局，明确写 `#[repr(C)]`。根模块的内部属性限 `#![no_std]` 和 `#![no_main]`，每种只写一次。参见[声明回归](../tests/engineering04/declarations.py)。

标记放错位置时，主诊断指向标记名。重复的布局指向第二个 `repr`，未知布局指向括号内的名字。一般声明错误为 `E1000`，非法的 `drop` 标记为 `E2405`。静态变量只支持 `no_mangle`，把函数标记如 `interrupt` 用在静态变量上会报 `E2202`。同时使用多种拼写不会改变布局或导出规则。

## 模式匹配

Rust 种子与自举编译器支持在枚举载荷和非空元组中组合整数、布尔值、区间、绑定及通配符。下例把一个字节与一个布尔值一起分类。完整的[嵌套示例](../tests/regressions/language04/pattern_values.aeth)还覆盖泛型、关联的多列条件、`Option<Result<…>>`、共享引用和整数极值。

```aether
fn classify(pair:(u8,bool))->i32{
 match pair{
  (0..64,_)=>1,
  (n,true) if n==200=>2,
  (64..=191,true)=>3,
  (192..=255,true)=>4,
  (64..=255,false)=>5,
 }
}
```

- `lo..hi` 含下界、不含上界。`lo..=hi` 两端都包含。两个端点都必须是被匹配整数类型可表示的整数字面量。`0..256` 对 `u8` 无效，可写成 `0..=255`。空区间和反向区间会报错。
- `(p)` 是分组，`(p,)` 匹配单元素元组。嵌套枚举先检查标签，再访问相应载荷。整个被匹配表达式只求值一次。
- 按源码顺序选择第一个结构匹配且守卫为真的分支。守卫可能失败，因此不计入静态覆盖。先前多个无守卫分支联合覆盖了后续分支时，后续分支即使带守卫也不可达。部分相交且仍有新输入的区间可以共存。
- 穷尽性检查保留各列之间的关联。例如 `(true,_)` 和 `(_,true)` 仍缺 `(false,false)`。整数覆盖按区间端点划分，不遍历整个 64 位值域。穷尽性、冗余和覆盖预算失败使用 `E2104`，消息区分三者。每个匹配有 1,000,000 个工作单位和 256 层覆盖递归预算。工作单位包括递归、矩阵行的列宽和构造器展开。达到限制时编译器不给出穷尽性结论。

## 浮点与资源

浮点值使用[显式守卫](../tests/regressions/language04/pattern_float_guards.aeth)。在严格浮点模式下，`x if x!=x` 捕获 NaN，`x if x==0.0` 同时捕获正零和负零。直接浮点字面量模式和浮点区间会报错。字符串或字符字面量也不能作为这一模式子集中的比较条件。

[守卫示例](../tests/regressions/language04/pattern_guards.aeth)展示了临时借用缩短和直接 `&mut T` 的重新借用。守卫返回假时，它执行过的写入和移动仍然生效。若守卫可能消费一个外部所有者，后续分支不能再依赖该值仍然存在。[这个最小反例](../tests/regressions/language04/reject/guard_owner.aeth)必须在编译时失败。绑定只在当前守卫和分支体内有效，不能把指向绑定自身的引用带出分支。

[所有权示例](../tests/regressions/language04/pattern_ownership.aeth)检查 `Option<own T>` 与 `Result<own T,E>` 中有效载荷的移交、忽略和提前返回。成功载荷可移动一次。忽略的载荷由原临时值清理。携带所有者的这类匹配要求无守卫，错误载荷必须不含所有者和引用。元组模式不能移动内嵌所有者或独占引用。直接匹配 `own T` 和字符串按内容匹配没有统一支持。局部资源组可以在匹配外部分移动，见下文。

## 复验

在仓库根目录运行。需要两套原生编译器和 Clang。

```sh
python3 tests/language_patterns.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-patterns --sanitize
```

[测试脚本](../tests/language_patterns.py)在 Python 中展开 `Empty` 和 `Pair((u8,bool))` 的 513 个输入。对 12 组不同的分支顺序和两种守卫值，逐个比较 12,312 个分支选择结果。另生成 48 组存在缺口或联合冗余的匹配，并检查整型越界、空区间、守卫移动、借用和覆盖预算负例。有限域比较只覆盖这些具体输入。

两套编译器分别检查、生成 C 与 LLVM IR，并按 O0、O2 构建和执行。负例验证诊断及失败时保留旧产物。`--sanitize` 另让 Clang 以 ASan 和 UBSan 选项编译生成文件，IR 的实际插桩取决于 Clang 和输入属性。工作目录中的 `results.json` 记录命令、编译器和源码摘要与执行结果。`oracle.txt` 保存生成矩阵的期望输出。

## 静态接口与动态分派

[静态接口](../tests/regressions/language04/interfaces/static.aeth)可以声明没有接收器的构造函数、返回 `Self` 的方法，以及在参数和元组中使用 `Self` 的签名。`Self` 绑定到每个具体实现的类型。同一模块中的同名类型别名不会覆盖它。即使没有调用者，接口中的重复方法、重复形参和不合法的接收器也会报错。

[默认方法](../tests/regressions/language04/interfaces/defaults.aeth)可以调用接口中的其他方法。某个实现提供同名方法时，编译器检查它的完整签名和效果上限。省略时，默认体按声明模块解析，使用对应实现的类型检查、借用和资源规则。两个接口为同一类型提供同名方法会产生实现冲突。默认体只有在具体实现继承时才进行完整的函数体检查。

借用动态对象 `&dyn I` 或 `&mut dyn I` 可以调用满足对象安全要求的默认方法。接口不能声明未指定的关联类型，方法须以 `&Self` 或 `&mut Self` 开头，并且其他参数和返回值都不能依赖具体的 `Self`。例如 `fn clone(self:&Self)->Self` 可用于静态调用，将这个接口用作动态对象则报 `E2407`。

## 泛型约束与关联类型

```aether
interface Source {
    type Item;
    fn read(self:&Self)->Self::Item;
    fn pair(self:&Self)->(Self::Item,Self::Item) {
        (self.read(),self.read())
    }
}
struct Token { n:i32 }
impl Source for Token {
    type Item=i32;
    fn read(self:&Self)->i32 { self.n }
}
fn first<T:Source>(x:&T)->T::Item { x.pair().0 }
fn main()->i32 {
    let t:Token=Token{n:42};
    if first(&t)!=42 { return 1; }
    return 0;
}
```

- 普通和异步自由函数使用 `T:Read+Tagged` 组合多个约束。每个约束都要求该类型有显式 `impl`，包括空接口和函数体没有调用方法的情况。组合实例见[常量形状与异步任务](../tests/regressions/language04/interfaces/bounds.aeth)。
- 接口和实现内部用 `Self::Item` 引用关联类型。可以在同一实现里引用稍后定义的关联类型，循环定义会被拒绝。函数中的 `T::Item` 要求恰好一个约束声明 `Item`。编译器先推导 `T`，再确定关联类型。相同的 `Item` 可以来自不同实现，所以只有关联类型的值无法反推出 `T`。
- [两种载荷](../tests/regressions/language04/interfaces/associated.aeth)验证了返回元组、泛型容器与显式类型标注。[形状示例](../tests/regressions/language04/interfaces/projected.aeth)组合了 `Batch<Self::Cell,2>`、`[T::Cell;R*C]`、闭包和挂起后的返回值。示例另传入形状为 `[u8;R]`、`[u8;C]` 的参数，分别确定两个维度。编译器检查乘积，不对乘积做因式分解来猜维度。
- [跨模块例子](../tests/regressions/language04/interfaces/modules/main.aeth)使用重导出和别名。另一个[包消费者](../tests/regressions/language04/interfaces/packages/consumer.aeth)通过 `--module NAME=FILE` 将五个名字绑定到三份独立源码。同一源码的别名共享名义类型，另一个文件里的同名接口和同布局记录不能替代它。[反例](../tests/regressions/language04/interfaces/packages/reject.aeth)即使提供同名方法也必须失败。这组测试直接验证编译器的包绑定，未调用 JXZ 求解器。
- 公共语法覆盖非泛型接口与具体记录的实现。泛型接口、超接口、关联类型默认值、`where` 子句、结构体或方法上的约束不在该子集内。重复声明和实现冲突报 `E2003`，未实现的约束、缺失或歧义的关联类型报 `E2104`，签名或投影类型不匹配报 `E2100`。默认方法展开后，返回类型错误仍为 `E2100`，超出声明的效果上限为 `E2200`，通过共享引用改写字段为 `E1000`。其他尚未分类的自举诊断可能仍用 `CORE`。

下列命令分别验证两套编译器的检查、C 和 LLVM 输出、原生执行、反例诊断和失败时的旧产物保留。

```sh
python3 tests/language_interfaces.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-interfaces --sanitize
```

## 内存、所有权与 C 接口

- `&T` 允许多个只读访问，`&mut T` 在有效借用期间排他。分析追踪声明身份、返回值来源、重借用和聚合内的共享引用。后续没有使用时，局部借用可以提前结束。调用参数、索引和组合表达式中较早的借用必须覆盖后续求值。条件路径取所有可能来源的并集。自举端对同一聚合的不同投影可能保守拒绝。
- `own T` 的移动转交清理责任。读取要求所有到达路径都仍持有该值，覆盖已有资源则要求所有到达路径都已消费旧值。循环分别合并下一次迭代与跳出时的状态。按字面量可选定的分支只贡献所选路径的状态。两个分支仍需通过类型检查。普通退出、提前返回、`?`、`break` 和 `continue` 在离开作用域时按创建逆序清理尚未转移的局部资源。临时所有者活到所在完整表达式结束。终止进程的 trap 没有栈展开或析构保证。
- 允许把直接绑定的所有者传给函数，以及在 `Option` 或 `Result` 成功分支转移其载荷。错误分支须可复制且没有借用。[局部资源组](../tests/regressions/language04/memory/fields.aeth)允许逐字段移动。普通按值结构体、数组和任意嵌套枚举不支持部分移动。不得用原始指针保存 `own` 的移动状态。
- `*T` 继续提供手工管理、偏移与原生 ABI。调用方保证对象存活、类型布局、可访问范围、对齐与并发访问正确。把裸地址包进记录、数组、枚举或条件分支不能产生受检查的来源。读取裸指针指向的普通数据后可以借用副本。直接的 `&mut place as *T` 只计算裸地址，不建立持久借用。所有权与原始地址之间已有的显式 `unsafe` 要求仍然有效。
- `@repr(packed)` 中的多字节字段可以按值读取和写回。直接借用或通过嵌套字段、数组得到未对齐的引用报 `E2302`。先拷贝至有对齐保证的局部变量。字节字段仍可借用。指向非对齐位置的裸地址只能用于支持这种对齐的操作。
- `extern "C"` 和 `#[no_mangle]` 应使用明确的布局和原始指针。按值传递的记录内也不能携带受检查引用。所有者越界报 `E2405`，引用越界报 `E2407`。变参保留直接地址表达式 `&place` 的调用期指针转换，禁止把含检查引用的聚合经该简写传出。迁移旧代码时将保存的引用显式转换成 `*T`，并约定外部代码何时结束访问。FFI 函数的实际读写、留存和回调由调用者核实。

[控制流与析构](../tests/regressions/language04/memory/control.aeth)和[对齐与手工地址](../tests/regressions/language04/memory/boundaries.aeth)可直接运行。错误变体包括只在一条路径消费后覆盖、跨 ABI 保存引用和未对齐投影。两端分别测试 check、C、LLVM、O0、O2、编译失败保留旧输出和可选 ASan/UBSan。

```sh
python3 -B tests/language_memory.py --seed "$SEED" --compiler "$AETHC_NATIVE" --work-dir "$OUT/memory" --sanitize
```

## 线程和可见性

同一存储位置的跨线程访问中，至少有一次写入，且这些访问没有全部使用相容的原子操作，也没有由同步建立先后关系，就构成数据竞争，程序行为无保证。普通引用的检查范围不包含裸指针、外部进程和设备内存。线程间转交时发布方结束所有权访问，接收方在同步之后接管，回收前等所有工作线程退出或归还任务。当前语言没有对任意 FFI 调用或用户类型做自动跨线程可发送性证明。

`stdlib/atomic.aeth` 的显式顺序与常量约定为 relaxed 0、acquire 1、release 2、acq_rel 3、seq_cst 4。relaxed 只保证该原子对象的不可分割访问和修改顺序。读到对应 release 写入的 acquire 读取建立先后关系。读改写可以同时具有两种语义。seq_cst 在这些保证上增加顺序一致操作的全序。比较交换失败只有读语义，失败顺序不得含 release 或强于成功顺序。普通 volatile 访问不提供跨线程同步。取消是协作式状态转换，已开始的设备操作必须排空才能归还相关存储。

## 条件表达式的数值类型

二元运算和整数范围会先向类型明确的一侧询问位宽。纯数字面量构成的算式、值块尾式、`if` 和 `match` 都能从另一侧取得上下文。混合分支中已有的变量仍须符合该类型，编译器不会把 `u32` 变量隐式缩窄成 `u8`。所有分支都会检查，包括字面条件没有选中的分支。例如 `x == (if ready { 255 } else { 4 })` 中的 `x` 为 `u8` 时，交换左右两侧仍合法。把 `4` 改成 `256` 会报错。推导顺序不影响从左到右的运行时求值。可运行样例见 [numeric_context.aeth](../tests/regressions/verify04/numeric_context.aeth)。

## 局部资源组与部分移动

```aether
struct Pair {left:own Ticket, right:own Ticket, sequence:i32}
let mut r:own Pair=Pair{left:make(1), right:make(2), sequence:0};
let view:&own Ticket=&r.right;
take(r.left);
r.left=make(3);
r.sequence=view.id;
```

`own Pair` 在此是一组独立受检查的局部变量。显式类型可以用别名，也可以实例化泛型。初始化必须直接给出匹配的非紧凑结构体字面量，每个字段恰好一次。成员限直接资源和数值、布尔标量。右侧表达式依次在声明前的词法环境里求值，每项是单独的完整表达式。途中 `?` 退出也会清理已成功取得的资源。退出时按**初始化列表的逆序**清理各槽内仍存活的值，补回某槽不改变其位置。

各字段单独记录借用和所有权。读取已转移的字段报 `E2301`，移动仍被借用的字段报 `E2302`。禁止覆盖仍存活的资源。修改或可变借用单个资源的内部载荷需要 `unsafe`。用户须维持底层句柄的唯一性和有效性。

整组无可观测布局，不能取整组地址、整体移动、定义整组析构、作为参数或结果、捕获到闭包或保存在异步帧中。函数边界逐项传递直接所有者。在两种编译器、两种后端及两档优化下运行 `tests/language_memory.py`，覆盖跨分支、循环、提前退出、补回、遮蔽与别名。
