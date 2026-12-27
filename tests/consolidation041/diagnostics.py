"""Replay all archived first diagnostics and the 9 mismatching live edits."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / 'engineering04'))
from measure import checksum
from script_parity import lsp_diagnostics, marked


def repair(name, text):
    if name == "naked_hash.aeth":
        token, code, fixed = "demo", "E2402", text.replace("#[naked]", "")
    elif name == "script_duplicate.ath":
        token, code, fixed = "名", "E2003", text.replace(", 名:int", ", alias:int")
    elif name == "unicode_script_inline.ath":
        token, code, fixed = "len", "E2001", text.replace('len("😀é中") + missing', '1')
    elif "缺失" in text:
        token, code, fixed = "缺失", "E2001", text.replace("缺失", "1")
    elif '" +' in text:
        token, code, fixed = "missing", "E2001", text[:text.index("return")]+"return 1\n"
    else:
        token, code, fixed = "missing", "E2001", text.replace("missing", "1")
    # Remove the original i64 annotation for the i32 process ABI.
    fixed = fixed.replace("def main() -> int:", "def main():")
    at = text.index(token, text.index(",")+1 if name == "script_duplicate.ath" else 0)
    _, loc = marked(text[:at]+"«"+token+"»"+text[at+len(token):])
    return code, loc, fixed


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("compiler", "seed", "work-dir"):
        p.add_argument("--"+arg, required=True, type=Path)
    a = p.parse_args()
    if not __debug__:
        p.error("assertions required")
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="diagnostics-", dir=a.work_dir.resolve()))
    source = ROOT/"docs/results/language04/attributes.json"
    archive = json.loads(source.read_bytes())
    targets = set(archive["remaining_code_or_span_differences"])
    os.environ.pop("AETHER_PATH", None)
    results = {}
    tools = (a.compiler.resolve(), a.seed.resolve())
    edits = 0
    for case in archive["cases"]:
        name, text = case["file"], case["source"]
        assert Path(name).name == name and name not in results
        path = out / name
        path.write_bytes(text.encode())
        previous = case["diagnostics"][2:]
        pairs = []
        for exe, old in zip(tools, previous):
            proc = subprocess.run([exe,"check","--error-format","json",path],
                                  capture_output=True, timeout=20)
            assert proc.returncode == old[0] and proc.returncode in (0, 1), (name, proc)
            d = json.loads(proc.stderr or proc.stdout) if proc.returncode else {}
            pos = d.get("location", {})
            actual = [proc.returncode,d.get("code"),pos.get("start"),pos.get("end")]
            pairs.append(actual)
            if name not in targets:
                assert actual == old, (name, actual, old)
                continue
            code, loc, fixed = repair(name, text)
            assert actual == [1,code,loc["start"],loc["end"]], (name,actual,loc)
            assert all(pos[k] == val for k, val in loc.items()), d
            expected = dict(start=dict(line=loc["line"]-1,character=loc["utf16_column"]),
                            end=dict(line=loc["end_line"]-1,character=loc["end_utf16_column"]))
            errs, ok = lsp_diagnostics(exe, path, [text, fixed])
            assert len(errs) == 1 and not ok, (name,errs,ok)
            assert errs[0]["code"] == code and errs[0]["range"] == expected
            assert path.read_bytes() == text.encode()
            edits += 1
        assert pairs[0] == pairs[1], (name,pairs)
        results[name] = pairs[0]
    assert len(results) == 72 and edits == 18 and len(targets) == 9
    report = dict(archive=checksum(source), compilers=list(map(checksum, tools)), edits=edits,
                  results=results, rejected=sum(v[0] for v in results.values()))
    assert report["rejected"] == 52
    (out/"results.json").write_text(json.dumps(report, indent=2)+"\n")
    print("72 matched, 52 rejected, 18 LSP edit pairs", out)


if __name__ == "__main__":
    main()
