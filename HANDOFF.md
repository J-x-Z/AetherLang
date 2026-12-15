# AetherLang 工程交接

外置源码位于 `/Volumes/WINDOWS/work/AetherLang`，分支 `work/aetherlang-upgrade`。升级起点为 `aceff15`，已发布 0.2.0 首批四个宿主包的源码为 `faec8d37de854e2de32fe0fb87e5e210813ea360`。当前分支提交用 `git rev-parse HEAD` 查询。[主线任务](MAINLINE_TASKS.md) · [升级报告与实测指标](docs/UPGRADE.md)

本机日常终端可直接运行 `aethc`、`aethc-native`、`jxz` 和 `jxz-native`。工具链安装在外置卷 `/Volumes/WINDOWS/work/aetherlang-toolchain`。

## 2026-12-15 vQPU 与内核（开发分支，未发布）

自 `fb4de42` 开始，日用安装保持 0.2.1。输出目录 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/vqpu-20261215`。起点实测见 `baseline/`，包括 CPU FP64、16 位 Metal、QEMU 定时器和 CUDA-Q 0.16 QPP/Quake。复验使用 `python3 -B tests/quantum_values.py --compiler aethc --backends llvm --work-dir <out>`，编译器参数可传绝对路径。接续顺序为独立 SDK 兼容层、QISA 校验和解释执行、可选采样、设备反馈与内核代理。0.16、0.17 实测各 22 项 SDK 检查，0.17 两后端 32 项 ABI 边界通过。用 `python3 -B scripts/build_cudaq.py --sdk <site-packages> --output <bridge>` 构建 0.17。构建适配见 `567a59a`。QISA v1、按需联合态、单次轨迹反馈、配额与检查点已在两编译器两后端 O0/O2 和 ASan/UBSan 复验。运行 `python3 -B tests/vqpu.py --compiler "$(command -v aethc)" --selfhost "$(command -v aethc-native)" --work-dir <out>`。参考机提交为 `11a1bb0`。Core AST 编译、读回、双编译器两后端逐字节对照和 5 组隐形传态共 177 项通过，结果在 `kernels-check/results.json`。用 `sh scripts/build_qisa.sh <out>`、`<out>/qisac build examples/vqpu/feedback.aeth <out>/f.aqi`、`<out>/vqrun <out>/f.aqi 1` 直接运行。Core 编译与任务服务见 `9154eed`。可选 SDK 进程加载、纯态对照和稳定子带噪声采样实测在 providers/results.json，0.16 和 0.17 的 QPP、Stim 均通过。cuStabilizer 在本机只有拒绝错误目标的证据。复验见 docs/QUANTUM.md。已接入 Core 设备目标，M4 Metal 与 MoltenVK 各 46 项通过。复验用 `python3 -B tests/device_programs.py --compiler "$(command -v aethc)" --work-dir <out> --device metal`，CPU 省略 --device。QISA 设备反馈、测量、设备内检查点、跨消息、16 位全量及 384 门分段运行通过。运行 python3 -B tests/vqpu_device.py --compiler "$(command -v aethc)" --work-dir <out> --device metal --bench。可换成 vulkan。单组版见 e1bc915。12–16 位、1–63 门的直线电路可改用多工作组，31 次 M4 全量读回中位数见 device/qwide-{metal,vulkan}/bench.json。多组版见 3f876e9。Rust 与自举 LLVM 现支持 x86_64 和 aarch64 的裸机聚合 ABI，严格对齐已修复 MMU 关闭时的异常。运行 python3 -B tests/bootstrap_kernel_target.py --seed <seed> --compiler <native> --cc <clang21> --work-dir <out> --qemu --arm-qemu。双架构 O0/O2 57 项通过。裸机目标见 859f49a。tests/kernel_agent.py --seed <seed> --selfhost <native> --work-dir <out> --qemu 的 12 种组合及 tests/aether_boot.py 的 Aether 0a659fe 临时 UEFI 集成通过，串口记录在 boot/uefi/efi-2mx45fxz。消息端口见 cd4f64b。tests/devbus_driver.py --compiler <seed> --selfhost <native> --work-dir <out> --linux <bzImage> 实测 macOS C/LLVM，隔离 Linux 6.12.117 QEMU 以 UID 65534 完成读写、短读错误、取消及重启。文件服务见 04bb988。M4 的 GPU 调度与文件、量子双向通信通过，实测在 device/service-{metal,vulkan}/results.json。16 组并发、54 个完成、背压、重启及旧回复隔离通过。复验见 [设备与内核](docs/DEVICE_KERNEL.md)。设备调度见 364cf7c。H 的 [隔离环境及能力表](docs/QUANTUM_PLUGINS.md) 已实测，h/full/plugins.json 的六条路径全部通过，h/legacy/results.json 保留原 95 项兼容检查。外部适配见 926d35e。I 的稳定子和稀疏态通过 tests/vqpu.py --only compact machine 双编译器双后端及 ASan/UBSan 38 项，结果在 native/check-compact。examples/quantum/ghz1024.aeth 的 1024 位 GHZ 通过 Z 相关性和 X 偶校验，单表 540936 字节。紧凑表示见 3171801。密度矩阵、MPS 及五种 CPU 表示的同一控制流测试已通过 57 项，详见 native/check-mixed，使用 tests/vqpu.py --only mps density compact。混态和 MPS 见 67cfb03。受控/伴随变换和共享参数梯度见 [vQPU](docs/VQPU.md)，native/check-signed 的 transform 与 kernels 共 200 项。参数变换见 cb82d39。AQS1 的所有者、代次、配额、损坏、重放与双编译器双后端已通过 19 项。隔离自举与移除实测在 closure/isolation-jmls7j87/result.json。跨进程快照见 7c9bf82。J 的 692 次数值与采样对照在 diff/full/diff.json，故障注入及重放在 diff/contracts/。差分见 f45c585。终端 jxz qisa run/sample 已实际在 CPU 和设备运行，sample/seed 66 项，sample/metal 和 sample/vulkan 各 96 项。下一步补齐本地包、交付复测。

### 同轮验收清单

两份输入已原样保留在输出目录 `brief/`。只在本分支开发，不更新日用安装或发布。每个勾选项对应实际运行，硬件范围单列。

- [x] A/B　`9154eed` Core 到 QISA，联合态、测量、生命周期、事件隔离和恢复。
- [x] C　Core 设备编译器、JXZ 缓存、Metal 与 Vulkan、GPU 量子反馈和调度、CPU 代理 I/O、16 位与误差和性能。
- [x] D/E　CPU 与裸机共用消息、权限、页池、虚拟块设备、QEMU，核对 Aether UEFI 及 Linux 驱动复用边界。
- [x] F/G　`d066b13` 原生无 SDK 运行、CUDA-Q 0.16/0.17、Stim 带噪声扩展，cuStabilizer 仅可用性拒绝。
- [x] H　六条隔离适配路径。另接 Aer/QASM3、Cirq、独立 Stim、QDK/Q#/QIR、PennyLane。逐一保留锁文件、实测和负例。
- [x] I　原生 tableau 1024 GHZ、精确稀疏态、密度矩阵/Kraus、MPS、自动受控和伴随、共享参数梯度、转换与资源边界。
- [x] J　带缩减与故障注入的[差分工具](docs/VQPU.md)、同负载计时。5 位 8 门的错误已缩至 2 位 2 门，重放定位在源文件第 5 行。
- [x] K　[无 SDK 自举和移除验证](docs/VQPU.md)，双版本临时入口、测量前后跨进程快照、原生 Metal 服务。

- [x] 稳定子仿射采样。128 组精确分布及 1024 位 GHZ 联合奇偶采样，实测见 frames/。CPU、M4 Metal、MoltenVK 逐箱相同。
- [x] L　见 [规模与验收](docs/VQPU.md)。ba4179c 完成 11＋11 位原子合并及回滚。sh scripts/test.sh quantum-scale --compiler "$NATIVE" --work-dir "$OUT/grid" --device metal --mode stress --repeat 3。M4 Metal、MoltenVK 的 22 位全态与四组并发、24 至 28 位压力组通过。证据在 grid/accepted-{metal,vulkan,vk28}，Vulkan 最大项在内存余量恢复后单独通过。两条路径 CLI 各 184 项。下一步核对 AQP1 错误回传、打包及无 SDK 再验收。

## 2026-12-13 日用版 0.2.1

使用 `scripts/package.py` 构建带版本的 macOS 包，安装到上述外置工具链目录。`bin/manifest.json` 的 `version` 和 `source_commit` 标识实际版本，`bin` 为原子切换的版本链接。检查 `aethc --version`、`aethc-native --version` 和 MCP、LSP 初始化响应。JXZ 版本独立。以下开发包记录为切换前的验证基线。

## 2026-12-13 交互程序与语言更新

开发包基于 `1caed4e`，之后补充了元组中的临时所有者回归。功能检查点为 `913c1bc`，含 `a338478` 的两套编译器修复。当前提交和远端用 `git rev-parse HEAD origin/master` 核对。此次提交源码，发行包及日常安装仍为 0.2.0。独立验证目录为 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/upgrade-20261213`。验证文件包括 `boot-checked/results.json`、`selfhost-checked/regular-bootstrap.json`、`core-checked/results.json` 和 `bench-final/measurements.json`。

