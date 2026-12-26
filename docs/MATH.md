# Mathematical domains, CPU tensors and automatic differentiation

The basic FP64 `Tensor` and `ad_backward` APIs are available in 0.3.3.
For the `0.4.0-dev` additions below, use the compiler and standard library
from the same checkout.

## Where operations execute

| Domain | Source and representation | Execution and limits |
| --- | --- | --- |
| Fixed-width integers and real scalars | Core types, seed middle IR, self-hosted typed expressions | C and LLVM use the declared widths. Runtime integer add, subtract and multiply wrap. Integral division by zero and signed minimum divided by minus one trap. Use an explicit cast to change precision. |
| Exact fractions and prime fields | Checked Core values in `exact` | CPU reference. Operations return errors on invalid domains, a noninvertible denominator or a checked intermediate overflow. |
| Real tensors and gradients | `tensor`, `autodiff`, legacy `matrix` aliases | CPU f64, row-major or strided views. An AD tape contains its own copies. |
| Complex scalars, tensors and amplitudes | `complex`, `complex_tensor`, `quantum` | Two f64 components per Complex64. The name is retained for ABI compatibility. No implicit GPU copy. |
| Device buffers and sparse matrices | `compute_types`, `compute`, `compute_sparse` | Explicit f32 storage. Host CSR multiplication and provider GEMM have distinct entry points. |
| Programs with observations or classical control | Core kernel to QISA. The separate workgroup compiler emits ADK1 for accelerators. | CPU reference uses f64. Metal and Vulkan vQPU states use paired f32 with f32 reductions. Selecting those paths explicitly accepts that conversion. |

Dense tensor layouts count strides in elements and align broadcasting at the last axis. The common layout checker prices storage by element size before allocation. A tensor operation remains a library call in Core. No new primitive IR type or compiler flag is required.

## Choosing a domain

Use `checked_add_i64`, `checked_sub_i64`, `checked_mul_i64` and `checked_div_i64` for trapping cases that should become a `Result`. The signed quotient truncates towards zero. `rational(n,d)` reduces the pair, normalizes the denominator to a positive i64 and represents zero as 0/1. Multiplication and division cross-cancel. Addition and subtraction check their intermediate scaled numerators as well as the final denominator. An intermediate overflow can therefore reject an otherwise representable result. There is no automatic floating conversion.

`fp(p,x)` checks the u32 modulus for primality and reduces the signed input to [0,p). Products widen to u64 before reduction. Negative inputs, p=2, maximum-size residues, mixed fields and a denominator divisible by p are covered in [exact_cases](../tests/regressions/math/exact_cases.aeth). Error codes are 71 for overflow, 72 for division by zero, 73 for an invalid domain and 74 for a noninvertible residue.

`tensor_contract(a,i,b,j)` and `ct_contract(a,i,b,j,out,n)` use the same axis plan. Contracted extents must match. Uncontracted axes on the left precede those on the right, up to four output axes. A length-zero reduction is zero. Complex views borrow storage, including `QuantumState.amplitudes`. Keep that owner alive until the last view is discarded. `ct_swap`, `ct_conj`, `ct_expand` and `ct_slice` change only the view. Conjugation is explicit even for a dot product. Supply separate writable space for a complex contraction. Output overlapping an input allocation is rejected before writes.

For [the network example](../examples/math/network.aeth), a rank-three COPY tensor contracts against the input and then a diagonal rotation. Only the intermediate four-element tensor counts toward its 64-byte temporary peak. The input, output and independent statevector reference are reported separately from that measure. Qubit 0 is the least significant basis bit. The XX expectation is real. Differentiation uses real parameters and the real expectation before measurement. A random measurement outcome has no pathwise derivative in this API.

## Real CPU tensors

The CPU examples use `stdlib/tensor.aeth` and `stdlib/autodiff.aeth`.
All shape handling, indexing, allocation ownership, matrix multiplication and
reverse propagation execute as Aether code. Scalar `tanh` uses the host math
library. Queue operations have separate entry points.

`Tensor` holds f64 elements with rank 0 through 4. Shapes, strides and offsets
are checked before allocation or view construction; shape products cannot wrap.
Rank 0 has one element. Zero-length dimensions are valid. Elementwise addition,
subtraction and multiplication align shapes from the last axis. Matching
extents are preserved. Missing axes and extents of one expand to the other
extent, including zero. Any other mismatch returns shape error 1. For example,
`[2, 3] + [3]` adds a shared bias to each row and `[2, 1] * [3]` produces a
`[2, 3]` outer product. Matrix multiplication requires compatible rank-2 inputs.
Transpose and positive-step, half-open slices produce shared-storage views.
Operations read logical row-major indices, including non-contiguous inputs.
Broadcasting uses zero strides to reuse input storage and allocates only the
output tensor. Call `tensor_same_shape` first if an application requires exact
shape equality. Negative strides, arbitrary ranks, BLAS and GPU execution
remain outside this API.

In `0.4.0-dev`, `tensor_bmm` accepts ranks 2 through 4 and broadcasts batch
axes from the right. The result owns FP64 storage. `tensor_numeric::TensorView`
borrows FP32, FP64 or complex host storage. Keep its owner alive. Queue buffers
remain FP32 and transfers are explicit. See [tensor layouts, precision and
solvers](TENSOR04.md) for stride, aliasing and accumulator limits.

Every successful tensor constructor, clone, transpose or slice returns one
owning `*Tensor` handle. Call `tensor_free` exactly once per handle. A view retains
its storage and remains usable after its parent handle is released. Pointer
copies do not retain ownership. `tensor_clone` copies the logical values into
independent contiguous storage. Views share mutations. Library fields are
invariants; do not modify them directly or access a handle after release. This
manual boundary does not claim automatic ownership checking for raw pointers.

