#!/usr/bin/env python3
"""Offline replay of tests/schedule/run.sh receipts. No providers or timing loops.

Use --input DIR for a complete schedule directory or --input replay.json.gz
for a portable projection. --pgo DIR optionally audits tests/systems/pgo.py.
Builds one small CPU-only adapter against the selected checkout's stdlib.
"""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
ENGINES = ('none', 'cpu', 'metal', 'vulkan', 'cuda')
SHAPE = 'algorithm precision qubits batch gates rotations controlled readout shots resident'.split()
POINT = SHAPE + 'engine signature setup_ns first_ns p50_ns p95_ns'.split()
PHASES = ('plan_ns', 'cache_ns', 'identity_ns', 'decision_ns', 'probe_ns', 'pipeline_ns')
SCHEMA = 'aether.schedule.replay/1'
NEGATIVE = dict(budget='admission', busy='admission', large='admission',
                axis='verified_unitary_prefix', malformed='cache', precision='usage')


def check(cond, detail):
    if not cond:
        raise ValueError(detail)


def canonical(obj):
    return json.dumps(obj, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def nearest(values, pct):
    return sorted(values)[(pct*len(values)-1)//100]


def project(folder, pgo):
    """Keep the measured scalar values, no binaries, AQI bodies or build paths."""
    def load(p):
        return json.loads((folder / p).read_bytes())

    def lines(p):
        return [json.loads(line) for line in (folder / p).read_text().splitlines()]

    train, held = lines('calibration.jsonl'), lines('holdout.jsonl')
    data = dict(schema=SCHEMA, train=train, held=held, cache=load('costs.json'),
                negative={}, aqis={}, raw={}, pgo=None)
    matrix = folder.parent / 'matrix.json'
    data['revision'] = json.loads(matrix.read_bytes()).get('revision') if matrix.is_file() else None
    for name in NEGATIVE:
        x = load(name+'.json')
        data['negative'][name] = [x['status'], x['stage'], x['fallback'], x.get('selected'),
                                  x['requested'], [c['reason'] for c in x.get('candidates', [])]]
    ids = {r['id'] for r in train+held}
    for name in sorted(ids):
        check(re.fullmatch('[A-Za-z0-9_-]+', name), 'invalid case name')
        data['aqis'][name] = sha((folder / 'inputs' / (name+'.aqi')).read_bytes())
        record = data['raw'][name] = {}
        for path in sorted((folder / 'raw').glob(name+'-*.json')):
            raw = path.read_bytes()
            x = json.loads(raw)
            engine = x['requested']
            check(path.name == name+'-'+engine+'.json' and engine not in record, path.name)
            y = record[engine] = {k: x[k] for k in (
                'schema', 'status', 'stage', 'requested', 'selected', 'reason', 'fallback',
                'energy_j', 'scope', 'preference', 'machine', 'runtime_sha256', 'program_sha256',
                'budget_bytes', 'host_available_bytes', 'seed', 'output', 'profile',
                'warm_repetitions', 'cold_ns', 'cold_including_selection_ns', 'norm_error',
                'rss_peak_bytes', 'queue_peak_bytes', *PHASES)}
            y['receipt_sha256'] = sha(raw)
            y['max_cpu_delta'] = x.get('max_cpu_delta')
            y['first'] = x['samples'][0]
            y['samples'] = [[v[k] for k in ('total_ns', 'submits', 'passes', 'bytes_up', 'bytes_down')]
                            for v in x['samples']]
            y['candidates'] = [{k: v[k] for k in ('engine', 'signature', 'reason', 'load_pct',
                'required_bytes', 'driver', 'provider_status', 'init_ns', 'estimate_ns')}
                for v in x['candidates']]
    if pgo:
        meta = json.loads((pgo/'results.json').read_bytes())
        data['pgo'] = {k: meta[k] for k in ('status', 'cases', 'llvm_version', 'sample_source',
            'trials', 'training_calls', 'count', 'unrelated_profile', 'target')}
        with (pgo/'samples.csv').open(newline='') as f:
            data['pgo']['samples'] = list(csv.DictReader(f))
    return data


def warm_stats(x):
    ns = [r[0] for r in x['samples'][1:]]
    return [(sum(ns)+len(ns)-1)//len(ns), nearest(ns, 99)]


def validate(data):
    check(data['schema'] == SCHEMA and data['cache']['schema'] == 'aether.cost/1', 'schema')
    for name, stage in NEGATIVE.items():
        status, step, fallback, selected, requested, reasons = data['negative'][name]
        check((status, step, fallback, selected) == ('error', stage, False, None), name)
        if stage == 'admission':
            check(requested == 'cpu' and reasons[0] == ('busy' if name == 'busy' else 'budget'), name)
    train, held, raw = data['train'], data['held'], data['raw']
    test = {r['id']: r for r in held}
    check(train and held and len(test) == len(held), 'empty or duplicate holdout')
    programs = [{r['program'] for r in rows} for rows in (train, held)]
    check(programs[0].isdisjoint(programs[1]), 'train/test AQI overlap')
    index = {(r['id'], r['engine']): r for r in train}
    check(len(index) == len(train) and not set(test).intersection(r['id'] for r in train), 'split')
    engines = {r['engine'] for r in train}
    check('cpu' in engines and engines <= set(ENGINES[1:]), 'engine sets')
    check(set(raw) == set(test) | {r['id'] for r in train}, 'raw coverage')
    points = data['cache']['points']
    check(sorted(map(canonical, points)) == sorted(canonical(r['profile']) for r in train), 'cost table')
    check(len({tuple(p[k] for k in POINT[:-4]) for p in points}) == len(points), 'duplicate cost key')
    machines, runtimes, signatures, drivers, counts = set(), set(), {}, {}, Counter()
    pinned = 0
    for name, records in raw.items():
        check(set(records) == (engines | ({'auto'} if name in test else set())), name+' backend set')
        keys = set()
        for requested, x in records.items():
            detail = name+' '+requested
            p, chosen = x['profile'], x['selected']
            check(x['schema'] == 'aether.schedule/1' and x['status'] == 'ok' and
                  x['stage'] == 'complete' and x['fallback'] is False and x['requested'] == requested,
                  detail+' status')
            check(x['energy_j'] is None, 'unexpected energy without trusted meter provenance')
            check(set(p) == set(POINT) and all(type(v) is int and 0 <= v < 2**53 for v in p.values()),
                  detail+' invalid profile')
            check(p['precision'] == 32 and p['algorithm'] == 1 and 1 <= p['qubits'] <= 31 and
                  chosen in engines and ENGINES.index(chosen) == p['engine'] and p['signature'] > 0,
                  detail+' profile key')
            check(x['program_sha256'] == data['aqis'][name] and
                  x['program_sha256'] == (test[name] if name in test else index[name, requested])['program'],
                  detail+' AQI')
            check([c['engine'] for c in x['candidates']] == list(ENGINES[1:]), detail+' candidates')
            c = x['candidates'][p['engine']-1]
            check(c['reason'] == 'eligible' and c['provider_status'] == 0 and c['signature'] == p['signature']
                  and c['load_pct'] == 0 and 0 < c['required_bytes'] <= x['budget_bytes'], detail+' admission')
            if requested != 'auto':
                check(requested == chosen and x['reason'] == 'pinned', detail+' forced substitution')
                pinned += 1
            if name not in test:
                check(p == index[name, requested]['profile'], detail+' calibration mismatch')
            keys.add((tuple(p[k] for k in SHAPE), x['scope'], x['preference'], x['seed'], x['output'],
                      x['budget_bytes'], x['warm_repetitions']))
            machines.add(x['machine'])
            runtimes.add(x['runtime_sha256'])
            check(signatures.setdefault(chosen, p['signature']) == p['signature'] and
                  drivers.setdefault(chosen, c['driver']) == c['driver'], detail+' stale engine')
            samples = x['samples']
            warm = [t[0] for t in samples[1:]]
            counts[len(warm)] += 1
            check(3 <= len(warm) == x['warm_repetitions'] <= 101 and 0 <= x['norm_error'] <= 1e-5,
                  detail+' warm samples')
            check((p['p50_ns'], p['p95_ns']) == (nearest(warm, 50), nearest(warm, 95)) and
                  p['first_ns'] == samples[0][0] == x['first']['total_ns'] and
                  p['setup_ns'] == c['init_ns']+x['pipeline_ns'] and
                  x['cold_ns'] == p['setup_ns']+p['first_ns'] and
                  x['cold_including_selection_ns'] == p['first_ns']+sum(x[k] for k in PHASES),
                  detail+' time summaries')
            if chosen != 'cpu':
                check(0 <= x['max_cpu_delta'] <= 2e-6, detail+' numerical check')
            for ns, submits, passes, up, down in samples:
                check(ns > 0 and ((submits == passes == 0) if chosen == 'cpu' else
                      (submits > 0 and passes == p['gates']+1+bool(p['shots']) and down > 0)),
                      detail+' device execution')
        check(len(keys) == 1, name+' noncomparable arms')
    check(len(machines) == len(runtimes) == 1, 'mixed machine/runtime archive')
    return dict(machine=machines.pop(), runtime_sha256=runtimes.pop(), engines=sorted(engines),
                signatures=signatures, drivers=drivers, revision=data['revision'], calibration=len(train),
                holdout=len(held), unique_programs=dict(train=len(programs[0]), holdout=len(programs[1])),
                forced_ok=pinned, rejection_receipts=len(NEGATIVE), warm_samples=dict(counts))


def query(records, warm=True, previous=0, fixed=0, fault=None):
    # Before ranking, expose only the shape, available engines and resource
    # envelope. Pinned times, original decisions and oracle labels stay out.
    out = [records['cpu']['profile'][k] for k in SHAPE]+[fixed, previous, int(warm)]
    for i, name in enumerate(ENGINES[1:], 1):
        if name not in records:
            out += [0, 32, 1, 0, 0, 0, 0]
            continue
        x = records[name]
        c = x['candidates'][i-1]
        cap = [c['signature'], 32, 0, c['load_pct'], c['required_bytes'], x['budget_bytes'],
               x['host_available_bytes'] or 0]
        if (fault == 'stale_cpu' and i == 1) or (fault == 'stale_gpu' and i != 1):
            cap[0] = 1 if cap[0] != 1 else 2
        if i == fixed and fault:
            index, value = dict(precision=(1, 64), unavailable=(2, 1), device_lost=(2, 2),
                                busy=(3, 100), budget=(5, 1))[fault]
            cap[index] = value
        out += cap
    return out


def decide(exe, rows, requests):
    words = [len(rows), len(requests)]
    for x in rows:
        words += [x['profile'][k] for k in POINT]+warm_stats(x)
    for q in requests.values():
        words.extend(q)
    check(all(type(v) is int and 0 <= v < 2**64 for v in words), 'request word')
    packet = (' '.join(map(str, words))+' ').encode('ascii')
    lines = subprocess.check_output([exe], input=packet, cwd=exe.parent).decode('ascii').splitlines()
    check(len(lines) == len(requests), 'missing decisions')
    decisions = {}
    for key, line in zip(requests, lines):
        r = line.split()
        check(len(r) == 33, 'malformed native adapter output')
        d = decisions[key] = {'latency': ENGINES[int(r[0])], 'latency_reason': r[1],
            'throughput': ENGINES[int(r[2])], 'throughput_reason': r[3],
            'balanced': ENGINES[int(r[-1])], 'estimates': {}}
        for name, offset in zip(ENGINES[1:], range(4, 32, 7)):
            reason, lo, hi, p50, p95, mean, tail = r[offset:offset+7]
            d['estimates'][name] = dict(reason=reason, anchors=[int(lo), int(hi)],
                throughput=float(p50) or None, latency=float(p95) or None,
                mean_ns=int(mean) or None, rank99_ns=int(tail) or None)
    return decisions


def checks(exe, data):
    rows = [data['raw'][r['id']][r['engine']] for r in data['train']]
    first = data['raw'][data['held'][0]['id']]
    checks = {fault: query(first, fault=fault) for fault in ('stale_cpu', 'stale_gpu')}
    for name in first:
        if name == 'auto':
            continue
        for fault in (None, 'unavailable', 'device_lost', 'precision', 'busy', 'budget'):
            checks[name, fault] = query(first, fixed=ENGINES.index(name), fault=fault)
    result = decide(exe, rows, checks)
    empty = decide(exe, [], {'auto': query(first), **{i: query(first, fixed=i) for i in range(1, 5)}})
    for goal in ('latency', 'throughput'):
        for choice in (result['stale_cpu'], empty['auto']):
            check(choice[goal] == 'cpu' and choice[goal+'_reason'] == 'uncalibrated_cpu' and
                  choice['balanced'] == 'none', 'missing CPU baseline')
        check(result['stale_gpu'][goal] == 'cpu', 'stale GPU admission')
        for i, name in enumerate(ENGINES[1:], 1):
            if name not in first:
                check(empty[i][goal] == 'none', 'forced missing provider')
                continue
            if name != 'cpu':
                check(result['stale_gpu']['estimates'][name]['reason'] == 'stale_fingerprint', name)
            check(empty[i][goal] == name and result[name, None][goal] == name, 'forced '+name)
            for fault in ('unavailable', 'device_lost', 'precision', 'busy', 'budget'):
                item = result[name, fault]
                check(item[goal] == 'none' and item['estimates'][name]['reason'] == fault,
                      'forced '+name+' '+fault)
    # Apply the same frozen training cache to both scopes; independently
    # evaluate all possible previous choices for the optional hysteresis run.
    requests = {}
    for r in data['held']:
        records = data['raw'][r['id']]
        for warm in (False, True):
            for previous in [0]+[ENGINES.index(k) for k in records if k != 'auto']:
                requests[r['id'], warm, ENGINES[previous]] = query(records, warm, previous)
    return decide(exe, rows, requests), len(checks)+len(empty)


def value(record, objective):
    if objective == 'cold':
        return record['cold_including_selection_ns']
    return record['profile']['p95_ns' if objective == 'latency' else 'p50_ns']


def choice(pinned, pick, goal, observed=None, why=None):
    values = {k: value(x, goal) for k, x in pinned.items()}
    best = min(values.values())
    winners = sorted(k for k, v in values.items() if v == best)
    result = dict(pick=pick, best=winners, best_ns=best, selected_ns=values[pick],
                  regret=values[pick]/best-1, reason=why)
    if observed is not None:
        result.update(observed_ns=observed, observed_ratio=observed/best)
    return result


def balanced(pinned, warm):
    # Ex-post oracle ranks from measured warm samples; no meter and no mixing
    # of units. The per-request bytes here are planned capacity, not traffic.
    def features(x):
        avg, tail = warm_stats(x)
        return (avg, x['profile']['p95_ns'], x['candidates'][x['profile']['engine']-1]['required_bytes'], tail)
    def rank(rows):
        score = {k: sum(w*sum(row[i] < x[i] for row in rows.values())
                        for i, w in enumerate((4, 3, 3))) for k, x in rows.items()}
        return min(score, key=lambda k: (score[k], rows[k][3], ENGINES.index(k))), score
    measured = {k: features(v) for k, v in pinned.items()}
    estimated = {k: (x['mean_ns'], int(x['latency']+0.5), measured[k][2], x['rank99_ns'])
                 for k, x in warm['estimates'].items() if x['mean_ns']}
    pick, predicted = rank(estimated)
    check(pick == warm['balanced'], 'native AVP rank drift')
    best, scores = rank(measured)
    return dict(pick=pick, best=best, predicted_scores=predicted, scores=scores,
                plan_bytes={k:v[2] for k, v in measured.items()}, score_gap=scores[pick]-scores[best],
                latency=choice(pinned, pick, 'latency'), throughput=choice(pinned, pick, 'throughput'))


def review(data, decisions):
    results = []
    for r in data['held']:
        key = r['id']
        records = data['raw'][key]
        auto = records['auto']
        pinned = {k: x for k, x in records.items() if k != 'auto'}
        warm = decisions[key, True, 'none']
        cold = decisions[key, False, 'none']
        current = warm if auto['scope'] == 'warm' else cold
        metric = auto['preference'] if auto['scope'] == 'warm' else 'cold'
        old = choice(pinned, auto['selected'], metric, value(auto, metric), auto['reason'])
        check((r['engine'], r['goal'], r['scope'], r['selected_ns'], r['auto_ns'], r['best_ns'],
               r['qubits']) == (auto['selected'], auto['preference'], auto['scope'], old['selected_ns'],
               old['observed_ns'], old['best_ns'], auto['profile']['qubits']), key+' archived oracle')
        observed = {c['engine']: c['reason'] for c in auto['candidates']}
        q = dict(id=key, program=r['program'], features={k: auto['profile'][k] for k in SHAPE},
                 historical=dict(objective=metric, decision=old, probe_outcomes=observed,
                    selected_again=current[auto['preference']] == auto['selected'],
                    setup={k:auto[k] for k in PHASES}, first=auto['first']),
                 warm=warm, cold=cold, modeled={})
        for goal in ('latency', 'throughput', 'cold'):
            row = cold if goal == 'cold' else warm
            selector = 'latency' if goal == 'cold' else goal
            pick = row[selector]
            item = choice(pinned, pick, goal, why=row[selector+'_reason'])
            if item['regret'] > 0:
                bounds = [row['estimates'][k]['anchors'] for k in [pick]+item['best']]
                item['miss'] = ('uncalibrated' if any(0 in v for v in bounds) else
                    'interpolated' if any(lo != hi for lo, hi in bounds) else 'exact_shape')
                item['best_probe_outcome'] = [observed[k] for k in item['best']] if goal == metric else None
                candidate = row['estimates'][item['best'][0]][selector]
                estimated = row['estimates'][pick][selector]
                if candidate and estimated:
                    item['estimated_edge_ns'] = candidate-estimated
                    item['estimated_edge_fraction'] = (candidate-estimated)/candidate
                if goal == 'cold':
                    item['best_without_selection'] = min(pinned, key=lambda k: pinned[k]['cold_ns'])
            q['modeled'][goal] = item
        if warm['balanced'] != 'none':
            q['modeled']['balanced'] = balanced(pinned, warm)
        results.append(q)
    return results


def summarize(results):
    a = [v for _, v in results]
    if not a:
        return None
    worst = max(results, key=lambda pair: pair[1]['regret'])
    total = sum(x['best_ns'] for x in a)
    chosen = sum(x['selected_ns'] for x in a)
    summary = dict(n=len(a), picks=dict(Counter(x['pick'] for x in a)),
                   misses=sum(x['regret'] > 0 for x in a),
                   over_5pct=sum(100*x['selected_ns'] > 105*x['best_ns'] for x in a),
                   sum_selected_ns=chosen, sum_item_min_ns=total, weighted_regret=chosen/total-1,
                   median_regret=nearest([x['regret'] for x in a], 50),
                   worst=dict(id=worst[0], **worst[1]))
    if 'observed_ns' in a[0]:
        worst_obs = max(results, key=lambda pair: pair[1]['observed_ratio'])
        summary.update(observed_to_min=sum(x['observed_ns'] for x in a)/total,
                       worst_observed=dict(id=worst_obs[0], **worst_obs[1]))
    return summary


def distribution(data, decisions, goal, small_weight, carry):
    # Equal cohorts in the full run: 30 small and 30 large. Weighting changes
    # frequency, not the timing evidence or the frozen calibration table.
    seq = []
    previous = 'none'
    selector = goal if goal != 'cold' else 'latency'
    switches = sticky = 0
    for r in data['held']:
        weight = small_weight if r['qubits'] <= 15 else 10-small_weight
        records = {k: x for k, x in data['raw'][r['id']].items() if k != 'auto'}
        for _ in range(weight):
            row = decisions[r['id'], goal != 'cold', previous if carry else 'none']
            pick, why = row[selector], row[selector+'_reason']
            sticky += why == 'hysteresis'
            switches += previous not in ('none', pick)
            previous = pick
            seq.append((r['id'], choice(records, pick, goal, why=why)))
    return dict(switches=switches, hysteresis=sticky, **summarize(seq))


def pgo_review(d):
    if not d:
        return None
    check(d['status'] == 'ok' and d['unrelated_profile'] == 'rejected', 'PGO archive status')
    stats = d['cases']
    check(stats['aether-use']['trained_calls'] == stats['aether-use']['profile_entries'] > 0 and
          stats['aether-use']['target_guard'] and stats['aether-use']['indirect_fallback'], 'PGO guard')
    cases = defaultdict(dict)
    for row in d['samples']:
        key = int(row['trial']), int(row['flip'])
        check(key[1] in (0, 1) and int(row['seed']) not in (17, 0xffffffff) and
              int(row['count']) == d['count'] and row['case'] not in cases[key] and int(row['ns']) > 0,
              'PGO sample')
        cases[key][row['case']] = row
    check(set(cases) == {(i, f) for i in range(d['trials']) for f in (0, 1)}, 'PGO missing pair')
    for trial, group in cases.items():
        check(set(group) == set(stats) and len({(v['seed'], v['checksum']) for v in group.values()}) == 1
              and {int(v['order']) for v in group.values()} == set(range(len(stats))),
              'PGO inputs/checksums '+str(trial))
    ret = {k: d[k] for k in ('llvm_version', 'target', 'training_calls', 'sample_source',
                              'count', 'trials', 'unrelated_profile')}
    ret['scope'] = 'separate systems/pgo.py indirect dispatch, no quantum PGO attribution'
    for flip, title in enumerate(('hot', 'reversed')):
        medians = {}
        for name, case in stats.items():
            obs = [int(group[name]['ns']) for (_, f), group in cases.items() if f == flip]
            medians[name] = nearest(obs, 50)
            check(all(nearest(obs, q) == case[title]['p%d_ns' % q] for q in (50, 95, 99)), 'PGO quantile')
        same = {k: medians['aether-'+k] for k in ('base', 'use', 'sample')}
        per_trial = []
        for (trial, f), arms in sorted(cases.items()):
            if f == flip:
                times = {k:int(arms['aether-'+k]['ns']) for k in same}
                best = min(times.values())
                per_trial.append((str(trial), dict(best_ns=best, selected_ns=times['use'], pick='use',
                    best=[k for k,v in times.items() if v == best], regret=times['use']/best-1)))
        ret[title] = dict(aether_p50_ns=same, against_per_trial_min=summarize(per_trial),
                          use_vs_base=same['use']/same['base']-1,
                          use_vs_best_aether=same['use']/min(same.values())-1,
                          best_aether=min(same, key=same.get))
    return ret


def report(data, source, decisions, ncontrols):
    rows = review(data, decisions)
    objectives = ('latency', 'throughput', 'cold')
    measured = {goal:summarize([(r['id'], r['historical']['decision']) for r in rows
                                if r['historical']['objective'] == goal]) for goal in objectives}
    model = {goal:summarize([(r['id'], r['modeled'][goal]) for r in rows]) for goal in objectives}
    balanced_rows = [(r['id'], r['modeled']['balanced']) for r in rows if 'balanced' in r['modeled']]
    model['balanced'] = dict(covered=len(balanced_rows),
        missed_min_rank=sum(x['score_gap'] > 0 for _, x in balanced_rows),
        picks=dict(Counter(x['pick'] for _, x in balanced_rows)),
        worst_rank_gap=max((x['score_gap'] for _, x in balanced_rows), default=None),
        **{goal:summarize([(key, x[goal]) for key, x in balanced_rows]) for goal in objectives[:2]})
    split = Counter('small' if r['qubits'] <= 15 else 'large' for r in data['held'])
    mixes = {}
    if len(split) == 2:
        for label, w in [('small_heavy', 9), ('large_heavy', 1)]:
            mixes[label] = {'small': w*split['small'], 'large': (10-w)*split['large']}
            for goal in objectives:
                mixes[label][goal] = {name:distribution(data, decisions, goal, w, carry)
                                      for name, carry in (('default', False), ('previous', True))}
            weighted = [r for r in rows if 'balanced' in r['modeled']
                        for _ in range(w if r['features']['qubits'] <= 15 else 10-w)]
            mixes[label]['balanced'] = dict(n=len(weighted),
                missed_min_rank=sum(r['modeled']['balanced']['score_gap'] > 0 for r in weighted),
                **{g:summarize([(r['id'], r['modeled']['balanced'][g]) for r in weighted])
                   for g in ('latency', 'throughput')})
    agreement = sum(r['historical']['selected_again'] for r in rows)
    return dict(schema='aether.schedule.assessment/1', archive=source,
        historical_auto=measured, native_replay=dict(agreement=agreement, controls=ncontrols,
            objectives=model, input_split=split, distribution=mixes),
        energy=dict(status='uncalibrated', joules=None, meter_rejections=len(balanced_rows),
                    policy='AVP_ENERGY_SAVING + AVP_METER, no eligible candidate'),
        pgo=pgo_review(data.get('pgo')), rows=rows,
        interpretation=[
            'Historical pins and auto are different runs. Regret uses one shared set of pinned arms.',
            'Warm objectives use empirical p50 (throughput) or p95 (latency). Warm n is small.',
            'Cold uses plan+cache+identity+probe+decision+pipeline+first, excluding process launch, cleanup and publication.',
            'First execution includes transfers and waits. Queue/kernel durations overlap waits and must not be added.',
            'Projection uses place_select on admitted pinned capacities. No live provider probing or remeasurement.',
            'AVP_BALANCED ranks warm mean, p95 and planned bytes with weights 4:3:3. No energy proxy.',
            'P99 is the archived nearest rank (often the maximum) and is used only as the AVP tie breaker.',
            'Reversal repeats the archived order, 9:1 or 1:9 by q<=15 vs q>=16. Counts are model weights.',
            'Ratios of sums weight expensive cases. They are not request-stream quantiles or measured throughput.',
            'PGO dispatch is a separate historical workload. Checksums cross-check archived arms, not a new run.'
        ])


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', type=Path, required=True, help='schedule directory or replay.json.gz')
    ap.add_argument('--out', type=Path, required=True, help='new or empty output directory')
    ap.add_argument('--repo', type=Path, default=HERE.parents[1])
    ap.add_argument('--kit', type=Path, required=True, help='SDK directory with aethc-native')
    ap.add_argument('--pgo', type=Path, help='optional pre-existing tests/systems/pgo.py results')
    ap.add_argument('--match-runtime', action='store_true',
                    help='also match the recorded executable digest to this installed scheduler')
    ap.add_argument('--require-match', action='store_true', help='require reproduction of all prior choices')
    args = ap.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    check(not any(out.iterdir()), 'choose an empty --out directory')
    repo = args.repo.resolve()
    compiler = args.kit.resolve() / ('aethc-native.exe' if os.name == 'nt' else 'aethc-native')
    if not compiler.exists():
        compiler = compiler.parent / 'bin' / compiler.name
    if args.input.is_dir():
        data = project(args.input, args.pgo)
    else:
        check(args.pgo is None, '--pgo only during raw import')
        data = json.loads(gzip.decompress(args.input.read_bytes()))
    source = validate(data)
    if args.match_runtime:
        runtime = compiler.with_name('aether-schedule' + compiler.suffix)
        check(sha(runtime.read_bytes()) == source['runtime_sha256'], 'scheduler digest mismatch')
    packed = canonical(data)
    source['projection_sha256'] = sha(packed)
    if args.input.is_dir():
        (out/'replay.json.gz').write_bytes(gzip.compress(packed, mtime=0))
    adapter = HERE / 'schedule.aeth'
    exe = out / ('decide.exe' if os.name == 'nt' else 'decide')
    env = dict(os.environ, TMPDIR=str(out), TEMP=str(out), TMP=str(out))
    subprocess.run([compiler, 'build', adapter, '--sysroot', repo, '--backend', 'llvm', '-O0',
                    '-o', exe], cwd=out, env=env, check=True)
    decisions, ncontrols = checks(exe, data)
    result = report(data, source, decisions, ncontrols)
    result['replay_sha256'] = {f.name:sha(f.read_bytes()) for f in
        (compiler, adapter, Path(__file__), repo/'stdlib/compute_placement.aeth', repo/'stdlib/sys_profile.aeth')}
    (out/'report.json').write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False)+'\n')
    print(out/'report.json', 'agreement', result['native_replay']['agreement'], '/', source['holdout'],
          'energy', result['energy']['status'])
    if args.require_match:
        check(result['native_replay']['agreement'] == source['holdout'], 'historical decision drift')


if __name__ == '__main__':
    main()
