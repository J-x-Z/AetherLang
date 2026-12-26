# 0.4 开发版的模式匹配、接口与泛型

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
- 公共语法覆盖非泛型接口与具体记录的实现。泛型接口、超接口、关联类型默认值、`where` 子句、结构体或方法上的约束不在该子集内。重复声明和实现冲突报 `E2003`，未实现的约束、缺失或歧义的关联类型报 `E2104`，签名或投影类型不匹配报 `E2100`。已有的方法体错误在自举端可能仍沿用 `CORE`。

下列命令分别验证两套编译器的检查、C 和 LLVM 输出、原生执行、反例诊断和失败时的旧产物保留。

```sh
python3 tests/language_interfaces.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-interfaces --sanitize
```
