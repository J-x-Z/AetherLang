# AetherLang

AetherLang compiles typed programs to native executables through LLVM or C.
Use `.ath` for indentation-based Script and `.aeth` for explicit Core. Core
provides control over memory layout, ownership and C interfaces. JXZ builds
multi-package projects, runs programs and discovers tests.

The 0.3.0 source tree adds [quantum parameter scans](docs/VQPU.md#03-参数扫描与可观测量),
energy gradients, [state migration](docs/VQPU.md#在运行中换表示和设备),
[shared GPU sampling with measurement feedback](docs/VQPU.md#两种共享策略)
and bounded JSON input for Script and Core.
The published 0.2.0 archives predate these changes. Build from source or use a
verified 0.3.0 package. [Upgrade notes and measurements](docs/UPGRADE.md)

## Install a release

For GNU/Linux 0.2.0, download the r2 archive for your architecture.
[x86-64](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-x86_64-r2.tgz) · [ARM64](https://github.com/J-x-Z/AetherLang/releases/download/v0.2.0/aetherlang-v0.2.0-linux-aarch64-r2.tgz)

The release page includes checksums, manifest digests and packages for macOS
and Windows. [GitHub Releases](https://github.com/J-x-Z/AetherLang/releases/tag/v0.2.0)

On macOS and Linux, extract the archive and run the installer from the directory
containing `manifest.json`.

```sh
sh install.sh --package . --prefix "$HOME/.aetherlang" --manifest-sha256 "$MANIFEST_SHA256"
"$HOME/.aetherlang/bin/aethc-native" --version
```

Set `MANIFEST_SHA256` to the digest listed for that platform in the release
notes. Building programs requires Clang. The macOS Rust seed also requires
LLVM 21.1. The packaged Aether-written compiler and JXZ target macOS 27.0
or newer. The r2 GNU/Linux archives package LLVM and its dependencies, including
libedit, libxml2 and ICU, in a private `lib/` directory. They require the host
ELF loader, glibc 2.39 or later, and a C++ runtime providing `GLIBCXX_3.4.30`
and `CXXABI_1.3.13`. The original 0.2.0 GNU/Linux archives still require
Ubuntu-compatible libraries such as `libedit.so.2` and `libxml2.so.2`.
Windows ships
the self-hosted compiler and JXZ. Extract the ZIP and run the PowerShell
validation command in the installation section below.

## Build from source

On macOS or Linux, install the pinned Rust toolchain and Clang. The Rust LLVM
backend defaults to LLVM 21.1. Set `LLVM_SYS_211_PREFIX` if needed. `CARGO_TARGET_DIR`
and `TMPDIR` can point to an external volume.

```sh
sh scripts/build.sh llvm
build="${CARGO_TARGET_DIR:-target}"
seed="$build/release/aethc"
python3 scripts/build_selfhost.py --seed "$seed" --work-dir "$build/selfhost" --output "$build/aethc-native"

"$build/aethc-native" build tests/regressions/script/compute.ath --sysroot . -O2 -o "$build/squares"
"$build/squares"
# 338350
# 25
```

The self-hosted compiler is written in Aether. This build checks that two
consecutive generations emit byte-identical C and byte-identical LLVM IR for
the full compiler entry. Clang compiles or assembles the output and the host
linker produces the executable. The Rust compiler also supplies cross-target,
inline assembly and vector facilities. The self-hosted compiler supports typed
atomics, memory fences and volatile access. Build a C-only seed with
`sh scripts/build.sh c`. [Capabilities](docs/FEATURES.md) · [Bootstrap](docs/BOOTSTRAP.md)

To opt into LLVM 23.1 for the Rust seed, run `sh scripts/build.sh llvm23`. For a local POSIX package built with the same SDK, pass `--llvm-feature llvm23` to `scripts/package.py`.
Use a separate `CARGO_TARGET_DIR` to keep both executables. Set
`LLVM_SYS_231_PREFIX` when autodetection needs a path. Use Clang 23 to read
textual IR emitted by that seed. The stable packages use LLVM 21.
[Measurements and compatibility](docs/UPGRADE.md#llvm-21-与-23-的迁移决定)

## Query code from an AI client

The toolchain includes an `aether-mcp --root PROJECT` stdio server for project checks,
definitions, references and paged symbol search. It accepts both Script and
Core and uses JXZ to resolve project dependencies. With the original Linux
0.2.0 archive on a distribution missing the Rust seed's dependencies, select
the self-hosted tools. This configuration passed on Arch Linux ARM:

```sh
bin="$HOME/.aetherlang/bin"
"$bin/aether-mcp" --root "$PWD" --compiler "$bin/aethc-native" --jxz "$bin/jxz-native"
```

[MCP client configuration and queries](docs/MCP.md)

## Work with data in the terminal

The streaming regression example reads a file or stdin, selects two named
columns and writes a JSON record to stdout.

```sh
"$build/aethc-native" build examples/analysis/regress.aeth --sysroot . -O2 -o "$build/regress"
printf 'time,value\n1,3\n2,5\n3,7\n' | "$build/regress" - time value
```

This gives three complete pairs, sample covariance 2, slope 2, intercept 1 and
R² within floating-point rounding of 1. The program handles quoted fields, embedded newlines and missing pairs.
Malformed records and a constant predictor return an error. An independent
test checks the floating-point results using exact rational arithmetic. Both
the parser and statistics routines can be imported into other programs.
[Analysis source](examples/analysis/regress.aeth) · [Tests](tests/terminal_stats.py)

For MATLAB-style work, the library includes dense tensors, matrix multiplication,
views, matrix-chain planning and low-rank decomposition. Reverse-mode
differentiation, finite-difference checks and a gradient-descent workload are
available. For R- and Python-style batch jobs, native programs handle streaming
data, statistics, files, subprocesses and exit status. Interactive notebooks,
a general statistical-model library, dataframe interoperability and plotting
remain gaps for users of those ecosystems. [Numerical API](docs/MATH.md) ·
[Computational workloads](tests/regressions/compute)

## Interactive applications

The [panel replay](examples/upgrade/panel_events.aeth) rotates a 3D surface,
projects rays into logical pixels and rejects late input after a slot is reused.
It reuses a fixed frame arena for 240 frames. The program exits with zero when
each hit and miss matches the expected result. No display server is required.

```sh
"$build/aethc-native" build examples/upgrade/panel_events.aeth --sysroot . --backend llvm -O2 -o "$build/panels"
"$build/panels"
```

The [fixed-step loop](examples/upgrade/fixed_step.aeth) and
[host frame API](examples/upgrade/viewport_frame.h) separate simulation time,
input mapping and redraw regions. The host supplies clocks, rendering and
presentation. [Memory and event lifetimes](docs/LANGUAGE.md#43-帧存储和事件路由)

## From a circuit to a measurement

With a 0.3.0 package on `PATH`, run these commands from the repository root
or the installed package directory. The CPU example works without a GPU SDK.

```sh
work=$(mktemp -d)
jxz qisa build examples/vqpu/two_spin.aeth "$work/two.aqi" 0.1 0.3
jxz qisa observe cpu "$work/two.aqi" examples/vqpu/two_spin.json
jxz qisa build examples/vqpu/bell_service.aeth "$work/bell.aqi"
aethc build examples/vqpu/shot_parity.ath -O2 -o "$work/parity"
jxz qisa sample --json blocks "$work/bell.aqi" 4096 731 6 7 1 | "$work/parity"
```

The scan returns one weighted energy, five term values and two derivatives per
row. The final command estimates parity from a histogram and prints `1`.
Use `metal` or `vulkan` in place of `cpu` and `blocks` with a matching provider
and device kernels. To share unaffected parts of a state across shots, run
`jxz qisa sample --json vulkan-branch "$work/bell.aqi" 4096 731 6 7 1`
or select `metal-branch`. This mode accepts forward-only programs with at
most 10 qubits per connected component and up to 1,024 instructions.
An unavailable device returns an error. See the
[execution contract](docs/VQPU.md) for budgets and explicit library paths.

## Systems, quantum simulation and project tools

- **Systems.** Fixed-size values, raw pointers, checked references, `own T`
  with typed destructors, packed structs, unions and C linkage are exercised in
  native programs. The self-hosted LLVM backend can emit x86-64 and AArch64
  freestanding objects. The [device service agent](docs/DEVICE_KERNEL.md)
  runs on both architectures under QEMU. The x86-64 timer test samples
  ordinary Aether work at O0 and O2.
  Structs can pass by value between Aether and independently compiled C in
  either direction on Apple arm64, x86-64 System V and Windows x64.
  The persistent accumulator reads commands, writes a journal and closes its
  resources. [Example source](examples/upgrade/accumulator.aeth)
- **Accelerators.** Aether code owns tensor shapes, budgets, operator scheduling
  and resource lifetimes. Compute providers have run on CPU, Apple Metal and
  Vulkan on NVIDIA, AMD Radeon and Qualcomm Adreno devices. On Arch Linux ARM, the self-hosted
  compiler rebuilt itself and compiled programs that ran on an Adreno 830. Callers select a device and receive
  errors for unsupported operations or allocation failures.
- **Quantum simulation.** An fp64 state-vector reference and an fp32 simulator
  using the compute queue run Aether circuits. The separate CUDA-Q SDK bridge
  supports QPP and NVIDIA environments and exports validated circuits as Quake MLIR.
  Reusable Aether circuit templates can bind shared rotation parameters or export
  them as scalar `f64` parameters in Quake. CUDA-Q can load one exported module
  and execute it with successive sets of angles. Metal and Adreno use Aether's own
  simulator. On Apple M4, AMD Radeon Vega and Adreno 750, C and LLVM builds
  both ran a 16-qubit circuit with GPU gate multiplication and host-side
  readout. Each checked all 65,536 amplitudes, ordered marginal probabilities
  and a parameter-shift gradient. [Quantum API and device results](docs/QUANTUM.md)
- **Resident simulation from source.** [QISA programs](docs/VQPU.md) keep state,
  measurement and feedback on the device between submissions. C and LLVM
  host builds passed the 22-qubit [full-state checks](docs/VQPU_UPGRADE.md#跨设备验收)
  on Apple M4, NVIDIA RTX 3060 Laptop, AMD Radeon, and Qualcomm Adreno 750 and 830.
  The separate CUDA-Q 0.17 adapter ran cuStateVec FP64 and cuStabilizer on
  NVIDIA Linux. These are classical simulations. The 0.3.0
  tools can [transfer paused FP32 batches](docs/VQPU.md#跨进程与跨物理-gpu-的检查点)
  between compatible devices. Vulkan [device selection](docs/VQPU.md#选择-vulkan-物理设备)
  uses capabilities and optional vendor, device and index filters. Results are
  specific to the tested hardware and drivers.
  [Android arm64 Core and JXZ](docs/VQPU.md#android-arm64-日用工具) ·
  [Measurements and limits](docs/VQPU_UPGRADE.md#030-多机验收)
- **Project tools.** JXZ checks, builds, runs and tests projects with local or
  locked registry dependencies and preserves child failures. The compiler has
  JSON diagnostics, a symbol index and a stdio language server for unsaved
  buffers and imports. [JXZ usage](jxz/README.md)

## Reproduce the release

```sh
sh scripts/test.sh llvm
python3 scripts/package.py --work-dir "$build/package-evidence" --output "$build/local-release"
sh install.sh --package "$build/local-release" --prefix "$HOME/.aetherlang" --manifest-sha256 "$MANIFEST_SHA256"
```

Set `MANIFEST_SHA256` to the hash printed by the package command. A POSIX release
contains `aethc` (Rust seed), `aethc-native` (Aether), their JXZ executables and
the standard library. On GNU/Linux, install `patchelf` on the build host to use
`--bundle-linux-llvm`. The release workflow loads the dependencies after moving
the installation and checks which files the loader actually selected. The
installer verifies file checksums and switches versions atomically.
Use the archive matching your operating system and CPU architecture.
The Windows x86-64 bundle runs on Windows 11 with llvm-mingw UCRT Clang.
Its PowerShell entry verifies the files, compiles another generation of the
compiler with both backends, and exercises JXZ, the language server, the MCP
server and CSV statistics. From the extracted bundle run:

```powershell
.\Test-Native.ps1 -Clang 'C:\Tools\llvm-mingw\bin\clang.exe' -Python python -WorkDir '.\native-results'
```

[Upgrade results](docs/UPGRADE.md) · [Engineering handoff](HANDOFF.md)

AetherLang is distributed under the [Apache License 2.0](LICENSE).
