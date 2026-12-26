# Self-hosted compiler

This page follows the `0.4.0-dev` source tree. Use a seed and standard library
from the same checkout. For the 0.3.3 SDK, use this guide at tag `v0.3.3`.

For new C records, prefer `#[repr(C)]`. Both compilers also accept `@repr(C)`
and the native formatter preserves the spelling. See the [common subset](LANGUAGE04.md)
for attribute targets, initialization requirements and closure diagnostics.

The regular entry `src_aether/core/aethc.aeth` reads Core and Script sources,
checks them, and emits LLVM IR or C11. The lexer, parser, type checking,
lowering, code generation and build driver are written in Aether. The regular
compiler builds its own complete source and compiles JXZ with either backend.
Rust supplies the initial seed and additional cross-target backends. Host
Clang supplies instruction selection, optimization and linking.

Build the regular executable and verify that two successive generations
produce byte-identical C and LLVM IR:

```sh
python3 scripts/build_selfhost.py --seed /path/to/aethc --work-dir /external/work/regular --output /external/work/aethc-native
```

The four-generation test uses the same implementation and a compatibility
entry whose bare invocation emits C:

```sh
python3 tests/bootstrap_core.py --compiler /path/to/aethc --work-dir /external/work/bootstrap --backend llvm
```

Use `--backend c` for a C-only seed. The runner copies the Core source files
and `stdlib/native_image.aeth` verbatim into its work directory. A manual build
from the checkout uses `--sysroot /path/to/AetherLang` to resolve the latter.
It is the same small format, CPU and table-size checker used by the JXZ
incremental publisher. It catches mistargeted or truncated tool output before
replacement. The loader remains responsible for executable semantics.

The runner builds stage1 from the real entry
`src_aether/core/main.aeth`. Each Aether compiler then finds, opens, lexes and
parses its own module graph to generate stages2, 3 and 4. No source concatenation,
Python import expansion, or generated front-end shim is involved. Clang compiles
generated C into machine code. Stages1 onward never invoke the Rust compiler;
the runner places a failing `aethc` command in PATH to enforce that boundary.
The three generated C files must be byte-identical. The self-compiled compiler
also compiles and executes independent single-file and multi-module workloads.

A built Core compiler accepts:

```sh
aethc-core project/main.aeth -I shared/modules -I other/modules --check
aethc-core project/main.aeth -I shared/modules -o program.c
clang -std=c11 -O2 program.c -lm -o program
```

The current Core driver can also invoke the host compiler and publish native
artifacts. This is the entry point JXZ uses when `AETHC` points to `aethc-core`.

```sh
aethc-core check main.aeth --backend llvm --sysroot /path/to/aetherlang
aethc-core build -O 2 --module mathlib=deps/math/src/lib.aeth --link-object native.o -o app -- main.aeth
aethc-core --emit-obj --backend c -O2 main.aeth -o main.o
```

Native build defaults to direct LLVM IR and Clang. Select `--backend c` to
compile generated C11. Set `CC` to one compiler executable. The driver passes
arguments directly, checks child termination and native output type, and
publishes only after a successful build. Existing executables survive a failed
link. The hosted driver checks ELF64 on Linux, Mach-O64 on macOS and
PE or COFF on Windows. It stages native builds in a private directory on the
destination filesystem. On macOS the linker sees the final basename, keeping
the random directory name out of the signing identifier.
Bare `input.aeth -o output.c` retains the source-emission interface used by
the preceding bootstrap generation. `-I`, exact module bindings, `AETHER_PATH`,
and the installed standard library are supported. Directory roots never expose
siblings of an exact `NAME=FILE.aeth` package binding.

**C floating point.** Both drivers use the options in `stdlib/native_cc.flags`.
They keep multiply/add rounding separate and preserve individual calls to
`sin`, `cos`, `sinf` and `cosf`. On macOS a combined call can change low
bits even with fast math off. When compiling emitted C manually, use e.g.
`xargs clang -std=c11 -O2 program.c -lm -o program < stdlib/native_cc.flags`
from the repository root. This is a same-toolchain check. Different math
libraries and architectures can still produce different low bits.

**LLVM passes and target selection.** In 0.4.0-dev, `aethc-native --emit-llvm`
defaults to `-O0`. It writes the ISA, object format and data layout directly
for supported 64-bit native hosts without running Clang. A native Darwin
triple leaves the deployment version to the linker driver. The generic Linux
triple leaves libc unspecified. The Bionic build identifies Android. Clang can
report an override when it adds a deployment version, vendor or libc.

