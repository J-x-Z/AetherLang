# Profiling elementwise tensors and model inference

Run from the source root with Python 3, a self-hosted compiler, Clang
and a native POSIX clock. The default experiment needs matching
`llvm-profdata` and `llvm-cov`, a linker with both LTO modes, and a
Clang that reads the emitted LLVM IR. Set `AETHER_IR_CC` if the latter
needs a separate installation.

```sh
python3 -B tests/engineering04/profile04.py \
  --compiler "$AETHC_NATIVE" --sysroot "$PWD" --revision "$(git rev-parse HEAD)" \
  --work-dir "$OUT" --report "$OUT/profile.json"
```

Use `--variants scalar strict` for a narrower comparison. The base build
is always included. Omitting `pgo` skips instrumentation and the LLVM
profile tools. Requested variants fail on errors. The runner creates a
fresh directory, retains emitted sources, IR, vectorization logs, binaries,
profiles and results, and records commands, warnings, hashes, build costs,
individual samples and ratios in JSON.

## Local measurements

The source snapshot was `003f7fd`, with self-hosted 0.4.0-dev SHA-256
prefix `3c74c5d6a993`, Apple Clang 21 and an Apple M4 running macOS arm64.
Each of 49 combinations ran once for warmup and five times for measurement
in shuffled rounds. Each execution used a fresh process. Times below are
median milliseconds **inside** the application, excluding input, output
and process startup. Build columns show one host compile and link in
milliseconds for each application. C emission took another 14 and 74 ms,
respectively. LLVM IR emission took 9 and 70 ms.

| Variant | Tensor | FP32 | INT8 | Tensor build | Deployment build |
|---|---:|---:|---:|---:|---:|
| C O2 | 3.729 | 14.353 | 24.618 | 97 | 593 |
| Disable loop and SLP vectorization | 4.913 | 14.665 | 24.567 | 94 | 578 |
| Strict FP | 4.935 | 14.844 | 31.119 | 95 | 606 |
| Full LTO | 3.631 | 14.186 | 24.864 | 109 | 688 |
| ThinLTO | 3.609 | 14.413 | 24.607 | 109 | 777 |
| Instrumented PGO, final binary | 3.717 | 13.962 | 24.160 | 95 | 432 |
| Direct LLVM IR with host O2 | 3.735 | 14.013 | 22.419 | 87 | 487 |

PGO took **585 and 1,621 ms** including instrumented compilation, training,
profile merge and final compilation. Training used separate input
(seed 20261227, eight tensor steps and four inference rows) and never read
the measurement profiles. Timed runs excluded instrumentation. Each
application emitted a single translation unit. These data give little
reason to default to LTO or PGO here. They do not establish the tradeoff
for a large multi-object build. Changes of a few percent merit further
measurement on the target machine.

## Where time went

For 128 iterations of `x = x * factor + bias` on 256 × 256 FP64 tensors,
every output became the next input. The two public operations took
3.640–3.854 ms with compact inputs. Forcing the general cursor with
`tensor_mul_mode(a,b,false)` and `tensor_add_mode(a,b,false)` took
35.143–35.782 ms. The median ratio was **9.57×**. The default still
checks the layout and uses the general path for broadcast or strided
inputs. See [tensor layouts](TENSOR04.md).

| C O2 path | Median ms | Calls to `alloc_bytes` | Calls to `tensor_broadcast_advance` |
|---|---:|---:|---:|
| Forced cursor | 35.705 | 777 | 16,777,216 |
| Public API | 3.729 | 777 | 0 |
| Flat loops, fresh outputs | 3.701 | 777 | 0 |
| Two loops with preallocated buffers | 3.103 | 15 | 0 |
| One loop with preallocated output | 2.023 | 12 | 0 |

Counts include setup. The last three rows are benchmark controls for
disjoint fixed-size buffers. The one-loop version avoids a 512 KiB
intermediate. Reuse needs explicit lifetimes and disjoint destinations.
The public functions preserve fresh outputs.

The runner trains and exports a width-three model using
`examples/learning/train.aeth`. Deployment measures 12,000 inferences on
128 rows each, after model load, plan setup and one warmup. All variants
matched the base probabilities, checksum, calibration and clipping count
for each precision. INT8 clipped eight inputs and took longer on this
small CPU workload. Each scoring function visited 19,969,664 generated
array guards including warmup. The optimized `nn_infer` contained eight
static trap sites. Preserving the validated width across the row loop is
a candidate for reducing repeated checks.

## Interpretation and limits

- The default C build uses `-O2 -fno-fast-math -ffp-contract=off`.
  `strict` uses `-ffp-model=strict -ffp-contract=off`. The base tensor
  IR had 12 vector multiplies and 12 vector adds. Strict IR had 28
  constrained FP calls and no vector multiply or add. Each full tensor
  output matched an independent Python FP64 evaluation byte for byte.
  One-step public and single-loop probes also checked negative zero,
  separate rounding and a minimum subnormal. No non-default rounding
  modes or FP exception handlers were exercised.
- Host optimization of emitted C reduced static `llvm.memcpy` calls from
  328 to 6 for tensors and 1,996 to 27 for deployment. Coverage counts
  generated statement visits, including scalar accesses expressed as
  `__builtin_memcpy`. Neither metric measures retired copies or bytes.
  The 28 emitted instances of five generic vector functions left no
  separate definitions at O2. Inlined code can remain.
- These are host toolchain experiments. The direct IR row uses
  `--emit-llvm -O0` and lets Clang select the host target. Raw C
  compilation reported built-in declaration warnings, and the IR
  reader reported a target override. The JSON retains those diagnostics.
  No cross-target, GPU or release-wide performance claim follows.
