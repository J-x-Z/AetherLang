"""Verify capture bounds, offline replay, seven goals and measured POSIX queue behavior."""
import hashlib
import json
import struct

from support import Check, options, ROOT, TESTS, EXAMPLES

GOALS = ["performance", "low-latency", "balanced", "energy-saving", "background",
         "battery-powered", "headless"]


def ceil(n, d):
    return (n + d - 1) // d


def select(rows, goal):
    # Independent scorer for the six verified host queue recipes.
    def metrics(row):
        jobs = row["jobs"]
        points = row["cpu_ns"] + 2000 * row["wakeups"] + 100 * row["signals"]
        return (ceil(row["elapsed_ns"], jobs), row["p99_ns"], row["p95_ns"], ceil(points, jobs),
                ceil(row["cpu_ns"], jobs), ceil(row["wakeups"] * 1000000, jobs))

    weights = [(1, 0, 0, 0, 0, 0), (0, 1, 0, 0, 0, 0), (4, 0, 3, 3, 0, 0), (0, 0, 0, 1, 0, 0),
               (0, 0, 0, 3, 4, 3), (0, 0, 0, 6, 2, 2), (5, 0, 0, 3, 2, 0)][GOALS.index(goal)]
    def rank(row):
        score = sum(w for other in rows for a, b, w in zip(metrics(row), metrics(other), weights) if b < a)
        return score, row["p99_ns"], row["id"]
    best = min(rows, key=rank)
    return best["id"], rank(best)[0], metrics(best)[3]


def main():
    t = Check(options(__doc__).parse_args())
    results, tools, captured = {}, {}, {}
    for backend in t.backends:
        work = t.out / backend
        work.mkdir()
        tool = (t.sdk / "bin/aether-profile" if t.sdk else
                t.build(ROOT / "tools/profile/main.aeth", backend, "aether-profile", obj=False))
        tools[backend] = tool
        assert "AVP1" in t.run(tool, "--version")
        lib = t.library("profile", "sys_profile", backend)
        test, host = work / "unit", work / "local"
        t.run(*t.cc, TESTS / "profile.c", lib, "-o", test)
        t.run(*t.cc, (t.sdk / "examples" if t.sdk else EXAMPLES) / "profile.c", lib, "-pthread", "-o", host)
        sample, mock = work / "synthetic.avp", work / "synthetic.avt"
        live, trials = work / "queue.avp", work / "queue.avt"
        overhead = json.loads(t.run(test, sample, mock))
        measured = json.loads(t.run(host, live, trials, timeout=15))
        assert overhead["counter_calls"] == 1000000 and overhead["record_calls"] == 65536
        overhead.update(count_ns_per_call=overhead["counter_ns"]/overhead["counter_calls"],
                        record_ns_per_call=overhead["full_ns"]/overhead["record_calls"],
                        period16_ns_per_call=overhead["period16_ns"]/overhead["record_calls"])
        data = json.loads(t.run(tool, "analyze", sample))
        assert data["origin"] == "synthetic" and data["events"] == 28 and data["batches"] == 6
        assert data["hints"] == 254 and data["repeats"] == 2 and data["exit_path"]["key"] == 42
        assert not json.loads(t.run(tool, "analyze", sample, "--window-ns", 99))["repeats"]
        report = json.loads(t.run(tool, "analyze", live))
        assert report["origin"] == "local" and not report["dropped"] and not report["filtered"]
        assert report["counts"] == report["sampled"] and report["events"] == report["exported"]
        assert report["counts"][1] == 0 and report["gpu_bp"] is None
        assert report["counts"][6] == 192 and report["counts"][10] == measured["trace_wakes"]
        assert report["empty_wakes"] == measured["trace_empty"] and report["counts"][13] == 192
        assert all(x["jobs"] == 576 and x["p50_ns"] <= x["p95_ns"] <= x["p99_ns"] for x in measured["trials"])
        assert measured["trials"][0]["polls"] and measured["trials"][1]["wakeups"]
        assert measured["trials"][1]["signals"] == 576 and measured["trials"][3]["signals"] == 36
        plans = []
        for i, goal in enumerate(GOALS):
            plan = json.loads(t.run(tool, "select", trials, goal))
            assert plan["origin"] == "local" and plan["goal"] == goal and plan["basis"] == "model"
            assert plan["meter_nj_per_job"] is None and plan["eligible"] == 6
            assert plan["id"] == measured["selected"][i]
            assert (plan["id"], plan["score"], plan["model_points_per_job"]) == select(measured["trials"], goal)
            (work / (goal + ".json")).write_text(json.dumps(plan, indent=2) + "\n")
            plans.append(plan["id"])
        t.run(tool, "select", trials, "energy-saving", "--meter", expect=1)
        assert "no eligible measurement" in t.logs[-1]["stderr"]
        fixture = json.loads(t.run(tool, "select", mock, "energy-saving", "--meter"))
        assert fixture["basis"] == "synthetic-nj" and fixture["fixture_nj_per_job"] == 10
        assert fixture["meter_nj_per_job"] is None and fixture["model_points_per_job"] is None
        other = json.loads(t.run(tool, "select", mock, "energy-saving", "--model"))
        assert other["id"] == 3 and other["gpu_percent"] == 75 and other["model_points_per_job"] == 20
        invalid = work / "invalid"
        blob = sample.read_bytes()
        first = struct.unpack_from("<I", blob, 4)[0]
        for bad in (blob[:-1], blob[first:], blob[:first] * 2, blob[:4] + b"\xff"*4 + blob[8:]):
            invalid.write_bytes(bad)
            t.run(tool, "analyze", invalid, expect=1)
        invalid.write_bytes(trials.read_bytes()[:-1])
        t.run(tool, "select", invalid, "balanced", expect=1)
        t.run(tool, "select", trials, "unknown", expect=2)
        captured[backend] = (live, trials, report, plans)
        results[backend] = dict(overhead=overhead, local=measured, analysis=report,
                                goals=dict(zip(GOALS, plans)), synthetic=data,
                                synthetic_sha256=hashlib.sha256(blob).hexdigest())
    if not t.sdk:
        assert results["c"]["synthetic_sha256"] == results["llvm"]["synthetic_sha256"]
        for b, other in (("c", "llvm"), ("llvm", "c")):
            live, trials, analysis, plans = captured[b]
            assert json.loads(t.run(tools[other], "analyze", live)) == analysis
            for i, goal in enumerate(GOALS):
                assert json.loads(t.run(tools[other], "select", trials, goal))["id"] == plans[i]
            results[b]["cross_backend_replay"] = True
    t.save("profile", results)


if __name__ == "__main__":
    main()
