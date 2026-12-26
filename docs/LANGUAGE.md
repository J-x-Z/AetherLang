# AetherLang 语言规范

> 本文概括 0.4 开发版的 Core 共同子集。配套的 [Core 与 Script 简明规范](LANGUAGE04.md)、[Script 规则](AETHER_SCRIPT_SPEC.md)、[使用指南](GUIDE.md)和[工程验收](ENGINEERING04.md)分别说明可运行的语法、前端边界与工具要求。

## 目录

1. [词法规范](#1-词法规范)
2. [语法规范](#2-语法规范-ai-native)
3. [类型系统](#3-类型系统)
4. [AI-Native 特性](#4-ai-native-特性)

---

## 1. 词法规范

### 1.1 关键字

#### 核心关键字
| 关键字 | 用途 |
|--------|------|
| `fn` | 函数定义 |
| `let` | 变量绑定 |
| `mut` | 可变性 |
| `if` / `else` | 条件分支 |
| `loop` / `while` / `for` / `in` | 循环 |
| `return` | 返回 |
| `match` | 模式匹配 |
| `struct` / `enum` | 类型定义 |
| `impl` | 方法实现 |
| `interface` | 接口定义 |
| `const` | 常量 |
| `unsafe` | 不安全块 |
| `break` / `continue` | 控制流 |
| `true` / `false` | 布尔字面量 |
| `asm` | 内联汇编 |

#### 语言及保留关键字
| 关键字 | 用途 |
|--------|------|
| `pub` | 公开可见性 |
| `type` / `trait` / `where` | 类型系统 |
| `own` / `ref` / `shared` | 所有权与参数修饰、设备共享存储 |
| `pure` / `effect` | 效果声明 |
| `requires` / `ensures` / `invariant` | 契约声明 |

0.3.0 自举编译器与 Rust 种子的标识符规则对齐。若旧版自举项目将 `ref own in volatile interface asm trait where shared pure effect requires ensures invariant` 中的词用作变量、参数或模块别名，请换名。例如 `use common as via_b;`。设备代码中的 `shared(...)` 调用仍可用于申请共享存储。

旧式参数 `x:mut i32` 和 `x:ref i32` 仍按值传递。前者允许修改局部副本，后者只读，禁止 `ref own` 组合。需要受检查的借用时使用 `x:&i32` 或 `x:&mut i32`。可用 [Core 引用回归](../tests/core_references.py) 对照两套编译器。

### 1.2 运算符

```
算术: + - * / %
比较: == != < <= > >=
逻辑: && || !
位运算: & | ^ ~ << >>
赋值: = += -= *= /=
其他: -> => .. :: @ ?
```

### 1.3 分隔符

```
( ) { } [ ] < >
, . : ; @
```

### 1.4 字符串与字符转义（2026-11-15实现）

`.aeth`和`.ath`的双引号字符串使用同一转义规则，存储UTF-8字节。`.aeth`的单引号字符表示一个Unicode scalar，类型`char`为32位；`'a`/`'static`等无结束引号的名字仍是生命周期记号。自举Core支持下表字符串子集，不新增字符字面量语法。

| 写法 | 值 |
| --- | --- |
| `\n`、`\r`、`\t` | LF、CR、TAB |
| `\\`、`\"`、`\'` | 反斜杠、双引号、单引号 |
| `\0` | 单个NUL；不继续吞入后面的数字 |
| `\xHH` | 恰好两位十六进制，值为ASCII `00..7F` |
| `\u{H...}` | 1至6位十六进制Unicode scalar；不允许下划线，最大`10FFFF`，拒绝`D800..DFFF`代理值 |

未知转义、缺失数字/括号、不完整输入和范围错误均产生编译诊断，不再丢弃反斜杠。十六进制数字可大小写混用。例如`"\x1b"`包含一个ESC字节；`"\x41F"`包含`41 46`两个字节；`"\07"`包含`00 37`；`"\u{4e2d}"`包含UTF-8的`E4 B8 AD`，而`'\u{4e2d}'`的标量值为20013。

`\u{...}`的值先解码为scalar，再编码为UTF-8；`\x80..\xFF`不是任意字节后门，应使用数值`u8`数组/缓冲区表达二进制数据。原始Unicode源字符与其对应Unicode转义具有相同值。字符串可以包含NUL，但调用C字符串接口时仍受该接口的终止规则约束；写二进制数据应显式传长度。

字符可用`as`显式转为整数：值为Unicode码点，窄化遵循整数转换的截断规则；常量与运行时一致。整数不能通过未经校验的`as char`构造字符，也不会隐式当作char使用。

真实验证入口为`tests/literal_escapes.py`：比较C/LLVM的O0/O2/O3实际输出字节、字符值和Script输出，并检查非法转义的源文件位置；`--core`可比较自举Core字符串子集。

---

### 1.5 数值与脚本互操作（0.3.0）

Core 和 Script 共用十进制、十六进制和科学计数法规则。分隔符 `_` 只能在同组数字之间，例如 `0xAB_CD`、`1_2.5e-0_1`。小数点后需有数字，旧脚本的 `1.` 请写成 `1.0`。范围 `1..4` 和元组投影 `t.0.1` 各自分词。语法错误、非法后缀和非有限浮点字面量会产生诊断。

Script 的 `int(x)` 和 `float(x)` 接受一个整数或浮点数，分别使用 Core 的 `as i64` 和 `as f64`，参数只求值一次。整数截取低位，有限浮点数转整数向零截断并在越界时饱和。布尔值、字符串和记录不能隐式作为数值。用户定义或导入的同名函数优先。标量 `print` 保留整数的有符号性，布尔输出 0 或 1，浮点用 `%g` 便于阅读。保存精确结果时使用 JSON 数值写出接口。

脚本可从 Core 显式导入泛型函数、记录及枚举。按实参推导类型，对冲突或未确定的类型参数报错。声明中只用于内部存储的字段类型无需一并导入。示例见 [JSON 读取](../tests/regressions/script/json_input.ath)、[泛型导入](../tests/regressions/script/import_types.ath) 和 [数值转换](../tests/regressions/script/scalars.ath)。

## 2. 语法规范 (AI-Native)

### 2.1 程序结构

下列产生式只列常用形式。泛型、关联类型、异步、声明属性、导入和模式匹配的完整示例见 [0.4 补充](LANGUAGE04.md)。`.ath` 使用缩进和 `def`，有单独的语法规则。

```bnf
<program> ::= <item>*

<item> ::= <function>
         | <struct>
         | <enum>
         | <impl>
         | <interface>
         | <const>
         | <use> | <module> | <extern> | <type_alias> | <static> | <union>
```

### 2.2 函数定义

```bnf
<function> ::= <visibility>? "async"? "fn" <ident> <generics>? "(" <params>? ")"
               ("->" <type>)?
               <contracts>?     # [requires ..., ensures ...]
               <effect>?        # pure | effect[...]
               <block>

<visibility> ::= "pub"
<contracts> ::= "[" <contract> ("," <contract>)* "]"
<contract> ::= ("requires" | "ensures") <expr>
<effect> ::= "pure" | "effect" "[" <effect_name> ("," <effect_name>)* "]"
<effect_name> ::= "io" | "alloc" | "read" | "write" | "panic"
```

以下函数分别演示前置条件、效果约束和公开入口。`invariant` 写在 `while` 循环上。
```aether
// 带契约的纯函数
fn divide(a: i32, b: i32) -> i32 [requires b != 0] pure {
    a / b
}

// 带副作用标注
fn log(msg: *u8) effect[io] {
    println(msg)
}

// 公开函数
pub fn main() {}
```

### 2.3 类型定义

```bnf
<struct> ::= <visibility>? "struct" <ident> "{" <field>* "}"
<field> ::= <ident> ":" <type> ","?

<enum> ::= "enum" <ident> "{" <variant>* "}"
<variant> ::= <ident> ("(" <type> ("," <type>)* ")")?
```

### 2.4 类型语法

```bnf
<type> ::= <ident>                    # 命名类型，如 i32
         | "own" <type>               # 资源的移动语义
         | "*" <type>                 # 指针
         | "&" "mut"? <type>          # 引用
         | "[" <type> ";" <expr> "]"  # 数组
         | "(" <type> ")"             # 分组
         | "(" <type> "," (<type> ("," <type>)* ","?)? ")"  # 元组
         | "()"                       # Unit
```

表达变长数据时，传入带边界的视图记录或显式的指针与长度。裸 `[T]` 和表面类型 `!` 不在两端共同支持的语法内。Core 中的 C 字符串参数使用 `*u8`。Script 的 `str` 在导入边界对应同一个指针表示。

### 2.5 语句

```bnf
<stmt> ::= "let" "mut"? <ident> ":" (<type> | "_") "=" <expr>
         | <expr>
         | "return" <expr>?
         | "break"
         | "continue"
```

普通 Core 局部要写类型。两套编译器共同支持的写法在声明时初始化。Rust 种子还可检查部分延迟初始化，自举编译器要求直接给出初值。`_` 只可用于能确定具体类型的闭包或异步任务等局部值。普通数字仍须写类型。Script 局部可从赋值和导入签名推导。

```aether
fn offset(ok:bool)->i32{
    let base:i32=if ok{11}else{31};
    let add:_=|x:i32|x+base;
    add(1)
}
```

普通算术、位运算和对应的复合赋值在两种表示中使用同一类型规则。`place op= rhs` 先定位目标并读取旧值，再求右值，计算后写回一次，结果为 Unit。指针加减整数以所指类型的大小为步长。缩进语法中整数位运算亦可使用 `& | ^ << >>`。回归覆盖有副作用的索引、同名局部、窄有符号偏移和 C/LLVM O0/O2/O3。

### 2.6 表达式

```bnf
<expr> ::= <literal>
         | <ident>
         | <expr> <binop> <expr>
         | <unop> <expr>
         | <expr> "(" <args>? ")"      # 调用
         | <expr> "." <ident>          # 字段访问
         | <expr> "[" <expr> "]"       # 索引
         | "if" <expr> <block> ("else" <block>)?
         | "match" <expr> "{" <arm>* "}"
         | "loop" <block>
         | "while" <expr> <block>
         | "for" <ident> "in" <expr> <block>
         | "{" <stmt>* "}"             # 块
```

---

## 3. 类型系统

### 3.1 值、借用和资源

数组、元组和具名结构按值传递。字段中的裸指针保留地址，复制含裸指针的记录可能产生资源别名。引用的初始化、投影及逃逸受到检查。

`own Record` 为显式选择的资源建立移动语义。由手工管理值接管所有权，以及把 owner 交回手工 API，需要 `unsafe`。确切的可组合范围、析构策略与迁移例见[迁移说明](MIGRATION.md)。`shared` 尚无引用计数实现。

### 3.2 基本类型

| 类型 | 大小 | 描述 |
|------|------|------|
| `i8` / `i16` / `i32` / `i64` | 1-8 | 有符号整数 |
| `u8` / `u16` / `u32` / `u64` | 1-8 | 无符号整数 |
| `isize` / `usize` | 4 或 8 | 随目标指针宽度变化 |
| `f32` / `f64` | 4 / 8 | 无类型上下文的浮点字面量默认为 `f64`。赋值、参数、返回值或另一运算数可指定 `f32`，每步运算均按该精度舍入。 |
| `bool` | 1 | 布尔值 |
| `()` | 0 | Unit 类型 |

名为 `char` 的类型注解在 Rust 种子通过检查，自举编译器不识别。需要跨前端传递 Unicode 标量值时，可用经过范围检查的 `u32`。按字节传入 UTF-8 时另传字节数。

---

## 4. AI-Native 特性

### 4.1 效果与契约

```aether
fn increment(n:i32)->i32 [requires n>0, ensures result==n+1] pure { n+1 }
```

`pure` 要求没有可观察副作用，`effect[...]` 约束推断效果的上界。未标注的普通函数按函数体与实际调用推断效果。契约谓词必须纯且返回 bool。入口检查前置条件，每个正常出口检查后置条件，返回表达式只求值一次。失败触发 trap。函数上的 `invariant` 会在检查阶段被拒绝。

### 4.2 错误值、容器与分配

从 `option` 导入 `Option`，从 `result` 导入 `Result`。使用模式匹配或 `option_or`、`result_or`。同步函数中的 `?` 只求值一次。对 `Option`，`Some(x)` 取出 x，`None` 立即返回目标类型的 `None`。对 `Result`，`Ok(x)` 取出 x，`Err(e)` 返回错误类型相同的 `Err(e)`。两种形式不能混用。泛型向量使用 `Vec<T>`，通过 `vec_new`、`vec_push`、`vec_free` 管理。独立的 arena/stack API 见[分配器源码](../stdlib/alloc.aeth)。

```aeth
use option::Option;

fn next(value: Option<i32>) -> Option<i64> {
    Option::Some((value? as i64) + 1)
}
```

### 4.3 帧存储和事件路由

- `owned_arena_new(bytes)?` 创建固定容量的 `own FrameArena`，退出作用域自动释放。用 `let items: Result<*Event, i32> = owned_arena_array(&mut arena, n);` 取得对齐的未初始化空间。只存放无需析构的普通数据，写入后才能读取。`owned_arena_reset` 使所有旧指针失效，编译器无法检查裸指针跨帧使用。不要单独释放其中的地址。
- `slot_pool_new(namespace, capacity)?` 创建 `own SlotPool`。由调用方为仍可能收到旧事件的池选择不重复的非零命名空间。保存 `slot_acquire` 返回的 `SlotKey`，派发时用 `slot_index(&pool, key)?` 重新查验。释放后旧键永久失效，代号用尽的槽停止复用。池只管理身份，数据及线程同步由宿主管理。
- [面板回放](../examples/upgrade/panel_events.aeth) 通过 [spatial](../stdlib/spatial.aeth) 把射线变换到面板局部空间，再用 viewport 换算为像素。点受平移影响，方向不受影响。`Rigid3` 使用右手系、弧度和 f64，只表示旋转和平移。缩放、剪切需要其他变换。

### 4.4 JSON 文件、管道与所有权（0.3.0）

[json](../stdlib/json.aeth) 接受一个完整的 [RFC 8259](https://www.rfc-editor.org/info/rfc8259/) UTF-8 文档。要求解码后的键唯一，拒绝无配对的代理码、非法 UTF-8、尾随内容、NaN 和无穷大。单文档上限为 8 MiB、131,072 个值、64 层容器，每个对象最多 4096 个键。数组按输入顺序保存。缺少字段是 `JSON_MISSING`，文档中的空值是 `JSON_NULL`。

- 内存输入可用 `json_decode_bytes(data,n)`，仅当输入保证由零结尾时用 `json_decode(text)`。若需直接传播错误，用 `json_parse_at(data,n,&mut offset as *u64)` 返回的 `Result`。
- [json_io](../stdlib/json_io.aeth) 的 `json_read_fd(fd)` 从当前位置读至 EOF，借用描述符。`json_read_file(path)` 自行打开并关闭。检查 `JsonInput.code`，非零表示失败。`JSON_IO` 的具体错误见 `io_code`，语法错误可读从零开始的字节偏移 `offset`。
- 成功后文档拥有节点和字符串。用 `json_get`、`json_at`、`json_text` 或 `json_field` 借用文档内容，带内嵌零字节的键和值使用长度明确的 `Bytes`。对大数组顺着 `first` 和 `next` 遍历。最后对文档调用一次 `json_free`，随后所有借用失效。
- 数字保留原始十进制文本。`json_i64`、`json_u64` 对整数直接检查范围。`json_f64` 拒绝非有限结果和非零值下溢为零。`json_compact` 返回独立的字节向量，调用方用 `vec_free` 释放。
- `json_emit_fd(fd,node)` 和 `json_emit_f64_fd(fd,x)` 借用描述符，先编码完整的值，再写出一行。检查返回的 `JsonOutput.code` 和 `io_code`。浮点数可按二进制双精度往返。若发生底层 I/O 错误，已写出的字节无法收回。

[采样脚本](../examples/vqpu/shot_parity.ath) 从标准输入读一份报告，校验计数总和和位掩码，输出奇偶期望。每次读取都等待 EOF，持续连接需由上层先划分消息边界。

## C ABI 声明与定义（2026-11-15实现）

主编译器允许多个模块声明同一 `extern "C"` 函数，并由整个程序中唯一一个
`#[no_mangle]` 非泛型函数提供实现。两者共享链接符号；普通函数仍使用模块私有的链接名。
这可以用于模块之间的回调接口，不需要为了导入实现而制造循环模块依赖。

```aether
extern "C" { fn native_callback(input: i32) -> i32; }
#[no_mangle]
pub fn native_callback(value: i32) -> i32 { value + 1 }
fn main() -> i32 { native_callback(1) - 2 }
```

声明与定义的参数个数、解析后的类型、返回类型和变参属性必须完全一致；参数名不参与比较。
类型别名与其目标等价，名义结构体即使布局相同仍是不同类型。省略返回类型和 `-> ()`
均表示 C 的 `void`。当前只支持 C ABI，Aether 函数体不能定义变参函数。
不相容声明、函数/静态变量重名、重复函数体及泛型 `#[no_mangle]` 导出会被拒绝。
已知函数体的调用效果由真实实现推断，extern 注解不能遮盖实现的效果。

此能力属于 Rust 实现的主编译器；最小自举 Core 的支持子集见 [BOOTSTRAP.md](BOOTSTRAP.md)，
不因主编译器支持而自动扩大。C ABI 目标覆盖与已知限制仍以主线 T07 为准。

普通私有函数、私有静态存储具有对象本地链接。要由其他对象访问稳定名称的存储，写 `#[no_mangle] static mut NAME:T=...;` 并使用相容的 C 声明。原有 `pub static` 保留模块修饰名。多个模块可用 `usize` 与目标同宽无符号类型声明同一个 C 符号。语义检查保留每处实际导入的类型，普通 Aether 函数仍区分两种类型。

## 实现参考

| 模块 | 文件 |
|------|------|
| Rust 种子 | `src/frontend/{lexer,token,parser,ast,semantic}.rs`、`src/types/type_system.rs` |
| 自举 Core | `src_aether/core/{lexer,parser,semantic,borrow}.aeth` |
| Script | `src/script/`、`src_aether/core/script_*.aeth` |
| 对照检查 | `tests/engineering04/{declarations,control_flow,script_parity,type_language}.py` |

---

## 5. 相关设计文档

- [AI-IR 设计](design/ai_ir_design.md)
- [AI-IR API](design/ai_ir_api.md)
- [架构概览](design/architecture_overview.md)
- [上下文参数模式](context-pattern.md) (P5.5)
- [双层架构](design/DUAL_LAYER_ARCHITECTURE.md)

---

## 6. 模块和资源边界

### 本地包入口、泛型检查与元组

`--module name=/absolute/path/lib.aeth` 把名称绑定到一个具体源文件。CLI 与 LSP 使用同一解析器；入口内部的相对导入从真实文件所在目录查找。本地模块与显式包入口重名且指向不同源时，编译器报告歧义。

泛型函数按使用到的具体类型实例化，函数体类型错误在实例化时报告。未调用模板的函数体仍须通过语法解析。相同类型参数的递归可以复用原实例；无限增长的类型和递归别名触发有源位置的诊断。

`(x,)` 是单元素元组，`(x)` 是括号表达式。元素从左到右各求值一次，`p.0` 与 `p.1.0` 访问对应位置。赋值复制值，引用保留借用约束。普通 Aether 函数可以传递和返回元组。C 互操作请使用具名且布局兼容的结构体。捕获型局部闭包可以使用 `let f:_=…`。尝试声明 `fn(i32)->i32` 函数指针类型时两端均报 `E2403`。

### 可释放的库资源

导入 `owned_vec` 后，`own Vec<T>` 通过 `owned_vec_new` 创建，可借用传给 `owned_vec_push/get/len`。每个实际使用的 T 都有唯一的析构函数，作用域结束时释放存储。裸 `Vec<T>` 继续通过 `vec_free` 释放。泛型 `@drop` 接受包含全部类型或常量参数的直接结构体实例，每个结构体族可注册一个通用析构。常量参数的种类、位宽和顺序须匹配。与具体析构重合的实例在检查阶段报 E2405。

`owned_tensor` 和 `owned_quantum` 分别提供 `own TensorHandle` 和 `own LeaseHandle`。创建空句柄后，通过可变借用取得资源。重新申请失败会保留现有资源；提前返回或使用 `?` 返回错误会清理所有已取得的资源。借用所有者时，通过显式 `unsafe` 才能取得原始指针或复制含指针的原始字段。原始 ABI 和内存接口仍由调用者保证生存期。可用 `owned_tensor_create(rank, shape)?`、`owned_lease_create(pool, qubits)?` 一次取得已初始化的所有者。资源池本身必须保持有效，直到租约全部归还。

`Option<own T>` 和 `Result<own T, E>` 按值传递时会移动整个枚举。两分支枚举具有 `Some(own T)` 和无载荷的 `None`，或 `Ok(own T)` 和不含所有者及引用的 `Err(E)` 时采用相同规则。枚举名和声明顺序不限。同步 `?` 或无守卫 `match` 可以取走所有者。未取走的成功值在退出作用域时释放，直接作为表达式语句丢弃时在该语句结束时释放。空值和错误分支不析构成功载荷。读取临时所有者的可复制字段（例如 `lookup(key)?.id`）时，所有者保留到完整表达式结束。后续实参早退时仍会逆序释放。不能借用或写入临时所有者的字段。不能复制、匹配后复用、通过借用移出，或将其嵌入其他聚合与外部 ABI。异步任务先解包，再传入 `own T`，取消时按已有任务清理规则释放。

### 子进程生命周期

`process` 模块在 Linux、macOS 和 Windows x64 提供共同的 `command_new`、`process_spawn`、`child_poll`、`child_wait_for`、`child_cancel` 和 `child_wait`。参数为以空指针结尾的 argv，按字面传入。Windows 使用 UTF-8 和 CreateProcessW。工作目录通过 `command.cwd` 设置。POSIX 版本另有描述符和环境变量控制。

`child_wait_for(ptr, ms)` 返回 `Result<Option<ExitStatus>, ProcessError>`。零毫秒等价于轮询，超时返回 `None`，无限等待请用 `child_wait`。最大 u32 值保留。每个子进程应由同一个调用方持有，避免复制 `Child` 或并发操作。`child_cancel` 请求强制结束直接子进程，不遍历后代。取消后仍须等待并回收，成功后重复等待返回缓存状态。可运行示例见 [lifecycle.aeth](../tests/regressions/process/lifecycle.aeth)。

### 复合赋值

两种源表示均支持 `+= -= *= /= %= &= |= ^= <<= >>=`。先求左侧地址并读取旧值，再求右侧，最后写回；索引或其他左侧表达式只求值一次。Core 中赋值表达式的结果是 `()`。复合赋值遵循对应二元运算的整数位宽、移位与错误规则。原始指针的加减按元素移动，偏移值按其原始有符号性扩展至目标指针宽度。Script 使用 `and/or` 做短路逻辑运算，`&/|/^` 是整数位运算。
