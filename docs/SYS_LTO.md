# 用 C ABI 连接 AetherLang、C、C++、Rust 和 Swift

[构建工具](../scripts/systems_lto.py) 接受一个 AetherLang 库入口、一份自包含的 C 头文件和可选的宿主入口。默认尝试 ThinLTO，同时交付普通静态库。部署程序无需携带编译器、Python 或 LLVM。当前工具面向本机 POSIX 构建。

## 在现有工程中试用

在源码或开发包根目录运行。需要本版自举编译器、Python 3、Clang 和 ar。构建 LTO 还需同一 LLVM 主版本的 llvm-dis、llvm-bcanalyzer 和 llvm-ar。每次输出到新目录。示例的两个计时区间分别处理标量调度和批量队列数据。

~~~sh
export AETHC="$(command -v aethc-native)"
if [ "$(uname -s)" = Darwin ]; then
  export MACOSX_DEPLOYMENT_TARGET=12.0
fi
work=$(mktemp -d "${TMPDIR:-/tmp}/queue-lto.XXXXXXXX")
ex="$PWD/examples/systems/lto"
python3 -B scripts/systems_lto.py "$ex/queue.aeth" \
  --name QueueKit --header "$ex/QueueKit.h" --intrinsics \
  --mode thin --host "$ex/host.c" --cache "$work/cache" --out "$work/sdk"
export AETHER_LTO_SDK="$work/sdk"
"$AETHER_LTO_SDK/bin/host" 23 50000 17
~~~

前三个输出整数应为 `71017 3732071922 1702205977`，分别表示构建标记、标量结果和整批校验值。最后两项是两个区间各自的纳秒数。换成 `host.cpp`、`host.rs` 或 `host.swift` 并换一个输出目录，即可调用相应语言的驱动。省略 `--host` 时只生成库和接入文件。可用 `--lang c|cpp|rust|swift` 选择将来的宿主工具链。构建工具不会执行用户程序。

| 选项 | 用途 |
| --- | --- |
| `--mode ffi` | 通过共享库调用 C ABI，示例使用相对运行路径，须同时保留 bin 和 lib |
| `--mode static` | 直接链接本机目标文件归档，适合工具链各异的项目 |
| `--mode thin` | 生成带模块摘要的位码，允许跨模块导入。可用私有 `--cache` 保留链接缓存 |
| `--mode full` | 由宿主链接器整体优化参与 LTO 的模块。未提供位码的系统库仍以本机 ABI 调用 |
| `--compiler`、`--sysroot`、`-I` | 选择自举编译器、AetherLang 标准库和额外模块目录 |
| `--cc`、`--cxx`、`--rustc`、`--swiftc` | 指定宿主驱动。可重复传入 `--host-arg=...` 添加本机依赖或编译选项 |
| `--llvm-bin`、`--linker` | 指定匹配的 LLVM 工具目录和 LTO 链接器。Swift 使用 swiftc 选择的链接器 |
| `--require-lto` | 禁止自动静态回退。未完成要求的链接时以非零状态退出 |

### 接入已有构建系统

普通库在 `lib/libQueueKit.a`，Swift 的 Clang 模块和 C/C++ 头文件在 `include`。CMake 导入目标为 `QueueKit::QueueKit`。下面的三个离线示例各自可独立运行，沿用前面的环境变量。复制示例目录是为了让 Cargo 的锁文件和 SwiftPM 缓存留在工作目录。

~~~sh
cp -R "$ex" "$work/client"
cmake -S "$work/client" -B "$work/cmake" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH="$AETHER_LTO_SDK"
cmake --build "$work/cmake" --parallel 1
"$work/cmake/queue-cpp" 23 50000 17

cargo build --offline --release --manifest-path "$work/client/Cargo.toml" \
  --target-dir "$work/cargo"
"$work/cargo/release/queue-client" 23 50000 17

swift build --package-path "$work/client" --scratch-path "$work/spm" -c release -j 1
"$work/spm/release/queue-swift" 23 50000 17
~~~

在自己的项目中复用 [Cargo 链接脚本](../examples/systems/lto/build.rs) 或 [SwiftPM 入口](../examples/systems/lto/Package.swift) 时，替换库名和头文件。Rust 用 `extern "C"`，Swift 用 `import QueueKit` 导入 C 声明，C++ 用 `extern "C"`。Swift 自定义的符号名不能保证 C 调用约定。上面三个构建系统的示例均使用普通静态库。要复现跨语言 LTO，请用前一节的 `--host` 入口。

