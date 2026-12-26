# CPU capabilities and kernel timing

Compile `runtime/composite/ac_host.c` as a **baseline** C11 translation unit. Include `ac_host.h` from C or C++. Keep optional instruction sets in separately dispatched kernels. Applying `-march=native` or AVX-512 flags to a dispatcher intended to run on older CPUs may introduce unsupported instructions before a feature check.

~~~sh
cc -std=c11 -O2 -c runtime/composite/ac_host.c -o ac_host.o
python3 -B tests/composite/host.py --work-dir "$WORK"
~~~

On an Apple Silicon Mac with Rosetta installed, add `--rosetta --cc /usr/bin/clang` to exercise the translated x86-64 process and simulated XCR0 combinations. Add `--zig "$(command -v zig)"` for Linux musl and Windows GNU object checks on arm64 and x86-64. The runner writes `host.json` in the work directory.

## Capabilities

Use `(ac_host_features() & required) == required` for every candidate. A clear bit means unsupported or unconfirmed. This is a capability check for the running process. A cross-compiler's target or the machine's model string cannot authorize a kernel.

| Bit | Feature | Bit | Feature |
| ---: | --- | ---: | --- |
| 0 | ASIMD / NEON | 8 | Arm DotProd |
| 1 | SSE2 | 9 | Arm BF16 or AVX512BF16 |
| 2 | AVX2 | 10 | Arm LSE |
| 3 | AVX512F | 11 | BMI1 |
| 4 | FMA | 12 | BMI2 |
| 5 | Arm scalar and SIMD FP16 or AVX512FP16 | 13 | F16C conversions |
| 6 | SVE | 14 | AVX |
| 7 | SVE2 | 15 | SSE4.1 |

On x86-64 the dispatcher checks CPUID leaf bounds, XSAVE and OSXSAVE before reading XCR0. AVX and its dependent features require XMM and YMM state. AVX512F and its optional FP16 and BF16 features also require opmask and both ZMM state bits. Extensions such as AVX512VL need their own checks. A kernel using them cannot infer support from AVX512F alone.

On macOS arm64 the implementation uses `sysctlbyname`. Linux arm64 uses the kernel's HWCAP and HWCAP2 values, with current thread SVE width from `PR_SVE_GET_VL` where available. Windows arm64 uses the processor flags available in the SDK and leaves unconfirmed bits clear. The library does not change vector length or enable optional state.

`ac_host_info(buf, cap)` fills a NUL-terminated JSON record. Use `char buf[AC_HOST_INFO_CAP]`. The return value counts bytes excluding NUL. Null or zero-capacity input returns -1, insufficient capacity returns -2 and both preserve the destination. `feature_bits` is numeric, `features` lists confirmed names and `architecture` identifies the process ISA. The optional `perf_levels` array exposes macOS core classes. Cache sizes use bytes. `simd_bits` is the largest confirmed fixed vector width, and `sve_bits` is separate. Missing measurements use `"unavailable"`. In particular, Linux arm64 and Windows arm64 can lack a CPU model here. Model strings are display labels, with non-printable or non-ASCII bytes replaced by `?`.

## Callback contract

`ACKernel` takes `(const void *x, const void *y, void *out, uint64_t n)`. The caller owns validation, feature checks, pointer lifetimes, allowed overlap and synchronization. `ac_host_invoke` calls a non-null function once. `ac_host_time` returns elapsed nanoseconds for exactly `reps` synchronous calls on the **same** pointers and count. Zero length is forwarded. Repeated in-place operations can change the next trial's input. Choose disjoint buffers or account for that change when comparing candidates.

The loop does no allocation, copying, setup or warm-up. A volatile function pointer keeps the indirect calls in the measured loop under link-time optimization. Elapsed time includes callback dispatch and scheduling delays. The clocks are macOS `CLOCK_UPTIME_RAW`, POSIX `CLOCK_MONOTONIC` and Windows QueryPerformanceCounter. A null kernel, zero repetitions or a clock failure yields `UINT64_MAX`. A failed final clock read can follow successful writes. A valid batch can take zero ticks. Increase repetitions before estimating throughput for tiny inputs.

## Local check

On the tested Apple M4, native arm64 reported mask 1841, a 128-byte cache line, four performance cores and six efficiency cores. The same machine under Rosetta returned mask 32770 (SSE2 and SSE4.1) and a 64-byte line. Both processes passed the guarded 8,193-element addition, exact callback count, large 64-bit length, in-place invocation and JSON capacity checks. The four Linux and Windows cross objects passed format, machine and symbol checks. Those targets were not executed.
