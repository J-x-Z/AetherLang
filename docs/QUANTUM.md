# Quantum and accelerator boundary

For resident QISA execution see the [vQPU guide](VQPU.md) and
[22-qubit hardware results](VQPU_UPGRADE.md#跨设备验收).
The 16-qubit checks below cover the earlier compute-queue API.

`stdlib/quantum.aeth` owns circuit construction, gate validation, a complex128
CPU state-vector simulator, Pauli expectations and parameter-shift derivatives.
H/X/Y/Z/Rx/Ry/Rz/CX/CZ/SWAP compose normally; qubit q is bit q of the amplitude
index. Large finite rotation angles use a separate same-axis shift rotation so
adding pi/2 cannot vanish through floating-point rounding. The reference state
allocator has a caller budget and a 24-qubit hard ceiling (256 MiB for amplitudes).

`stdlib/quantum_cudaq.aeth` is an optional adapter to NVIDIA's CUDA-Q SDK.
Aether builds the circuit and runs the classical optimizer. Its version 1 C ABI
sends gate records to a C++ adapter, which creates an SDK kernel, applies the
requested gates and invokes `cudaq::get_state`. The adapter requires fp64,
copies amplitudes into an Aether-owned host buffer and returns the SDK state's
original CPU/GPU placement. Calls are serialized and SDK exceptions become
`Result` errors. The interface covers pure-state simulation for the ten gates
above. Arbitrary CUDA-Q kernels, physical QPU submission and multi-GPU
selection are outside this interface. [CUDA-Q dynamic kernel builder](https://nvidia.github.io/cuda-quantum/latest/specification/cudaq/dynamic_kernels.html)

| Host and device | Execution path | Verified workload |
| --- | --- | --- |
| macOS arm64, Apple M4 CPU | CUDA-Q qpp, fp64 | Mixed circuits and a 16-qubit, 65,536-amplitude comparison, `on_gpu=0` |
| Linux x86_64, RTX 3060 Laptop GPU | CUDA-Q cuStateVec, fp64 | Eight mixed circuits and 40 optimizer steps, `on_gpu=1` |
| macOS arm64, Apple M4 GPU | Aether compute queue, Metal, complex64 | C and LLVM builds, 16 qubits, all 65,536 amplitudes, 42 submissions |
| CachyOS x86-64, AMD Radeon Vega (Cezanne) | Aether compute queue, Vulkan RADV RENOIR, complex64 | C and LLVM builds, same 16-qubit checks and 42 submissions |
| Linux x86_64, RTX 3060 Laptop GPU | Aether compute queue, Vulkan, complex64 | Same 16-qubit workload and 42 submissions |
| Windows 11 x86-64, RTX 3060 Laptop GPU | Aether compute queue, Vulkan, complex64 | Same 16-qubit workload and 42 submissions |
| Arch Linux ARM, Adreno 830 | Aether compute queue, Mesa Turnip 26.2.3, complex64 | C/LLVM binaries and an on-device self-hosted build agreed on all amplitudes, expectations and gradient |
| Android 17, Galaxy Z Fold6, Adreno 750 | Aether compute queue, Vulkan, complex64 | C and LLVM builds, same 16-qubit checks and 42 submissions, Qualcomm vendor ID `0x5143` |

On M4, Radeon Vega and the Fold6, the C and LLVM executables each produced a
maximum per-amplitude L1 error of `7.81873961e-8` against the fp64 reference.
They also checked two orders of marginal probabilities, three Pauli
expectations and a parameter-shift gradient. The peak charged to the queue
was 2,129,920 bytes on Metal and 2,097,216 on both Vulkan devices. After
release the charge returned to zero. The GPU performed the batched gate
matrix multiplications. The Aether host code packed and scattered
amplitude pairs, computed the readouts and ran the classical optimizer.
The Vulkan provider selects a physical integrated or discrete GPU.

CUDA-Q documents GPU simulation targets on Linux and CPU simulation on Apple
Silicon. On Windows its documented installation route is Linux under WSL 2.
The table records the tested host/device combinations. Native Windows and WSL 2
CUDA-Q execution are unverified in this project. The Metal and Adreno rows run
Aether's own simulator and require no CUDA-Q SDK. [CUDA-Q installation](https://nvidia.github.io/cuda-quantum/latest/using/install/local_installation.html) · [CUDA-Q simulator targets](https://nvidia.github.io/cuda-quantum/latest/using/quick_start.html)

The Arch Linux ARM device used glibc 2.43 and reported Vulkan 1.4.354 on
the integrated Adreno 830. The 16-qubit run checked all 65,536 amplitudes
against the fp64 reference. Maximum per-amplitude L1 error was
7.81873961e-8. The queue accounted for 2,097,216 bytes at peak and zero
after cleanup. The application and planning suites also ran on the device
and passed their independent numerical checks. These figures measure queue
allocations. Whole-system memory headroom on an 8 GiB device remains unmeasured.

To repeat the three workloads on a GNU/Linux Vulkan host with Clang, Vulkan
development headers and `glslc`, set `AETHC` to an absolute compiler path
and `WORK` to a writable directory. Select the intended device's ICD in the
environment when multiple drivers are installed.

```sh
python3 scripts/build_vulkan.py --output "$WORK/libaether_vulkan.so"
for suite in compute_applications compute_planning compute_runtime; do
    python3 "tests/$suite.py" --compiler "$AETHC" --work-dir "$WORK/$suite" \
        --backends c llvm --provider "$WORK/libaether_vulkan.so" --device vulkan
done
```

On Windows the optional compute package contains `aether_vulkan.dll`,
`loader.obj` and C/LLVM workloads. Run
`python windows_vulkan.py run --dir . --vendor 10de` from its extracted directory to check NVIDIA device selection,
the CPU reference, the provider ABI, and the quantum result. An explicit
provider path such as `.\aether_vulkan.dll` selects the library. Source build
options are available through `python tests/windows_vulkan.py build --help`.

Build against an existing C++ SDK (no implicit download or global installation):

```sh
python3 scripts/build_cudaq.py --sdk /path/to/cudaq \
  --backend qpp --output /external/work/libaether_cudaq.dylib
/path/to/aethc build examples/quantum/cudaq_device.aeth --sysroot . \
  --link-object /external/work/libaether_cudaq.dylib -o /external/work/cudaq-device
/external/work/cudaq-device
python3 tests/cudaq_runtime.py --compiler /path/to/aethc \
  --bridge /external/work/libaether_cudaq.dylib --work-dir /external/work/cudaq-test
python3 tests/cudaq_boundaries.py --compiler /path/to/aethc \
  --library /external/work/libaether_cudaq.dylib --work-dir /external/work/cudaq-boundaries
```

The probe prepares X|0⟩, checks both complex amplitudes, and prints
`state_location=cpu` or `state_location=gpu` from CUDA-Q's `is_on_gpu()`.
Use `cudaq-device --require gpu` when a CPU result must fail. This probes the
linked simulator and reports placement for that execution. It does not enumerate
adapters or return a GPU model or ordinal.

The build helper selects the SDK simulator library at link time. Linux uses
`.so`. Select `--backend custatevec-fp64` and make matching CUDA and cuStateVec
libraries available to both the linker and loader. `--runtime-path` sets
rpaths in the adapter. Transitive dependencies may also need `LD_LIBRARY_PATH`
or a linker rpath-link. Pass `--gpu` to the validation runner to require GPU
placement. The compiler's own `--backend c|llvm` selects host code generation.

For an existing wheel runtime, matching source headers can be supplied with
`--source /path/to/cuda-quantum-source --include /path/to/dependencies`. This run
used CUDA-Q 0.16.0 on Apple ARM64 and 0.16.0.post1 plus cuStateVec 1.15.1 on Linux
with an RTX 3060. No nvq++ installation or shell profile modification was needed.
The adapter uses a normal C++20 compiler and the SDK's JIT builder.

The validation circuit combines all ten gate kinds on three qubits, checks
complex amplitudes against Aether's own simulator for eight parameter sets, and
runs a 40-step Aether optimization loop with SDK evaluations. Both tested devices
reached energy -0.999999575958. These are correctness observations, not GPU speedup
measurements. CPU qpp tensor storage and GPU to_host use logical little-endian
wire order; the adapter deliberately avoids CUDA-Q's big-endian display index
operator when copying amplitudes.

### Bind parameter slots to a circuit

`quantum_template::quantum_template_new(source,slot_count)` snapshots a
validated circuit. For example, call `quantum_template_parameter(t,0,0)` and
`quantum_template_parameter(t,2,0)` to bind gates 0 and 2 to the same angle
slot. Both indices and slots start at zero. Only Rx, Ry and Rz accept a slot.
Other gates and unassigned angles retain their original values.

`quantum_template_bind(t,values,count)` requires exactly one finite f64 per
declared slot and returns an independently owned ordinary `Circuit`. A template
with zero slots accepts a null values pointer and count zero. Editing or
freeing the source, binding a new parameter vector, or reassigning a slot
leaves existing bound circuits intact. Use `quantum_free` on each bound circuit
and `quantum_template_free` on the template owner. Copies of the template
record alias its storage.

Assignment returns `QT_GATE_INDEX` for an unknown gate, `QT_SLOT_INDEX` for an
unknown slot and `QT_NOT_ROTATION` for a fixed gate kind. Binding returns
`QT_ARITY` for too few or too many values and `QT_NONFINITE` for a NaN or
infinite value. Failed allocations release intermediate storage and leave the
template available for another bind.

The regression circuit shares an angle θ between two Ry gates on qubit 2,
sets qubit 1, controls an X on qubit 0 from qubit 2, and applies Rz(φ) to
qubit 0. Its only populated amplitudes are `cos(θ) exp(-iφ/2)` at index 2
and `sin(θ) exp(iφ/2)` at index 7. The runner checks every complex amplitude
for several bindings and injects allocation failures. Its default CPU checks
support both C and LLVM. Use `--backends c` for a C-only compiler.
Add `--bridge /path/to/libaether_cudaq.dylib` to check the states through
CUDA-Q, or `--metal` on macOS to require Aether's Metal provider.

On Apple M4, C and LLVM each evaluated the original circuit and its bindings
five times in total through Metal. All five gates per evaluation completed on
the queue, with zero managed bytes remaining after release. The largest real
or imaginary amplitude error against the analytic result was
`7.48710555e-8`. Metal's f32 test uses a per-component tolerance of `1e-6`,
and the reference and CUDA-Q fp64 tests use `1e-10`.

```sh
python3 tests/quantum_templates.py --compiler /path/to/aethc \
  --work-dir /external/work/quantum-templates
```

### Export an Aether circuit to Quake

`quantum_quake::quantum_export_quake(circuit,max_bytes,error,error_capacity)`
returns `Result<QuakeText,i32>`. It sends the validated ten-gate circuit through
the same CUDA-Q kernel builder used by state simulation and asks the SDK for
its Quake MLIR module. Qubit indices and bound f64 angles are preserved. Export
accepts 1–62 qubits and builds IR without executing the kernel or allocating an
amplitude vector. This is Aether-to-Quake export of a constructed circuit.
Importing Quake, CUDA-Q C++, or Python is outside this API.

On success, `.data` points to NUL-terminated UTF-8 and `.length` counts the
bytes before NUL. The text remains readable after freeing the circuit. Release
the owner with `quantum_quake_free(&mut text as *QuakeText)`. Copies alias the
same allocation. The byte budget includes the trailing NUL and covers the
returned text allocation. SDK builder and serialization workspace are additional.
Error codes 1, 2, 3 and 100 mean invalid input or ABI, output allocation failure,
insufficient output budget and SDK failure, respectively. The SDK generates the
kernel symbol, so independent exports can differ in spelling.

Rebuild the optional bridge to obtain the two new export/free symbols. Existing
state-vector applications can continue to use their version-1 bridge.

```sh
/path/to/aethc build examples/quantum/export_quake.aeth --sysroot . \
  --link-object /external/work/libaether_cudaq.dylib -o /external/work/export-quake
/external/work/export-quake > /external/work/circuit.mlir
python3 tests/cudaq_runtime.py --compiler /path/to/aethc \
  --bridge /external/work/libaether_cudaq.dylib --work-dir /external/work/cudaq-test \
  --quake-python /path/to/python-with-cudaq
```

The verifier loads the exported module using CUDA-Q's MLIR bindings and checks
the register width, gate sequence, signed rotation angles and the distinct
control/target operands. The boundary tests include a 62-qubit IR export, small
budgets, invalid gates and release of the Aether-owned result.

### Passing angles to an exported Quake function

`quantum_template_quake::quantum_template_export_quake(template, max_bytes, error, capacity)`
exports a function with one scalar `f64` argument per declared slot, in slot order.
A shared slot feeds each corresponding rotation. Unused slots remain in the signature
and literal angles stay constant. The result is the same owned `QuakeText` as the
concrete export and can outlive its source template. Rebuild the SDK bridge for the
additional template export symbol. Older concrete-export and state clients keep
their existing ABI.

```sh
/path/to/aethc build examples/quantum/export_template_quake.aeth --sysroot . \
  --link-object /external/work/libaether_cudaq.dylib -o /external/work/export-template
/external/work/export-template > /external/work/template.mlir
```

With CUDA-Q 0.16 installed in Python, add `runtime/cudaq` to `PYTHONPATH`.
The loader parses and verifies the SDK module once, adds the SDK's host launch
metadata, and reuses its compilation cache. The quantum instructions and their
parameter uses come from the exported file.

```python
from pathlib import Path
from quake import QuakeKernel

kernel = QuakeKernel(Path("/external/work/template.mlir").read_text())
first = kernel.get_state(0.32, 0.4, 0.0)
second = kernel.get_state(-0.93, 1.13, 0.0)
```

The SDK regression passes five argument sets to one loaded module and compares
all eight complex amplitudes against an analytic circuit. Wrong arity and
nonfinite input fail before launch. The example runs on the Mac qpp CPU target.
For a CUDA-Q GPU target pass `--gpu` to the SDK test runner.

`stdlib/cuda.aeth` separately exposes the CUDA runtime and cuBLAS C ABI with
fallible owned buffer/stream/handle helpers. Raw GPU pointers and asynchronous
lifetimes remain under caller control. Differentiation in the circuit layer
uses parameter-shift evaluations of the supported rotations.

On a CUDA host, reproduce the native cuBLAS checks with:

```sh
python3 tests/cuda_native.py --compiler /path/to/aethc \
  --work-dir /external/work/cuda-native --backends c llvm \
  --cuda-lib-dir /opt/cuda/lib64
```

The optional library directory supplies full shared-library paths to the
compiler's `--link-object` option and updates the child process's loader search
path. Without it, the runner uses `--link-library cublas --link-library cudart`
and the host's configured library paths. Every build and execution is recorded
in `results.json`. Exit 77 means no CUDA device: the runner reports a skip and
returns 77, rather than counting it as a successful GPU run. Missing libraries,
other runtime errors and numerical failures are failures.

Linux x86_64 with an RTX 3060 passed both C and LLVM at O0/O2 for this workload:
17×13 output matrices with reduction dimension 19, nonzero alpha/beta, and both
SGEMM and DGEMM. Aether initializes the inputs, computes the reference and checks
every output; cuBLAS performs the device computation. All four runs reported
`sgemm-max=0 dgemm-max=0` for these exact test inputs. The separate CUDA-Q GPU
workload also passed C/LLVM O0/O2 with `on_gpu=1`. These results establish the
tested native interoperability, not arbitrary target ABI coverage or a speedup.

## Explicit host-state budgets

The initial portable workload target is 16 qubits on devices with 8 GiB unified
memory; 16 GiB is an expansion configuration. Physical RAM is not an allocation
budget: the OS, application, runtime/JIT and device workspace need headroom.

`quantum_pool_new(byte_limit, max_qubits, max_live_states)` creates an explicitly
owned admission pool. For example `quantum_pool_new(2097152,16,2)` admits at most
two complex128 16-qubit host states, with 2 MiB total requested amplitude bytes.
Use `quantum_simulate_in_pool` or `quantum_cudaq_in_pool` to get a `QuantumLease`;
its `.state` is borrowed. Release through `quantum_lease_free`, never by calling
`quantum_state_free` separately. Allocation failure rolls back all allocations
and accounting. Freeing a lease returns its byte and state slots.

`quantum_pool_close` consumes the sole pool owner and refuses new allocations.
Existing leases retain the pool and remain readable/releasable. With no leases,
close frees the pool immediately; its raw pointer must then not be used. Pointer
copies are borrowed aliases, not extra owners. Calls on one pool must be
serialized; this is not an implementation of a concurrent GPU scheduler.
The original unpooled API and QuantumState layout remain unchanged.

The budget covers requested **host amplitude bytes only**. Metadata, gate lists,
allocator overhead, SDK/JIT workspace and internal host/device copies are outside
it. It is not a process RSS limit or GPU memory guarantee. `quantum_state_bytes`
provides checked complex128 planning independently of the existing 24-qubit
allocation ceiling; requests whose byte count overflows u64 are rejected.

| Pure state qubits | complex64 (Aether compute) | complex128 (Aether reference and CUDA-Q adapter) |
| --- | --- | --- |
| 16 | 512 KiB | 1 MiB |
| 20 | 8 MiB | 16 MiB |
| 24 | 128 MiB | 256 MiB |
| 28 | 2 GiB | 4 GiB |

These are byte counts for a single `2^n` pure state vector. A full 16-qubit
complex128 density matrix would require `4^16 * 16` bytes, or 64 GiB. The
current simulators represent pure states. Aether's Metal and Vulkan paths use
two f32 lanes per amplitude and compare results against a complex128 host
reference. Vulkan shader fp64 support varies by device. [VkPhysicalDeviceFeatures](https://docs.vulkan.org/refpages/latest/refpages/source/VkPhysicalDeviceFeatures.html)

New validation builds a 16-qubit GHZ state, checks all 65,536 amplitudes, exact
budget boundaries, concurrent live-state admission, close-before-release, and
allocation failure rollback. CPU reference and native CUDA-Q qpp versions pass
C/LLVM O0/O2. On this 16 GiB Mac, single native O2 measurements report total RSS
3,866,624 B for the reference fixture and 60,325,888 B for the SDK comparison;
both use a 2 MiB managed host-state peak. These are not measurements from an
8 GiB phone. The added pooled path was validated on Mac CPU; earlier NVIDIA
validation covers the unpooled API, eight mixed circuits and optimization.

```sh
python3 tests/quantum_values.py --compiler /path/to/aethc \
  --work-dir /external/work/quantum
# Includes both the original mixed-circuit workload and the 16-qubit pool test:
python3 tests/cudaq_runtime.py --compiler /path/to/aethc \
  --bridge /external/work/libaether_cudaq.dylib --work-dir /external/work/cudaq-test
```

## Shared compute queue

`quantum_compute(queue,circuit)` supports the ten Circuit gates on the F32 CPU, Metal and Vulkan GEMM providers. Amplitudes use two f32 lanes; observables accumulate in f64. Aether packs disjoint amplitude pairs and encodes the complex gate into a real 4×4 operator. It waits for the device event before scattering the completed amplitudes. Controlled and swap gates select only active pairs. Batches contain at most 32,768 pairs. Admission charges host state, packing and native buffers to the same queue; driver metadata and SDK-internal workspace remain outside the specified budget. Use `quantum_compute_free` to release the result. Scope is a single serialized queue with explicit provider selection.

`quantum_compute_gradient` uses parameter shift with separate rotations, including when a large finite angle would round away an added shift. `quantum_compute_cudaq` accepts an explicit SDK placement requirement, returns the same readable state, and propagates SDK failures and placement mismatches. Its host f64 return and f32 conversion storage both count against the queue. SDK verification requires the optional CUDA-Q bridge.

`tests/compute_runtime.py` runs the 16q all-gate workload, checks every amplitude against the f64 reference, all three Pauli axes, analytic gradient, a classical optimizer update, rollback and zero remaining bytes. Use `--metal` or `--device vulkan --provider /absolute/path/libaether_vulkan.so` to require a real GPU. `tests/cudaq_runtime.py` checks the same circuit through the SDK and verifies the reported state placement.

### Reading a subset of qubits

`quantum_marginal(state, selected, count, output, length)` writes the exact
computational-basis distribution of the selected qubits. Supply a disjoint
output array of exactly `2^count` f64 elements. Position `j` in `selected`
is bit `j` of the output bin. An empty selection produces the total squared
norm in one bin. Duplicate or out-of-range indices and incorrect lengths
return an error before writing. The computation preserves the state and uses
fixed scratch space independent of state size.

`quantum_compute_marginal` accepts a state produced on a compute queue. It
reads the synchronized f32 amplitudes already held by the simulator and
accumulates probabilities on the host in f64. CUDA-Q results exported through
the fp64 bridge use `quantum_marginal`. Two Bell states can have identical
one-qubit marginals and disjoint two-qubit distributions. The reference tests
exercise that distinction and the 16-qubit workload checks the specified bit
order against analytical probabilities.

## Isolated CUDA-Q providers

The existing v1 state and Quake entry points keep their signatures and ownership
rules. The POSIX broker loads exactly one explicitly named library per process.
An absent optional query symbol keeps legacy FP64 execution available, with
unknown SDK version and target. A query describes the adapter contract. It does
not certify hardware placement. Only a completed state request supplies the
SDK's CPU or GPU placement flag. The broker is process isolation for incompatible
SDKs, not a sandbox for untrusted native plugins.

Build with an existing C++ SDK or extracted split 0.17 wheels. In a Python
installation, pass the directory containing the frontend lib directory and
cudaq_core/cudaq/core. For separate prefixes use --core. A 0.16 wheel needs
matching source headers as described above. Build each SDK in a different
output directory. No global Python environment change is required.

~~~sh
sh scripts/build_qhost.sh "$out"
python3 scripts/build_cudaq.py --sdk "$sdk" --backend qpp --output "$out/state.dylib"
python3 scripts/build_cudaq.py --sdk "$sdk" --backend stim --output "$out/stim.dylib"
"$out/aqprobe" "$out/aq-broker" "$out/stim.dylib"
aethc build examples/quantum/clifford_sampling.aeth --sysroot . --backend llvm -O2 -o "$out/shots"
"$out/shots" "$out/aq-broker" "$out/stim.dylib" stim
python3 tests/cudaq_provider.py --compiler "$(command -v aethc)" --work-dir "$out/check" \
    --bridge "$out/state.dylib" --stim "$out/stim.dylib"
~~~

Use absolute paths. On Linux use .so filenames. For a local NVIDIA installation
with the CUDA-Q 0.17 cuStabilizer target, build with --backend custabilizer and
pass custabilizer to the sample, then --custabilizer /absolute/plugin.so to the
test suite. No remote or billable target is selected. [NVIDIA's simulator
documentation](https://nvidia.github.io/cuda-quantum/latest/using/backends/sims/noisy.html)
describes the different paths for batched and single-shot execution.

On CachyOS with the split CUDA-Q 0.17.0 SDK, all four providers can be
checked together. Set `sdk` to the prefix containing the CUDA-Q headers
and libraries. Make the corresponding NVIDIA runtime libraries discoverable
by the dynamic loader. Use a fresh output directory.

~~~sh
mkdir -p "$out"
for backend in qpp custatevec-fp64 stim custabilizer; do
    python3 -B scripts/build_cudaq.py --sdk "$sdk" --backend "$backend" --output "$out/$backend.so"
done
python3 -B tests/cudaq_provider.py --compiler "$NATIVE" --work-dir "$out/check" \
    --bridge "$out/qpp.so" --bridge "$out/custatevec-fp64.so" \
    --stim "$out/stim.so" --custabilizer "$out/custabilizer.so"
~~~

The Clifford channel applies an X error after each unconditional X gate.
At probability one the pair cancels exactly. The bridge leaves controlled
gates intact and avoids passing the upper endpoint to the Stim sampler.
Hardware placement can be checked independently by tracing the broker
process with [CUPTI](https://docs.nvidia.com/cupti/main/main.html).

The quantum_provider module offers aq_probe, aq_state and aq_clifford. The
state policies are AQ_NATIVE (no broker), AQ_AUTO (FP64, unspecified target,
pre-execution unavailability only), AQ_REQUIRE and AQ_COMPARE (native reference
with one global phase correction, maximum complex residual 1e-9). Placement,
execution, discrepancy and fallback status are in AqReport. Never retry a
timed-out or already executed request. Every operation owns its result. Use
quantum_state_free or vec_free as appropriate. Each call incurs process startup,
SDK initialization, JIT work and host readback. Bound inputs to 65,536 gates and
the chosen state limit. External workspace is outside the native pool.

The optional cudaq.clifford.v1 extension accepts H, X, Y, Z, CX, CZ and SWAP
with terminal readout, 2 to 1,048,576 shots and an optional independent bit-flip
channel after each uncontrolled X. Dense histogram bit q represents logical
wire q, up to 20 wires. The extension refuses rotations, feedback, single-shot
dispatch and target substitution. These are classical counts, with no claim of
a recoverable quantum state. The legacy direct-link state backend remains
appropriate for repeated calls to one known SDK.
