#!/usr/bin/env python3
"""Verify the compact Surface archive offline, or compare with original local reports."""
import argparse
import csv
import hashlib
import io
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

DATA = Path(__file__).resolve().parents[2]/"docs/results/surface04"
ENGINES = ("c", "llvm")
PCT = ("p50", "p95", "p99")
QA = "third/qa-68ab244"
PORTS = {"c-arm": "c-arm-r1-tested", "c-x64": "c-x64-r1-tested",
         "llvm-arm": "llvm-arm-r1-tested2", "llvm-x64": "llvm-x64-r1-tested"}


def keep(d, fields):
    return {k: d[k] for k in fields.split()}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def quantiles(values):
    seq = sorted(values)
    assert seq and seq[0] >= 0
    return {f"p{p}": seq[(len(seq)*p-1)//100] for p in (50, 95, 99)}


def decode(record):
    """All times and byte counts are integers. Divide only at the end."""
    div, precision, counts = record
    assert div > 0 and len(counts) % 2 == 0 and counts
    values, freqs = counts[::2], counts[1::2]
    assert values[0] >= 0 and values == sorted(set(values)) and min(freqs) > 0
    n = sum(freqs)
    assert 0 < n <= 1_000_000
    summary = {"n": n}
    total = 0
    for v, count in zip(values, freqs):
        total += count
        for p in (50, 95, 99):
            key = "p"+str(p)
            if key not in summary and total*100 >= n*p:
                summary[key] = round(v/div, precision) if precision else v
    return summary


class Archive:
    """Only read explicitly named reports. Never store command lines or paths from them."""
    def __init__(self, surface, motion):
        self.roots = {"surface": surface, "motion": motion}
        self.sources = {}
        self.series = {}

    def read(self, name, expected=None):
        root = "motion" if name.startswith("motion/") else "surface"
        relative = name[7:] if root == "motion" else name
        data = (self.roots[root]/relative).read_bytes()
        self.sources[name] = {"bytes": len(data), "sha256": sha(data)}
        if expected is not None:
            assert self.sources[name]["sha256"] == expected, name
        return data

    def report(self, name):
        return json.loads(self.read(name))

    def records(self, name, expected=None):
        reader = csv.DictReader(io.StringIO(self.read(name, expected).decode("ascii")))
        n = 0
        for n, row in enumerate(reader, 1):
            yield {k: int(v) if v.isdigit() else v for k, v in row.items()}
        self.sources[name]["rows"] = n

    def sample(self, tag, values, expected, div=1, digits=0):
        assert tag not in self.series
        counts = sorted(Counter(values).items())
        self.series[tag] = [div, digits, [x for pair in counts for x in pair]]
        stats = decode(self.series[tag])
        assert [stats[k] for k in PCT] == (expected if isinstance(expected, list)
                                          else [expected[k] for k in PCT]), tag
        return stats["n"]


def local(a):
    state = a.report("state/measured/surface.json")
    plan = a.report("plan/verified/plan.json")
    inputs = a.report("input/timing/input.json")
    transit = a.report("transport/check2/transport.json")
    assert state["compiler_sha256"] == plan["compiler_sha256"] == inputs["compiler_sha256"]
    result = dict(compiler=state["compiler_sha256"], host=state["host"],
                  sizes=state["sizes"], scales=state["scales"])
    for b in ENGINES:
        surface = state["backends"][b]
        run = surface["stress"]
        assert surface["library_sha256"] == plan["backends"][b]["surface_sha256"]
        samples = []
        for i, row in enumerate(a.records(f"state/measured/{b}-samples.csv"), 1):
            assert row["rounds"] == i*64
            samples.append(row["sampled_commit_ns"])
        assert a.sample(f"commit/{b}/ns", samples, run["sampled_commit_ns"]) == run["sample_count"]
        data = {"state": keep(run, "windows rounds commits elapsed_ns bytes_checked callbacks cancelled "
                               "buffer_releases peak_frames peak_rss_bytes live_after_drain sample_count"),
                "state_checks": surface["checks"]["checks"], "plan_checks": plan["backends"][b]["checks"],
                "input_checks": inputs["backends"][b]["checks"], "input": {}}
        for model in ("serial", "spsc", "mpsc"):
            for mode in ("raw", "reduced"):
                rec = inputs["backends"][b]["stress"][model][mode]
                path = f"input/timing/{b}/{model}-{mode}.csv"
                elapsed = [r["delivered_ns"]-r["before_ns"] for r in a.records(path)]
                assert len(elapsed) == rec["samples"] and min(elapsed) >= 0
                q = rec["source_to_callback_ns"]
                assert quantiles(elapsed) == keep(q, "p50 p95 p99") and max(elapsed) == q["p100"]
                if model == "mpsc":
                    a.sample(f"input/{b}/{mode}/ns", elapsed, q)
                data["input"][model+"-"+mode] = keep(rec, "events devices samples packets merged callbacks "
                                                       "pressure contention elapsed_ns source_to_callback_ns")
        transport = transit["backends"][b]
        assert all(transport[k].endswith("passed") for k in ("core", "apr", "adapters"))
        data["shared_fd"] = keep(transport["shared_fd"], "rounds payload_bytes producer_copies producer_copy_bytes "
                                 "consumer_copy_bytes maps receive_waits elapsed_ns p50_ns p95_ns p99_ns")
        data["iosurface"] = keep(transport["iosurface"], "mach_iosurface bytes copies waits wait_ns")
        result[b] = data

    m = plan["metal"]
    frames = list(a.records("plan/verified/metal.csv", m["csv_sha256"]))
    assert len(frames) == m["scenes"] * m["frames_per_scene"]
    assert sum(r["pixels"] for r in frames) == m["draw_pixels"]
    assert sum(r["draws"] for r in frames) == m["draws"]
    assert sum(r["released"] for r in frames) == m["releases"]
    hot = [r for r in frames if r["frame"] >= 6]
    for k, q in m["hot_ns"].items():
        assert a.sample("metal/"+k, (r[k] for r in hot), q) == m["hot_frames"]
    result["metal"] = keep(m, "device backend scenes frames_per_scene hot_frames borrowed_commands skipped "
                            "callbacks releases checked_pixels draw_pixels draws in_flight")
    return result


def delta(a):
    out = {}
    for profile in ("base", "codecs"):
        prefix = "delta/"+profile+"/"
        report = a.report(prefix+"delta.json")
        benchmark = report["benchmark"]
        assert benchmark["backend"] == "llvm"
        for b in ENGINES:
            assert report["checks"][b]["verification"].endswith("random_frames=512 verified=1")
        rows = a.records(prefix+"samples.csv", benchmark["samples_sha256"])
        totals = Counter()
        for case in benchmark["cases"]:
            group = [next(rows) for _ in range(case["samples"])]
            for i, r in enumerate(group, 1):
                assert r["trial"] == i and all(r[k] == case[k] for k in ("scene","width","height","scale","windows","mbps"))
                assert r["total_ns"] == r["encode_ns"]+r["decode_ns"]+r["finish_ns"]
                assert r["fulls"]+r["patches"]+r["repeats"]+r["refs"] == r["windows"]
                assert r["wire_bytes"] <= r["raw_bytes"] + 112*r["windows"]
                assert r["lz4"]+r["zstd"] <= r["attempts"] <= r["windows"]
            for k, value in case["totals"].items():
                assert sum(r[k] for r in group) == value
            totals.update(case["totals"])
            for k in ("total_ns", "wire_bytes"):
                values = [r[k] for r in group]
                assert quantiles(values) == case[k]
                if (case["width"], case["scale"]) == (1920, 1) and case["scene"] in ("desktop", "editor", "video", "game"):
                    a.sample(f"delta/{profile}/{case['scene']}/{k}", values, case[k])
        assert next(rows, None) is None
        assert a.sources[prefix+"samples.csv"]["rows"] == benchmark["trials"]
        assert benchmark["cases"][-1]["scene"] == "soak"
        out[profile] = dict(cases=len(benchmark["cases"]), trials=benchmark["trials"],
                            soak=benchmark["cases"][-1]["samples"], totals=dict(totals),
                            checks={b: report["checks"][b]["verification"] for b in ENGINES})
        if "metal" in report:
            out["metal"] = keep(report["metal"], "width height dispatches patches repeats cpu_fallback")
    pre = "delta/rows/portable/"
    report = a.report(pre+"rows.json")
    groups = defaultdict(list)
    out["rows"] = {}
    for row in a.records(pre+"samples.csv", report["samples_sha256"]):
        kind = "batch" if row["caps"] else "default"
        build, scene = row["build"], row["scene"]
        item = report["builds"][build][kind][scene]
        assert all(row[k] == item[k] for k in ("ops", "copies", "packet_bytes", "copied_bytes"))
        group = groups[(build, kind, scene)]
        assert row["trial"] == len(group)+1
        group.append(row["total_ns"])
    assert len(groups) == 15
    for (build, kind, scene), samples in groups.items():
        rec = report["builds"][build][kind][scene]
        assert len(samples) == 200 and quantiles(n/rec["ops"] for n in samples) == rec["ns"]
        if scene == "dirty":
            key = build+"/"+kind
            a.sample("rows/"+key+"/ns", samples, rec["ns"])
            out["rows"][key] = keep(rec, "packet_bytes copies copied_bytes")
    return out


def video(a):
    root = "delta/video-llvm/"
    report = a.report(root+"video.json")
    result = {"frames": report["frames_per_run"], "software": keep(report["runs"]["software"], "available stage code")}
    for mode in ("hardware", "lossless"):
        run = report["runs"][mode]
        rows = list(a.records(root+mode+".csv", run["csv_sha256"]))
        assert len(rows) == run["render_verified"] and sum(r["wire_bytes"] for r in rows) == run["wire_bytes"]
        for r in rows:
            assert r["send_ns"] >= r["decode_ns"]
            assert r["total_ns"] == r["encode_ns"]+r["send_ns"]+r["ack_ns"]+r["present_ns"]
            assert r["video"] or not r["rgb_sse"]
        measured = [r for r in rows if r["video"]] if mode == "hardware" else rows
        assert len(measured) == run["measured_packets"]
        assert sum(r["wire_bytes"] for r in measured) == run["measured_wire_bytes"]
        for key in ("total_ns", "wire_bytes"):
            a.sample(f"video/{mode}/{key}", (r[key] for r in measured), run[key+"_distribution"])
        result[mode] = keep(run, "render_verified measured_packets measured_wire_bytes width height lossless "
                            "video wire_bytes hardware_encoder hardware_decoder alpha_fallback lost stale")
        result[mode]["rgb_sse"] = sum(r["rgb_sse"] for r in measured)
    result["rgb_psnr_db"] = report["runs"]["hardware"]["rgb_psnr_db"]
    return result


def waypipe(a):
    root = "waypipe/check/"
    data = a.report(root+"waypipe.json")
    groups = defaultdict(list)
    for row in a.records(root+"samples.csv", data["samples_sha256"]):
        group = groups[(row["method"], row["scene"])]
        assert row["trial"] == len(group)
        group.append(row)
    assert len(groups) == len(data["cases"]) == 12
    for case in data["cases"]:
        method, scene = case["method"], case["scene"]
        values = groups.pop((method, scene))[1:]
        assert len(values) == data["samples_per_case"]
        for k in ("forward_bytes", "return_bytes", "delta_bytes", "app_roundtrip_ns", "delta_local_ns"):
            assert quantiles(r[k] for r in values) == case[k]
            if k.endswith("bytes"):
                a.sample(f"waypipe/{method}/{scene}/{k}", (r[k] for r in values), case[k])
    return dict(version=data["version"].splitlines()[0],
                **keep(data, "verified_waypipe_frames verified_delta_frames samples_per_case width height threads"))


def wayland(a):
    wire = a.report("protocol/wire3/wire.json")
    assert wire["llvm"] == wire["c"]
    scan = a.report("wl/scan1/scanner.json")
    assert len(scan["inputs"]) == 5 and len(scan["headers_and_code"]) == 15 and not scan["physical"]
    out = {"wire": keep(wire["c"], "languages valid invalid rejected_prefixes"),
           "scan": keep(scan, "scanner target messages interfaces kernel_sha256"), "ports": {}}
    for label, folder in PORTS.items():
        rec = a.report("ports/"+folder+"/wayland.json")
        sdk = json.loads(a.read("ports/"+label+"-r1/sdk.json", rec["sdk"]))
        assert sdk["backend"] == label.split("-")[0] and sdk["target"] == rec["target"]
        assert not rec["physical"] and rec["network"] == "internal loopback only"
        assert rec["samples"] == "surface plan input delta transport routes adapters sync".split()
        assert all("lib/libwayland-"+k+".so.0" in rec["binaries"] for k in ("client", "server"))
        out["ports"][label] = keep(rec, "target sdk kernel kernel_sha256 emulator")
        assert out.setdefault("exchanges", rec["exchanges"]["sdk"]) == rec["exchanges"]["sdk"]

    for prefix in ("wl/words1/", QA+"/words/"):
        words = a.report(prefix+"words.json")["backends"]
        for b, results in words.items():
            groups = defaultdict(list)
            for r in a.records(prefix+b+".csv", results["samples_sha256"]):
                tag = r["operation"]+"-"+("generic", "scalar", "batch")[r["variant"]]
                assert r["trial"] == len(groups[tag]) and r["iterations"] == 256
                groups[tag].append(r["total_ns"])
            assert len(groups) == len(results["ns"]) == 5
            for k, v in groups.items():
                assert a.sample(f"words/{b}/{k}", v, results["ns"][k], 256, 3) == 240
            out.setdefault("messages", {})[b] = keep(results, "eligible total")

    for version in ("old", "current"):
        prefix = "motion/"+version+"/"
        record = a.report(prefix+"motion.json")
        assert out.setdefault("motion_table", record["table"]) == record["table"]
        for b, cases in record["results"].items():
            assert cases["core_messages"] == 84 and cases["batch_rejections"] == 12
            for tag, reps in (("one", 1), ("repeated", 64)):
                entry = cases[tag]
                rows = list(a.records(f"{prefix}{b}-{reps}.csv", entry["sha256"]))
                assert [r["trial"] for r in rows] == list(range(200))
                assert all(r["count"] == 200*reps for r in rows)
                for k in ("c_ns", "aw_ns"):
                    a.sample(f"motion/{version}/{b}/{reps}/{k}", (r[k] for r in rows), entry[k], 200*reps, 5)
    return out


def rust(a):
    root = "wayland-rs/sdk-check/"
    data = a.report(root+"wayland_rs.json")
    groups = defaultdict(list)
    for row in a.records(root+"samples.csv", data["samples_sha256"]):
        groups[(row["server"], row["kind"])].append(row["ns"])
    assert len(groups) == 4
    for (peer, name), values in groups.items():
        source = data["servers"][peer][name]
        assert a.sample(f"rust/{peer}/{name}", values, source) == source["samples"]
    return dict(**keep(data, "rounds frames_per_round syncs_per_round crates"), reverse=data["reverse"]["sdk"])


def lanes(a):
    root = "lanes/accept/"
    data = a.report(root+"lanes.json")
    host = [json.loads(s) for s in a.read(root+"host.jsonl").splitlines()]
    guest, progress = [json.loads(s) for s in a.read(root+"console.log").splitlines() if s.startswith(b"{")]
    assert host.pop() == data["host_bytes"] and guest == data["guest_bytes"]
    assert len(host) == data["frames"] and sum(r["adl1"] for r in host) == guest["pixels_tx"]
    assert sum(r["apr1"] for r in host) == guest["ctrl_tx"]
    assert progress["input_dispatches"] == data["input_dispatches_before_release"]
    assert progress["blocked_encodes"] == data["blocked_encodes"]
    for i, row in enumerate(host, 1):
        assert row["serial"] == i and row["generation"] == (i-1)//16+1
        assert row["mode"] == (1 if i%16 == 1 else 2 if i%4 else 3)
        assert len(row["input_rtt_ns"]) == 2 and sum(row["input_rtt_ns"]) <= row["hold_ns"]
        assert row["hold_ns"] >= data["minimum_hold_us"]*1000
    for name, values in (("host_hold_ns", [r["hold_ns"] for r in host]),
                         ("host_input_rtt_ns", [t for r in host for t in r["input_rtt_ns"]]),
                         ("guest_release_rtt_ns", progress["release_rtt_ns"])):
        assert a.sample("lanes/"+name, values, data[name]) == data[name]["count"]
    return keep(data, "frames verified_pixels generations stale_deltas_rejected duplicate_commits_rejected "
                "blocked_encodes input_dispatches_before_release minimum_hold_us image_modes acceleration "
                "host_bytes guest_bytes guest_to_host_bytes host_to_guest_bytes full_frame_equivalent_bytes sha256")


def kit(a):
    def read(name):
        return a.report(QA+"/"+name)
    qa = read("checks.json")
    assert all(task["exit"] == 0 for task in qa["tasks"])
    abi = read("abi_inventory/abi_inventory.json")
    assert not abi["missing"] and not abi["unreferenced"] and not abi["unused_archives"]
    routes = read("routes/routes.json")["backends"]["sdk"]
    wl = read("wayland/wayland.json")["sdk"]
    return dict(**keep(qa, "sdk hardware compiler platform status quick"),
                tasks=[t["name"] for t in qa["tasks"]], abi=keep(abi, "headers declared client_passed"),
                modules=len(abi["archives"]), standalone=read("standalone/standalone.json"),
                wayland=keep(wl, "summary runtime hosts rejections"),
                io=keep(read("wayland_io/wayland_io.json")["backends"]["sdk"],
                        "fd_byte_positions short_write_retries fd_balance max_message_bytes bounded_fds"),
                routes=keep(routes, "fixed dynamic cross_process invalid_inputs"),
                mcp=keep(read("mcp.log"), "accepted rejected unchanged"))


def verify(d, q):
    """Checks available without the external work volume or a compiler."""
    rates = {}
    for b in ENGINES:
        r = d["local"][b]
        s = r["state"]
        assert (r["state_checks"], r["plan_checks"], r["input_checks"]) == (884, 37488, 414)
        assert s["windows"] == 24 and s["rounds"] == 64*s["sample_count"]
        assert s["commits"] == s["windows"]*s["rounds"] == s["callbacks"]+s["cancelled"]
        assert s["bytes_checked"] == s["commits"]*256 and s["buffer_releases"] == 3*s["rounds"]
        assert s["elapsed_ns"] >= 30*10**9 and not s["live_after_drain"]
        assert q[f"commit/{b}/ns"]["n"] == s["sample_count"]
        rates[b] = {"commits_per_second": round(s["commits"]*10**9/s["elapsed_ns"])}
        for name, item in r["input"].items():
            assert item["events"] == item["packets"]+item["merged"] == item["devices"]*4194304
            assert item["samples"]*128 == item["events"]
            if name.startswith("mpsc"):
                tag = f"input/{b}/"+name[5:]+"/ns"
                assert q[tag]["n"] == item["samples"]
                assert keep(q[tag], "p50 p95 p99") == keep(item["source_to_callback_ns"], "p50 p95 p99")
        fd = r["shared_fd"]
        assert fd["rounds"] == fd["producer_copies"] == 128 and fd["payload_bytes"] == 262144
        assert fd["producer_copy_bytes"] == fd["rounds"]*fd["payload_bytes"] and not fd["consumer_copy_bytes"]
        rates[b]["shared_fd_MiB_per_second"] = round(fd["producer_copy_bytes"]/2**20*1e9/fd["elapsed_ns"], 2)
        assert r["iosurface"]["mach_iosurface"] and r["iosurface"]["bytes"] == 65536
    m = d["local"]["metal"]
    assert m["in_flight"] == 0 and m["backend"] == "llvm"
    assert m["scenes"]*m["frames_per_scene"] == m["callbacks"] == m["borrowed_commands"]+m["skipped"]
    assert m["hot_frames"] == q["metal/encode_ns"]["n"] == 144

    for mode in ("base", "codecs"):
        delta_run = d["delta"][mode]
        assert delta_run["cases"] == 61 and delta_run["trials"] == delta_run["soak"]+60*101
        t = delta_run["totals"]
        assert t["lz4"]+t["zstd"] <= t["attempts"]
        if mode == "base":
            assert t["attempts"] == 0
        else:
            assert t["lz4"] and t["zstd"]
    for b in ENGINES:
        rows = d["delta"]["rows"]
        assert rows[b+"/batch"]["copied_bytes"] == rows[b+"/default"]["copied_bytes"] == 49152
        assert rows[b+"/batch"]["copies"] == 3 and rows[b+"/default"]["copies"] == 768
    video_run = d["video"]
    hardware, keys = video_run["hardware"], video_run["lossless"]
    for mode in ("hardware", "lossless"):
        run = video_run[mode]
        assert run["render_verified"] == run["video"]+run["lossless"]
        assert run["render_verified"]+run["stale"]+run["lost"] == video_run["frames"]
        assert q[f"video/{mode}/total_ns"]["n"] == run["measured_packets"]
    assert hardware["hardware_encoder"] == hardware["hardware_decoder"] == 1
    assert hardware["measured_packets"] == 117 and not keys["rgb_sse"]
    pixels = hardware["measured_packets"]*hardware["width"]*hardware["height"]
    assert video_run["rgb_psnr_db"] == round(10*math.log10(255**2*3*pixels/hardware["rgb_sse"]), 3)
    assert not video_run["software"]["available"]
    wp = d["waypipe"]
    assert wp["verified_waypipe_frames"] == wp["verified_delta_frames"] == 12*(1+wp["samples_per_case"])

    wl = d["wayland"]
    assert set(wl["wire"]["languages"]) == set("c cpp swift rust aether".split())
    assert set(wl["ports"]) == set(PORTS)
    for key, port in wl["ports"].items():
        assert port["target"] == ("aarch64" if key.endswith("arm") else "x86_64")+"-unknown-linux-gnu"
    server, client = wl["exchanges"]
    assert (server["aether"], client["aether"]) == ("server", "client")
    assert server["fd_transfers"] == client["fd_transfers"] == 1 and server["pixels"] == 131072
    assert server["callbacks"] == server["releases"] == 64 and client["shm_formats"] == 2
    assert wl["scan"]["interfaces"] == 33 and wl["scan"]["messages"] == 189
    assert len([v for k,v in q.items() if k.startswith("motion/") and v["n"] == 200]) == 12
    assert len([v for k,v in q.items() if k.startswith("words/") and v["n"] == 240]) == 15
    rs = d["rust"]
    for side in ("sdk", "rust"):
        assert rs["rounds"]*rs["frames_per_round"] == q[f"rust/{side}/frame_flush_ns"]["n"]
        assert rs["rounds"]*rs["syncs_per_round"] == q[f"rust/{side}/sync_ns"]["n"]
    assert rs["reverse"]["fds"] == rs["reverse"]["frames"] == 32

    run = d["lanes"]
    n, host, guest = run["frames"], run["host_bytes"], run["guest_bytes"]
    assert run["acceleration"] == "TCG" and run["sha256"]["kernel"] == wl["scan"]["kernel_sha256"]
    assert n == run["blocked_encodes"] == run["duplicate_commits_rejected"] == 256
    assert n == sum(run["image_modes"].values()) and run["generations"] == run["stale_deltas_rejected"]+1
    assert n*2048 == run["verified_pixels"] == run["full_frame_equivalent_bytes"]//4
    assert run["input_dispatches_before_release"] == q["lanes/host_input_rtt_ns"]["n"] == 2*n
    for port in ("ctrl", "pixels", "input"):
        assert host[port+"_tx"] == guest[port+"_rx"] and host[port+"_rx"] == guest[port+"_tx"]
    for peer, tag in ((guest, "guest_to_host_bytes"), (host, "host_to_guest_bytes")):
        assert sum(v for k,v in peer.items() if k.endswith("_tx")) == run[tag]
    sdk = d["kit"]
    assert sdk["quick"] and sdk["status"] == "passed" and len(set(sdk["tasks"])) == 15
    assert sdk["abi"]["client_passed"] and not sdk["io"]["fd_balance"]
    runtime = sdk["wayland"]["runtime"]
    assert runtime["dispatch"] and runtime["messages"] == 3*runtime["reuse_cycles"] == 150000
    assert runtime["live_after_churn"] == 1 and not sdk["wayland"]["summary"]["unresolved_references"]
    assert sdk["routes"]["cross_process"]["identical"] and sdk["mcp"]["unchanged"]
    for mode in ("fixed", "dynamic"):
        route = sdk["routes"][mode]
        assert route["revoked"] and route["frame_preserved"] and route["binding_stale"]
    return rates


def encoded(data, compact=False):
    # One group per line keeps large count vectors inspectable in version control.
    if compact:
        lines = [json.dumps(k)+":"+json.dumps(data[k], separators=(",", ":")) for k in sorted(data)]
        return ("{\n"+",\n".join(lines)+"\n}\n").encode()
    return (json.dumps(data, indent=2, sort_keys=True)+"\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surface", type=Path, help="original Surface results root")
    parser.add_argument("--motion", type=Path, help="original motion results root")
    parser.add_argument("--write", action="store_true", help="refresh from both original roots")
    args = parser.parse_args()
    if not __debug__:
        parser.error("verification requires assertions")
    if bool(args.surface) != bool(args.motion) or (args.write and not args.surface):
        parser.error("provide both --surface and --motion for a source check or refresh")
    if args.surface:
        a = Archive(args.surface, args.motion)
        reports = {f.__name__: f(a) for f in (local, delta, video, waypipe, wayland, rust, lanes, kit)}
        sources, series = a.sources, a.series
    else:
        reports, sources, series = [json.loads((DATA/name).read_bytes())
                                     for name in ("counts.json", "sources.json", "series.json")]
    assert all(re.fullmatch(r"[a-zA-Z0-9_./-]+", k) and not k.startswith("/") and ".." not in k
               and re.fullmatch("[0-9a-f]{64}", v["sha256"]) and v["bytes"] > 0 for k,v in sources.items())
    matrix = {k: decode(v) for k,v in series.items()}
    rates = verify(reports, matrix)
    files = {"counts.json": encoded(reports), "sources.json": encoded(sources, True),
             "series.json": encoded(series, True)}
    summary = dict(source_files=len(sources), csv_rows=sum(v.get("rows", 0) for v in sources.values()),
                   rates=rates, quantiles=matrix, sha256={k:sha(v) for k,v in files.items()})
    files["summary.json"] = encoded(summary)
    for name, data in files.items():
        assert not re.search(rb'"(?:/|[a-zA-Z]:[\\/])', data), "absolute path in "+name
    if args.write:
        DATA.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        path = DATA/name
        if args.write:
            path.write_bytes(data)
        elif path.read_bytes().replace(b"\r\n", b"\n") != data:
            raise SystemExit("Surface evidence mismatch in "+name)
    print(f"Verified {len(matrix)} distributions from {len(sources)} source digests "
          f"({summary['csv_rows']} recorded CSV rows). "
          +("Originals compared." if args.surface else "Offline check only."))


if __name__ == "__main__":
    main()
