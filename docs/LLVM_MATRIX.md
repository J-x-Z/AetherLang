# LLVM 21, 22 and 23 on macOS arm64

Build the native compiler and Jxz once. Use an empty work directory. The runner uses the repository's pinned Clang driver and requires each LLVM prefix to include Clang, opt and llvm-dwarfdump. Choose a CPU supported by the machine and all three Clang versions.

~~~sh
export SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
python3 -B tests/engineering04/llvm_matrix.py \
  --compiler "$AETHC" --jxz "$JXZ" --cpu apple-m4 \
  --llvm /opt/homebrew/opt/llvm@21 --llvm /opt/homebrew/opt/llvm@22 \
  --llvm "$LLVM23" --work-dir "$WORK"
~~~

The runner records compiler and source hashes, commands, environment, size, status, warnings, time and maximum RSS in `matrix.json`. Each completed prefix also has a `report.json`. `driver.txt` contains the driver's `-###` probe with the resolved Clang path, CPU and target. The test checks the selected compiler version, resolved cc1 and the C harness's `__clang_version__`. The host cases use `-O2` with the LLVM backend. Jxz runs at its normal project defaults in a fresh project per version. Both cross targets omit the host CPU override.

## Checks

- Aether Core kernels convert RGBA/BGRA byte order, evaluate two forms of `0.75*x+y`, copy unaligned bytes, and sum `sqrt(x²+1)` in double precision. The C host uses separate reference loops with contraction disabled, compares floating-point bits and checks the output boundary. Inputs include zero length, vector tails, and 65,539 elements. Two pthreads split disjoint output slices of the same pixel kernel. Their creation and joins are timed once per batch.
- The script case checks Unicode identifiers, grouped expressions and exact UTF-8 output. The FFI case checks integer and float promotion through variadic libc calls and a temporary file. A generic async program verifies captured values, an aggregate and repeated pending/ready transitions. Its `-g` object must contain DWARF info and line sections, pass `llvm-dwarfdump --verify`, link and run.
- `opt -passes=verify` checks the optimized IR. `core.ll` and `core.s` retain the IR and disassembly. Opcode hashes cover mnemonics only. Inspect the saved operands and branches before attributing a change to a transformation. Cross checks validate the architecture, format and function name of x86-64 Linux ELF and ARM64 Windows COFF objects. They do not execute guest code.
- The three-module Jxz program calls a generic identity and a function from another module. A full build precedes a cold incremental build, an unchanged build, and a single change to the number returned by one function. All four executables must print the expected value (42, 42, 42, 41). Each incremental build uses one job and links even on a complete cache hit. The runner checks every reported unit and keeps each `jxz_*.log`.

## Measurement boundaries

Each toolchain runs serially. `samples.csv` holds the Clang version, CSV header, raw trials and a final check record. The timed section excludes initialization and verification. One warm-up batch is followed by 11 rotated samples of 24 calls per operation. Copy uses bytes, the other rates use elements. These are small, repeatedly accessed buffers. Copy throughput here describes cache-resident work. The startup case times a subprocess launch through exit with no kernel work, once after linking and nine more times. It includes process creation and the Python caller's wait.

Wall times include `/usr/bin/time -l`, child creation and file system delays. RSS is the reported maximum in bytes, without summing concurrent processes. Build, first launch and cross compile times are single observations. Disk contention, file verification and thermal state can dominate these measurements. Do not use one such sample as a release threshold.

After the first pass, `recheck.json` records rotations of the linked programs in both directions. With three versions, each runs in every position twice. The runner checks their hashes and output and repeats only the small Core object build in reverse order. This repeated object must match the original byte for byte.

## Local observation on Apple M4

The test used one `aethc-native` (SHA-256 prefix `6698c86b6fc3`), one `jxz-native` (`3c32ac15e8fa`) and macOS SDK 27.0. All three produced matching values. Each incremental sequence compiled 5, 0 and 1 units. The optimized IR had the same layout and `arm64-apple-macosx27.0.0` triple. The host builds all reported Clang's module target override warning.

| Metric | 21.1.8 | 22.1.8 | 23.1.8 |
| --- | ---: | ---: | ---: |
| Core object, first / repeat (ms) | 577.8 / 176.0 | 612.8 / 334.1 | 51744.6 / 235.2 |
| Core object, first maximum RSS (MiB) | 44.86 | 46.12 | 59.56 |
| Core object / executable (bytes) | 2120 / 34472 | 2128 / 34472 | 2120 / 34472 |
| Core executable, first / warm median launch (ms) | 350.0 / 1.96 | 358.2 / 1.89 | 349.4 / 1.97 |
| Harness with all checks (ms) | 24.41 | 24.81 | 24.92 |
| Harness maximum RSS (MiB) | 2.77 | 2.75 | 2.75 |
| Jxz full build (ms) | 3648 | 1234 | 305 |
| Jxz incremental cold / unchanged / edit (ms) | 4599 / 6716 / 1907 | 8797 / 7512 / 1758 | 953 / 479 / 938 |
| Optimized debug object (bytes) | 11848 | 12120 | 9448 |

Disk activity varied sharply. The LLVM 23 installation was on external storage, where even the first timed `clang --version` took 4.77 seconds. The repeat built exactly the same object in 235 ms. These observations cannot establish a compiler speed ranking.

The following rates are the median of the six run medians, in ns per element or byte. Parentheses show the range of run medians.

| Kernel | 21.1.8 | 22.1.8 | 23.1.8 |
| --- | ---: | ---: | ---: |
| Pixels | 0.10216 (0.09992–0.11054) | 0.10425 (0.10010–0.11279) | 0.10159 (0.09989–0.11073) |
| Float loop | 0.09535 (0.09393–0.10236) | 0.09878 (0.09383–0.10527) | 0.09506 (0.09383–0.10400) |
| Explicit SIMD | 0.09808 (0.09406–0.10418) | 0.09973 (0.09404–0.10522) | 0.09650 (0.09478–0.10368) |
| Copy per byte | 0.01676 (0.01618–0.01795) | 0.01741 (0.01622–0.01868) | 0.01688 (0.01621–0.01796) |
| Double square root and sum | 0.50941 (0.50317–0.54770) | 0.52877 (0.50664–0.56815) | 0.51138 (0.50813–0.55221) |
| Two-thread pixels | 0.07396 (0.06784–0.07534) | 0.07483 (0.07322–0.07775) | 0.07400 (0.06922–0.07764) |

The scalar float source auto-vectorized to `<4 x float>` and `fmul.4s` / `fadd.4s` in every build. The pixel and byte-copy functions had 85 and 45 static instructions in all versions. LLVM 23 combined the size and alias tests using `cmn` and `ccmp`. The copy loop still used two `ldp` and two `stp` instructions per 64 bytes. Its initial 23 vs 21 medians were 0.01757 vs 0.01636 ns/byte. The gap narrowed on rotation and the ranges overlap. This run gives no clear evidence of a sustained slowdown.

For generated virtual-device code, [the dispatch experiment](MMIO_DISPATCH.md) records the earlier device model and checked C, Rust and Direct IR comparisons separately. These CPU measurements do not cover GPU execution or compiler self-hosting.
