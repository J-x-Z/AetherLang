# Direct x86-64 pointwise kernels

`tools/composite/x86.aeth` selects instructions from a validated `ACProgram`. It emits AT&T syntax for LLVM MC or Clang's integrated assembler. Selection, immediate handling, last-use analysis, register assignment, spill slots and the vector and tail loops run in Aether. The assembler and linker handle instruction encoding, object records, relocations and linking.

```aether
use x86::ac_x86_emit;
// f is a writable FILE*. symbol has passed ac_symbol.
let ok:bool=ac_x86_emit(f,p,symbol,platform,lanes);
```

| Platform | Object | Registers for x, y, out, n |
|---|---|---|
| 1 Darwin | Mach-O, leading underscore | RDI, RSI, RDX, RCX |
| 2 Linux | ELF | RDI, RSI, RDX, RCX |
| 3 Windows | COFF | RCX, RDX, R8, R9 |

The C entry is `void kernel(const void *x,const void *y,void *out,uint64_t n)`. Each element occupies four bytes. The caller checks the symbol, ISA availability, byte ranges and overlap before selecting this path. Inputs and output may be unaligned. Exact in-place output is supported for either input or both. Partial overlap with the output requires a separate safe path. Null buffers are permitted at zero length. Check the emitter result and the stream's close result before publishing an object.

Four lanes use baseline x86-64 SSE2. Unsigned multiplication uses two `pmuludq` instructions on even and shifted odd words, then shuffles and interleaves the low halves. Eight lanes require AVX2 plus enabled OS XMM and YMM state. The caller must establish both, or use four lanes. The AVX2 body ends with `vzeroupper`. The tail processes a single 32-bit element per iteration without speculative wide accesses.

The selector supports the checked pointwise U32 and F32 DAG, including wrapping integer add, subtract and multiply, bit operations and constant logical shifts by 0 through 31. Floating add, subtract and multiply stay separate. The kernel preserves input order for floating operations and inherits MXCSR rounding, denormal and exception handling. A strict caller must supply its required floating environment. There is no FMA contraction, AVX-512, gather, reduction, cross-element dependency or runtime feature detection inside these leaf functions.

Only nodes reachable from the root are scheduled. A shift count becomes an immediate. The allocator reuses a dying left operand and can swap integer commutative operands to reuse the right register. System V uses volatile XMM/YMM0–15 and Win64 uses 0–5. Temporaries, index and limit use only caller-saved registers. Stack slots are reused after the last consumer. The emitter records stack adjustments in CFI or Windows SEH unwind metadata.

## Reproduction

Use a POSIX host with Clang, llvm-readobj, Zig, Python and the current native Aether compiler.

```sh
python3 -B tests/composite/x86.py --compiler "$AETHC" --work-dir "$NEW"
```

The script builds the emitter through both Aether backends, compares assembly byte for byte, assembles Darwin, Linux and Windows objects, checks Windows unwind records and links a static Linux client. On macOS it builds an x86-64 Mach-O client and runs it on x86-64 or an existing Rosetta installation. On native Linux x86-64 it runs the Linux client. For a separately provisioned x86-64 Linux environment use the generated `x86-test` or `x86-test --avx2`. The latter checks CPUID, OSXSAVE and XCR0, returns 77 if unavailable and otherwise tests both widths. Keep each result tied to the client digest in `x86.json`.

The test interpreter consumes the original nodes independently of instruction selection. It checks 25 deterministic DAGs, including BGRA byte exchange, strict multiply followed by add, 128-node pressure cases and seeded randomized DAGs. The test covers zero length, distinct and aliased buffers, unaligned offsets, prefix and suffix canaries, protected terminal pages, stack restoration and scalar tails. Non-NaN results are compared bitwise. NaNs must be NaNs on both sides, with payload differences counted separately.

The second calling convention in the client uses the generated Windows instruction stream with only object directives and symbol names adapted to the host, called through `ms_abi`. The Windows COFF object is inspected separately. This verifies the argument convention and exercises the generated spill paths. Native Windows loader and exception-unwinding behavior require a Windows run.

On macOS arm64 under Rosetta the four-lane test completed 16,900 calls and 512,650 element comparisons, including 52,242 matching NaN pairs and zero payload differences. Rosetta did not expose AVX2 in this run. This is translated differential execution. No physical x86 performance claim or formal equivalence follows from it.