Fallible operations return `Result<T, i32>`: 1 means incompatible/invalid shape,
2 means allocation failure, 3 means out-of-bounds/null data, and 4 means size or
stride overflow. Except the documented nullable `tensor_free`, pass live handles.
Allocation failure rolls back newly allocated state. No operation intentionally
aborts the process on a shape or allocation error.

Create a tape with `ad_new`, add inputs with `ad_variable`, combine node IDs with
`ad_add`, `ad_sub`, `ad_mul`, `ad_matmul`, `ad_tanh` and `ad_sum`, then call
`ad_backward` on a rank-0 loss. Variables copy input data so later source
mutation cannot change the recorded forward pass. Values and gradients returned
by `ad_value` and `ad_gradient` are borrowed handles: do not free or mutate them;
clone if an independent value must outlive the tape. `ad_free` frees all nodes.
Backward resets gradients, follows only ancestors of the selected loss, and
accumulates every incoming edge, including repeated operands. It sums gradients
over expanded axes into the original input shapes. For `sum(x + bias)` with
`x` shaped `[batch, features]` and `bias` shaped `[features]`, each bias
gradient is `batch`, including zero when the batch is empty. Invalid node IDs
return error 10; a non-scalar loss returns 11. Failed recording leaves the
previous tape intact. The tape can be reused until `ad_free`.

In `0.4.0-dev`, `ad_bmm` records batched multiplication. Use `ad_jvp` for
forward tangents and `ad_vjp` for reverse products. Both use the same gradient
storage, so copy results you need before another sweep. `ad_release` removes
a suffix. `ad_checkpoint` replaces a supported pure suffix with a replayable
node. Both invalidate the removed IDs and borrowed handles. Use the new ID
returned by `ad_checkpoint`. See [checkpoint examples and limits](LEARNING04.md#用检查点换取较低的内存峰值).
The tape provides first derivatives only.

For a scalar loss on a tape that keeps **all** intermediate values, 0.4 also
provides `ad_backward_retained(tape, loss)?`. It resets derivatives and uses
the same reverse rules and addition order as `ad_backward`. If **any** node
is a checkpoint it returns `AD_REPLAY` (12) before changing gradients.
Use `ad_backward` for tapes that may contain checkpoints.

The retained path excludes the recipe evaluator from the reachable call graph.
That is useful for small WebAssembly modules. The [offline fit](../examples/web/fit.aeth)
uses multiplication and addition and needs zero imports. Its previous generic
reverse path also linked `env.tanh` through checkpoint replay. A model that
actually computes `tanh` still needs that function.

Migration: the former generic `Tensor<T, const N>`/`Vector` declarations and
scalar `Value` tape were not an executable equivalent of these guarantees.
Use the concrete f64 handle API above. The `autograd` module now re-exports
`autodiff`; it contains no second engine. `matrix` is a rank-2 convenience layer
using tensor storage and operations (`matrix_zeros`, `matrix_mul`,
`matrix_transpose`, logical-index `matrix_get`/`matrix_set`, `matrix_free`). The
old f32 `Matrix4x4`/`Vec3`/`Vec4` API is removed. Old generated tensor, matrix and
autograd C snapshots are removed from the source tree and remain in Git history.

Run the CPU acceptance suite with an LLVM-enabled Aether seed on PATH. The
output directory must be new. See the [native examples and measurement
guide](MATH_UPGRADE.md) for the parameterized circuit and GPU runs.

```sh
sh tests/native_math.sh quick /external/math-quick
```

The earlier regression harness is also available for a selected compiler.

```sh
python3 tests/math_values.py --compiler /path/to/aethc --work-dir /external/math
```

It compares C and LLVM at O0/O2, checks retained non-contiguous views, shape
errors, broadcasts and their gradients, differentiates every parameter of a matmul/tanh/squared-loss expression
against finite differences, and runs 240 gradient-descent steps. A separate
allocator shim injects failure at each allocation boundary and checks that live
allocation counts return to zero. C and LLVM emitted failure workloads run with
AddressSanitizer/UndefinedBehaviorSanitizer; the numerical C workload also runs
with both sanitizers. The shim only controls allocation; it implements no math.

## Native math consumers

`stdlib/blas.aeth` binds LP64 CBLAS with 32-bit dimensions and C `size_t`
indices for raw IAMAX. Its OpenBLAS consumer checks a 2×3 by 3×2 matrix
product, vector updates and a double-precision dot product.

On macOS, `runtime/metal/bridge.m` exposes retained Metal handles. Release
them with `aether_mtl_release`. The pointer from `aether_mtl_buffer_contents`
is borrowed for the lifetime of its buffer. `metal_sync` returns the command
completion status. The tested Aether consumer allocates a shared buffer,
compiles a Metal kernel, dispatches it and checks every one of 257 results
before releasing its resources. The output includes the device registry ID.

```sh
python3 tests/ffi_modules.py --compiler "$AETHC" --work-dir "$WORK/native-sdks" \
  --backends c llvm --metal --openblas "$OPENBLAS_LIBRARY"
```

CUDA-Q uses its own SDK backend. Aether's Metal compute interface runs a Metal
kernel directly. See the [earlier device measurements](VQPU_UPGRADE.md)
and the `0.4.0-dev` [CPU, Metal and Vulkan comparisons](HETERO04.md) for
workloads, precision and host timing boundaries.
