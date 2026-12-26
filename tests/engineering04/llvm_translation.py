#!/usr/bin/env python3
"""Exercise the LLVM translation validator through its public command line."""
import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]


def function(body, result="i8", args="i8 %x"):
    return f"define {result} @f({args}) {{\n{body}\n}}\n"


def arithmetic(expr, ty="i8"):
    return function(f"%v = {expr}\nret {ty} %v", ty, f"{ty} %x")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llvm-bin", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--tool", type=Path, default=ROOT/"tools/verify/llvm_translation.py")
    parser.add_argument("--require-smt", action="store_true")
    options = parser.parse_args()
    root = options.work_dir.resolve()
    root.mkdir(parents=True,exist_ok=False)
    llvm = options.llvm_bin.resolve()
    tool = options.tool.resolve()
    results = []

    def case(name, source, target, expected, *extra, mode="smt"):
        folder = root/name
        folder.mkdir()
        before, after = folder/"before.ll", folder/"after.ll"
        before.write_text(source)
        if target is None:
            subprocess.run([llvm/"opt","-S","-verify-each","-passes=instcombine",before,"-o",after],
                           check=True, timeout=60)
            assert after.read_text() != source
        else:
            after.write_text(target)
        command = [sys.executable,"-B",str(tool),str(before),str(after),"--function","f",
                   "--llvm-bin",str(llvm),"--json","--mode",mode,"--timeout","90",*extra]
        result = subprocess.run(command,cwd=folder,capture_output=True,text=True,timeout=105)
        (folder/"command.json").write_text(json.dumps(command,indent=2)+"\n")
        (folder/"result.json").write_text(result.stdout)
        if result.stderr:
            (folder/"stderr.txt").write_text(result.stderr)
        report = json.loads(result.stdout)
        status = report["status"]
        assert status==expected,(name,status,expected,report.get("reason"),result.stderr)
        assert report["verified"]==(status=="formally_verified"),name
        assert result.returncode=={"failed":1,"timeout":3,"unsupported":2,"unverified":2}.get(expected,0),name
        if status=="failed" and report.get("kind")!="llvm_verifier":
            assert "counterexample" in report,name
        if status not in ("timeout","failed"):
            for record in report["inputs"].values():
                assert len(record["checks"])==2 and record["status"]=="valid",name
        results.append({"case":name,"status":status,"verified":report["verified"]})
        (root/"summary.json").write_text(json.dumps(results,indent=2)+"\n")
        print(name,status,flush=True)
        return report

    try:
        import z3
        have_z3 = hasattr(z3,"BitVec")
    except (ImportError,OSError):
        have_z3 = False
    if options.require_smt and not have_z3:
        raise SystemExit("Z3 Python bindings required by --require-smt")

    add = arithmetic("add i8 %x, 1")
    nsw = arithmetic("add nsw i8 %x, 1")
    nuw = arithmetic("add nuw i8 %x, 1")
    double = arithmetic("mul i8 %x, 2")
    shift = arithmetic("shl i8 %x, 1")
    zero = function("ret i8 0")
    unchanged = function("ret i8 %x")
    prove = "formally_verified"
    fail = "failed"

    bounded = case("full-small-domain", double, shift, "bounded_verification", mode="bounded")
    assert bounded["stages"]["reference"]["tested"] == 257
    bad = case("overflow-replay", add, nsw, fail, mode="bounded")
    assert bad["counterexample"]["arguments"]["%x"]=="0x7f"
    assert bad["counterexample"]["source"]=="0x80"
    assert bad["counterexample"]["target"]=="poison"
    case("wide-differential",arithmetic("add i64 %x, %x","i64"),arithmetic("shl i64 %x, 1","i64"),
         "differentially_tested","--seed","123","--samples","137",mode="differential")
    case("wide-not-enumerated",arithmetic("add i64 %x, 0","i64"),arithmetic("sub i64 %x, 0","i64"),
         "unsupported",mode="bounded")
    case("timeout",double,shift,"timeout","--timeout","0")
    case("malformed",zero,function("ret i8 %absent"),fail)
    case("absent-symbol",zero,zero.replace("@f","@g"),"unsupported")
    case("different-target",'target triple = "aarch64-unknown-linux-gnu"\n'+zero,
         'target triple = "x86_64-unknown-linux-gnu"\n'+zero,"unsupported")
    case("unfrozen-undef",zero,arithmetic("add i8 %x, undef"),"unsupported")
    case("cfg-boundary",zero,function("br i1 true, label %l, label %r\nl:\nret i8 0\nr:\nret i8 1"),"unsupported")
    mem = function("%p = getelementptr inbounds i8, ptr %x, i64 1\n"
                   "%v = load i8, ptr %p, align 1\nret i8 %v",args="ptr %x")
    memory = case("unsupported-pointer-claims",mem,
                  mem.replace("ptr %x)","ptr noalias nonnull align 8 dereferenceable(8) %x)"),"unsupported")
    assert {"noalias","nonnull","align 8","dereferenceable(8)"} <= set(memory["added_assumptions"])
    assert "inbounds" in memory["inputs"]["before"]["assumptions"]
    fp = arithmetic("fadd float %x, 0.0","float")
    fast = case("unsupported-fast-math",fp,fp.replace("fadd ","fadd fast "),"unsupported")
    assert "fast" in fast["added_assumptions"]
    if not have_z3:
        print("SMT cases skipped: Z3 Python bindings unavailable")
        return

    case("instcombine",arithmetic("add i8 %x, 0"),None,prove,mode="auto")
    case("multiply-to-shift",double,shift,prove)
    bad = case("introduced-nsw",add,nsw,fail)
    assert bad["counterexample"]["arguments"]["%x"]=="0x7f"
    assert bad["stages"]["smt"]["replay"]=="aether-core-machine"
    case("removed-nsw",nsw,add,prove)
    case("introduced-nuw",add,nuw,fail)
    case("introduced-exact",arithmetic("ashr i8 %x, 2"),arithmetic("ashr exact i8 %x, 2"),fail)
    case("overshift",zero,arithmetic("shl i8 0, %x"),fail)
    case("signed-extension",function("%v = sext i8 %x to i64\nret i64 %v","i64"),
          function("%v = zext i8 %x to i64\nret i64 %v","i64"),fail)
    case("strengthened-result",unchanged,unchanged.replace("define i8","define noundef i8"),fail)
    bad = case("strengthened-input",zero,zero.replace("(i8 %x)","(i8 noundef %x)"),fail)
    assert bad["counterexample"]["arguments"]["%x"]=="poison"
    case("masked-poison",zero,arithmetic("select i1 false, i8 poison, i8 0"),prove)
    case("direct-poison",unchanged,function("ret i8 poison"),fail)
    case("empty-domain",function("ret i8 poison","noundef i8"),zero,"unverified")
    case("undef-refines-to-constant",function("ret i8 undef"),zero,prove)
    case("constant-to-undef",zero,function("ret i8 undef"),fail)
    frozen = function("%a = freeze i8 undef\n%v = xor i8 %a, %a\nret i8 %v")
    different = function("%a = freeze i8 undef\n%b = freeze i8 poison\n%v = xor i8 %a, %b\nret i8 %v")
    case("one-frozen-choice",zero,frozen,prove)
    case("two-frozen-choices",frozen,different,fail)
    case("freeze-nondeterminism",arithmetic("freeze i8 poison"),zero,prove)
    case("select-with-comparison",function("%c = icmp ult i8 %x, 7\n"
         "%v = select i1 %c, i8 %x, i8 %x\nret i8 %v"),unchanged,prove)
    vector = arithmetic("add <2 x i8> %x, <i8 1, i8 1>","<2 x i8>")
    case("vector-nsw",vector,vector.replace("add ","add nsw "),fail)
    case("vector-rewrite",vector,vector.replace("add ","sub ").replace("i8 1","i8 -1"),prove)
    print(f"{len(results)} LLVM translation cases passed")


if __name__ == "__main__":
    main()
