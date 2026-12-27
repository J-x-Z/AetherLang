#!/usr/bin/env python3
"""Summarize existing AC1 receipts only. Pass a workspace, raw, or direct-* directory.
Example: python3 -B direct_evidence.py --root RUN_ROOT > direct.csv
"""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

FIELDS = ('revision compiler_sha12 file section graph dtype backend numerator denominator '
          'fixed_ids runs events words max_ulp nan_differences selected_p50_ns portable_p50_ns '
          'selected_p95_ns portable_p95_ns ratio_p50 ratio_p95 raw_cpu_gap detail').split()
HOST = ('llvm', 'c', 'direct-llvm', 'isa')
GPU = ('metal', 'vulkan')
BACKENDS = HOST + GPU + ('wasm',)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path, digest=None):
    data = path.read_bytes()
    require(not digest or sha256(data).hexdigest() == digest, 'report digest mismatch: '+path.name)
    return json.loads(data)


def discover(root):
    root = root.resolve()
    if root.name.startswith('direct-'):
        return [root]
    return sorted({d for p in [root, root/'agent/direct', root/'raw', root/'final/raw']
                   for d in p.glob('direct-*') if d.is_dir()})


def collect(d):
    # Never export absolute SDK, source or object locations from the receipts.
    diag = d.parent.name == 'direct' and d.parent.parent.name == 'agent'
    stage = d.parent.parent
    prefix = 'agent/direct/' if diag else ('final/raw/' if stage.name == 'final' else 'raw/')
    commit = stage/'logs/pack.commit'
    revision = 'diagnostic' if diag else (commit.read_text().strip()[:12] if commit.is_file() else 'unknown')
    require(re.fullmatch('[0-9a-f]{7,12}|diagnostic|unknown', revision), 'invalid revision')
    compiler = None
    rows = []

    def add(f, section, graph, dtype, backend, n, total, **values):
        rows.append(dict(revision=revision, compiler_sha12=compiler[:12], file=prefix+d.name+'/'+str(f),
                         section=section, graph=graph, dtype=dtype, backend=backend,
                         numerator=n, denominator=total, **values))

    def report(path, digest):
        nonlocal compiler
        r = read(d/path, digest)
        key = r['toolchain']['compiler_sha256']
        require(r['format'] == 'aether.competition.1' and compiler in (None, key), 'mixed compilers')
        compiler = key
        return r

    if (d/'result.json').is_file():
        root = read(d/'result.json')
        types = {}
        for graph, rec in root['graphs'].items():
            f = graph+'/report.json'
            r = report(f, rec['report_sha256'])
            dtype = types[graph] = r['precision']['dtype']
            require(root['source_sha256'] == r['source_sha256'] and r['graph'] == rec['graph']
                    and rec['rejections'] == r['rejections'] and r['mode'] == 'verify', 'graph mismatch')
            cs = {x['id']:x for x in r['candidates']}
            require(len(cs) == len(r['candidates']), 'duplicate candidate')
            rejected = Counter(x['backend'] for x in rec['rejections'])
            hit = Counter()
            for h in rec['host']:
                require(h['last_session']['error'] == 0 and not h['max_ulp'] and h['runs'] > 0
                        and all(v < 0 for k in ('rejected', 'rejected_run') for v in h.get(k,{}).values()), 'host check')
                counts = Counter({int(k):v for k,v in h['hits'].items()})
                require(counts == Counter({i:n*h['runs'] for i,n in Counter(h['ids']).items()})
                        and all(cs[i]['backend'] in HOST for i in counts), 'host hit mismatch')
                hit.update(counts)
            host = rec['host']
            for k in ('rejected', 'rejected_run'):
                errors = [v for h in host for v in h.get(k,{}).values()]
                if errors:
                    add('result.json', 'host_'+k, graph, dtype, 'host', sum(v<0 for v in errors), len(errors))
            add('result.json', 'fixed_host_plans', graph, dtype, 'host', len(host), len(host),
                runs=sum(h['runs'] for h in host), events=sum(hit.values()), words=sum(h['words'] for h in host),
                max_ulp=max(h['max_ulp'] for h in host), nan_differences=sum(h['nan_payloads'] for h in host),
                detail='events=symbol calls; includes mixed plans')
            for dev in rec['device']:
                route = [cs[i]['backend'] for i in dev['ids']]
                stat, v = dev['stats'], dev['verification']
                require(Counter(route) == Counter({k:n for k,n in dev['passes'].items() if n})
                        and stat['dispatches'] == len(route) and not stat['error'] and not stat['calls']
                        and v['bitwise'] and not v['rejected'], 'device path')
                hit.update(dev['ids'])
                add('result.json', 'fixed_device_passes', graph, dtype, '>'.join(route), stat['dispatches'],
                    len(route), runs=stat['runs'], events=stat['dispatches'], words=v['words'],
                    max_ulp=v['max_ulp'], nan_differences=v['nan_payloads'],
                    detail=f"upload_B={stat['uploaded']} download_B={stat['downloaded']}")
            for b in rec['attempted']:
                candidates = [x for x in cs.values() if x['backend'] == b]
                verified = [x['verification'] for x in candidates if x['verified'] and x['verification']['verified']]
                require(len(verified) == rec['verified'].get(b, 0), 'candidate count mismatch')
                require(all(v['id'] in cs and v['max_ulp'] == 0 and (v['bitwise'] or v['nan_payloads'] > 0)
                            for v in verified), 'candidate precision')
                checks = [v['device'] for v in verified if 'device' in v]
                require(all(x['passes'] > 0 and not (x['pending'] or x['buffers'] or x['failure'])
                            for x in checks), 'device work or cleanup')
                note = f"generated={len(candidates)} bitwise={sum(v['bitwise'] for v in verified)} rejected={rejected[b]}"
                note += ' events='+('symbol_calls' if b in HOST else 'device_passes' if b in GPU else 'outside_ACX')
                if rejected[b]:
                    note += ' '+','.join(sorted(set(x['reason'] for x in rec['rejections'] if x['backend'] == b)))
                if checks:
                    note += ' differential_passes='+str(sum(x['passes'] for x in checks))
                add(f, 'verified_candidates', graph, dtype, b, len(verified), len(candidates)+rejected[b],
                    fixed_ids=sum(bool(hit[x['id']]) for x in candidates),
                    events=sum(hit[x['id']] for x in candidates), words=sum(v['words'] for v in verified),
                    max_ulp=max((v['max_ulp'] for v in verified), default=''),
                    nan_differences=sum(v['nan_payloads'] for v in verified), detail=note)
            cases = rec.get('split_complex')
            if graph == 'hadamard' and not cases and (d/'complex.json').is_file():
                cases = read(d/'complex.json')
            if cases:
                note = ' '.join(f'{k}={max(v[k] for v in cases):.6g}'
                                for k in ('amplitude_abs','probability_abs','norm_abs'))
                add('result.json' if rec.get('split_complex') else 'complex.json', 'split_complex', graph,
                    'f32_vs_f64', 'host', len(cases), len(cases), detail=f"pairs_each={cases[0]['pairs']} "+note)
        negatives = root['rejected']
        require(set(negatives) == set('float64 mixed shift wide forward orphan cuda webgpu'.split()), 'negative set')
        add('result.json', 'expected_rejections', 'AC1', 'various', 'unavailable_or_invalid',
            sum(bool(x) for x in negatives.values()), len(negatives), detail=' '.join(sorted(negatives)))
        for f in sorted(d.glob('abi-*/result.json')):
            a = read(f)
            require(a['calls'] and a['programs'] == len(a['kernels']), 'incomplete ABI')
            add(f.relative_to(d), 'abi_kernels', 'AC1', 'f32+u32', '+'.join(a['backends']),
                a['programs'], len(a['kernels']), events=a['calls'], words=a['elements'],
                nan_differences=a['nan_payload_differences'], detail='lanes='+'+'.join(map(str, a['lanes'])))
        for f in sorted(d.glob('wasm-*/result.json')):
            wasm = read(f)
            for graph, variants in wasm['graphs'].items():
                for mode, v in variants.items():
                    check = v['verification']
                    require(mode != 'simd128' or any(s['ops'] for s in v['steps']), 'missing SIMD ops')
                    add(f.relative_to(d), 'node_graphs', graph, types[graph], mode,
                        int(check['bitwise'] and not check['rejected']), 1, words=check['words'],
                        max_ulp=check['max_ulp'], nan_differences=check['nan_payloads'],
                        detail='separate memories; not ACX')
    if (d/'pairs.json').is_file():
        pairs = read(d/'pairs.json')
        selected, eligible, raw_wins = Counter(), Counter(), Counter()
        ratios = {'p50_ns':[], 'p95_ns':[]}
        for idx, item in enumerate(pairs['rows']):
            f = f'pair-{idx}/report.json'
            r = report(f, item['report_sha256'])
            n = pairs['elements']
            x = r['shapes'][str(n)]
            plan, linked = x['plan'], x['execution']
            cs = {v['id']:v for v in r['candidates']}
            ids = [v['id'] for v in plan['steps'] if v['id']]
            require(x['profile_source'] == 'measured' and x['seed'] == item['seed'] and
                    ids == item['ids'] and [cs[i]['backend'] for i in ids] == item['selected']
                    and all(cs[i]['verified'] for i in ids), 'selection mismatch')
            require(r['validation']['refused_without_fallback'] and r['precision']['dtype'] == 'u32',
                    'unmatched shape not refused')
            measures = {int(i):v for i,v in x['measurements'].items()}
            require(set(measures) == {i for i,z in cs.items() if z['verified'] and z['backend'] != 'wasm'},
                    'candidate pool changed')
            for i,v in measures.items():
                require(cs[i]['verified'] and len(v['samples_ns']) == x['rounds'] and
                        v['check']['bitwise'] and v['check']['words'] == n, 'unverified measurement')
            eligible.update(set(cs[i]['backend'] for i in measures))
            selected.update(set(item['selected']))
            fused = {i:v['p50_ns'] for i,v in measures.items()
                     if cs[i]['backend'] in HOST and len(cs[i]['functions']) == len(r['graph'])}
            best = min(fused.values())
            raw_wins.update(set(cs[i]['backend'] for i in fused if fused[i] == best))
            for arm, v in linked.items():
                samples = sorted(v['timing']['samples_ns'])
                require(len(samples) == x['rounds'] and v['verification']['bitwise']
                        and v['verification']['words'] == n and not v['runtime']['error']
                        and v['runtime']['runs'] > 0, 'linked execution')
                require(arm != 'selected' or v['runtime']['calls']+v['runtime']['dispatches'] == len(ids),
                        'linked execution mismatch')
                for metric,pct in [('p50_ns',50),('p95_ns',95)]:
                    require(samples[(len(samples)*pct-1)//100] == item['linked_ns'][arm][metric]
                            == v['timing'][metric], 'pair summary mismatch')
            a,b = linked['selected']['timing'], linked['portable']['timing']
            for k in ratios:
                ratios[k].append(a[k]/b[k])
            gap = fused[ids[0]]/best-1 if len(ids) == 1 and ids[0] in fused else None
            if gap is not None:
                require(math.isclose(gap, item['raw_fused_gap'], abs_tol=1e-10), 'raw gap')
            add(f, 'measured_objects', 'labels', 'u32', '+'.join(item['selected']), len(measures), len(cs),
                runs=x['rounds'], words=n, selected_p50_ns=a['p50_ns'], portable_p50_ns=b['p50_ns'],
                selected_p95_ns=a['p95_ns'], portable_p95_ns=b['p95_ns'], ratio_p50=ratios['p50_ns'][-1],
                ratio_p95=ratios['p95_ns'][-1], raw_cpu_gap=gap,
                detail=f"seed={x['seed']} ids={'+'.join(map(str,ids))} warmup={x['warmup']} "
                       f"fused={int(len(ids)==1)} fallback_refused")
        for b in BACKENDS:
            add('pairs.json', 'auto_selected', 'labels', 'u32', b, selected[b], eligible[b],
                detail=f'raw_fused_cpu_wins={raw_wins[b]}' if b in HOST else
                       ('not admitted to native selection' if not eligible[b] else 'device'))
        for k,values in ratios.items():
            add('pairs.json', 'linked_faster_'+k, 'labels', 'u32', 'selected_vs_portable',
                sum(v < 1 for v in values), len(values), **{'ratio_'+k[:3]:median(values)},
                detail=f'losses={sum(v>1 for v in values)} ties={values.count(1)} range={min(values):.6g}..{max(values):.6g}')
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--out', type=Path, help='new CSV; default stdout')
    args = p.parse_args()
    rows = [row for d in discover(args.root) for row in collect(d)]
    require(rows, 'no complete direct reports')
    require(not any(marker in str(rows) for marker in ('/Volumes/', '/Users/', '/home/')), 'private path in projection')
    out = args.out.open('x', encoding='utf-8', newline='') if args.out else sys.stdout
    try:
        writer = csv.DictWriter(out, FIELDS, lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k:format(v, '.10g') if isinstance(v,float) else v for k,v in row.items()})
    finally:
        if args.out:
            out.close()


if __name__ == '__main__':
    main()
