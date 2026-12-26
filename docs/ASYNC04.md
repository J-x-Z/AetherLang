# 0.4 开发版的协作式任务

本页说明 Rust 种子和 Aether 自举编译器在原生目标上共同支持的语言行为。任务由调用方驱动。线程池、计时器和 I/O 调度由上层提供。

## 从一个程序开始

从仓库根目录运行。下面的程序在四层递归中检查每次挂起时的存活资源数，并在不同深度取消任务。成功时返回 0。

```sh
aethc-native build tests/regressions/async04/recursive_box.aeth --sysroot . --backend llvm -O2 -o /tmp/aether-task
/tmp/aether-task
```

[完整示例](../tests/regressions/async04/recursive_box.aeth)使用显式间接表示。下面是它的递归函数。

```aether
async fn visit(n:i32)->i32{
 let g:own Guard=guard(n);
 await yield_now();
 if n==1{return g.id;}
 let sum:i32=await box_task(visit(n-1));
 return sum+g.id;
}
```

调用构造函数会立即求值实参并把传入的所有者移进任务。函数体从首次 `poll()` 开始运行。`await yield_now()` 返回一次 `Pending`。子任务若立即完成，父任务可以在同一次轮询中继续。完成时返回一次 `Ready(value)`，之后返回 `Finished`。`is_finished()` 可观察终态。Script 用 `block_on(...)` 在同步入口驱动任务，见 [Script 调用示例](../tests/regressions/async04/script_await.ath)。

## 表达式、泛型与错误

- [条件与参数](../tests/regressions/async04/expressions.aeth)按从左至右的顺序执行。每次回到 `while` 的条件都会重新求值。`&&` 和 `||` 跳过的操作数不会构造或轮询子任务。挂起前已求值的实参及可变全局量的读取结果保存在帧内，恢复时不会再次执行。局部赋值可使用右侧的等待结果。
- [分支结果](../tests/regressions/async04/value_join.aeth)允许 `let x:T=if cond{await left()}else{await right()};`、有返回值的块和 `return if`。只执行选中的分支。汇合时才把结果交给后续代码，之前取消不会析构未初始化的结果。末尾可用 `return`、`break` 或 `continue` 退出，其余路径须给出相同类型的值。保留跨挂起槽的显式类型与活跃局部名互异要求。
- [分支内等待](../tests/regressions/async04/selection.aeth)可写 `let y:i32=match await read(){Ok(v)=>await scale(v),Err(code)=>code};`，也可用于 `return match` 和只有副作用的语句。匹配对象只求值一次，按源码顺序计算守卫。匹配成功后只把选中分支的按值绑定带到下一个状态。枚举、嵌套元组、整数范围、守卫、循环跳转及取消沿用原来的语义。守卫必须同步，按值绑定要求主体类型可在拆帧前确定。必要时先绑定到带类型的局部变量。分支不能捕获所有者或检查引用作为模式载荷，不能遮蔽仍存活的名字。作为语句使用时，在每个分支中用分号丢弃无用结果。
- [调用中的分支](../tests/regressions/async04/branch_args.aeth)允许把含等待的 `if`、`match` 及值块直接传给具名函数和异步构造器。例如 `return add(offset,match n{0=>0,v=>await later(v)});`。需要有已知的按值形参类型。临时槽保存之前实参的求值结果，未选中的分支不执行，结束分支后在计算后续实参之前释放该分支的资源。进入子任务、挂起前提前返回与调用方取消都遵守同一清理顺序。
- [泛型任务](../tests/regressions/async04/generics.aeth)按实参和可用的结果类型实例化。类型与常量参数均可参与推导，包括定长数组的元素类型和长度。[同步泛型调用方和捕获环境](../tests/regressions/async04/generic_composition.aeth)可以组合。若上下文不足，请先把值绑定到显式类型的局部变量。
- [异步错误传播](../tests/regressions/async04/propagate.aeth)支持 `await child()?`、`(await child())?` 和同步调用的 `?`。传播应用于一次求值得到的完成值。识别规则与同步表达式相同，要求二选一的 `Ok(value)` / `Err(error)` 或 `Some(value)` / `None`。失败分支提前完成父任务并清理活动所有者。成功类型可变，错误类型必须匹配。[不同宽度的成功和错误载荷](../tests/regressions/async04/try_width.aeth)覆盖了这一点。
- [异步闭包](../tests/regressions/async04/closures.aeth)写成 `let f:_=async |x:i32|->i32{...};`。参数和返回值都要显式标注。捕获是定义处的只读值快照，每次直接调用 `f(1)` 都创建独立任务。不能写入捕获、捕获所有者或检查引用，也不能把闭包本身转存到其他变量。