```sh
sh scripts/build.sh llvm
build="${CARGO_TARGET_DIR:-target}"
python3 -B scripts/build_selfhost.py --seed "$build/release/aethc" --work-dir "$build/selfhost" --output "$build/aethc-native"
for test in arena spatial; do
    python3 -B "tests/$test.py" --compiler "$build/aethc-native" --work-dir "$build/$test"
done
# 全链路包含 Core 四阶段、所有权和上面两组检查
sh scripts/test.sh llvm
```

`Option` 传播、临时所有者清理、帧内存、代号检查、三维刚体和旋转面板回放已接入。下一步在 Plyra 独立分支用真实输入记录比对点击路由与重绘，重点验证窗口销毁重建、拖动、缩放和持续刷新。当前仓库的离线回放不覆盖真实显示器。

独立安装位于该验证目录的 `local/bin`，两套编译器均能从安装路径找到标准库并执行面板回放。macOS 包在 `macos-arm64-dev`，Windows x64 交叉包在 `windows-x64-dev`。

## 2026-12-13 首轮开发版

从 `5a2a67c` 开始，本地开发工具包对应 `9a894c4`。该目录保留首轮开发版，用于同机比较。外置验收目录为 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/upgrade-20261212`。新工具在该目录的 `local/bin`，可仅在当前终端将其置于 PATH 首位。开发包为 `aetherlang-9a894c4-macos-arm64.tar.gz`、`aetherlang-9a894c4-windows-x64.zip` 和 `viewport-sdk.zip`，校验见 `SHA256SUMS`。实测数据在 `benchmark/measurements.json`。

- `5b64f76` 实现张量尾轴广播和梯度归约。`05bf4d4` 支持 `Result<own T, E>`，修复自举参数重绑导致的重复析构。
- `ae876e6` 处理 Windows 目标、库选择和子进程生命周期。`316d26c` 增加 JXZ 分目标构建、回滚和清理。
- `467e418` 增加固定步长、输入映射、区域重绘与 C ABI。`2abf33c` 增加 Rust 像素回放。`9a894c4` 修复 C 文本参数和打包工具链记录。
- 下次可在 Plyra 单独分支用记录下来的真实帧与当前合成器对照，首帧、尺寸改变、缓冲区内容失效均全量重绘。不要把离线宿主回放计为真机接入。

在仓库根目录复验，工作目录用新路径即可。现有 macOS 缓存位于外置卷。

```sh
base=/Volumes/WINDOWS/work/aetherlang-upgrade-work
export CARGO_TARGET_DIR="$base/target" CARGO_HOME="$base/cargo-home" CARGO_BUILD_JOBS=3
export LLVM_SYS_211_PREFIX=/opt/homebrew/opt/llvm@21 CC=/usr/bin/clang
out=$(mktemp -d "$base/replay.XXXXXX")
export TMPDIR="$out"
sh scripts/build.sh llvm
seed="$CARGO_TARGET_DIR/release/aethc"
python3 -B tests/bootstrap_core.py --compiler "$seed" --backend llvm --work-dir "$out/boot"
python3 -B tests/core_owned.py --seed "$seed" --compiler "$out/boot/stage4" --work-dir "$out/owned"
for test in viewport process_lifecycle math_values target_layout; do
  python3 -B "tests/$test.py" --compiler "$seed" --work-dir "$out/$test"