At `-O1` through `-O3` the driver calls Clang and checks the target header
while copying the optimized IR for publication. It removes Clang's temporary
ModuleID comment. Missing or duplicate target declarations, malformed
deployment suffixes and NUL bytes preserve the old output. This validates
target selection and leaves instruction validation to the selected LLVM tool.
Explicit cross targets retain an exact triple and layout at every level.
Old 0.3.3 native O0 modules lack both declarations.

Before choosing an object format, section name or ABI, inspect the module.
If target information is absent, use the intended host toolchain to supply
it. An empty triple gives no evidence for ELF. For a native build, this
produces a second IR file without scheduling the LLVM optimization pipeline.

```sh
aethc-native build entry.aeth --backend llvm -O0 --emit-llvm -o base.ll
clang -target "$(clang -print-target-triple)" -x ir -S -emit-llvm -O0 \
  -Xclang -disable-llvm-passes base.ll -o host.ll
```

Keep the recorded target of cross-compiled modules. The absence of a triple
does not make previously lowered ABI decisions portable to another platform.

Imports may appear between top-level declarations. Supported forms are `use library;`,
`use library as alias;`, `use library::item;`, `use library::item as alias;`,
and `use library::*;`. Flat groups such as
`use library::{first, second as alias};` are supported. Named imports permit `library::function()`,
`library::CONSTANT`, and `*library::Type`; selected and wildcard imports bring
public declarations into the file's scope. A wildcard also binds its module
name. Public re-exports preserve type identity through aliases and diamond imports. `0.4.0-dev` also handles nested groups such as `use lib::{a::{Item as T, size}, b::count};`, with the same visibility rules at every level.

Each module has private functions, constants and nominal struct types; `pub`
exports a declaration, while `extern "C"` declarations expose their ABI name.
Exported struct fields follow the existing Core field-access rules. Imports do
not expose another module's imports. Conflicting imported names, duplicate
bindings, private-name access and incompatible foreign declarations are errors.
Repeated compatible declarations of the same C symbol share that ABI identity;
an alias of a different C symbol cannot silently replace a local declaration.

Resolution tries `name.aeth`, then `name/mod.aeth` in the importing file's real
source directory, then each `-I` directory in argument order. Paths are
canonicalized, so diamonds and symlink aliases reuse one parsed module and one
nominal type identity. Cyclic imports are rejected. The root file alone supplies
the executable `main`; an imported file's private `main` remains an ordinary
function. Diagnostics retain the originating file, line and column.

Core v1 supports functions, C FFI and variadics, explicit scalar/pointer/struct
types, fixed arrays, transparent type aliases, constants, lexical locals, casts, fields, indexing, `size_of`/`align_of`, arithmetic,
conditionals, loops, returns, and raw-address operations. All locals require an
initializer. Non-void functions must return a value on every reachable finishing path; a
provably diverging `loop` or `while true` does not require a trailing return.
Only `main()` or `main(argc:i32, argv:**u8)` is an entry point, returning void/i32.
Semicolons are optional at the same token boundaries as the primary parser. A
final expression without a semicolon supplies a non-void function value,
including final blocks and `if` branches; a semicolon discards that value.
`if` and block expressions also produce typed values inside initializers, calls
and larger expressions. Early returns and loop exits retain their enclosing
function/loop destination; only paths that continue need to yield the value.
Struct values can be constructed, copied and returned; recursive layouts require
pointers. Initializers must supply every field exactly once, may use shorthand
names, and evaluate fields in source order regardless of declaration order.
Fixed arrays use `[T; N]` types with a nonnegative integer literal extent, `[a, b]`
values and `[value; N]` repeat values. They can be copied, passed and returned by
value, nested, or stored in structs. A repeat evaluates its initializer once,
including when `N` is zero. Array indexing traps before access when the index is
negative or outside the extent; raw pointer indexing retains its unchecked
system-programming semantics. Impossible object sizes are rejected before native
compilation. Foreign by-value arrays remain explicitly unsupported.

`type Name = Type` and `pub type Name = Type` are transparent, including forward
aliases and imported aliases; cyclic aliases are rejected. `loop`, `break` and
`continue` use the same reachable-exit rules as ordinary `while` statements.
Compound arithmetic and bitwise assignments evaluate the place once, load its
old value, then evaluate the right operand before storing the result.

`()` is a real zero-sized value with alignment one; `void` is its existing
alias. Unit values can be passed internally, copied, stored in structs and arrays,
and returned. Returning Unit keeps the native `void` return ABI. Raw Unit pointers
use C `void*`; their zero-stride arithmetic and zero-byte loads/stores never access
sentinel memory. Foreign by-value Unit parameters remain explicitly rejected.
Unit-returning functions discard an ordinary final expression consistently even
when their return type is spelled through an alias.

Integer operations wrap by width except division/remainder by zero and signed
MIN/-1, which trap. Operand and argument evaluation is left-to-right, Boolean
operators short-circuit, and float-to-integer casts saturate (NaN becomes zero).

