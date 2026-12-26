# Systems SDK 宿主工程

将 `SDK` 设为与目标系统和架构匹配的 SDK 根目录。Rust crate、Swift 包和 CMake 导入文件只使用本地静态库。构建宿主需要相应语言的工具链，运行时无需 Aether 编译器。库可以随工程移动，移动后需重新配置构建目录。

~~~sh
export SDK="/absolute/path/to/systems-sdk"
work="$(mktemp -d)"
src="$SDK/examples/hosts"
~~~

## Rust

[crate](../runtime/systems/rust/Cargo.toml) 默认只启用 `ir`。在应用的 Cargo.toml 中使用本地路径，按需添加功能。

~~~toml
[dependencies]
aether-systems = { path = "../systems-sdk/rust", features = ["queue", "devices"] }
~~~

`queue` 引入队列库，`devices` 引入六个设备模型及设备运行时。只需要队列时使用 `default-features = false, features = ["queue"]`。默认从 crate 的上级目录读取 lib/。单独复制 crate 或使用另一架构的 SDK 时，可通过 `AETHER_SYSTEMS_SDK` 指定匹配的根目录。Windows MSVC 目标按归档的实际文件名链接。

[随包应用](../examples/systems/hosts/rust/src/main.rs) 使用相对路径依赖和本地锁文件，构建产物可全部输出到包外。

~~~sh
cargo run --offline --locked --release --target-dir "$work/cargo" \
    --manifest-path "$src/rust/Cargo.toml"
~~~

## Swift

根目录的 [Package.swift](../runtime/systems/swift/Package.swift) 提供 `AetherSystems`。在 Swift 5.9 或更高版本的本地 SwiftPM 工程中声明以下依赖，并在宿主源文件中使用 `import AetherSystems`。

~~~swift
dependencies: [
    .package(name: "AetherSystems", path: "../systems-sdk")
],
targets: [
    .executableTarget(name: "Host", dependencies: [
        .product(name: "AetherSystems", package: "AetherSystems")
    ])
]
~~~

包为本地路径依赖，使用本地 `-L` 搜索路径和四个静态库 ir、queue、devices、device。SwiftPM 将搜索路径设置视为 unsafeFlags，因此不要把这个包当作远程版本依赖。macOS 包声明最低 12.0，实际部署还须满足归档自身的最低系统要求，见 `sdk.json`。运行[独立示例](../examples/systems/hosts/swift/Sources/Host/main.swift) 时，可用 `AETHER_SYSTEMS_SDK` 改写包根目录。

~~~sh
swift run --package-path "$src/swift" --scratch-path "$work/swift" \
    --disable-automatic-resolution -c release Host
~~~

只需 C ABI 中个别函数时，可直接导入 Clang 模块 `CAetherSystems`。它覆盖 Systems 头文件及六个生成设备，不自动链接库。例如只读取 IR 版本。

~~~sh
printf 'import CAetherSystems\nprint(asys_abi())\n' > "$work/abi.swift"
swiftc -I "$SDK/include" "$work/abi.swift" "$SDK/lib/libaether_ir.a" -o "$work/abi"
"$work/abi"
~~~

## 接口范围与所有权

| 操作 | Rust | Swift |
| --- | --- | --- |
| 紧凑字段的字节序、位移及符号扩展 | `ir::Field` | `PackedField` |
| 私有字节区上的加载、写入、填充和事件 | `ir::execute` / `ir::Op` | `runPrivateIR` / `Instruction` |
| Split / Packed 环布局与容量 | `queue::layout` | `RingLayout` |
| 多生产者队列 | `queue::channel` | `MPSCChannel` |
| 设备配置、寄存器读写、时间与输入 | `device::Device` | `VirtualDevice` |

- IR 只在调用期间使用一个独占的私有内存区。先验证整段操作。寄存器编号为 0–31，事件位为 0–63。位域读写接受扩展到 64 位的位模式，写负数时先符号扩展。需要共享区、MMIO 或原子操作时按 C ABI 的映射和同步契约调用。
- 队列容量为 1 到 1,048,576 之间的 2 的幂。`push` 和 `pop` 返回实际处理的前缀长度。0 表示没有进展，生产者保留未发送的后缀。Rust 可以克隆生产端，消费端需要独占可变借用。Swift 允许并行生产并用锁串行化消费。最后一个引用释放时回收队列。应用负责停止工作线程和选择退避策略。
- 每个生成设备由单个宿主执行域串行使用，寄存器地址为设备内偏移。先读取能力并协商特征，再执行相应操作。设备包装类型调用生成的静态分派器，处理大小端和寄存器宽度，在销毁时释放模型。共享内存和图形设备的模型不创建映射或提交 GPU 工作。
- 绑定检查 ABI 1。原生错误保留模块名和状态码。Rust 返回 `Error::Status`，Swift 抛出 `SystemsError.status`。不同模块的状态码含义可能不同。

## C 和 C++ 的 CMake 目标

在 CMake 3.16 或更高版本中引入 [AetherSystems.cmake](../runtime/systems/AetherSystems.cmake)。所有目标都携带 SDK 的头文件路径。省略 `AETHER_SYSTEMS_COMPONENTS` 时导入全部目标，最终链接仍由 `target_link_libraries` 指定。

~~~cmake
set(AETHER_SYSTEMS_COMPONENTS ir queue devices)
include("${AETHER_SYSTEMS_SDK}/cmake/AetherSystems.cmake")
target_link_libraries(my_host PRIVATE AetherSystems::ir AetherSystems::queue AetherSystems::devices)
~~~

| 目标名，省略 AetherSystems:: | 附带依赖 |
| --- | --- |
| ir, pool, commands, protocol, device, dx, blocks, profile, vector | 无其他 Systems 静态库 |
| queue | POSIX 平台使用 Threads::Threads |
| devices | device |
| protocol_io | protocol |
| region | pool |
| endpoint | device、region、commands |

已有 Graphics SDK 的工程应在首次导入 pool 或 commands 之前，将 `AETHER_SYSTEMS_GRAPHICS_TARGET` 设置为已有目标名。该目标须提供兼容的 `ag_pool_*` 和 `ag_cmd_*` 实现及宿主所需的系统依赖。此时不会再引入 Systems 的两个相应归档。参考[示例工程](../examples/systems/hosts/cmake/CMakeLists.txt)。

~~~sh
cmake -S "$src/cmake" -B "$work/cmake" -DCMAKE_BUILD_TYPE=Release
cmake --build "$work/cmake" --config Release
"$work/cmake/ir_host"
"$work/cmake/systems_host"
~~~

上面的运行路径适合单配置生成器。传 `-DIR_ONLY=ON` 可只构建 C 示例。传 `-DAETHER_GRAPHICS_ARCHIVE=/path/to/libaether_graphics.a` 可检验共用图形库的 CPU 接口。

## 离线验收

在源码根目录执行。测试在新的工作目录复制或构建外部应用，核对 IR 优化前后的结果、失败时的原始内存、四个生产者、六个设备标识、计时器中断、大端传感器、CMake 最终链接的归档清单，以及 SDK 文件在测试前后的内容。原始命令记入 `commands.json`，结果记入 `hosts.json`。

~~~sh
python3 -B tests/systems/hosts.py --sdk "$SDK" --work-dir "$work/check"
~~~

可重复传入 `--host rust`、`--host swift`、`--host cmake` 选择已安装的工具链。额外传入 `--graphics-sdk "$GRAPHICS_SDK"` 可在本机系统版本上运行共用图形库的 CMake 检查。所选工具缺失会报错。该检查不执行 GPU 任务。