done
"$seed" build examples/upgrade/viewport_frame.aeth --backend llvm -O2 --emit-obj -o "$out/frame.o"
"$LLVM_SYS_211_PREFIX/bin/llvm-ar" rcs "$out/libaether_viewport.a" "$out/frame.o"
rustc --edition=2021 -O examples/upgrade/viewport_host.rs -L "native=$out" -o "$out/replay"
"$out/replay"
AETHC="$seed" AETHER_BACKEND=llvm sh jxz/build.sh "$out/jxz"
export ZIG_GLOBAL_CACHE_DIR="$base/zig-global"
python3 -B jxz/tests/cross.py --jxz "$out/jxz" --aethc "$seed" --work-dir "$out/cross"
```

## 0.2.0 交接

标签 `v0.2.0`、四个归档和下列凭据使用同一源码提交。外置卷的验收根目录为 `WORK/v0.2.0/builds/faec8d37de854e2de32fe0fb87e5e210813ea360`。日常终端的两个编译器均报告 0.2.0，安装清单 SHA-256 为 `f7dde881aa6e270984a7707def12eb565dc4254bf5291b7cf55c303eef497acd`。JXZ 仍使用自己的版本号。[四平台下载](https://github.com/J-x-Z/AetherLang/releases/tag/v0.2.0)

| 复验对象 | 命令或原始凭据（相对于验收根目录） |
| --- | --- |
| 原生 Linux 双架构、完整自举、MCP、JXZ、284 项异步检查 | `scripts/release_linux.sh`；依赖及结果在 `linux-actions/linux-{x86_64,aarch64}-package/evidence/` |
| Ubuntu 包移至 Arch Linux ARM | `linux-actions/arch-arm-compatibility.json`；自举编译器和 C-only 种子均完成 MCP 查询 |
| 笔记本 CachyOS、Mac 与 Fold6 的 16 量子比特 GPU 运行 | `amd-radv/accepted/summary.json`、`metal-gpu/results.json`、`qualcomm/device.json` |
| Windows 原生自举、按值结构体、JXZ、MCP | [使用同一 Windows 归档及 Linux 种子的原生检查](https://github.com/J-x-Z/AetherLang/actions/runs/44377855758) |
| 归档哈希、签名与分发回读 | `archives.json`、`FileVeil.log`、`public-readback.json` |

### Linux 0.2.0 打包修订 r2

GitHub v0.2.0 发布页提供两个 Linux r2 归档。[x86-64 下载](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-x86_64-r2.tgz) · [ARM64 下载](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-aarch64-r2.tgz)

原版 Ubuntu 构建的 LLVM 种子在 Arch 上因缺少 `libedit.so.2`、`libxml2.so.2` 而无法启动。`99320dc` 将 LLVM 的直接、间接共享库一并打包，并验证安装目录搬移后的实际加载位置。r2 保留原版编译器、JXZ 和标准库，两个种子的 SHA-256 分别与对应的 0.2.0 发布件相同。

本地修订归档位于 `WORK/linux-seed-portability-20261124/dist`，包含两份 `*-r2.tgz`、`SHA256SUMS` 和 `MANIFEST-SHA256SUMS`。复用原版二进制的步骤及来源记录在同级 `reseal_020.py` 和 `local/donor-*.json`。在配置好 LLVM 21、Rust、Clang 和 patchelf 的 Ubuntu 构建机上，从源码重建的入口仍是 `sh scripts/release_linux.sh /path/to/new-work-dir`。

Arch Linux ARM（glibc 2.43）及本机翻译执行的 Arch x86-64 用户态（glibc 2.44）均先复现了旧问题，再从 r2 归档安装、搬移，运行默认 MCP 四项查询，并将同一程序经 LLVM O2 生成对象、链接和执行，输出 `338350`、`25`。两套环境均从安装树加载 12 个私有 ELF 库。原始回执在 `local/accept/{arm64,amd64}/results.json`，归档回读在 `independent-readback.json`。远端物理 x86 主机这次离线。保留原始归档的用户可在缺库宿主上显式选 `aethc-native` 与 `jxz-native` 启动 MCP。

## 0.1.0 之后的开发快照

MCP 与编译修复的源码提交为 `84c270b`，在公开 `v0.1.0` 之后。MCP 的本地入口为 `aether-mcp --root /Volumes/WINDOWS/work/AetherLang/jxz`。包内和项目均可直接启动 `tools/mcp/aether_mcp.py`。它支持检查、定义、引用和分页符号搜索。[配置示例](docs/MCP.md) · [审计及测量](docs/UPGRADE.md#010-之后的本地-mcp-与编译审计)

工具链已按清单 SHA-256 `4afd1f42c3e98ececa0c971b8b7019c18ad944fd49f774abd8566efd3180d0d7` 原子安装。命令中的版本号仍为 0.1.0，安装清单的 `release_id` 为 `aetherlang-mcp-dev-84c270b`。验收记录位于 `/Volumes/WINDOWS/work/aetherlang-upgrade-work/mcp-cycle`。载入下方“本机重建”的环境后，可运行这组检查。

```sh
cycle="$WORK/mcp-cycle"
prefix=/Volumes/WINDOWS/work/aetherlang-toolchain/bin
python3 -B tests/mcp_protocol.py
python3 -B tests/mcp_queries.py --compiler "$prefix/aethc" --jxz "$prefix/jxz" --work-dir "$cycle/recheck-seed"
python3 -B tests/mcp_queries.py --compiler "$prefix/aethc-native" --jxz "$prefix/jxz" --work-dir "$cycle/recheck-native"
```

Windows x64 开发包 `d7f119c` 已在 RTX 4060 笔记本上通过完整原生验收，覆盖双后端自举、LSP、JXZ、MCP 与 CSV。安装目录为 `D:\AetherLang`，NTFS 分配 2,630,896 字节。新终端可直接运行 `aethc`、`jxz` 和 `aether-mcp`。需要重跑时，在 PowerShell 中执行以下命令。详细记录保存在 `WORK/mcp-cycle/win4060/d7f119c0e7dbd09ed4593a0b05b81f4e8b04a835/native-receipts.zip`。下文多平台验收表对应已发布的 0.1.0。

```powershell
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
& D:\AetherLang\Test-Native.ps1 -Clang (Get-Command clang.exe).Source -Python $python -WorkDir D:\AetherLang-work\recheck
```

## 本机重建

```sh
cd /Volumes/WINDOWS/work/AetherLang
. /Volumes/WINDOWS/work/aetherlang-upgrade-work/typed-facts-20261117/env.sh
sh scripts/build.sh llvm
python3 scripts/build_selfhost.py --seed "$CARGO_TARGET_DIR/release/aethc" \
  --work-dir "$WORK/regular-work" --output "$WORK/aethc-native"