String escapes use the same UTF-8 rules as the primary compiler: `\xHH`
consumes exactly two hexadecimal digits and accepts only ASCII `00..7f`;
`\u{H...}` accepts one to six hexadecimal digits naming a Unicode scalar
through `10ffff`, excluding surrogates `d800..dfff`, and emits its UTF-8 bytes.
Raw Unicode text and the existing `\n`, `\r`, `\t`, `\0`, `\\`, `\"`, and `\'`
escapes remain supported. Embedded NUL is preserved in the token length.
Unknown or malformed escapes are errors. Migrate former `\x80..\xff` string
escapes to a Unicode scalar such as `\u{e9}` (UTF-8 `c3 a9`), or write numeric
`u8` values into a byte buffer when the intended data is arbitrary binary.
Core still has no character-literal syntax. The semantic corpus includes
native byte checks for UTF-8 boundaries, NUL, ASCII escapes, and raw Unicode.

Generic structs and functions with type parameters are instantiated as distinct
concrete layouts and function bodies. Calls infer types from result annotations
and typed arguments before contextual literals; missing or conflicting
information is an error. Nested instances, recursive pointer structures, Unit
payloads, array arguments and recursive generic functions use the same rules.
Each instantiated body is checked and emitted normally; as in the primary
compiler, unused function templates do not establish body type correctness.
Integer and bool const parameters participate in concrete type and function
identity: `struct Block<T,const N:usize>{data:[T;N]}` and
`fn length<T,const N:usize>(data:[T;N])->usize{N}`. Array lengths, repeat counts,
const arguments and ordinary integer/bool constants share one checked evaluator,
including casts, comparisons, bit operations and short-circuit boolean operators.
Overflow, division by zero, invalid shifts, cyclic constants and conflicting
inference are diagnostics. Typed array literals can infer their own length,
including zero; an empty array without a known element type remains an error.
Computed dimensions are checked after direct parameters are inferred; the
compiler does not solve arbitrary expressions backwards. Transparent generic
aliases such as `type Pair<T>=Block<T,2>` are supported.

Scalar constants support finite f32/f64 arithmetic, comparisons, casts and per-operation rounding. Short-circuit operands are both type-checked. Trait bounds and const parameters on aliases or inherent impl declarations remain unsupported. Layout intrinsics
remain ordinary checked expressions, not constant-expression operators. The
runtime regression entry uses the shared primary-compiler const fixture
and an actual fixed-size matrix stored in `Vec`, plus multi-module constants:

```sh
python3 tests/bootstrap_constants.py --compiler "$WORK/core-stage4" \
  --work-dir "$WORK/core-constants" --sanitize
```

Generic payload enums use a real tag and union payload in both emitters.
`match` checks nested variants, nonempty tuples, integer and boolean literals,
bounded integer ranges, guards and binding scope. The subject is evaluated once.
Only a matching tag exposes its payload. A failed guard preserves its writes
and moves but contributes no static coverage. Correlated columns matter.
`Bits(true, _)` and `Bits(_, true)` still miss `Bits(false, false)`.
Overlapping ranges may jointly cover a domain or make a later arm unreachable.
Both endpoints must fit the subject type. Use `0..=255` for all of `u8`.
For floats, use explicit guards. Under strict floating-point semantics,
`x!=x` selects NaN and `x==0.0` selects both signed zeros. Direct float,
string and character patterns remain unavailable. See [pattern semantics
and differential tests](LANGUAGE04.md) for ownership and coverage limits.

```sh
python3 tests/bootstrap_patterns.py --compiler "$WORK/core-stage4" \
  --reference-compiler "$WORK/aethc" --work-dir "$WORK/core-patterns" --sanitize
```

Synchronous `?` evaluates its operand once. Both enums must have exactly two
variants of the same family. `Ok(T)/Err(E)` propagates the original error with
an identical error type. `Some(T)/None` returns the target's empty variant
without reading a payload. Names of the enum types, success types and tag
order can differ. Conversions between the two families require an explicit match.
`Option`, `Result`, `Vec<T>` and zero-sized `Vec<()>` consumers run natively.
Enum values, including enums nested in a struct, currently have no foreign
by-value ABI; use explicit pointer interfaces at that boundary.

Integer `for name in start..end` evaluates both bounds once, keeps the binding
local to each iteration, and preserves `break` and `continue`. The exclusive
upper bound follows the primary compiler's existing range syntax. Enum and
constant declarations are importable without `pub`, matching the primary
resolver; functions, structs, aliases and statics retain explicit visibility.

## Bare-metal C and LLVM

