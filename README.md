# AetherLang

[简体中文](README.zh-CN.md) · [Download 0.3.3](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3) · [Examples](examples) · [Language features](docs/FEATURES.md) · [JXZ](jxz/README.md)

**0.4.1 from source**　[Native tests and setup](docs/CONSOLIDATION041.md#日用验收) · [Security checks and limits](docs/SECURITY041.md)

The 0.4.1 compiler and JXZ were tested as daily tools on Apple silicon, x86-64 Linux and [Windows x64](docs/CONSOLIDATION041.md#windows-041-日用复验). On macOS and Linux, run `aether04 --toolchain` to see the selected LLVM and CPU. JXZ supports native sampling and observables on [CUDA, Metal and Vulkan](docs/DEVICE_KERNEL.md).

The [engineering guide (Chinese)](docs/ENGINEERING04.md) covers bootstrapping from a Rust seed with just the C backend, local contract checking, incremental workspaces, and offline model training. The [capability matrix](docs/results/engineering04/matrix.json) lists the tested platforms and limits. Downloads below are for stable 0.3.3.

The [0.4 graphics kit](docs/GFX_SDK.md) includes a frame graph compiler, CPU / Metal / Vulkan image kernels, and an embeddable Metal render pass. See the [M4 measurements](docs/GFX.md) and [Cocoa-Way integration guide](docs/COCOA_WAY_3.md).

The [Systems SDK](docs/SYSTEMS.md) generates virtual devices and binary protocols, processes split and packed VirtIO queues, and checks shared-memory ownership. Link individual archives from C, C++, Rust or Swift. The [systems guide](docs/COCOA_WAY_SYSTEMS.md) covers host responsibilities and measured workloads.

AetherLang compiles typed programs to native executables through LLVM or C.
Write a command-line tool in **Script** (`.ath`), use **Core** (`.aeth`) for
explicit memory layout and C interfaces, or compile a quantum circuit for
the bundled CPU and GPU simulators. Native programs in both syntaxes share a type checker.

**Run an example** — [Download the offline pages](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-offline.zip), extract the archive
and open `mote.html`, `lab.html` or `fit.html` in a browser. The simulations and fitting
run locally. Visitors need no toolchain. Use the [static site bundle](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-web.zip)
to host the same examples. Desktop kits include `aether-web` for building your own apps.
[Examples](examples/web) · [Build and embedding guide in Chinese](docs/WEB.md) · [0.3.2 device results](docs/results/web-release-0.3.2.json)

## Implementation and examples by language

![Source bytes excluding tests. AetherLang 51.8%, Rust 26.0%, C / C++ / Obj-C 9.0%, Python 7.9%, JS / TS 2.3%, Other 3.0%](docs/assets/source-mix.svg)

**AetherLang accounts for 51.8%** of these bytes across 522 Core and 6 Script files.
The [self-hosted compiler](src_aether/core) contains 103 of those Core files.
The [Rust seed](src) builds the first generation. The compiler then
[rebuilds itself and checks for a fixed point](scripts/build_selfhost.py).

GitHub's language bar does not list `.aeth` and `.ath` separately.
This chart counts them directly and excludes test directories for every language.
Python used for builds, MCP and the runtime still counts.

<details>
<summary>Counting method and full breakdown</summary>

Snapshot `301bc55495ffb2b132dd8fdfd1a46b5683084596`. We use the Git blob sizes from
`git ls-tree -rl --full-tree` for the paths and suffixes below. We exclude
`tests/`, `jxz/tests/` and six drivers under `scripts/` (`test_build_paths.py`, `validate.py`, `validate_windows.py`, `benchmark.py`, `benchmark_host.py`, `measure_service.py`).
Each path counts once. Symlinks contribute only the stored link text.
The denominator is **6,874,756 bytes across 954 files**. Percentages are rounded independently.
Including tests, AetherLang accounts for 38.6% of the bytes under the same suffix and path rules.

| Language | Extensions or paths | Files | Bytes | Share |
| --- | --- | ---: | ---: | ---: |
| AetherLang | `.aeth` `.ath` | 528 | 3,564,128 | 51.8% |
| Rust | `.rs` | 132 | 1,784,278 | 26.0% |
| C / C++ / Obj-C | `.c` `.h` `.cpp` `.m` | 133 | 615,476 | 9.0% |
| Python | `.py` `scripts/aether-web` `tools/mcp/aether-mcp` `tools/verify/aether-verify` | 63 | 543,797 | 7.9% |
| JS / TS | `.js` `.mjs` `.cjs` `.ts` | 20 | 160,281 | 2.3% |
| Other | `.sh` `.ps1` `.cmd` `.jq` `.S` `.s` `.inc` `.ld` `.comp` `.hlsl` `.wgsl` `.qasm` `.html` `.css` `.swift` `.cmake` `.modulemap` `scripts/aether-cc` `scripts/aether-ir` `scripts/aether-opt` `scripts/aether-verify` `scripts/aether04` `src/host_abi.def` | 78 | 206,796 | 3.0% |

</details>

## Try a program

Save this as `squares.ath`. Script uses indentation and infers local types.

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

Add `--backend c` to compile through C. Use `--emit-llvm` or `--emit-c`
to inspect the generated code. On Windows, name the executable `squares.exe`.

## Install 0.3.3

Choose an archive and compare its SHA-256 with [SHA256SUMS](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/SHA256SUMS)
before extracting it. The [release notes](https://github.com/J-x-Z/AetherLang/releases/tag/v0.3.3)
list the exact runtime requirements and manifest hashes. Building native
programs needs Clang, a linker and a C runtime.

| Host | Download | Toolchain and optional GPU support |
| --- | --- | --- |
| macOS 27+ on Apple silicon | [arm64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-macos-arm64.tar.gz) | Includes private LLVM 21, zstd and MoltenVK libraries. Supports Metal and Vulkan. |
| GNU/Linux | [x86-64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-linux-x86_64.tgz) · [arm64](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-linux-aarch64.tgz) | Private LLVM 21 libraries. Use a compatible glibc and libstdc++. Vulkan needs a loader and a device driver. |
| Windows x64 | [ZIP](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-windows-x86_64.zip) | Self-hosted compiler and JXZ. Use llvm-mingw UCRT. Vulkan is optional. |
| Android arm64 | [Termux / shell](https://github.com/J-x-Z/AetherLang/releases/download/v0.3.3/aetherlang-v0.3.3-android-arm64.tgz) | Self-hosted tools and Vulkan. Install Clang in Termux to link programs. |

**macOS and Linux** — Run the installer from the extracted directory. It requires Python 3.
It checks the files and switches `bin` to the new version together with its standard library.

```sh
sh install.sh --package . --prefix "$HOME/.aetherlang"
export PATH="$HOME/.aetherlang/bin:$PATH"
aethc --version
jxz --version
```

The macOS and Linux packages also provide `aethc-native`, the compiler written in Aether.
Run `export AETHC=aethc-native` to use it with JXZ.

**Windows** — Keep the extracted files together. Add the directory containing
`aethc.exe` and the llvm-mingw `bin` directory to `PATH`. See `README-WINDOWS.md`
in the ZIP for the PowerShell validation suite.

**Android** — In the extracted directory, run the following as your Termux user.
The installer expects the digest of the inner file list. [Android setup](docs/VQPU.md#android-arm64-日用工具)

```sh
sh install_android.sh "$HOME/.local" "$(sha256sum SHA256SUMS | cut -d' ' -f1)"
export PATH="$HOME/.local/bin:$PATH"
aethc --version
```

### Native simulation in 0.3.3

From the extracted package root with its commands on PATH, run the included feedback circuit and inspect the native worker.

```sh
aether-qplugins query native
aether-qplugins run native examples/math/native.json --binary counts.u64
jxz qisa build examples/math/phase.aeth phase.aqi 0.7 0.2
jxz qisa fold-bound phase.aqi folded.aqi
jxz equiv unitary phase.aqi folded.aqi absolute
jxz qisa schedule run cpu folded.aqi fp32 state.f32 --checksum sha256
```

The first file contains four little-endian 64-bit counts, [2098, 1998, 0, 0]. The second holds four interleaved complex FP32 amplitudes at the first suspension. These commands work without Python. The [math guide](docs/MATH_UPGRADE.md) explains calibration, GPU choices and error bounds.

## Reproducible builds and encrypted data

JXZ can fetch a [signed dependency graph](jxz/README.md)
and rebuild it offline with `--frozen`. Downloaded packages that link native
objects now require an approved manifest digest. For release builds,
`jxz build --release --strip` removes private symbols at link time.

The [asset guide](docs/SECURITY.md) and [two-spin example](examples/security/protected_aqi.aeth)
show how to encrypt a data file for an ML-KEM-768 recipient and verify its
content before use. This optional feature needs OpenSSL with ML-KEM CMS
support. On macOS use Homebrew `openssl@4` or `openssl@3.6` and the matching
libcrypto. The built-in pin works without FileVeil.

The [0.3.3 verification record](docs/results/security-release-0.3.3.json) includes
asset rejection cases, repeat-build comparisons and per-platform results.

## Start a project

`jxz init` writes `Jxz.toml` and a Core entry point in the **current directory**.

```sh
mkdir hello && cd hello
jxz init hello
jxz check
jxz run
# Hello, AetherLang!
```

Add programs under `tests/test_*.aeth` and run `jxz test`. A nonzero exit
status fails a test. [Project layout, dependencies and cross-compilation](jxz/README.md)

## Run a circuit, then analyze its measurements

The [Bell example](examples/vqpu/bell_service.aeth) prepares two entangled
qubits. A message on channel 7 selects the measurement basis. The individual
measurements vary, but the two answers should always agree.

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

On macOS or Linux, run this in a writable directory. The CPU path needs no GPU SDK.

```sh
src="$HOME/.aetherlang/bin/examples/vqpu"
jxz qisa build "$src/bell_service.aeth" bell.aqi
jxz qisa sample --json blocks bell.aqi 4096 731 6 7 1 > shots.json
aethc-native build "$src/shot_parity.ath" -O2 -o parity
./parity < shots.json
# 1
```

With 4,096 shots and seed 731 the histogram is `[2098, 0, 0, 1998]`.
Mask `6` selects classical bits 1 and 2. The final `7 1` supplies the channel
and reply. The [Script reader](examples/vqpu/shot_parity.ath) checks the
histogram and calculates parity.

For GPU sampling, replace `blocks` with `metal-branch` or `vulkan-branch`.
These modes share state across shots of forward-only circuits with up to
10 qubits per connected component and 1,024 instructions. Other simulators have
different limits. An unavailable GPU returns an error. [Simulator selection and budgets](docs/VQPU.md)

## Explore the libraries and tools

| Task | Start here |
| --- | --- |
| Manage memory and call C | [Ownership, layouts and FFI](docs/FEATURES.md) · [Journaled service](examples/upgrade/accumulator.aeth) · [Freestanding kernels](docs/DEVICE_KERNEL.md) |
| Process data | [Streaming CSV regression](examples/analysis/regress.aeth) · [Tensors and differentiation](docs/MATH.md) |
| Run an event loop | [Fixed timesteps](examples/upgrade/fixed_step.aeth) · [Input replay and frame arenas](examples/upgrade/panel_events.aeth) |
| Simulate quantum programs | [Parameter scans and gradients](docs/VQPU.md#03-参数扫描与可观测量) · [Optional engines](docs/QUANTUM_PLUGINS.md) · [Device measurements](docs/VQPU_UPGRADE.md) |
| Connect an editor or AI client | [Language server and JSON diagnostics](docs/FEATURES.md) · [Read-only MCP project queries](docs/MCP.md) |

## Build from source

Start on macOS or Linux with the [pinned Rust toolchain](rust-toolchain.toml),
Clang and a POSIX shell. Build a C-only seed from this checkout. The self-host
then emits LLVM IR, checks two generations of output and runs a local quantum
simulation. This path needs neither Python nor an LLVM development kit.
Use a fresh SDK directory.

```sh
sh scripts/build.sh c
build="$(cd "${CARGO_TARGET_DIR:-target}" && pwd -P)"
AETHC_SEED="$build/release/aethc" AETHER_SEED_BACKEND=c \
  sh scripts/build_native_sdk.sh "$build/math-sdk"
export PATH="$build/math-sdk/bin:$PATH"
aether-qplugins run native examples/math/native.json --binary "$build/math-sdk/counts.u64"
od -An -t u8 "$build/math-sdk/counts.u64"
```

The 0.3.3 archives also include these commands. See the
[math, equivalence and scheduling guide](docs/MATH_UPGRADE.md).
The release installer, MCP and some optional SDK integrations still use Python.

The optional [browser development page](tools/web-studio/README.md) builds from the current source tree. It compiles Core and Script locally in a Worker and ships separately from the v0.3.3 examples.

### Build the Rust seed

On macOS or Linux use the [pinned Rust toolchain](rust-toolchain.toml), Python 3
and an LLVM 23.1 developer installation with matching `clang` and `llvm-config`.
If needed, set `AETHER_LLVM_PREFIX` to its installation root. The Clang driver
below keeps both bootstrap generations on LLVM 23.

```sh
sh scripts/build.sh llvm23
build="${CARGO_TARGET_DIR:-target}"
CC="$PWD/scripts/aether-cc" AETHER_LLVM_VERSION=23 \
python3 scripts/build_selfhost.py --seed "$build/release/aethc" \
  --work-dir "$build/selfhost" --output "$build/aethc-native"
sh scripts/test.sh llvm23
```

The [bootstrap](docs/BOOTSTRAP.md) compares the C and LLVM IR emitted by
two consecutive generations of the Aether compiler. The build and test scripts
also accept `llvm22`, `llvm21` and `c`. Their legacy `llvm` argument selects LLVM 21.
With no argument or project pin, they try 23, 22 and 21 in order.
[Upgrade notes](docs/UPGRADE.md)

[Apache License 2.0](LICENSE)