```

完整验收同时启用 QEMU、Metal、OpenBLAS 和已安装的 CUDA-Q SDK。可选 LLVM 23 使用独立的 Cargo 产物目录。发布包默认用 LLVM 21.1。普通宿主可从 [README](README.md) 的无可选设备命令开始。

```sh
cycle="$WORK/closure-20261118"
export AETHER_TEST_QEMU=1 AETHER_TEST_METAL=1
export OPENBLAS_LIBRARY=/opt/homebrew/opt/openblas/lib/libopenblas.dylib
export AETHER_CUDAQ_BRIDGE="$cycle/quake/libaether_cudaq.dylib"
export AETHER_CUDAQ_QUAKE_PYTHON="$cycle/sdk-python"
sh scripts/test.sh llvm
LLVM_SYS_231_PREFIX=/opt/homebrew/opt/llvm CARGO_TARGET_DIR="$WORK/llvm23-kernel-quantum-20261118/opt-in-target" sh scripts/test.sh llvm23 selfhost
python3 scripts/package.py --work-dir "$WORK/rebuild-evidence" --output "$WORK/rebuild-release"
```

包输出应为新目录。Linux 打包可加 `--bundle-linux-llvm`。Windows 从解包根运行 `Test-Native.ps1`，传入 x64 Python 和 llvm-mingw UCRT Clang 的路径。

## 当前验收凭据

原始执行记录使用当时的目录名。提交身份重写的逐提交对照保存在外置卷 `closure-20261118/identity/commit-map.json`。下列路径相对 `/Volumes/WINDOWS/work/aetherlang-upgrade-work`。原始日志留在外置卷，程序、输入和测试入口随仓库交付。

| 平台或能力 | 已执行的工作 | 本地凭据 |
| --- | --- | --- |
| macOS arm64 | 稳定版完整入口、可选版本自举、安装和 SDK 模板的分步状态 | `closure-20261118/accept/6dc584cc1e/acceptance.json` |
| Linux x86-64 | 双种子、安装树、JXZ、独立 Shell、QEMU、CPU/Vulkan 实机及 236 项自举异步检查 | `closure-20261118/identity/verified/6dc584c-linux-evidence/{final-release,async-verified}.json` |
| Windows x86-64 | 发行 ZIP 在原生 Windows 上完成自举、JXZ、LSP、CSV 与 64 KiB 数组；维护者 RTX 3060 实机另有早一轮 GPU 验收 | `closure-20261118/identity/verified/6dc584c-windows/hosted-summary.json`、`closure-20261118/platforms/a24134e/windows/final-verification.json` |
| Arch Linux ARM | Xiaomi Warsaw 实机，板上自举固定点、JXZ、张量微分与 Adreno 830 Vulkan | `closure-20261118/arm64-linux/receipt.json` |
| x86-64 裸机 | 种子和自举生成的周期中断程序，LLVM 21/23 的 O0/O2 共八次 QEMU 启动 | `closure-20261118/quake/kernel-independent-review.json` |
| 参数化量子程序 | CUDA-Q SDK 通过同一 Quake 模块执行五组角度 | `closure-20261118/quake/parameterized-final.json` |

16 比特状态向量结果及 SDK 和原生计算路径见[量子运行时](docs/QUANTUM.md)。维护者已暂缓物理 8 GiB 整机余量测试。

## 0.1.0 发行存档

同版发行源码为 `6dc584cc1ef88ed37a1d60d3c5722f65be8d2b0f`。三份归档、`SHA256SUMS` 和 FileVeil 签名 TOML 位于 `closure-20261118/identity/verified/6dc584c-public`。各平台清单与五份文件的匿名下载校验位于 `closure-20261118/identity/verified/6dc584cc1ef88ed37a1d60d3c5722f65be8d2b0f/release-verification`。[0.1.0 发布页](https://github.com/J-x-Z/AetherLang/releases/tag/v0.1.0) · [报告](docs/UPGRADE.md)

0.1.0 留下的 ARM64 Linux 分发工作已在上方 0.2.0 交接中记录。