Both compilers accept `#![no_std]` roots for
`x86_64-unknown-none` and `aarch64-unknown-none`. Select `--backend llvm`
(the self-host default) or `--backend c` for `check` and `--emit-obj`.
Use `--emit-llvm` or `--emit-c` to inspect the corresponding source.
`--cc` selects a target-capable Clang for C and for assembling self-hosted
LLVM IR. Provide startup code, a linker script and an ELF linker.

```sh
aethc-native build examples/kernel/timer.aeth --target x86_64-unknown-none \
  --backend c -O2 --emit-obj -o "$OUT/timer.o"
```

When compiling the C by hand, use the correct Clang target, the strict C
options above and `-ffreestanding`. Add `-mno-red-zone` on x86-64 even for
separate worker objects, and `-mstrict-align` on AArch64. For x86-64 interrupt
code, keep handlers in an integer-only unit with `-mgeneral-regs-only`.
The drivers select it for integral handler units. In a mixed unit only the
handler carries this restriction, preserving the normal floating-point ABI
for other functions. The handler retains the address of the incoming frame
through its final compiler memory barrier to keep stores visible to IRET.
`@interrupt` requires `#![no_std]` on `x86_64-unknown-none`. A concrete
handler returns void and receives a pointer to five unpacked `u64` frame
fields, with an optional `u64` hardware error code. Handlers use integer
and pointer operations and typed memory intrinsics. Calls to ordinary
functions, inline assembly and suspension are rejected.
Their LLVM interrupt calling convention preserves the interrupted context.
QEMU runs the same Aether periodic timer and ordinary worker compiled by the
seed and the self-host at O0 and O2. Both compilers now accept `@naked` on parameterless void functions with
only nonempty operandless assembly in `unsafe` blocks. Assembly owns the
return. Use `#[no_mangle]` for a named entry from a linker script. The
self-host also checks standalone `asm!` with integer and raw-pointer
inputs and multiple mutable bindings for `out` and `inout`. Use general
register class `r`, or `&r` for an output overwritten before the last
input read. The default permits a late output to reuse an input register.
Fixed `a,b,c,d,S,D` registers require x86-64. Explicit clobbers are `cc`
and `memory`. Operand numbers start at zero in source order, ignoring
clobbers. Write `$$` for a literal dollar. Register names in an x86 template
have one percent sign. See [wide multiplication](../examples/asm_test.aeth).

Both compilers reject duplicate output bindings and out-of-range placeholders
during checking. Use one `inout` instead of declaring a fixed register twice.
Operands are evaluated in source order and results written back after the
instruction. The self-host accepts at most 30 operands including clobbers.
Projected destinations, vector operands and other native constraint classes
still require the seed. The C route uses Clang/GCC extensions. Both routes
trust the assembly, including its effects and assignment of every output.
The QEMU tests run both backends against an emulated debug console,
periodic interrupts, a software interrupt and an exception with a hardware
error code. They never execute privileged port instructions on the host. See the [timer](../tests/kernel_timer.py),
[bare-metal ABI test](../tests/bootstrap_kernel_target.py) and
[bootable page pool](../tests/kernel_boot.py).

## Scope and budgets

The self-hosted compiler implements a subset of the primary compiler. Its data
model covers the supported 64-bit hosts and these two freestanding targets.
Clang performs optimization and instruction selection.

In `0.4.0-dev`, the native loader uses an explicit depth-first stack.
Defaults are 4096 modules (including inline modules), depth 256, 64 MiB of
input and 768 MiB for the zeroed chunk arena. The arena includes headers and
unused tails. It is released on success and failure. It is separate from host
toolchain memory. To restore the 0.3.3 limits pass
`--max-modules 256 --max-depth 64 --source-mib 32 --arena-mib 512` to the
self-hosted compiler or its LSP. Maximum accepted values are 65536, 1024,
512 and 4096 respectively. A larger cap reserves no memory up front.
Nesting of `use` groups is independently bounded at 128. Syntax and AST depth
remain bounded. The driver atomically renames the staged file after success.
Failed compilation leaves an existing output intact. Output may not replace the
entry source or any imported source, including canonical path aliases. Handles and raw pointers in compiled programs have explicit
lifetimes. Values explicitly declared with `own T` can use a typed `@drop` destructor for scope exits, errors and cancellation.

Validation includes recursive heap structures, NUL-containing files, call and
assignment order, numeric boundaries, malformed inputs, and ASan/UBSan builds
of the compiler compiling itself and loading valid/invalid module graphs. The
external file-statistics project combines heap ownership, byte parsing, private
helpers, imported structs and filesystem I/O. Run its module corpus separately
with `python3 tests/bootstrap_modules.py --compiler /path/to/aethc-core
--work-dir /external/work/core-modules`; `--compare` accepts another generation
for byte-identical generated C checks. Results contain stage hashes, sizes, commands
and single-run timings. The earlier placeholder `src_aether/*.aeth` pipelines
and stale bootstrap binaries were removed; their history remains in Git.

