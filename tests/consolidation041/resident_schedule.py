#!/usr/bin/env python3
"""Repeat the 19q resident holdout with one live control and the current kit's
frozen cache. --audit-only checks existing inputs/receipts without executing
anything or writing files. Full run requires a schedule matrix with both GPUs.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import time

PINNED = ('cpu', 'metal', 'vulkan')
ARMS = PINNED + ('auto',)
# Only the original portable AQI identities cross runs, never timing data.
AQI = {17: 'd5c8838c471662f3125827fdd7dc631816f79194ab7e57927e6ea64d02196e52',
       19: '94f468370b23a960ed3f899c6bd9c2536f34a077e56d277eb7f005689cee7be9',
       21: 'd4a861b997742b02cf30d0411e4093f856bdf632cace9fda42ba9c957f43fe49'}
PRE = ('plan_ns', 'cache_ns', 'identity_ns', 'probe_ns', 'decision_ns', 'pipeline_ns')
WARM = ('submit_ns', 'wait_ns', 'read_ns', 'queue_ns', 'kernel_ns')


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def digest(p):
    return sha256(p.read_bytes()).hexdigest()


def quantile(x, pct):
    return sorted(x)[(len(x)*pct-1)//100]


def spread(values):
    m = median(values)
    return dict(median=m, mad=median(abs(v-m) for v in values),
                min=min(values), max=max(values), n=len(values))


def estimate(points, shape, engine, signature):
    # Same workload and fingerprint. Interpolate in amplitudes as place_estimate.
    q = shape['qubits']
    anchors = {p['qubits']: p['p50_ns'] for p in points if p['engine'] == engine and
               p['signature'] == signature and abs(p['qubits']-q) <= 2 and
               all(k == 'qubits' or p[k] == v for k, v in shape.items())}
    lo, hi = max(k for k in anchors if k <= q), min(k for k in anchors if k >= q)
    f = 0 if lo == hi else (2**(q-lo)-1)/(2**(hi-lo)-1)
    return dict(anchors=[lo, hi], ns=anchors[lo]+f*(anchors[hi]-anchors[lo]))


def validate(x, c, arm, expected):
    p, q, selected = x['profile'], c['shape']['qubits'], x['selected']
    require(x['schema'] == 'aether.schedule/1' and x['status'] == 'ok' and x['stage'] == 'complete'
            and x['error'] == 0 and x['fallback'] is False and x['requested'] == arm, 'status/fallback')
    require(x['program_sha256'] == expected and x['runtime_sha256'] == c['runtime']
            and x['machine'] == c['machine'] and x['budget_bytes'] == c['budget']
            and x['seed'] == c['seed'] and x['output'] == 'state'
            and x['scope'] == 'warm' and x['preference'] == 'throughput'
            and all(p[k] == v for k, v in c['shape'].items()), 'input/runtime/workload drift')
    require(selected in PINNED and p['engine'] == PINNED.index(selected)+1, 'engine')
    devices = {v['engine']: v for v in x['candidates']}
    require(set(devices) == set(PINNED) | {'cuda'} and len(x['candidates']) == 4, 'engine list')
    d = devices[selected]
    require(d['reason'] == 'eligible' and d['provider_status'] == 0 and d['signature'] == p['signature']
            and p['signature'] == c['signatures'][selected] and all(not v['load_pct'] for v in devices.values())
            and 0 < d['required_bytes'] <= c['budget'], 'capacity or signature')
    if arm == 'auto':
        require(x['reason'] == 'measured_warm', 'auto did not use measured cache')
        for name, est in c['estimates'].items():
            v = devices[name]
            if v['reason'] == 'no_faster_cached_point':
                require(est['ns'] >= c['estimates'][selected]['ns'], 'pruned cheaper point')
            else:
                require(v['reason'] == 'eligible' and v['signature'] == c['signatures'][name]
                        and v['anchors'] == est['anchors'] and math.isclose(v['estimate_ns'], est['ns'],
                        rel_tol=1e-9, abs_tol=0.5), 'missing or stale estimate '+name)
    else:
        require(arm == selected and x['reason'] == 'pinned' and
                all(v['reason'] == 'not_requested' for k, v in devices.items() if k != arm), 'forced arm')
    first, *warm = x['samples']
    require(len(warm) == x['warm_repetitions'] == c['repeat'] and 0 <= x['norm_error'] <= 1e-5
            and (selected == 'cpu' or 0 <= x['max_cpu_delta'] <= 2e-6), 'numerical check or count')
    for i, row in enumerate(x['samples']):
        require(row['total_ns'] > 0 and row['release_ns'] == row['sample_ns'] == 0, 'execution')
        if i:
            require(row['allocation_ns'] == row['upload_ns'] == row['bytes_up'] == 0, 'not resident')
        if selected == 'cpu':
            require(row['submits'] == row['passes'] == row['bytes_up'] == row['bytes_down'] == 0, 'CPU')
        else:
            require(row['submits'] > 0 and row['passes'] == p['gates']+1 and
                    row['bytes_down'] == 8*(1 << q) and (i or row['bytes_up'] > 0), 'GPU readback')
    times = [r['total_ns'] for r in warm]
    require(p['first_ns'] == first['total_ns'] and p['setup_ns'] == d['init_ns']+x['pipeline_ns']
            and x['cold_ns'] == p['setup_ns']+p['first_ns'] and
            x['cold_including_selection_ns'] == p['first_ns']+sum(x[k] for k in PRE)
            and (p['p50_ns'], p['p95_ns']) == (quantile(times, 50), quantile(times, 95)), 'timing receipt')


def prepare(a, kit, sizes):
    base = a.input
    costs = json.loads((base/'costs.json').read_bytes())
    lines = lambda name: [json.loads(s) for s in (base/name).read_text().splitlines()]
    train, held = lines('calibration.jsonl'), lines('holdout.jsonl')
    points = costs['points']
    canonical = lambda rows: sorted(json.dumps(p, sort_keys=True) for p in rows)
    require(costs['schema'] == 'aether.cost/1' and canonical(points) ==
            canonical(t['profile'] for t in train), 'cache differs from calibration')
    require({t['program'] for t in train}.isdisjoint([AQI[q] for q in sizes]), 'training overlap')
    runtime = digest(kit/'aether-schedule')
    cases, files = {}, {'costs.json': base/'costs.json'}
    for q in sizes:
        row, = [t for t in held if t['shape'] == 'live' and t['qubits'] == q and
                (t['scope'], t['goal']) == ('warm', 'throughput')]
        name = row['id']
        require(name in (f'test-live-{q}-1-warm-throughput', f'test-live-{q}-5-warm-throughput')
                and digest(base/'inputs'/(name+'.aqi')) == row['program'], 'matrix AQI')
        path = (a.aqi_dir or base/'inputs') / f'test-live-{q}-5-warm-throughput.aqi'
        require(path.is_file() and digest(path) == AQI[q],
                f'{q}q exact variant 5 required. Use SV_TEST_VARIANT=4 or --aqi-dir ORIGINAL/inputs')
        files[path.name] = path
        refs = {k:json.loads((base/'raw'/f'{name}-{k}.json').read_bytes()) for k in ARMS}
        x = refs['cpu']
        shape = dict(algorithm=x['profile']['algorithm'], precision=32, qubits=q, batch=1, resident=1,
                     gates=12, rotations=0, controlled=4, readout=0, shots=0)
        sig = {k:refs[k]['profile']['signature'] for k in PINNED}
        c = cases[q] = dict(file=path.name, program=AQI[q], matrix_program=row['program'], runtime=runtime,
            machine=x['machine'], shape=shape, signatures=sig, repeat=x['warm_repetitions'], seed=x['seed'],
            budget=x['budget_bytes'], estimates={k:estimate(points, shape, i+1, sig[k])
                                                for i,k in enumerate(PINNED)})
        require(3 <= c['repeat'] <= 101 and c['budget'] % 1048576 == 0, 'repeat or budget')
        for arm in ARMS:
            validate(refs[arm], c, arm, row['program'])
    return cases, files


def order(round_no, index):
    # Four-period Williams design. Each ordered pair occurs once per block.
    shift = (round_no+2*index) % 4
    return [ARMS[(i+shift) % 4] for i in (0, 1, 3, 2)]


def command(c, arm):
    args = ['jxz', 'qisa', 'schedule', 'bench', arm, c['file'], 'fp32',
            '--repeat', str(c['repeat']), '--scope', 'warm', '--prefer', 'throughput',
            '--work', 'resident', '--batch', '1', '--shots', '0', '--seed', str(c['seed'])]
    if c['budget'] != 536870912:
        args.extend(['--budget-mib', str(c['budget']//1048576)])
    if arm == 'auto':
        args.extend(['--cache', 'costs.json'])
    return args


def summarize(rounds):
    arms, paired = {}, []
    for arm in ARMS:
        xs = [r[arm] for r in rounds]
        warm = [v for x in xs for v in x['samples'][1:]]
        periods = [v['total_ns'] for v in warm]
        metrics = {k:spread([x[k] for x in xs]) for k in (*PRE, 'cleanup_ns',
            'cold_including_selection_ns', 'process_wall_ns', 'rss_peak_bytes', 'queue_peak_bytes')
            if all(x.get(k) is not None for x in xs)}
        for k in ('setup_ns', 'first_ns', 'p50_ns', 'p95_ns'):
            metrics[k] = spread([x['profile'][k] for x in xs])
        arms[arm] = dict(selected=dict(Counter(x['selected'] for x in xs)), round_spread=metrics,
            warm_n=len(warm), pooled_p95_ns=quantile(periods, 95) if len(warm) >= 100 else None,
            warm_phase_medians={k:median(v[k] for v in warm) if all(v[k] is not None for v in warm)
                                else None for k in WARM})
    for i, group in enumerate(rounds):
        costs = {k:group[k]['profile']['p50_ns'] for k in ARMS}
        best = min(costs[k] for k in PINNED)
        selected = group['auto']['selected']
        paired.append(dict(round=i+1, order=list(group), warm_p50_ns=costs, selected=selected,
            best=[k for k in PINNED if costs[k] == best], best_ns=best, selected_ns=costs[selected],
            metal_vs_vulkan=costs['metal']/costs['vulkan']-1, policy_regret=costs[selected]/best-1,
            throughput_loss=1-best/costs[selected], observed_auto_vs_best=costs['auto']/best-1,
            observed_auto_vs_same_engine=costs['auto']/costs[selected]-1))
    delta = [v['metal_vs_vulkan'] for v in paired]
    total = sum(v['best_ns'] for v in paired)
    return dict(arms=arms, paired=paired, metal_vs_vulkan=spread(delta),
        metal_faster=sum(d < 0 for d in delta), vulkan_faster=sum(d > 0 for d in delta),
        policy_regret=spread([v['policy_regret'] for v in paired]),
        weighted_regret=sum(v['selected_ns'] for v in paired)/total-1,
        auto_vs_best=spread([v['observed_auto_vs_best'] for v in paired]),
        throughput_loss_above_5pct=sum(v['throughput_loss'] > .05 for v in paired),
        winner_at_every_round=('vulkan' if min(delta)>0 else 'metal' if max(delta)<0 else None))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', required=True, type=Path)
    ap.add_argument('--kit', required=True, type=Path)
    ap.add_argument('--work-dir', type=Path)
    ap.add_argument('--aqi-dir', type=Path, help='optional original variant 5 inputs directory')
    ap.add_argument('--rounds', type=int, default=8)
    ap.add_argument('--control', type=int, choices=(17, 21), default=17)
    ap.add_argument('--note', default='', help='operator-recorded power, thermal and concurrent load conditions')
    ap.add_argument('--audit-only', action='store_true')
    a = ap.parse_args()
    require(a.rounds >= 6 and (a.audit_only or a.work_dir), 'need at least six rounds and --work-dir')
    kit = a.kit.resolve()
    if not (kit/'jxz').is_file():
        kit = (kit/'bin').resolve()
    sizes = [19, a.control]
    cases, files = prepare(a, kit, sizes)
    hashes = {k:digest(v) for k,v in files.items()}
    config = dict(schema='aether.schedule.resident/1', cases=cases, rounds=a.rounds, files=hashes,
        jxz_sha256=digest(kit/'jxz'), script_sha256=digest(Path(__file__)), note=a.note,
        commands={q:{k:command(c, k) for k in ARMS} for q,c in cases.items()},
        position_balanced=a.rounds % 4 == 0, energy='uncalibrated',
        interpretation=['Only fresh bench receipts contribute to results. The reference matrix supplies configuration.',
            'Each process has a first execution excluded from its warm quantiles. Independent unit is a round.',
            'Pooled warm p95 is descriptive. Per-round p95 reproduces the native receipt, not an independent tail estimate.',
            'Setup overlaps probe and pipeline. GPU/kernel and queue times overlap wait. Do not sum these fields.',
            'Process wall includes launch, validation and cleanup. Native cold cost ends at the first execution.',
            'Policy regret compares the chosen pinned arm to the fastest pin. Auto timing is a different execution.'])
    if a.audit_only:
        print(json.dumps(config, indent=2))
        return
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix='schedule-followup-', dir=a.work_dir)).resolve()
    print(out, flush=True)
    (out/'raw').mkdir()
    for name, path in files.items():
        (out/name).write_bytes(path.read_bytes())
        require(digest(out/name) == hashes[name], 'copy changed '+name)
    (out/'config.json').write_text(json.dumps(config, indent=2)+'\n')
    env = dict(os.environ, PATH=str(kit), MVK_CONFIG_LOG_LEVEL='1', AETHER_SCHEDULE=str(kit/'aether-schedule'))
    samples = {q:[] for q in sizes}
    for r in range(a.rounds):
        for q in (sizes if r%2 == 0 else sizes[::-1]):
            group = {}
            for pos, arm in enumerate(order(r, sizes.index(q))):
                path = out/'raw'/f'{r+1:02d}-{q}q-{pos+1}-{arm}'
                args = config['commands'][q][arm]
                with path.with_suffix('.json').open('xb') as stdout, path.with_suffix('.log').open('xb') as stderr:
                    start = time.perf_counter_ns()
                    rc = subprocess.run([kit/'jxz', *args[1:]], cwd=out, env=env, stdout=stdout,
                                        stderr=stderr, timeout=120).returncode
                    wall = time.perf_counter_ns()-start
                require(rc == 0, 'bench failed, see '+str(path))
                x = json.loads(path.with_suffix('.json').read_bytes())
                validate(x, cases[q], arm, AQI[q])
                x['process_wall_ns'] = wall
                group[arm] = x
                with (out/'progress.jsonl').open('a') as f:
                    print(json.dumps(dict(round=r+1, q=q, position=pos+1, arm=arm, selected=x['selected'],
                        process_wall_ns=wall, receipt_sha256=digest(path.with_suffix('.json')))), file=f)
            samples[q].append(group)
    for k, p in files.items():
        require(digest(p) == digest(out/k) == hashes[k], 'input changed '+k)
    require(digest(kit/'jxz') == config['jxz_sha256'] and
            digest(kit/'aether-schedule') == cases[19]['runtime'], 'kit changed')
    report = {**config, 'results':{q:summarize(samples[q]) for q in sizes}, 'status':'ok'}
    (out/'report.json').write_text(json.dumps(report, indent=2, allow_nan=False)+'\n')
    print(out/'report.json')


if __name__ == '__main__':
    main()
