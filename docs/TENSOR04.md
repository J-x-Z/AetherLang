# Tensor layouts, mixed precision and linear systems

The examples in `tests/regressions/tensor04` run directly as Aether programs.
Python and NumPy provide a separate numerical reference for the test runner.

## Shape and ownership

`tensor_add`, `tensor_sub` and `tensor_mul` use a linear loop for equal
shapes with contiguous data. Each input may have a different storage
offset. Singleton strides do not affect contiguity. Empty outputs never
dereference storage. Broadcast and noncontiguous inputs use the general
cursor. To force that cursor on a particular call, pass `false` as the last
argument to `tensor_add_mode(a,b,false)`, `tensor_sub_mode(a,b,false)`
or `tensor_mul_mode(a,b,false)`. Each call still allocates a fresh result.

`Tensor` remains an owned FP64 handle. `tensor_swap_axes` and
`tensor_slice` retain shared storage. Release each handle once with
`tensor_free`. `tensor_matmul` still requires two matrices. For rank 2 to 4,
`tensor_bmm(a,b)` returns a new tensor for `(...,M,K) @ (...,K,N)`. Batch
axes align from the right. A singleton can expand to any extent including
zero. An empty contraction returns zeros. The forward and derivative paths
share `tensor_strides::tensor_batch_plan`.

`tensor_numeric::TensorView` borrows host storage for the lifetime of its
owner. Keep the owner live, the metadata valid and the inputs stable throughout
a call. `tv_host(ptr, capacity, dtype, layout, writable)` takes an aligned
pointer and a capacity in elements. `DenseLayout` supports ranks 0 to 4 with
unsigned element strides and offsets. `tv_tensor` borrows an existing tensor.
`tv_complex` borrows a read-only `ComplexView`, including its conjugation flag.

| Dtype | Storage | Host products and sums |
| --- | --- | --- |
| `TV_F32` | FP32 | FP64 |
| `TV_F64` | FP64 | FP64 |
| `TV_C128` | The existing `Complex64` pair of FP64 values | FP64 per component |

`tv_get` and `tv_set` use row-major logical indices. `tv_swap` and
`tv_slice` preserve mutability. `tv_expand` and `tv_conj` are read-only.
`tv_copy(dst,src)` requires equal shapes. Use `tv_expand` explicitly for
broadcast copies. `tv_matmul(dst,a,b)` follows the batch rules above. Its
product is bilinear. Apply `tv_conj` and swap the last two axes for an adjoint.

Writable views must address each element at most once. Separated strides
permit ordinary slices and permutations. For two nontrivial axes the GCD
test is exact, including shape `[2,3]` with strides `[3,2]`. Ambiguous
higher-rank layouts are checked by enumerating signed coordinate differences
along all but the largest axis. Beyond 65,536 combinations they are rejected.
Read-only repeated addresses are allowed. The host copy, matmul and unscale
operations also reject overlapping operand byte intervals whenever either
side is written. This conservative check includes gaps between elements.
Use separate storage for interleaved input and output. Raw queue transfer
pointers must refer to independent caller-owned arrays.

## Arithmetic and updates

Host sums and contractions use compensated FP64 accumulation with power-of-two
rescaling on transient overflow. `tv_norm` scales before squaring and sums
with compensation. This cannot recover an individual product already outside
FP64 range. Older tensor and complex reductions retain IEEE propagation.
Checked view reductions and writes reject nonfinite values. A complex source
requires a complex destination for copy and matmul. FP64 to FP32 rounds on
store, with a range check before narrowing. `tv_copy` and `tv_matmul` validate
every result before the first store. This costs two traversals and needs no
output scratch.

Use `tv_scale_new(initial,ceiling,interval)` and multiply the loss by
`scale.value` before differentiation. Call `tv_unscale(grads,count,&mut scale)`
once for all disjoint, mutable gradient views. On a nonfinite gradient the
function returns `Ok(false)`, leaves every gradient untouched, resets the
success counter and halves the scale down to 1. Skip that optimizer step.
`Ok(true)` divides every gradient by the original scale and doubles it after
the requested number of successful calls, up to the ceiling. Invalid metadata
or aliasing returns an error with the scale and gradients unchanged.