The Core emitter selects a C identifier prefix disjoint from the program's
foreign function names. Generated helpers, types and bindings share this
prefix. External calls retain the requested ABI names. The bootstrap suite
links an independently compiled C companion and executes both the foreign
functions and the generated arithmetic helpers at O0, O2 and with sanitizers.

A positive integer literal explicitly cast to `u64` or a raw pointer accepts
the full 64-bit unsigned range. Ordinary signed arithmetic before a cast keeps
its signed division semantics.

The direct LLVM path is selected explicitly:

```sh
aethc-core project/main.aeth --emit-llvm -o program.ll
clang -O2 program.ll -lm -o program
python3 tests/bootstrap_llvm.py --compiler /external/work/bootstrap/stage4 \
  --work-dir /external/work/bootstrap-llvm
```

This second runner starts with an already self-hosted Core compiler. That
compiler builds the new compiler's complete module graph through C;
the resulting compiler emits LLVM IR for its complete source. Three consecutive
LLVM-built generations must reproduce identical `.ll` bytes. The LLVM-built
compiler must also reproduce the current emitter's C output exactly, comparing
the same implementation built through C and through LLVM. The runner
blocks accidental calls to Rust `aethc`, runs external module projects, and
executes heap/aggregate, file I/O, short-circuit, numeric, UTF-8, and C ABI
workloads at O0/O2. Its ASan/UBSan build instruments the C-built compiler while
it executes the Aether-written LLVM emitter; it does not claim C-front-end
UBSan instrumentation for arbitrary LLVM IR inputs.