## 生命周期与边界

`cancel()` 消耗任务。直接丢弃任务也会清理已经初始化的槽。未开始的任务释放传入的所有者。已挂起的任务先销毁活动子任务，再逆序清理父帧中仍然存活的所有者。正常完成和错误返回同样只释放一次。[所有权转移](../tests/regressions/async04/owner_transfer.aeth)覆盖外层顺序语句中把具名所有者移给直接子调用的情况。跨分支的部分移动、跨挂起点的普通闭包、含所有者的任务结果仍受限制。

[短借用](../tests/regressions/async04/borrow_short.aeth)可在同一段同步代码内结束。循环体每轮重新声明的引用在该轮内按最后一次使用结束。外层的活跃借用在回边上仍有效。[恢复时重新借用](../tests/regressions/async04/reborrow.aeth)支持不可变局部变量或按值参数 `x` 上的直接声明 `let r:&T=&x;`。挂起结束这一次借用。编译器只保存 `x`，每次恢复先还原 `x`，再在同一词法作用域重新建立 `r`。移动任务不会保留旧栈指针，取消也没有额外的引用需要释放。地址数值在不同轮询中可能改变。

`x` 必须是可复制、不可变、由本任务持有的值。可变借用、可重绑定的引用、借用所有者、对子字段的借用、引用参数、先创建引用再等待后续实参等仍不能跨挂起点。可以传入拥有数据的值，恢复后再借用。任务体内把检查引用显式转成裸地址需要 `unsafe`。一次轮询内产生的局部地址不能保留到下次轮询或返回给调用者。外部缓冲区指针可以按值传入，调用方必须保证存活期、别名和并发约束，直到调用完成或取消。

普通子帧内联存放，直接依赖路径最多含 32 个帧且不能成环。每条递归环至少要有一条 `await box_task(child(...))` 边。该语法接受一个新构造的子任务，使用原生宿主的 `malloc` 和 `free`。在调用链中至多允许 32 层间接边。超深或分配失败会触发 trap，进程异常终止不保证析构。不要将此路径用于需要可恢复分配失败的请求。无标准库目标不支持此分配路径。

每个函数最多 64 个静态挂起点和 1024 个控制流块。异步入口 `main`、导出属性、异步函数上的契约或效果声明、携带循环不变式的挂起循环，以及在 `unsafe` 内挂起均被拒绝。复杂左值、间接调用、没有实参类型信息的多层分支组合尚无统一支持。可以拆成多个有明确类型的顺序步骤。既有直接等待、手写匹配和显式取消代码无需迁移。

## 报错定位

生成的构造器和每个状态保留各自的内部标识。诊断优先引用原始表达式，错误发生在生成的槽转移时，映射到产生该状态的等待、条件或选择表达式。缺少更精确的位置时指向源函数。两套编译器可分别标出被调函数名和整个调用。编辑器仍使用 UTF-16 列，JSON 另含 UTF-8 字节范围。测试会读取被导入模块，验证带中文和补充平面字符的行，并比较 `check` 和两个后端的错误位置。

## 复验

轻量检查需要两套编译器和原生 Clang。完整检查将 `--quick` 换为 `--sanitize`。工作目录会保存生成的源码、独立参考轨迹和逐条命令的 `results.json`。

```sh
python3 tests/async_combinations.py --seed /path/to/aethc --compiler /path/to/aethc-native --work-dir /tmp/aether-async --quick
```

[测试程序](../tests/async_combinations.py)枚举两个短路运算符、四组布尔输入、四个错误注入设置和五个取消时机。独立 Python 参考计算每条路径的挂起次数、结果、执行轨迹和释放顺序。完整模式分别用两套编译器检查、生成 C 和 LLVM IR、以 O0 和 O2 构建执行，并验证负例诊断及失败时保留旧产物。另用 Clang 以 ASan 和 UBSan 选项编译生成文件。IR 上的实际插桩取决于 Clang 和输入属性。宿主分配计数器独立检查递归任务的分配与释放，并注入分配失败。运行时深度越界和分配失败必须触发 trap，不能仅以非零应用返回码通过。
