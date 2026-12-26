# Aether Script in the 0.4 development tree

Script (`.ath`) and Core (`.aeth`) use the same type checker and native backends in each compiler. The Rust seed lowers Script to mapped Core source. The self-hosted compiler lowers tokens to the typed Core pipeline directly. Both produce a native executable. The following example uses only the common subset.

```python
def combine(甲: int,
            β: int) -> int:
    return (甲 +
            β)

def main():
    total = combine(11, 4)
    if total != 15:
        return 1
    print('你好，Aether!')
    return 0
```

Use `aethc-native check sample.ath` followed by `aethc-native build sample.ath --backend llvm -O2 -o sample`. Select `--backend c` on a host with only a C compiler. For the seed, use `aethc` and a backend supported by its build.

## Source and migration

- Indent code with spaces. Dedent to an earlier indentation level. Blank and comment-only lines have no level. LF and CRLF are accepted. A newline within matching `()` or `[]` continues the current statement. Neither comments nor quoted strings change the delimiter stack. The lexical grouping limit is 256. Parsing and expression construction have additional depth limits.
- **Migration from earlier Rust seeds**. Some accepted a leading tab as four spaces. The self-host already rejected tab indentation. Replace each leading tab with exactly four spaces. For example, run the following once on a trusted UTF-8 file and review the new file before switching. Tabs inside literals are preserved.

```sh
python3 -c 'import re,sys;sys.stdout.buffer.write(re.sub(rb"(?m)^[ \t]+",lambda m:m[0].replace(b"\t",b"    "),sys.stdin.buffer.read()))' < old.ath > spaces.ath
aethc-native check spaces.ath
```

- Core and Script identifiers begin with an underscore or a Unicode alphabetic character. Subsequent characters may also be numeric. The pinned seed uses Rust `char::is_alphabetic` and `char::is_alphanumeric`. The self-host uses the [generated boundaries](../src_aether/core/identifier_data.aeth) from the same toolchain. Names are case sensitive and compared without Unicode normalization. Module files, external symbols, C compilers and linkers may impose additional restrictions. Prefer ASCII for a portable external ABI. LSP ranges use UTF-16 units.
- Use single or double quotes in Script. Escape handling follows the [Core literal rules](LANGUAGE.md). `str` has pointer representation `*u8`. A literal has static storage and must not be modified or freed. Passing a pointer does not transfer ownership. C consumers may stop at an embedded zero.
- The old design sketches for `@comptime`, automatic C header translation, classes and implicit allocator injection were never part of the working Script compiler. Unsupported constructs produce errors. Declare exact foreign signatures in a Core module, provide a typed wrapper for variadics, and import that wrapper in Script. Keep allocation, explicit release and ABI decisions at that boundary.

## Programming model

From lowest to highest, the precedence groups are `or`, `and`, prefix `not`,
`== !=`, `< <= > >=`, `|`, `^`, `&`, `<< >>`, `+ -`, `* / %`, then the numeric
prefixes `-` and integer `~`. Binary operators in a group associate left.
`True == 2 < 3` tests equality with the Boolean result of `2 < 3`. Express
an interval with `1 < x and x < 3`. Bind a side-effecting value once before
both tests. The pair of comparisons in `1 < x < 3` would order a Boolean
and an integer, so both compilers reject it. Explicitly group masks, e.g.
`(bits & 7) >= 3`, when translating to Core. The self-hosted compiler also
accepts a historical prefix `+`. Omit it for portability. See the
[executable precedence cases](../tests/regressions/script04/precedence.ath).

Use `def`, explicit parameter types and an optional result type. `int` means `i64`, `float` means `f64`, and `bool` is a Boolean. Sized numeric types are available. Local bindings are mutable and function-scoped. A read must have a value along every incoming path. A loop may execute zero times. Use `if`, `elif`, `else`, `while`, `for i in range(...)`, `break`, `continue`, `pass` and `return`. Logical `and` and `or` short circuit. See the [executable examples](../tests/regressions/script/compute.ath).

- Use [fixed arrays and constant dimensions](../tests/regressions/bootstrap/script/repeat.ath). Array elements and returned arrays have value semantics. Typed closures use [Callable signatures](../tests/regressions/script/closures.ath).
- Use `from module import name as alias` or `import module` for [typed Core imports](../tests/regressions/script/import_types.ath). See [bounded JSON input](../tests/regressions/script/json_input.ath) for a complete consumer.
- The return type of an imported factory retains its declaring module, including nested public type arguments. In the [circuit example](../examples/language04/circuit.ath), only `bell`, `sample_bell` and `show_bell` need importing. Explicitly naming a record still requires a visible declaration. Keep types exposed by public functions public for seed compatibility.
- [Async calls](../tests/regressions/async04/script_await.ath) may suspend in conditions and nested arguments. The [async specification](ASYNC04.md) describes supported suspension points, ownership and cancellation.
- See [language rules](LANGUAGE04.md) for contracts, ABI and borrow boundaries in Core. Use the checked Core interface for unsupported Script expressions.

`tests/engineering04/script_parity.py` checks grouped expressions, literal quoting, diagnostics, identifier categories, ABI linkage and the seed/self-host C and LLVM matrix. After intentionally changing the pinned Rust toolchain, build `scripts/identifier_ranges.rs` with `rustc --edition 2021`, inspect its stdout against `src_aether/core/identifier_data.aeth` and rerun the full matrix. No Rust process or locale service participates in identifier classification at run time.