## Queues and residency

`tensor_compute` keeps queue buffers FP32. `tv_upload` and `tv_download`
explicitly convert through a queue-charged host buffer. `compute_upload`,
`compute_copy` and `compute_vmap_gemm` reject repeated destination addresses
before writing or submitting the first batch. An exact self-copy remains a
no-op. Distinct queue views backed by the same allocation cannot be used as
input and output of one product.

`tensor_precision(q,require_f64)` reports hardware capability separately from
the available GEMM accumulator. `tensor_queue_gemm(q,a,b,c,require_f64)` uses
compensated FP64 host arithmetic on CPU, charging an extra four bytes per
logical element of the three operands combined. On a provider it uses
native FP32 or rejects a strict FP64 request with `COMPUTE_DTYPE`. Hardware
FP64 alone does not supply a double-precision GEMM entry in this provider ABI.

`tensor_queue_bmm_f32(q,a,b,c)` explicitly selects native FP32 accumulation
on the current queue, including CPU. Provider execution uses this same path.
Inputs can be transposed, sliced or broadcast across batches. Each output
matrix must be contiguous. The implementation reuses the existing buffers
and completes one synchronous GEMM per matrix, with no host staging between
products. Native arithmetic follows the queue's FP32 behavior. Device errors
may leave preceding batches complete. No transactional rollback across
submissions is promised. Unscaling and the sparse solvers below use host work.

## Solvers

- `tensor_linalg::tensor_solve(a,b)` uses partial row pivoting on independent
  FP64 copies. It accepts a square matrix and a vector or matrix of right-hand
  sides, preserves both inputs and returns an owned result. A zero pivot
  yields `TENSOR_SINGULAR`. No condition estimate is provided.
- `compute_sparse::compute_csr_spmm_host` retains canonical FP32 CSR storage
  and uses compensated FP64 sums. `compute_csr_cg_host(m,rhs,tol,steps)`
  expects a real symmetric positive-definite matrix and one `[n,1]` RHS on the
  same queue. The matrix must be nonempty. Symmetry, finite values, positive
  diagonal and encountered curvature are checked. Positive definiteness
  remains a caller precondition. The solver uses 40 bytes of queue-charged
  scratch per row plus the FP32 result, with no dense matrix. Success requires
  the true residual of the rounded result to satisfy `||Ax-b|| / ||b|| <= tol`.
  A zero RHS gives the zero solution in zero iterations. A step limit or
  failed residual check yields `COMPUTE_EXECUTION`. Free the returned
  `ComputeCg.solution` once with `compute_buffer_free`.

## Focused verification

```sh
python3 -B tests/tensor04.py --compiler "$AETHC" --work-dir "$OUT" --backends llvm c --legacy
```

The runner compiles the portable queue loader with `CC` or accepts an existing
object with `--loader`. The POSIX residency case runs on Darwin and Linux.
On macOS add `--metal-provider "$METAL_DYLIB"` to run it on the first backend
with a real Metal queue. The runner writes commands, numerical errors,
individual logs and queue metrics under the chosen work directory.

On the tested Apple M4, both host backends agreed with the 24 real batched
values and all 66 FP32 CSR products exactly. The complex maximum absolute
error was below `8e-17`. A 33-row tridiagonal system reached `4.61e-7` relative
residual in 10 iterations. The stride predicate matched explicit address
enumeration on 50,625 small layouts.

For the real Metal test, two products on 1, 8 and 64 batches completed
2, 16 and 128 submissions. The 64-batch workload uploaded 22,080 bytes
across three application arrays, reused the intermediate on the queue and
read back 49,152 bytes once. The peak charge was 163,840 bytes and the final
charge was zero. All Metal results were within `8.12e-7` of FP64 NumPy.
Transfer sizes count application data on shared memory. Timings include
host submission and synchronization. They do not measure isolated kernel time.
