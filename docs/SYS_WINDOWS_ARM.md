# Windows ARM64 交叉发射

自举编译器 `aethc-native` 和 Rust 种子 `aethc` 接受显式目标 `aarch64-pc-windows-gnu`，把
`aarch64-w64-windows-gnu` 规范化为同一目标。支持检查、符号查询以及
`--emit-llvm`、`--emit-c`、`--emit-obj`。输出对象使用小端 ARM64 COFF。
最终链接由目标 SDK 完成。给 `tests/systems/windows_arm.py` 同时传入 `--seed /path/to/aethc`
可用同一组签名、寄存器和 COFF 断言核对两种实现。尚未在 Windows ARM64 主机上
运行产物、自举编译器或验证本机目标自动探测。

## 从源码树复验

`AETHC` 指向包含此目标的自举编译器。以下命令在仓库根目录的 POSIX shell 中执行。
[测试单元](../tests/systems/windows_arm.aeth) 导出 C 接口并引用外部符号，可单独
编成对象。直接 LLVM 路径只需要支持此目标的 Clang。

~~~sh
out=$(mktemp -d)
src=tests/systems/windows_arm.aeth
t=aarch64-pc-windows-gnu
"$AETHC" check "$src" --sysroot "$PWD" --target "$t"
"$AETHC" build "$src" --sysroot "$PWD" --target "$t" --backend llvm \
  --emit-llvm -O0 -o "$out/unit.ll"
"$AETHC" build "$src" --sysroot "$PWD" --target "$t" --backend llvm \
  --emit-obj --cc clang -O2 -o "$out/llvm.obj"
llvm-readobj --file-headers --relocations "$out/llvm.obj"
~~~

C 后端需要对应 Windows 头文件。可给 `--cc` 传入配置好 MinGW sysroot 的
Clang，或为对象生成使用以下 Zig 包装器。若选择 `--emit-c` 后自行编译，
必须在 C 编译器中同样指定 Windows ARM64 目标，并沿用
[C 编译选项](../stdlib/native_cc.flags)。

~~~sh
cat > "$out/arm-cc" <<'SH'
#!/bin/sh
set -eu
test "$1" = --target=aarch64-pc-windows-gnu
shift
exec zig cc -target aarch64-windows-gnu "$@"
SH
chmod +x "$out/arm-cc"
"$AETHC" build "$src" --sysroot "$PWD" --target "$t" --backend c \
  --emit-obj --cc "$out/arm-cc" -O2 -o "$out/c.obj"
python3 -B tests/systems/windows_arm.py --compiler "$AETHC" --work-dir "$out/check"
~~~

直接 `-O0` LLVM IR 写入完整三元组和数据布局。优化 IR 要求外部工具保留两者，
复验使用 Clang。Zig 0.17 的 `-target aarch64-windows-gnu` 会将 IR 三元组写作
`aarch64-unknown-windows-gnu`。上面的 Zig 包装器只用于 `--emit-obj`。

## C ABI 边界

- Windows 使用 LLP64。指针和 `size_t` 为 64 位，C `long` 为 32 位。
  `ftell` 返回 `i32`，`_ftelli64` 返回 `i64`，`__errno_get()` 使用 `_errno`。
  Win32 `BOOL` 用 `i32` 表达，C `_Bool` 对应 Aether `bool`。
- 普通 C 接口按 [Windows ARM64 ABI](https://learn.microsoft.com/en-us/cpp/build/arm64-windows-abi-conventions?view=msvc-170)
  分类。最多四个同类浮点成员的结构体可使用浮点寄存器。其他普通记录在
  16 字节内使用一至两个整数寄存器，较大的记录通过副本地址传入，返回地址走
  `x8`。可变参数函数的具名结构体也按整数或指针传参，返回仍应用常规分类。
  省略号位置只收标量和指针，按 C 规则提升窄整数和 `f32`。
- 按值传递含零大小字段的结构体或外部向量会被拒绝。请使用普通 C 接口，
  复杂平台类型可通过指针传递。本目标不覆盖 C++ 成员函数、ARM64EC 或 ARM64X。

[回归脚本](../tests/systems/windows_arm.py) 使用 Clang、Zig、`llvm-readobj`
和 `llvm-objdump`，比较两条后端的参数分类、系统符号及实际寄存器。它检查
`-O0` 和 `-O2` 的 [COFF 机器类型](https://learn.microsoft.com/en-us/windows/win32/debug/pe-format)
`0xaa64`、外部调用重定位、反向误发 `0x8664` 的拒绝和原文件保留，同时复查
Windows x64 与 Linux ARM64 的 ABI 区别。结果写入 `windows_arm.json`，
详细命令与反汇编保存在 `commands.json`。

## Windows Systems SDK 链接验收

在仓库根目录设置 `SDK` 为 ARM64 或 x64 的 Systems SDK 根目录，确保
`zig` 和 `llvm-readobj` 在 PATH 中。每份 SDK 使用一个新的空目录。

~~~sh
python3 -B tests/systems/windows_link.py --sdk "$SDK" --work-dir "$(mktemp -d)"
~~~

脚本按 `sdk.json` 核对头文件、静态库摘要和 COFF 成员，使用包内头文件编译
[客户端](../tests/systems/windows_client.c)，检查六种设备和全部队列接口的对象
重定位，整库链接后核对 PE32+ 架构、入口、Windows 事件与 CRT 导入。输出目录有
`windows_client.exe`、`source/`、`windows_link.json` 和 `commands.json`。
脚本不会启动 EXE。以后在相应 Windows 主机上运行时，客户端还会断言 split/packed
写入、失败回滚、共享视图、事件合并与超时，并要求 POSIX 套接字转接返回
`AP_UNSUPPORTED`。成功时退出码为 0，最后一行含 `"windows_client":"passed"`。