## 位码、平台和回退

库入口应声明 `#![no_main]`，公共函数使用 `#[no_mangle]`。自举编译器先以 `--backend llvm -O0 --emit-llvm` 生成可编辑 IR。工具读取本机 Clang 的目标三元组、数据布局和 CPU 属性。Rust 宿主另用 rustc 探测目标 CPU。只有本次由编译器直接产生的无目标 IR 可以补齐本机布局。输入已有目标时须兼容。随后用选定的 LLVM 前端以 `-O3 -fPIC` 编译本机对象并生成所选形式的位码。

可用 `--import-bc kernel.bc` 加入其他编译器产生的位码。可重复使用，并按相同顺序提供 `--import-object kernel.o`。这些本机备份应由同一源码编译，具有相同的 ABI 和语义。工具检查位码生成器、LLVM 主版本、目标、布局和导出位码的 Thin 摘要，并实际调用宿主链接器。不同布局、缺失链接器或不匹配的 LLVM 会触发静态回退。外来位码本身无法读取或目标不匹配时必须有对应的本机备份。只给不兼容的位码会报错。调用方仍需保证接口声明、结构体布局、内存所有权和对象寿命一致。只导入受信的构建输入。

- 每次先检查 `build.json` 的 `requested`、`mode` 和 `fallback`。普通 ABI 库始终保留。LTO 成功时还会提供 `bitcode/QueueKit.bc` 和 `lib/libQueueKit_thin.a` 或 `lib/libQueueKit_full.a`。不要把同一模块的本机库和位码库同时链接。
- macOS Rust LTO 使用与 rustc 匹配的 LLVM 和 ld64.lld。[私有链接驱动](../scripts/systems_lto_ld.py) 只将优化级别和目标 CPU 参数改写成 Mach-O LLD 的形式，其他未知插件参数会报错。命令日志按步骤保留用时、参数、诊断和返回码。
- `--cpu baseline` 使用目标默认指令集。显式指定 `--cpu native` 可针对当前 CPU 编译 Aether 模块。此类包可能无法在较早的处理器上运行。将 macOS 部署目标设为所有组件均支持的同一版本，再构建和部署。

## ARM64 内核

[队列示例](../examples/systems/lto/queue.aeth) 的输入是有效、对齐的宿主数组。数组范围由调用方保证，复制和数值转换要求输入输出不重叠。对设备寄存器、带副作用的读取和未同步共享区不能套用这些普通内存循环。保留 acquire/release 计数器操作，普通负载不引入隐式原子操作。

`--intrinsics` 只识别以下精确的外部声明。在生成的本机 LLVM 模块内降为相应的内建操作，普通函数及浮点表达式保持原有语义。

~~~aether
extern "C" {
    fn aether_lto_fma32(a:f32,b:f32,c:f32)->f32;
    fn aether_lto_fma64(a:f64,b:f64,c:f64)->f64;
    fn aether_lto_bswap32(x:u32)->u32;
    fn aether_lto_bswap64(x:u64)->u64;
    fn aether_lto_prefetch_read(p:*void);
}
~~~

显式 FMA 对乘加结果舍入一次，普通乘加保留两次舍入。预取只接受有效地址。示例每隔 16 个字读取一次，用 0、32、128、512 个字的距离对照。是否受益取决于访问步长、缓存和工作集，默认关闭预取。

## 复验

~~~sh
python3 -B tests/systems/lto.py --compiler "$AETHC" --work-dir "$work/results" --integrations
~~~

`--quick` 使用三轮小输入。完整模式默认每组九轮，按轮次改变种子并轮换和反转不同客户端的执行顺序。只有重算的整数结果和全部 8,191 个输出字的滚动校验值一致时才接受计时。默认在 macOS 下使用 12.0 部署目标，也可在环境中显式指定。缺少可选语言驱动时会记录跳过。用 `--languages c cpp rust swift` 可要求四个驱动均可用。

| 产物 | 含义 |
| --- | --- |
| `results.json` | 各语言的实际模式、代码段与整文件字节数、首建和增量耗时、保留符号、运行分位数、输入摘要 |
| `samples.csv` | 各次运行的顺序、输入、两段原始纳秒数和输出，包含各语言的独立优化实现 |
| `native/instructions.json`、`native/*.csv` | AArch64 指令计数与少量反汇编、浮点逐位对照、两种 CPU 选择和各预取距离的原始耗时 |
| `commands.jsonl`、各构建目录下的同名文件 | 实际调用的外部命令、耗时和错误输出 |
| `compatibility/` | 位码导入、目标和链接器错配、静态回退与拒绝路径的产物 |

