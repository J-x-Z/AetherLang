#!/usr/bin/env python3
"""Verify a native LLVM release, the installed Rust pairing and ABI fallback."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"systems"))
from lto_checks import EX, MASK, check, config, lto, oracle, require


def options(a):
    flags = []
    for name in ("llvm_bin", "llvm_version", "linker", "rustc"):
        value = getattr(a, name)
        if value:
            flags += ["--"+name.replace("_", "-"), value]
    return flags


def summary(state):
    keys = ("requested", "mode", "fallback", "cc", "llvm_version", "lld", "rustc", "rust_host",
            "rust_llvm_version", "target", "archive", "build_ns")
    result = {key: state[key] for key in keys if key in state}
    result["modules"] = [{k: b[k] for k in ("producer", "thin_summary", "sha256")}
                         for b in state.get("bitcode", [])]
    if state["mode"] in ("thin", "full"):
        require(result["modules"] and all(b["thin_summary"] == (state["mode"] == "thin")
                                          for b in result["modules"]), result)
        require(state.get("lld"), "expected a matched LLD")
    return result


def mixed_inputs(run, out, state, other):
    # A real Rust -> C++ template -> C -> Aether call chain. Both imports
    # have native equivalents, so rejection must preserve all four semantics.
    sources = [
        ("chain.c", "extern unsigned aq_step(unsigned,unsigned);\n"
         "unsigned c_step(unsigned x){return aq_step(x ^ 7u,17u);}\n"),
        ("chain.cpp", 'extern "C" unsigned c_step(unsigned);\n'
         'template<unsigned K> unsigned mix(unsigned x){return c_step(x)+K;}\n'
         'extern "C" unsigned cpp_step(unsigned x){return mix<29>(x);}\n'),
    ]
    flags = []
    for i, (name, body) in enumerate(sources):
        src = out/name
        src.write_text(body)
        cc = state["clang"] if not i else state["cxx"]
        bc, obj = out/(name+".bc"), out/(name+".o")
        args = [cc, *state["sdk_flags"], *state["cpu_flags"], "-O3", "-fPIC"]
        run(*args, "-c", src, "-o", obj)
        run(*args, "-emit-llvm", "-c", src, "-o", bc)
        flags += ["--import-bc", bc, "--import-object", obj]
    if other:
        run(other/"clang", *state["sdk_flags"], "-O3", "-emit-llvm", "-c",
            out/"chain.c", "-o", out/"foreign.bc")
    host = out/"chain.rs"
    host.write_text('extern "C" {fn cpp_step(x:u32)->u32;}\n'
                    'fn main(){let mut x=std::env::args().nth(1).unwrap().parse::<u32>().unwrap();\n'
                    ' for i in 0..8191 {x=unsafe{cpp_step(x ^ i)};} println!("{}",x);}\n')
    return host, flags


def chain(run, kit):
    x = 0xffb1643b
    actual = int(run(kit/"bin/host", x, phase="execute"))
    for i in range(8191):
        x ^= i ^ 7
        x = (((x << 11) | (x >> 21))*1664525 + 1013904223 + 29) & MASK
    require(actual == x, f"mixed-language output {actual} != {x}")
    return x


def inspect(run, kit, state):
    # Losing tune-cpu on a generated hook is enough to block inlining on
    # some LLVM releases. Check attribute parity without prescribing an
    # optimizer's final inlining decisions.
    ir = (kit/"bitcode/QueueKit.ll").read_text()
    for name in ["aq_step", *state["intrinsics"]]:
        head = re.search(r"^define .*?@"+name+r"\(.*$", ir, re.M)
        require(head and all(x in head[0] for x in state["cpu_attributes"]), name+" target attributes")
    tools = Path(state.get("llvm_bin", Path(state["clang"]).parent))
    symbols = run(tools/"llvm-nm", kit/"bin/host", phase="inspect")
    return sorted(set(re.findall(r"\b_?(aq_(?:step|transform|version)|cpp_step|c_step)$", symbols, re.M)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--llvm-bin", type=Path)
    p.add_argument("--llvm-version", "--llvm-major")
    p.add_argument("--rustc")
    p.add_argument("--linker")
    p.add_argument("--other-llvm-bin", type=Path, help="also reject a real second major's bitcode")
    p.add_argument("--other-rustc", help="also pin an incompatible rustc and verify fallback")
    a = p.parse_args()
    if lto.MAC:
        os.environ.setdefault("MACOSX_DEPLOYMENT_TARGET", "12.0")
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    require(not any(out.iterdir()), "choose a new or empty --work-dir")
    run = lto.Commands(out/"commands.jsonl", out)
    cases = {}
    flags = options(a)
    if not a.llvm_bin and not a.llvm_version and not (os.environ.get("AETHER_LLVM_PREFIX") or
                                                       os.environ.get("AETHER_LLVM_VERSION")):
        p.error("supply --llvm-bin, --llvm-version or AETHER_LLVM_PREFIX")
    def build(key, host, mode, args):
        kit = out/key
        state = lto.publish(config(a, kit, "--mode", mode, "--host", host, *flags, *args))
        cases[key] = summary(state)
        cases[key]["retained"] = inspect(run, kit, state)
        return kit, state

    def strict(key, host, args):
        dest = out/(key+"-strict")
        try:
            lto.publish(config(a, dest, "--mode", "thin", "--host", host,
                               *flags, *args, "--require-lto"))
        except lto.Incompatible as error:
            require(not dest.exists() and str(error) == cases[key]["fallback"], str(error))
            cases[key]["strict"] = "rejected"
        else:
            raise ValueError("strict LTO unexpectedly succeeded for "+key)

    params = (0xfffffff9, 32769, 9)
    expected = oracle(*params)
    for lang, suffix in (("c", "c"), ("cpp", "cpp"), ("rust", "rs")):
        for mode in ("thin", "full"):
            key = lang+"-"+mode
            kit, state = build(key, EX/("host."+suffix), mode, [])
            if lang == "cpp":
                cpp = state
            if lang == "rust":
                rust = state
            mismatch = lang == "rust" and state["rust_llvm"] != state["llvm_major"]
            require(state["mode"] == ("static" if mismatch else mode), cases[key])
            if mismatch:
                require("rustc LLVM" in state["fallback"] and "aq_step" in cases[key]["retained"], cases[key])
            check(run, kit/"bin/host", params, expected)
            cases[key].update(step=expected[0], batch=expected[1])
            print(key, state["mode"], flush=True)

    other = a.other_llvm_bin.resolve() if a.other_llvm_bin else None
    host, imports = mixed_inputs(run, out, cpp, other)
    for mode in ("static", "thin", "full"):
        key = "mixed-"+mode
        kit, state = build(key, host, mode, imports)
        expected_mode = "static" if rust["rust_llvm"] != cpp["llvm_major"] else mode
        require(state["mode"] == expected_mode and len(state["imports"]) == 2, cases[key])
        if state["mode"] != "static":
            require(len(state["bitcode"]) == 3, cases[key])
        cases[key]["checksum"] = chain(run, kit)
        print(key, state["mode"], flush=True)

    if a.other_rustc or rust["rust_llvm"] != cpp["llvm_major"]:
        args = ["--rustc", a.other_rustc] if a.other_rustc else []
        key = "wrong-rustc"
        kit, state = build(key, host, "thin", [*imports, *args])
        require(state["mode"] == "static" and "rustc LLVM" in state["fallback"], cases[key])
        cases[key]["checksum"] = chain(run, kit)
        strict(key, host, [*imports, *args])

    # Exercise a deliberate non-linker, even when no second LLVM is installed.
    bad = {"wrong-linker": [*imports, "--linker", Path(cpp["llvm_bin"])/"llvm-ar"]}
    if other:
        foreign = imports.copy()
        foreign[1] = out/"foreign.bc"
        bad["wrong-producer"] = foreign
    for key, args in bad.items():
        # Use C as the host: a missing Rust pairing must not mask the reason.
        client = out/"client.c"
        client.write_text('#include <stdio.h>\nextern unsigned cpp_step(unsigned);\n'
                          'int main(void){unsigned x=0xffb1643bu;for(unsigned i=0;i<8191;++i)'
                          'x=cpp_step(x^i);printf("%u\\n",x);}\n')
        kit, state = build(key, client, "thin", args)
        require(state["mode"] == "static" and state.get("fallback") and
                not list((kit/"bitcode").glob("*.bc")), cases[key])
        if key == "wrong-producer":
            require("native_sha256" in state["imports"][0], cases[key])
        cases[key]["checksum"] = chain(run, kit)
        strict(key, client, args)
    data = dict(status="ok", cases=cases, llvm_version=cpp["llvm_version"],
                rust_llvm=rust["rust_llvm_version"], rust_paired=rust["rust_llvm"] == cpp["llvm_major"])
    (out/"results.json").write_text(json.dumps(data, indent=2, sort_keys=True)+"\n")
    print("checked", len(cases), "cases", out/"results.json")


if __name__ == "__main__":
    main()