The LLVM emitter uses explicit control flow and typed values: local storage is
allocated once at function entry, struct values retain their layout, pointer
indexing uses `getelementptr`, and short-circuit operands have actual conditional
branches. Integer operations wrap without `nsw`/`nuw`; division/remainder guards
trap zero and signed MIN/-1. Float casts use LLVM saturating conversion intrinsics, following the
[LLVM language reference](https://llvm.org/docs/LangRef.html#saturating-floating-point-to-integer-conversions).
Scalar and pointer C ABI calls use the target's narrow-integer rules and C
varargs promotions. The LLVM emitter supports external C record arguments and
results on Apple arm64, System V x86-64 and Windows x64. The x86-64 freestanding
target uses System V. On Windows, records of 1, 2, 4 or 8 bytes travel as
integers of that width. For other sizes, the caller passes a 16-byte-aligned
copy of an argument or supplies storage for the result. By-value records with
zero-sized members or zero total size are rejected. Opaque record pointers can
still cross the ABI. The Windows native suite links independent C callers and
callees against the code emitted by the second-stage compiler.

Existing application/standard-library validation is separate from compiler
fixtures:

```sh
python3 tests/bootstrap_production.py --compiler /external/work/bootstrap-llvm/stage4 \
  --work-dir /external/work/bootstrap-production
```

This runner compiles the unchanged `examples/upgrade/accumulator.aeth` and its
real `stdlib/parse_int.aeth` dependency through both self-hosted emitters at
O0/O2. It verifies the live request/response loop, journal bytes, input limits,
and the established stdout/write/flush/close failure oracle. A second consumer
imports the unchanged `stdlib/args.aeth` and `stdlib/string.aeth`, exercising
owned buffers, argv boundaries, grouped aliases and aggregate values. There is
no application reimplementation in Python or C; C is used only for the existing
fault-injection shim and native code compilation.

The production runner also records `jxz-capability.json`, separately from
native application execution. The active JXZ source graph now builds through
both self-hosted emitters. Its independent command regression is:

```sh
python3 tests/bootstrap_enums.py --compiler /external/work/bootstrap-llvm/stage4 \
  --work-dir /external/work/bootstrap-enums --sanitize
python3 tests/bootstrap_jxz.py --compiler /external/work/bootstrap-llvm/stage4 \
  --work-dir /external/work/bootstrap-jxz
```

The JXZ runner distinguishes its compiler builder from JXZ's `AETHC` project
compiler, recording both paths and hashes. By default both are the self-hosted
compiler. It builds both JXZ backends, then exercises real init/build/run/test/
clean commands, argument boundaries, exit/signal status, preserved user output,
and a changing three-package dependency graph. `--project-compiler` permits an
explicit comparison compiler; that does not count as self-hosted project
compilation. This command runner does not claim LSP acceptance or full parity
with every feature of the primary compiler.


## Checked references and methods

The self-hosted compiler gives `&T` and `&mut T` distinct type identities. Convert an address used by a manual C interface explicitly, for example `&mut n as *i32`. Passing an exclusive reference to a checked reference parameter reborrows it. A binding, assignment or return that transfers the reference checks subsequent uses. The compiler traces function result origins and releases loans after their last use. For ordinary aggregates, loans use the root storage identity, so simultaneous mutable loans of disjoint fields can be rejected. Shared references can be copied through records, arrays, tuples, enum payloads, nested references and closure captures. Aggregate values retain the union of their referenced storage origins across fields and branches. Borrowing an aggregate keeps both its own storage and embedded targets alive. Reference-valued blocks are checked at their exit. Exclusive-reference aggregate payloads and projected replacement of reference fields remain diagnosed until precise per-field moves are available.

A checked reference requires tracked, aligned storage. Copy a potentially
unaligned packed field into an aligned local before borrowing it. By-value
arguments and results of `extern "C"` or `#[no_mangle]` functions cannot
contain checked references, even inside records. See [borrowing and the C ABI](LANGUAGE04.md#内存所有权与-c-接口).

Inherent implementations can define associated functions, shared and mutable methods, and methods on generic records. Static and instance calls enter the same checked function path. Script can call typed Core methods. The regressions include an actual Vec-backed statistics module, private methods, references returned by methods, and a side-effecting receiver evaluated once.

### Native packed records, unions and static pointers

Core computes byte offsets once for both backends. `@repr(C)` and `@repr(packed)` apply to structs and unions. Construct a union with one named field. Reading or writing a union member requires an unsafe block. A newly constructed union zeroes the bytes beyond its active field. `offset_of(T, field)` uses the same layout as static address relocations and runtime reads. Checked storage includes nested packed records and arrays of unions holding pointers. On macOS the native driver selects classic dyld rebases when a packed static initializer contains a pointer relocation. When linking such emitted C, LLVM or objects separately, pass `-Wl,-no_fixup_chains` to Clang. The linker may report the intentionally unaligned slots. The validation entry is `tests/bootstrap_layout.py`.

### Opt-in owned resources

Core keeps `own T` distinct from the plain nominal record `T`. Adopting or releasing the payload uses an explicit unsafe cast; existing raw pointers and manual containers acquire no destructor implicitly. A by-value binding, argument, assignment or return transfers the resource and invalidates its old binding. Branches and loops retain possible moves, and a live borrow prevents a move. Reassignment requires the previous owner to have been consumed.

Declare one internal `@drop fn release(value: own T)` per canonical type. In 0.4.0-dev a nominal struct family can declare one unconditional destructor over all its type and constant parameters, in declaration order. The self-host materializes concrete destructors on the ordinary body worklist, including owners introduced by another destructor. Concrete overlaps, bounds on the destructor, contracts and duplicate markers are rejected. See [nested cleanup](../tests/regressions/bootstrap/owned/generic.aeth) and [the owned vector](../stdlib/owned_vec.aeth). Exposing a checked borrow of an owner as a pointer requires `unsafe` and the exact payload type. Both emitters consume the same lowered cleanup statements: reverse declaration order at scope exit, return, break, continue and `?`. A transferred value is skipped, and the destructor's own parameter is exempt. Call transfers commit only after every argument has evaluated, so an early return from a later argument still cleans the caller's live resource. An explicit close that returns an error can release the payload with an unsafe cast and report the result.

An internal `Some(own T)/None` or `Ok(own T)/Err(E)` enum moves as one value. E must be owner-free and reference-free. Unguarded matches and synchronous `?` transfer its payload. Scope cleanup checks the actual success tag, in either declaration order. A field read from a temporary owner keeps the owner live through the full expression, including nested calls and propagation. The field cannot be borrowed or assigned. A discarded owner or owned result lives to the end of its statement. Ordinary aggregates with nested owners and transfers of ownership through the C ABI remain unsupported. Owned value blocks and call-argument temporaries preserve moves and cleanup. Arguments are evaluated and saved in order. If a later argument replaces a consumed source binding, the call still receives the original value. If it exits early, the saved owners are destroyed. Access to a raw-pointer field of an owned resource remains an explicit unsafe operation. These restrictions preserve existing manual ABI behavior while the projection-aware ownership surface grows.

`tests/core_owned.py` compares shared rejection cases with the primary compiler and executes actual descriptor closure, heap release, conditional transfers, early exits and packed payloads through C and LLVM at O0/O2 and with ASan/UBSan.

A [local owner group](LANGUAGE04.md#局部资源组与部分移动) is a special case.
Initialize `let mut r:own Pair` directly with a matching unpacked record
literal. The record can contain direct owners and optional numeric or Boolean
fields. Each initializer becomes an independent local. Borrowing `r.right`
allows moving `r.left`. Refill an owner slot only after its previous value has
moved on every incoming path. Cleanup follows reverse initializer order,
including after a refill. The group has no aggregate address or destructor.
It cannot be moved as a whole, passed, returned, captured or stored in a
task frame. See [field moves and cleanup](../tests/regressions/language04/memory/fields.aeth).

### Captured closures in Core and Script

Core `|x: i64| -> i64 { base + x }` and Script `lambda (x: int) -> int: base + x` create a concrete environment value. Captures are copied when the closure is created; changing a captured field changes the environment, not the original local. Core requires a mutable closure binding for such calls. Each site has its own nominal type, so different closure sites cannot overwrite one fixed local even when their signatures match. Core `let f: _ = ...` infers a concrete closure type, including a closure returned by another call.

The self-hosted compiler supports nested closures, returned environments, immediate calls, generic callback parameters, closure fields in concrete generic records, array/record/enum captures, private module calls and const-generic algorithms using callbacks. References passed as closure parameters and references returned into the closure's own environment use the ordinary provenance checks. Closure environments do not expose a C ABI. Shared-reference captures retain checked provenance and prevent writes or escapes while live. Capturing exclusive references or owned resources remains explicitly rejected; no checked reference is erased into a raw pointer.

`tests/bootstrap_closures.py` checks the common Core/Script subset against the primary compiler and executes both native backends with optimization and sanitizers. The environment and exact hidden callee lower to ordinary typed nodes, so arithmetic, borrowing and code generation remain shared with named functions.

Core tuple types and values use structural identity: `(i32, i64)` denotes the
same type across modules, while a named record with those fields remains a
different type. Parentheses without a comma group an expression or type;
`(value,)` is a one-element tuple and `()` is Unit. Numeric projections such as
`value.1.0` retain integer field boundaries. Tuple construction evaluates each
operand once in source order and copies its value before later operands run.
Tuples support generic inference, array and enum storage, `Vec`, static
initializers, packed-record fields, zero-sized elements and ordinary returns in
both emitters. Read-only access to a temporary aggregate evaluates the value;
taking a reference still requires valid addressable storage.

Tuple values, including those nested in records, have no stable C ABI; use a
named C-compatible record at a foreign value boundary. Raw pointers to opaque
Aether-owned tuple storage remain available. Shared-reference tuple payloads retain checked provenance. Exclusive-reference and owner
projection restrictions still apply to tuple payloads. Per-field initialization
of a declared but uninitialized tuple is not migrated yet. The standalone
acceptance command covers the supported value semantics and explicitly checks
these storage boundaries:

```sh
python3 tests/bootstrap_tuples.py --compiler "$WORK/core-stage4" \
  --reference-compiler "$AETHC" --work-dir "$WORK/core-tuples" --sanitize
```

### Interface constraints and associated types

The 0.4 development compilers check nominal bounds on free functions,
including async functions. Each bound in `fn f<T:Read+Tagged>(x:&T)` requires
an explicit implementation. A declaration such as `type Item;` is supplied
by `type Item=i32;` in each implementation. Use `Self::Item` inside the
interface or implementation. A bound parameter can use `T::Item` when
exactly one bound declares that name. The receiver must be inferred
independently of its associated type.

Default bodies retain their lexical module. Concrete inherited methods
receive the same signature, effect and ownership checks as overrides.
Object-safe defaults support dynamic dispatch. Interfaces with associated
types currently require static dispatch. See the [examples and differential
tests](LANGUAGE04.md) for the supported syntax and inference limits.

### Borrowed dynamic interfaces

The self-hosted compiler implements `&dyn Interface` and `&mut dyn Interface`
as opaque closed-world values with a runtime tag and one active checked
reference. Concrete non-generic record implementations must exactly match
the interface signatures. Shared and mutable receiver rules, private direct
methods, effect bounds and returned-reference provenance remain enforced.
Descriptors can select different implementations at runtime; shared descriptors
can also enter aggregates and closure environments. They have no stable C ABI,
including when nested inside pointer-reachable records or unions. This is an
internal whole-program representation, not a separately linked plugin ABI.

Script imports the same Core interfaces, using `Dyn[I]`, `DynMut[I]`, `ref`,
`ref_mut` and `deref`. Local definite-assignment checking precedes storage
allocation: reference-bearing slots remain physically uninitialized until their
first assignment instead of receiving fabricated null references. Ordinary
Core source still requires a `let` initializer. Generic interface implementations
and exclusive-reference aggregate payloads remain outside this implementation.

`tests/bootstrap_dynamic.py` executes the original Core/Script dynamic workloads,
shared aggregate references, nested reference projections and private imported
implementations on C/LLVM O0/O2 and with ASan/UBSan; it compares rejection cases
with the primary compiler.

Hosted execution provides the same twelve implicit names as the primary
compiler: `print`, `println`, `print_i64`, `println_i64`, `puts`, `alloc`,
`malloc`, `free`, `atof`, `strcmp`, `exit` and `assert`. Visible source functions
and imports take priority. Their parameter types, Unit/value results and
IO/allocation/read/panic effects are checked before lowering; `exit` is a
diverging expression, including in an initializer or short-circuit operand.
Printing treats the string as data, and `assert(false)` traps in both backends.

A root `#![no_std]` disables these implicit calls across the loaded module graph;
explicit declarations remain available. It can coexist with `#![no_main]`.
This flag does not promise a libc-free executable or a new target ABI. The
self-hosted implementation currently uses 64-bit host allocation sizes. Hosted
C symbols such as `malloc`, `printf` and the `strto*` family must match their
platform signatures; freestanding explicit declarations retain their chosen
ABI. Raw pointer pointee spellings may differ across a C boundary, while scalar
width, return and variadic mismatches are rejected.

In `0.4.0-dev` the seed and native compiler share [the C ABI table](../src/host_abi.def).
Its fixed entries cover 103 shared names and six Windows CRT names. The
`win:` entries select the declarations for the compilation target, including
`_wfopen` and the 64-bit seek and tell APIs. They leave other targets free to
declare their own shims. Rows marked `?` only select a header and
known pointer positions, e.g. for platform-specific `va_list` and `off_t`.
When porting a declaration, spell allocation and I/O counts as `usize` and
check C `long` separately (32 bits on Windows x64, 64 on the tested LP64 targets).
Use the Windows stdlib seek adapters for large files. Aether integer literals
in an unconstrained variadic tail default to i64. Pass an explicit `as i32`
for C `%d`. Format strings and pointee validity remain caller obligations.
Hosted C output uses the C headers and handles conversion end pointers via
a temporary and a byte copy. After editing the table, run
`python3 scripts/host_headers.py`. Its generated lookup is checked in, so
building the compiler never runs the generator.

```sh
python3 tests/bootstrap_hosted.py --compiler "$WORK/aethc-native" \
  --seed "$WORK/aethc" --work-dir "$WORK/core-hosted" --sanitize
```

This runner requests `--emit-c` or `--emit-llvm` explicitly, so it works with
both the bootstrap emitter CLI and the regular native compiler CLI.

### Cooperative async in both source forms

The self-hosted compiler lowers Core `async fn` and Script `async def` into
concrete owned frames. Calling an async function evaluates its arguments and
creates the frame; its body begins on `poll()`. `await yield_now()` yields once,
and awaiting a child preserves both parent locals and the child's frame until
its next poll. `Pending`, `Ready(value)` and `Finished` distinguish suspension,
completion and repeated polling. `is_finished()` observes completion; `cancel()`
consumes the task. Script drives a task with `block_on(...)` or awaits it from
an async function, including typed imports of Core async functions.

Every persistent slot is a real `Empty`/`Full` enum. An inactive slot never
fabricates a value or reference. The ordinary owner checker and cleanup pass
handle restored values, return expressions, cancellation and reverse-order
destruction. Only generated storage transfers are unsafe; user code retains its
original checks. A task dropped before its first poll releases its captured
owners; cancellation after suspension also releases a stored child.

This surface is cooperative and single-threaded, without an implicit executor.
Core accepts type and const-generic async constructors, typed local async
closures with immutable value captures, and Result or Option propagation.
Conditions, short-circuit operators and return values can contain awaits.
A suspending `if`, `match` or value block can supply an argument to a named
call with a known by-value parameter type. Earlier arguments are saved once.
Only the selected arm runs. Match guards must be synchronous and bindings
carried into a suspending arm must be copyable values.

For `let r:&T=&x;`, each resume can borrow the restored `x` again if `x` is
an immutable, copyable local or by-value parameter. The frame stores no
address for `r`. This exception excludes mutable loans, field projections
and borrowed owners. Other checked loans must end before suspension. Async
declaration contracts, explicit effect bounds, suspension inside `unsafe`
and suspending loops with invariants remain unsupported.

Each function allows 64 static suspension points and 1024 control-flow
blocks. Inline child paths are acyclic and contain at most 32 frames.
Recursive paths require an explicit `await box_task(child(...))` edge on
each cycle. This hosted allocation traps on allocation failure or a 33rd
indirect edge. See [async semantics and differential tests](ASYNC04.md)
for examples, cancellation behavior and remaining restrictions.

`tests/bootstrap_async.py` runs the shared Core/Script workloads through the
self-hosted C and LLVM backends at O0/O2 and with ASan/UBSan. It also verifies
shared rejection cases and preserves existing output files after failed checks.
