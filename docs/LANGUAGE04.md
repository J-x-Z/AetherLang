# 0.4 开发版的模式匹配

## 使用方法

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

[所有权示例](../tests/regressions/language04/pattern_ownership.aeth)检查 `Option<own T>` 与 `Result<own T,E>` 中有效载荷的移交、忽略和提前返回。成功载荷可移动一次。忽略的载荷由原临时值清理。携带所有者的这类匹配要求无守卫，错误载荷必须不含所有者和引用。元组模式不能移动内嵌所有者或独占引用。直接匹配 `own T`、聚合部分移动和字符串按内容匹配没有统一支持。

## 复验

在仓库根目录运行。需要两套原生编译器和 Clang。

```sh
python3 tests/language_patterns.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-patterns --sanitize
```

[测试脚本](../tests/language_patterns.py)在 Python 中展开 `Empty` 和 `Pair((u8,bool))` 的 513 个输入。对 12 组不同的分支顺序和两种守卫值，逐个比较 12,312 个分支选择结果。另生成 48 组存在缺口或联合冗余的匹配，并检查整型越界、空区间、守卫移动、借用和覆盖预算负例。有限域比较只覆盖这些具体输入。

两套编译器分别检查、生成 C 与 LLVM IR，并按 O0、O2 构建和执行。负例验证诊断及失败时保留旧产物。`--sanitize` 另让 Clang 以 ASan 和 UBSan 选项编译生成文件，IR 的实际插桩取决于 Clang 和输入属性。工作目录中的 `results.json` 记录命令、编译器和源码摘要与执行结果。`oracle.txt` 保存生成矩阵的期望输出。

## 静态接口与动态分派

[静态接口](../tests/regressions/language04/interfaces/static.aeth)可以声明没有接收器的构造函数、返回 `Self` 的方法，以及在参数和元组中使用 `Self` 的签名。`Self` 绑定到每个具体实现的类型。同一模块中的同名类型别名不会覆盖它。即使没有调用者，接口中的重复方法、重复形参和不合法的接收器也会报错。

借用动态对象 `&dyn I` 或 `&mut dyn I` 要求接口方法以 `&Self` 或 `&mut Self` 开头，并且其他参数和返回值都不能依赖具体的 `Self`。例如 `fn clone(self:&Self)->Self` 可用于静态调用，将这个接口用作动态对象则报 `E2407`。示例和拒绝用例使用与模式匹配相同的双端执行矩阵。

```sh
python3 tests/language_interfaces.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-interfaces --sanitize
```
