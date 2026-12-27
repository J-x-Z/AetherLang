# AetherLang

[English](README.md) · [下载 0.3.3](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3) · [示例](examples) · [语言特性](docs/FEATURES.md) · [JXZ](jxz/README.md)

**源码版 0.4.1**　[实机数据与安装复验](docs/CONSOLIDATION041.md#日用验收) · [安全检查与使用边界](docs/SECURITY041.md)

编译器和 JXZ 已在 Apple 芯片 Mac、x86_64 Linux 和 [Windows x64](docs/CONSOLIDATION041.md#windows-041-日用复验) 上通过日用验收。macOS 和 Linux 可运行 `aether04 --toolchain` 查看所选 LLVM 和 CPU。JXZ 可在 [CUDA、Metal 和 Vulkan](docs/DEVICE_KERNEL.md) 上原生执行采样和观测。

[工程验收与上手指南](docs/ENGINEERING04.md)涵盖使用仅启用 C 后端的 Rust 种子完成自举、局部契约验证、增量工作区和离线模型训练。[能力矩阵](docs/results/engineering04/matrix.json)列出实测平台和边界。以下下载链接仍指向正式版 0.3.3。

[0.4 图形 SDK](docs/GFX_SDK.md) 提供帧图编译、CPU / Metal / Vulkan 图像内核和可接入已有命令缓冲的 Metal 渲染通道。参见 [M4 实测与复现](docs/GFX.md)、[Cocoa-Way 接入指南](docs/COCOA_WAY_3.md)。

[系统 SDK](docs/SYSTEMS.md) 可生成虚拟设备和二进制协议，处理 split、packed 两种 VirtIO 队列，检查共享内存所有权。宿主可按需从 C、C++、Rust 或 Swift 链接单个静态库。[系统接入指南](docs/COCOA_WAY_SYSTEMS.md)列出了实测结果和宿主边界。

AetherLang 通过 LLVM 或 C 把有类型的程序编译为原生可执行文件。
可以用 **Script**（`.ath`）写命令行工具，用 **Core**（`.aeth`）控制内存布局和 C 接口，也可以把量子电路编译给内置的 CPU 或 GPU 模拟器运行。两种语法编写的原生程序共用类型检查器。

**直接试用**　[下载离线网页](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-offline.zip)，解压后双击 `mote.html`、`lab.html` 或 `fit.html`。
浏览器在本机执行形态模拟、量子线路和拟合，访客无需安装工具链。部署站点可用
[静态目录包](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-web.zip)。桌面 SDK 提供 `aether-web`。
[构建和嵌入指南](docs/WEB.md) · [三个示例](examples/web) · [0.3.2 发行复测](docs/results/web-release-0.3.2.json) · [首轮基准](docs/results/web-0.3.2.json)

## 实现与示例的语言构成

![按源码字节统计，不含测试。AetherLang 51.8%，Rust 26.0%，C / C++ / Obj-C 9.0%，Python 7.9%，JS / TS 2.3%，其他 3.0%](docs/assets/source-mix.svg)

**AetherLang 占 51.8%**，包括 522 个 Core 文件和 6 个 Script 文件。其中 103 个 Core 文件位于[自举编译器](src_aether/core)中。[Rust 种子](src)构建第一代，随后编译器用 AetherLang [重新构建自身并核对结果](scripts/build_selfhost.py)。

GitHub 侧栏尚未单列 `.aeth` 和 `.ath`。上图直接按文件后缀统计，所有语言统一排除测试目录。构建工具、MCP 和运行时使用的 Python 仍计入。

<details>
<summary>统计方法和完整数据</summary>

以 `301bc55495ffb2b132dd8fdfd1a46b5683084596` 为准，按 `git ls-tree -rl --full-tree` 统计下表列出的路径和后缀。排除 `tests/`、`jxz/tests/`，以及 `scripts/` 下的 `test_build_paths.py`, `validate.py`, `validate_windows.py`, `benchmark.py`, `benchmark_host.py`, `measure_service.py`。每个路径计一次，符号链接只计链接文本。共 **954 个文件，6,874,756 字节**，各项占比独立四舍五入。加入测试后，同一组后缀和路径下 AetherLang 占 38.6%。

| 语言 | 后缀或路径 | 文件数 | 字节数 | 占比 |
| --- | --- | ---: | ---: | ---: |
| AetherLang | `.aeth` `.ath` | 528 | 3,564,128 | 51.8% |
| Rust | `.rs` | 132 | 1,784,278 | 26.0% |
| C / C++ / Obj-C | `.c` `.h` `.cpp` `.m` | 133 | 615,476 | 9.0% |
| Python | `.py` `scripts/aether-web` `tools/mcp/aether-mcp` `tools/verify/aether-verify` | 63 | 543,797 | 7.9% |
| JS / TS | `.js` `.mjs` `.cjs` `.ts` | 20 | 160,281 | 2.3% |
| 其他 | `.sh` `.ps1` `.cmd` `.jq` `.S` `.s` `.inc` `.ld` `.comp` `.hlsl` `.wgsl` `.qasm` `.html` `.css` `.swift` `.cmake` `.modulemap` `scripts/aether-cc` `scripts/aether-ir` `scripts/aether-opt` `scripts/aether-verify` `scripts/aether04` `src/host_abi.def` | 78 | 206,796 | 3.0% |

</details>

## 运行第一个程序

把下面的代码保存为 `squares.ath`。Script 用缩进表示代码块，编译器会推断局部变量的类型。

```text
def square(x: int) -> int:
    return x * x

def main():
    total = 0
    for i in range(1, 101):
        total = total + square(i)
    print(total)
    return 0
```

```sh
aethc check squares.ath
aethc build squares.ath -O2 -o squares
./squares
# 338350
```

添加 `--backend c` 可以改用 C 后端。用 `--emit-llvm` 或 `--emit-c` 查看生成代码。在 Windows 上将输出文件命名为 `squares.exe`。

## 安装 0.3.3

下载对应的压缩包，解压前对照 [SHA256SUMS](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/SHA256SUMS) 核对 SHA-256。[发行说明](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3) 列出了运行库版本要求和包内清单的哈希值。生成原生程序需要 Clang、链接器和 C 运行库。

| 平台 | 下载 | 工具链和可选的 GPU 支持 |
| --- | --- | --- |
| macOS 27 及以上，Apple 芯片 | [arm64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-macos-arm64.tar.gz) | 自带 LLVM 21、zstd 和 MoltenVK 运行库，支持 Metal 和 Vulkan。 |
| GNU/Linux | [x86-64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-linux-x86_64.tgz) · [arm64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-linux-aarch64.tgz) | 包内带有独立的 LLVM 21 动态库。系统需要兼容的 glibc 和 libstdc++。Vulkan 需要加载器和设备驱动。 |
| Windows x64 | [ZIP](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-windows-x86_64.zip) | 自举编译器和 JXZ。配合 llvm-mingw UCRT 使用。可选 Vulkan。 |
| Android arm64 | [Termux / shell](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-android-arm64.tgz) | 自举工具和 Vulkan。要在手机上链接程序，请在 Termux 安装 Clang。 |

**macOS 和 Linux** 请在解压目录中运行以下命令。安装器需要 Python 3，会校验文件，再把 `bin` 切换到配套的新工具链和标准库。

```sh
sh install.sh --package . --prefix "$HOME/.aetherlang"
export PATH="$HOME/.aetherlang/bin:$PATH"
aethc --version
jxz --version
```

这两个平台还提供用 Aether 编写的编译器 `aethc-native`。执行 `export AETHC=aethc-native` 即可让 JXZ 使用它。

**Windows** 请保留完整的解压目录。将 `aethc.exe` 所在的目录和 llvm-mingw 的 `bin` 目录加入 `PATH`。包内的 `README-WINDOWS.md` 介绍了如何用 PowerShell 验证安装。

**Android** 请用 Termux 用户身份在解压目录中执行以下命令。第二个参数是压缩包内部文件清单的摘要。[Android 安装与验证](docs/VQPU.md#android-arm64-日用工具)

```sh
sh install_android.sh "$HOME/.local" "$(sha256sum SHA256SUMS | cut -d' ' -f1)"
export PATH="$HOME/.local/bin:$PATH"
aethc --version
```

### 0.3.3 原生模拟

将工具目录加入 PATH 后，在解压目录执行以下命令。内置模拟、等价检查与调度都无需 Python。

```sh
aether-qplugins query native
aether-qplugins run native examples/math/native.json --binary counts.u64
jxz qisa build examples/math/phase.aeth phase.aqi 0.7 0.2
jxz qisa fold-bound phase.aqi folded.aqi
jxz equiv unitary phase.aqi folded.aqi absolute
jxz qisa schedule run cpu folded.aqi fp32 state.f32 --checksum sha256
```

第一份文件是四个小端 64 位计数 [2098, 1998, 0, 0]。第二份是首个挂起点的四个 FP32 复振幅，实部和虚部交错排列。设备校准、GPU 选择与误差界见[数学指南](docs/MATH_UPGRADE.md)。

## 依赖验签与资源加密

[JXZ](jxz/README.md) 可以验证注册表依赖的发布者签名，再用 `--frozen` 按锁文件离线构建。**升级提示**　从注册表下载的依赖如果链接原生对象，需要额外批准清单摘要。本地路径依赖沿用原有规则。构建发布版可用 `jxz build --release --strip` 移除私有符号。

[使用指南](docs/SECURITY.md)和[双自旋示例](examples/security/protected_aqi.aeth)演示如何给 ML-KEM-768 接收者加密资源，并在应用读到明文前核验内容。此功能需安装支持 ML-KEM CMS 的 OpenSSL。macOS 可选 Homebrew 的 `openssl@4` 或 `openssl@3.6`，并链接同一套安装中的 libcrypto。内置的内容校验可独立使用，也可接入 FileVeil 可信凭证。

[0.3.3 验收记录](docs/results/security-release-0.3.3.json)列出了加密资源拒绝用例、重复构建比对和各平台实测结果。

## 创建项目

`jxz init` 会在**当前目录**写入 `Jxz.toml` 和一个 Core 入口文件。

```sh
mkdir hello && cd hello
jxz init hello
jxz check
jxz run
# Hello, AetherLang!
```

把测试程序放在 `tests/test_*.aeth`，执行 `jxz test`。测试进程以非零状态退出时，JXZ 会报告失败。[项目布局、依赖与交叉编译](jxz/README.md)

## 运行量子电路，再用脚本处理测量结果

[Bell 电路](examples/vqpu/bell_service.aeth) 制备一对纠缠的量子比特，再读取通道 7 的消息选择测量基。单个比特的测量结果有随机性，两个比特的结果应始终一致。

```text
fn kernel() {
    let pair: QReg = qreg(2);
    init(pair);
    h(pair[0]);
    cx(pair[0], pair[1]);
    let basis: Bit = wait(7);
    if basis { h(pair); }
    let left: Bit = mz(pair[0]);
    let right: Bit = mz(pair[1]);
    reset(pair);
    qfree(pair);
}
```

在 macOS 或 Linux 的可写目录中执行以下命令。CPU 模拟无需安装 GPU SDK。

```sh
src="$HOME/.aetherlang/bin/examples/vqpu"
jxz qisa build "$src/bell_service.aeth" bell.aqi
jxz qisa sample --json blocks bell.aqi 4096 731 6 7 1 > shots.json
aethc-native build "$src/shot_parity.ath" -O2 -o parity
./parity < shots.json
# 1
```

用种子 731 采样 4096 次，直方图为 `[2098, 0, 0, 1998]`。掩码 `6` 选取经典位 1 和 2，最后的 `7 1` 表示给通道 7 回复 1。[Script 程序](examples/vqpu/shot_parity.ath) 校验计数并计算奇偶期望值。

在支持的 GPU 上，把 `blocks` 换成 `metal-branch` 或 `vulkan-branch` 即可。这两种模式在多次采样间共享状态，适用于只向前跳转、每个连通分量不超过 10 个量子比特、总指令不超过 1024 条的电路。其他模拟器的限制各不相同。所选 GPU 不可用时，运行时会报错。[模拟器选择与资源预算](docs/VQPU.md)

## 库与工具

| 任务 | 入口 |
| --- | --- |
| 管理内存与调用 C | [所有权、布局和 FFI](docs/FEATURES.md) · [带日志的常驻服务](examples/upgrade/accumulator.aeth) · [裸机内核](docs/DEVICE_KERNEL.md) |
| 处理数据 | [流式 CSV 回归](examples/analysis/regress.aeth) · [张量与自动微分](docs/MATH.md) |
| 运行事件循环 | [固定时间步](examples/upgrade/fixed_step.aeth) · [输入回放与逐帧内存管理](examples/upgrade/panel_events.aeth) |
| 模拟量子程序 | [参数扫描与梯度](docs/VQPU.md#03-参数扫描与可观测量) · [可选引擎](docs/QUANTUM_PLUGINS.md) · [设备实测](docs/VQPU_UPGRADE.md) |
| 连接编辑器或 AI 客户端 | [语言服务器与 JSON 诊断](docs/FEATURES.md) · [MCP 只读项目查询](docs/MCP.md) |

## 从源码构建

在 macOS 或 Linux 上使用[指定的 Rust 工具链](rust-toolchain.toml)、Clang 和 POSIX shell。下面从同一份源码构建只含 C 后端的种子，随后由自举编译器生成 LLVM IR，核对两代输出并运行量子模拟。此路径无需 Python 或 LLVM 开发包。请使用新的 SDK 目录。

```sh
sh scripts/build.sh c
build="$(cd "${CARGO_TARGET_DIR:-target}" && pwd -P)"
AETHC_SEED="$build/release/aethc" AETHER_SEED_BACKEND=c \
  sh scripts/build_native_sdk.sh "$build/math-sdk"
export PATH="$build/math-sdk/bin:$PATH"
aether-qplugins run native examples/math/native.json --binary "$build/math-sdk/counts.u64"
od -An -t u8 "$build/math-sdk/counts.u64"
```

0.3.3 发行包也包含这些原生命令。请参阅[数学示例、等价验证和调度实测](docs/MATH_UPGRADE.md)。官方安装脚本、MCP 和部分外部 SDK 仍需 Python。

可从当前源码构建[独立浏览器开发台](tools/web-studio/README.md)。它在本机 Worker 内编译和运行 Core 与 Script，与 v0.3.3 的网页示例分开构建。

### 从 Rust 种子构建

在 macOS 或 Linux 上准备[指定版本的 Rust](rust-toolchain.toml)、Python 3 和 LLVM 23.1 开发套件。检查 `clang` 与 `llvm-config` 版本一致。自动搜索不到时，将 `AETHER_LLVM_PREFIX` 设为安装根目录。下面的 Clang 驱动让两代自举都使用 LLVM 23。

```sh
sh scripts/build.sh llvm23
build="${CARGO_TARGET_DIR:-target}"
CC="$PWD/scripts/aether-cc" AETHER_LLVM_VERSION=23 \
python3 scripts/build_selfhost.py --seed "$build/release/aethc" \
  --work-dir "$build/selfhost" --output "$build/aethc-native"
sh scripts/test.sh llvm23
```

[自举流程](docs/BOOTSTRAP.md) 会逐字节比较连续两代编译器生成的 C 和 LLVM IR。构建和测试脚本也支持 `llvm22`、`llvm21` 和 `c`。旧参数 `llvm` 固定选择 LLVM 21。省略参数且未固定版本时，脚本依次查找 23、22、21。[升级记录](docs/UPGRADE.md)

[Apache License 2.0](LICENSE)
