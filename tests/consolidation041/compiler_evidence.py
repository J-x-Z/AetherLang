#!/usr/bin/env python3
"""Offline only. python3 -B compiler_evidence.py RUN_ROOT > compiler.csv"""
import argparse
import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median


def check(ok, where):
    if not ok:
        raise SystemExit("Missing or inconsistent evidence: " + str(where))


def read(path):
    return json.loads(path.read_bytes())


def select(main):
    # Do not follow the SDK root or command paths saved by the harness.
    items = [(f, read(f)) for f in sorted(raw.glob(main + "/report.json"))]
    items = [(f, r) for f, r in items if r.get("complete") and "llvm" in r and "old" in r]
    check(len(items) == 1, "select one completed --bootstrap sdk-bootstrap-<id>")
    return items[0]


def emit(file, domain, case, phase, arms, extra=None):
    # Each arm contains per-round lists of response times in ms.
    control = next(iter(arms)) if len(arms) > 1 else ""
    ref = None
    for arm, (identity, groups, peaks) in arms.items():
        xs = sorted(t for g in groups for t in g)
        check(xs and all(math.isfinite(t) and t >= 0 for t in xs), file)
        means = [sum(g) / len(g) for g in groups]
        row = dict(raw=file.relative_to(root).as_posix(), receipt=report.relative_to(root).as_posix(),
                   domain=domain, case=case, phase=phase,
                   arm=arm, control=control, blocks=len(groups), n=len(xs), min_ms=xs[0],
                   median_ms=median(xs), max_ms=xs[-1], **identity)
        for p, floor in ((95, 100), (99, 500)):
            if len(xs) >= floor:
                row[f"p{p}_ms"] = xs[math.ceil(p * len(xs) / 100) - 1]
        if peaks and all(peaks):
            field = "session_median_peak_bytes" if domain == "lsp" else "median_peak_bytes"
            row[field] = median(peaks)
        if ref is not None:
            check(len(ref) == len(means), file)
            if len(ref) >= 5 and all(ref):
                row["paired_drop_pct"] = median(100 * (x - y) / x for x, y in zip(ref, means))
        else:
            ref = means
        if extra:
            row.update(extra.get(arm, {}))
        output.append({k: round(v, 9) if isinstance(v, float) else v for k, v in row.items()})


def identity(sdk, tool="aethc-native"):
    return dict(version=sdk["version"], commit=sdk["commit"], manifest=sdk["manifest"],
                tool=tool, tool_sha256=sdk["compilers"][tool], llvm=sdk["toolchain"]["llvm"])


def matches(entries):
    return sorted((i.get("manifest"), i["sha256"]) for i in entries.values() if i.get("manifest")) == signatures


def bootstrap():
    for label, tool in (("c", "aethc-c"), ("llvm", "aethc"), ("llvm-chain", "aethc-core")):
        chain = label == "llvm-chain"
        f = (report.parent / label if chain else root / "package" / ("bootstrap-" + label)) / "results.json"
        proof = receipt["llvm"] if chain else receipt["package"][label]
        data = read(f)
        meta, rows = data["metadata"], data["checks"]
        check(hashlib.sha256(f.read_bytes()).hexdigest() == proof["receipt"] and meta["complete"]
              and meta["seed_sha256"] == new["compilers"][tool] and len(rows) == proof["checks"]
              and all(r["passed"] for r in rows), f)
        fixed = "llvm-three-generations-identical" if chain else "three-generations-byte-identical"
        end = next(i for i, r in enumerate(rows) if r["name"] == fixed)
        for r in rows[:end]:
            ms = 1000 * r["seconds" if chain else "elapsed_seconds"]
            ident = dict(identity(new, tool), receipt_checks=len(rows))
            emit(f, "bootstrap", label, r["name"], {"seed:" + tool: (ident, [[ms]], [])})


def frontend():
    for meta in sorted(raw.glob("frontend-*/build.json")):
        info = read(meta)
        if info["trace"] or info["seed"] or not matches(info["drivers"]):
            continue
        f = meta.with_name("cases.json")
        for case, block in read(f).items():
            arms = {}
            for sdk in (old, new):
                name = next(k for k, t in info["drivers"].items() if t["manifest"] == sdk["manifest"])
                rows = block["blocks"][name]
                check([r["round"] for r in rows] == list(range(info["pairs"] + 1))
                      and all(r["exit"] == 0 for r in rows), f)
                arms[name] = (identity(sdk), [[r["ms"]] for r in rows[1:]], [r["rss_bytes"] for r in rows[1:]])
            emit(f, "frontend", *case.rsplit("-", 1), arms)


