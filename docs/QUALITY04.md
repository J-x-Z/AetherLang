# Focused quality checks

Run from the repository root with the Rust seed and a self-hosted compiler
built from the source under test. The command uses Python 3, Clang, POSIX
threads and the local LLVM tools. It does not run Cargo, contact a service
or require a GPU.

```sh
python3 -B tests/engineering04/quality.py \
  --seed-compiler "$AETHC_SEED" --compiler "$AETHC_NATIVE" --sysroot "$PWD" \
  --work-dir "$OUT" --report "$OUT/quality.json" \
  --reference-compiler "$REFERENCE" --opt "$LLVM_PREFIX/bin/opt"
```

The combined `python3 -B scripts/engineering04.py quality` profile accepts the
same reference and ratio. For the local 0.4 comparison the reference is
the native compiler from `70280e7`. Run with `--reference-compiler "$REFERENCE"
--max-slowdown 1.20`. The limit was set on the separate calibration input
(seed 20261225, 2,048 terms). The measured gate uses seed 20261226. Both
operations must independently stay within the limit. It is a local
regression threshold, not a cross-machine performance guarantee.

- `--reference-compiler` is optional. With it, the runner alternates the two
  compilers on the same generated input. Add `--max-slowdown FACTOR` to fail
  when either candidate/reference median exceeds that factor. Without a
  threshold the runner records timings only.
- `--opt` selects the IR verifier. Discovery also checks `PATH` and
  `LLVM_SYS_211_PREFIX`. Use matching `llvm-profdata` and `llvm-cov` for
  Clang. Missing optional tools and unavailable TSan runs are listed under
  `blocked`. Check this list as well as the exit status. Failed stages exit
  nonzero.
- `--seed 20261226 --rounds 32` are the defaults. The runner retains the
  corpus, digests, tool versions, commands, profiles and JSON report in a
  fresh subdirectory. A reproducible input failure gets `original.*`,
  `minimum.*`, `failure.json` and `replay.py`. Run `python3 -B replay.py` in
  that folder with the recorded executables in place. Exit zero means the
  recorded failure recurred. The reducer preserves the observed failure
  class. `one_byte_minimal` requires a complete deletion pass. It does not
  imply a globally shortest input. Oracle failures and timeouts keep the
  original input.

## Local evidence

On macOS arm64 with Apple Clang 21 and LLVM 21.1.8, the runner in `faaa26e`
tested the source snapshot `7d89244` with seed SHA-256 prefix `38e1cdc9e288`
and self-hosted prefix `3c74c5d6a993`. All eight stages passed. The previous
seed rejected a valid tail expression under a literal condition. Reduction
of a 194-byte input produced the 28-byte `literal_tail.aeth` regression.
Both updated compilers accept it.

The default run checked 43 Core and Script inputs, two invalid IR controls,
66 ANM1 inputs, 58 QISA images and 32 FIFO traces. Each of 256 deterministic
integer examples matched the Python result on both compilers and both C
and LLVM paths. The decoder tests include a separate ANM1 writer and FP64
payload comparison, checkpoint state, unaligned input, QISA verification
and re-encoding. Arbitrary mutations check for clean handling. Structured
cases also have an expected acceptance result.

ASan and UBSan instrument generated C. The LLVM path uses verification and
execution. A separate ThreadSanitizer run exercised two synchronized host
workers, 896 completions, 128 cancellations and 1,024 releases.

| Instrumented unit | Functions hit | Branches hit | Lines hit |
| --- | ---: | ---: | ---: |
| Compiler | 311 / 822 | 4,108 / 16,946 | 69,971 / 278,247 |
| Decoders and FIFO | 64 / 324 | 643 / 1,176 | 13,165 / 71,346 |
| Task queue | 36 / 67 | 222 / 376 | 5,837 / 10,540 |
| Workers and host adapter | 36 / 96 | 143 / 399 | 3,184 / 7,615 |

These are Clang coverage counts for physical generated C, including `#line`
directives, and the linked host adapter. They do not measure the entire
repository or the original Aether source lines. The report retains warnings
about C library declarations and the host IR target triple.

On a 120,503-byte generated input, the five-run medians after one warm-up
were 5.974 ms for `check` and 52.794 ms for `--emit-llvm -O0`. The `70280e7`
reference took 7.676 ms and 53.741 ms respectively. These wall times include
process startup. This run applied no performance threshold.