每个构建记录一次从新目录开始的构建时间。增量时间是只改变宿主构建标记后，复用原有库及可用 ThinLTO 缓存，重新编译宿主并链接的耗时。首建包含目标探测、生成本机备用库和必要的位码检查。宿主独立实现没有这些步骤。代码段大小单列，共享库需另计其自身代码及部署体积。运行计时在进程内完成，排除进程启动、队列初始化和末尾校验。单步包含有数据依赖的整数计算。每字耗时来自整批调用，包含读写和字节序转换。

## Apple M4 实测

本次为 macOS arm64、部署目标 12.0、自举编译器 0.4.0-dev。C、C++ 和 Swift 6.4 采用 Apple LLVM 21，Rust 1.100.0 采用 LLVM 23.1.5 与 Clang、LLD 23.1.2。四种宿主各五组，共 180 条计时样本。每组每轮执行 500,000 次标量更新，再执行 256 轮批量更新。下表运行时间取 P50，首建和宿主增量各采一次。动态库另有 1,280 字节代码段。表中“独立”指相应宿主语言自行实现同一算法。

| 宿主 | 链接方式 | ns/步 | ns/字 | 主程序代码 B | 首建 ms | 增量 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| C | 独立 | 1.360 | 0.06247 | 1056 | 51 | 52 |
| C | 动态 FFI | 1.606 | 0.06677 | 760 | 215 | 47 |
| C | 静态 | 1.590 | 0.06581 | 1148 | 158 | 52 |
| C | ThinLTO | 1.364 | 0.06247 | 1056 | 230 | 59 |
| C | Full LTO | 1.374 | 0.06295 | 1032 | 238 | 87 |
| C++ | 独立 | 1.364 | 0.06247 | 1056 | 71 | 52 |
| C++ | 动态 FFI | 1.616 | 0.06629 | 884 | 191 | 50 |
| C++ | 静态 | 1.594 | 0.06486 | 1272 | 161 | 56 |
| C++ | ThinLTO | 1.374 | 0.06343 | 1056 | 246 | 59 |
| C++ | Full LTO | 1.364 | 0.06343 | 1032 | 263 | 59 |
| Rust | 独立 | 1.359 | 0.06096 | 224616 | 751 | 112 |
| Rust | 动态 FFI | 1.639 | 0.06472 | 224680 | 288 | 111 |
| Rust | 静态 | 1.601 | 0.06551 | 225064 | 387 | 150 |
| Rust | ThinLTO | 1.364 | 0.06092 | 218472 | 765 | 899 |
| Rust | Full LTO | 1.359 | 0.06122 | 205976 | 3501 | 1943 |
| Swift | 独立 | 1.370 | 0.06104 | 5800 | 1135 | 460 |
| Swift | 动态 FFI | 2.320 | 0.06486 | 4992 | 1091 | 407 |
| Swift | 静态 | 2.284 | 0.06486 | 5380 | 1060 | 410 |
| Swift | ThinLTO | 1.372 | 0.06104 | 5816 | 1216 | 455 |
| Swift | Full LTO | 1.364 | 0.06104 | 5316 | 1183 | 460 |

普通静态宿主保留了 `aq_step`、`aq_transform`、`aq_version`，未被使用的 `aq_unused` 已删除。ThinLTO 和 Full LTO 的八个宿主在相同输入下均消除了这三个跨模块调用。C++ 的动态和静态对照保留 `aq_route` 中的间接分派，两个 LTO 版本均消除了该路径。Rust Full LTO 还涉及 Rust 运行库优化，编译成本和体积差包含这部分影响。这里核算主程序和配套动态库，不推算运行时工作集、物理寄存器占用或真实应用速度。

本机目标识别为 apple-m4。批量内核出现 `rev32.16b`、`ucvtf.4s` 和 `fmla.4s`，普通乘加保留 `fmul.4s` 与 `fadd.4s`。8,191 个单精度输入中有 4,170 项能区分两种舍入，两组均逐位符合各自参考实现。计数器生成 `ldaddal`，预取出现 `prfm`，复制和填充保留对系统函数的尾跳转。本机 16,385 字小工作集的 128 次遍历中，不预取的中位数为 76 微秒，预取为 100 至 101 微秒。2,097,153 字工作集的两次遍历各组均为 223 至 224 微秒。这组访问模式下保留默认的无预取路径。