def builds():
    # Successive packages can contain the same compiler executable but
    # different drivers and libraries. Never infer the package from that
    # executable alone. Use the local manifest checked against bootstrap.
    manifests = [args.manifest] if args.manifest else sorted((root/"dist").glob("*/manifest.json"))
    matches = [m for m in manifests if hashlib.sha256(m.read_bytes()).hexdigest() == new["manifest"]]
    check(matches, "provide --manifest for the bootstrapped SDK")
    artifacts = {a["name"]: a["sha256"] for a in read(matches[0])["artifacts"]}
    for f in sorted(raw.glob("builds-*/results.json")):
        data = read(f)
        if data["compiler_sha256"] != new["compilers"]["aethc-native"] or not data["measured"]:
            continue
        check(data["status"] == "passed", f)
        check(data["driver_sha256"] == artifacts["jxz-native"] and
              data["cc_sha256"] == artifacts["aether-cc"], f)
        binding = "tools"
        if "kit_manifest_sha256" in data or "sysroot_manifest_sha256" in data:
            check(data.get("kit_manifest_sha256") == new["manifest"] == data.get("sysroot_manifest_sha256"), f)
            binding = "tools+manifest"
        groups = defaultdict(list)
        for i, row in enumerate(data["rows"]):
            c = row["cache"]
            check(row["whole_observed"] == row["incremental_observed"] and c["hits"] + c["compiled"] == c["total"]
                  and c["reasons"].count("hit") == c["hits"] and c["jobs"] == data["jobs"], f)
            groups[row["project"], row["case"], row["llvm"], row["source_sha256"]].append((i, row))
        for (project, case, llvm, source), entries in groups.items():
            indices, rows = zip(*entries)
            ident = dict(identity(new), llvm=llvm, jxz_sha256=data["driver_sha256"], jxz_version=data["driver_version"],
                         source_sha256=source, cc_sha256=data["cc_sha256"], sdk_binding=binding,
                         indices="|".join(map(str, indices)))
            arms = {}
            for arm in ("whole", "incremental"):
                samples = [r[arm + "_measurement"] for r in rows]
                check(all(s["exit"] == 0 for s in samples), f)
                arms[arm] = (ident, [[s["ms"]] for s in samples], [s["rss_bytes"] for s in samples])
            cache = {k: "|".join(str(r["cache"][k]) for r in rows) for k in ("hits", "total", "compiled")}
            emit(f, "jxz", project, case, arms, {"incremental": dict(cache, jobs=data["jobs"])})


def editor():
    for meta in sorted(raw.glob("editor-*/context.json")):
        info = read(meta)
        if not info["bench"] or not matches(info["programs"]):
            continue
        f = meta.with_name("raw.jsonl")
        entries = [json.loads(line) for line in f.read_text().splitlines()]
        for name in info["cases"]:
            rows = [r for r in entries if r["case"] == name]
            check([r["round"] for r in rows] == list(range(info["pairs"]))
                  and len({v["response_sha256"] for r in rows for v in r["results"].values()}) == 1, f)
            for phase in rows[0]["results"]["C"]["ns"]:
                arms = {}
                for arm, sdk in (("C", old), ("D", new)):
                    check(info["programs"][arm]["manifest"] == sdk["manifest"], f)
                    groups = [[t / 1e6 for t in r["results"][arm]["ns"][phase]] for r in rows]
                    peaks = [r["results"][arm]["peak_bytes"] for r in rows] if phase == "initialize" else []
                    arms[arm] = (identity(sdk), groups, peaks)
                emit(f, "lsp", name, phase, arms)


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("root", type=Path, help="run root containing raw/ and package/")
parser.add_argument("--manifest", type=Path, help="pinned SDK manifest if dist/ is absent")
parser.add_argument("--bootstrap", default="sdk-bootstrap-*", help="specific raw/ directory name if multiple")
args = parser.parse_args()
root = args.root.resolve()
raw = root / "raw"
check(Path(args.bootstrap).name == args.bootstrap and args.bootstrap.startswith("sdk-bootstrap-"), args.bootstrap)
report, receipt = select(args.bootstrap)
old, new = receipt["old"], receipt["sdk"]
signatures = sorted((s["manifest"], s["compilers"]["aethc-native"]) for s in (old, new))
output = []
bootstrap()
frontend()
builds()
editor()
check({r["domain"] for r in output} == {"bootstrap", "frontend", "jxz", "lsp"}, "expected all four domains")
fields = ("domain case phase arm control blocks n min_ms median_ms max_ms p95_ms p99_ms paired_drop_pct "
          "median_peak_bytes session_median_peak_bytes hits total compiled jobs version commit manifest tool tool_sha256 llvm jxz_version "
          "jxz_sha256 cc_sha256 source_sha256 sdk_binding receipt_checks raw indices receipt").split()
writer = csv.DictWriter(sys.stdout, fields, lineterminator="\n")
writer.writeheader()
writer.writerows(output)
