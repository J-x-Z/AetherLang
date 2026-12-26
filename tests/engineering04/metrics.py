"""Check the 0.4 performance tables offline. No compiler or benchmark is run."""
import argparse
from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import median

RESULTS = Path(__file__).resolve().parents[2] / "docs/results/engineering04"
MARKDOWN = RESULTS / "metrics.md"
INPUTS = ("quality-final", "profile-final", "seed-memory", "symbols", "build-scale",
          "service-comparison", "service-hour", "protected-hour", "checkpoint")
MIB = 2**20


def load(root):
    """Only the nine inputs used here. receipts.py checks the full catalog."""
    catalog = json.loads((root / "catalog.json").read_bytes())
    assert catalog["schema"] == "aether.engineering04.measurements.1"
    data = {}
    for name in INPUTS:
        meta = catalog["sets"][name]
        assert meta["file"] == f"raw/{name}.json.gz", name
        block = (root / meta["file"]).read_bytes()
        assert len(block) == meta["bytes"] and hashlib.sha256(block).hexdigest() == meta["sha256"], name
        payload = gzip.decompress(block)
        assert hashlib.sha256(payload).hexdigest() == meta["json_sha256"], name
        data[name] = json.loads(payload)
    return data


def table(headers, rows):
    divider = ["---"] + ["---:"] * (len(headers) - 1)
    assert all(len(row) == len(headers) for row in rows)
    return "\n".join("| " + " | ".join(row) + " |" for row in [headers, divider, *rows])


def values(items, fmt=".2f"):
    return " / ".join(format(x, fmt) for x in items)


def spread(samples, fmt):
    low, mid, high = (format(f(samples), fmt) for f in (min, median, max))
    return f"{mid} [{low} 至 {high}]"


def time_rss(samples):
    assert all(s["exit"] == 0 and s["ms"] > 0 and s["rss_bytes"] > 0 for s in samples)
    return median(s["ms"] for s in samples), median(s["rss_bytes"] for s in samples) / MIB


def quality(q):
    tools, perf = q["tools"], q["performance"]
    assert not q["failure_count"] and q["stages"]["performance"]["status"] == "passed"
    assert tools["reference"]["version"] == "aethc 0.3.3 (self-hosted)"
    assert tools["native"]["version"] == "aethc 0.4.0-dev (self-hosted)"
    assert perf["limit"] == 1.2
    rows = []
    for lane, label in (("check", "check"), ("emit-llvm", "-O0 --emit-llvm")):
        prefix = f"performance/{lane}/"
        commands = [s for s in q["commands"] if s["tag"].startswith(prefix)]
        # Each consecutive pair belongs to one round. Check the alternating
        # order before matching values and discard exactly the warm-up pair.
        order = ["candidate", "reference", "reference", "candidate"] * 3
        assert [s["tag"] for s in commands] == [prefix + side for side in order]
        assert all(s["exit"] == 0 for s in commands)
        assert len({tuple(s["argv"][1:]) for s in commands}) == 1
        assert all(c["argv"][0] == tools["native" if side == "candidate" else side]["path"]
                   for c, side in zip(commands, order))
        wall, rss = [], []
        result = perf[lane]
        for side in ("reference", "candidate"):
            samples = [s for s in commands[2:] if s["tag"] == prefix + side]
            times = [s["ms"] for s in samples]
            elapsed, peak = time_rss(samples)
            assert times == result["wall_ms"][side] and elapsed == result["median_ms"][side]
            wall.append(times)
            rss.append(peak)
        old, new = map(median, wall)
        assert math.isclose(new / old, result["ratio"]) and new / old <= perf["limit"]
        paired = [b / a - 1 for a, b in zip(*wall)]
        if lane == "emit-llvm":
            assert sum(x > 0 for x in paired) == 1
        rows.append([label, f"{old:.3f}", f"{new:.3f}", f"{new / old - 1:+.1%}",
                     spread(paired, "+.1%"), values(rss)])
    return [
        "## 自举编译器版本对照",
        f"算术输入 {perf['input_bytes']:,} B。每版预热 1 次，随后交替先后顺序测 5 轮。"
        "表中耗时与峰值 RSS 为中位数，含进程启动，均不含链接。",
        table(["操作", f"0.3.3（{tools['reference']['sha256'][:8]}）ms",
               f"0.4.0-dev（{tools['native']['sha256'][:8]}）ms", "中位耗时变化",
               "配对变化中位数 [最小至最大]", "峰值 RSS 前 / 后 MiB"], rows),
        f"中位耗时变化为新版中位数除以旧版中位数再减 1。两项比值均未超过 {perf['limit']:.2f} 倍上限。"
        "配对列先算每轮的耗时变化。IR 导出有一轮变慢，五轮数据不足以判断稳定收益。",
    ]


def snapshots(seed, symbols):
    before, after = (seed["profile"][side] for side in ("before", "after"))
    assert all(before[k] == after[k] for k in ("c_sha256", "llvm_sha256"))
    old, new = (x["uninstrumented"] for x in (before, after))
    a, b = (x["peak_rss_bytes"] / MIB for x in (old, new))
    clean = seed["clean"]["seed"]
    stats = []
    for name, title in (("compiler", "编译器"), ("jxz", "JXZ"), ("app", "多包应用")):
        entry = symbols[name]
        assert entry["warmup"] == 1
        timings = []
        for side in ("reference", "candidate"):
            samples = entry["samples"][side]
            assert len(samples) == 6 and samples[0]["exit"] == 0
            elapsed, _ = time_rss(samples[1:])
            assert elapsed == entry["median_ms"][side]
            timings.append(f"{elapsed:,.3f}")
        stats.append(title + " " + " → ".join(timings))
    return [
        "## 种子编译器与符号索引",
        f"种子编译器共享结构体字段前后各测 1 次（输入提交 {seed['input_commit'][:8]}，无插桩）。"
        f"耗时 {old['wall_s']:.2f} → {new['wall_s']:.2f} s，峰值 RSS {a:,.1f} → {b:,.1f} MiB"
        f"（{b / a - 1:+.1%}）。C 和 LLVM 输出的哈希各自不变。"
        f"另从头构建种子编译器用时 {clean['wall_s']:.2f} s，峰值 RSS {clean['peak_rss_bytes']/MIB:,.1f} MiB。",
        f"符号索引导出（{symbols['tools']['reference'][:8]} → {symbols['tools']['candidate'][:8]}）"
        f"各预热 1 次。5 次耗时中位数（ms）为{'，'.join(stats)}。测试逐次核对了各输入的输出哈希。",
    ]


def builds(build, service):
    labels = [("real-aethc-native", "编译器 O2"), ("real-jxz", "JXZ O2"), ("real-app", "多包应用 O2")]
    labels += [(f"scale-{n*10000}", f"合成 {n} 万行 O0") for n in (1, 10, 50, 100)]
    rows, medians = [], {}
    for name, label in labels:
        e = build[name]
        real = name.startswith("real-")
        assert e["compiler"] == service["compiler"] and e.get("driver", e.get("jxz")) == service["jxz"]
        assert e["platform"] == service["host"] and e["jobs"] == 3
        assert e["flags"] == ["-O2" if real else "-O0", "--backend", "llvm"]
        if not real:
            assert name == f"scale-{e['lines']}" and e["memory_bytes"] == 16 * 2**30
        trials = e["results"]
        edits = ["private", "public"] + ([] if name == "real-aethc-native" else ["generic"])
        cases = ["cold", "warm", "warm", "warm", *edits, "lock", "target"]
        assert [trial["case"] for trial in trials] == cases
        for trial in trials:
            cache = trial["cache"]
            assert cache["total"] == cache["hits"] + cache["compiled"] == len(cache["reasons"])
            if trial["case"] == "warm":
                assert cache["compiled"] == 0
            elif trial["case"] in edits:
                assert 0 < cache["compiled"] < cache["total"]
            else:
                assert cache["hits"] == 0
        sizes = []
        for mode in ("full", "inc"):
            images = [(r[mode + "_bytes"], r[mode + "_sha256"]) if real else
                      (r[mode + "_image"]["bytes"], r[mode + "_image"]["sha256"]) for r in trials[:4]]
            assert len(set(images)) == 1
            sizes.append(images[0][0] / 1024)
        full, hit = [median(r[mode]["ms"] for r in trials[1:4]) for mode in ("full", "incremental")]
        medians[name] = full, hit
        peak = [median(r[mode]["sampled_tree_peak_bytes"] for r in trials[1:4]) / MIB
                for mode in ("full", "incremental")]
        costs = [f"{r['incremental']['ms']:,.1f}" for r in trials if r["case"] in edits]
        rows.append([label, f"{full:,.1f}", f"{trials[0]['incremental']['ms']:,.1f}", f"{hit:,.1f}",
                     " / ".join(costs + ["—"] * (3 - len(costs))), values(peak, ",.1f"), values(sizes, ",.1f")])
    million = build["scale-1000000"]
    full, hit = medians["scale-1000000"]
    assert million["arena_mib"] == 1536 and million["old_budget_rejected"] and million["modules"] == 102
    assert all(r["cache"]["hits"] == 33 and r["cache"]["total"] == 34 for r in million["results"][4:7])
    assert medians["real-app"][0] < medians["real-app"][1]
    return [
        f"## 工程构建与缓存（编译器 {service['compiler'][:8]}，JXZ {service['jxz'][:8]}）",
        "LLVM 后端。每轮先增量后全量，增量构建用 3 个并行作业。全量与无改动列取相同 3 轮的中位数。"
        "冷增量和各次修改只测 1 次，按表中顺序累积修改。RSS 约每 25 ms 汇总进程树，可能漏掉短峰或重复计算共享页。",
        table(["项目", "全量 ms", "冷增量 ms", "无改动 ms", "私有 / 公开签名 / 泛型修改 ms",
               "全量 / 无改动峰值 RSS MiB", "全量 / 增量产物 KiB"], rows),
        "百万行合成项目使用整数运算，102 个模块分为 34 个缓存单元。JXZ 内存池预算 512 MiB 未通过检查，实测使用 1,536 MiB。"
        f"无改动仍需 {hit / 1000:.2f} s（全量的 {hit / full:.1%}），三类源码修改均命中 33/34。"
        "所有项目在改动锁文件或目标后均零命中。多包应用全部命中时仍慢于全量。编译器项目未测泛型修改。",
    ]


def percentiles(samples):
    assert samples and all(math.isfinite(x) and x >= 0 for x in samples)
    ordered = sorted(samples)
    return {f"p{p}": ordered[(len(samples) * p + 99) // 100 - 1] for p in (50, 95, 99)}


def services(sc):
    report, raw = sc["report"], sc["us"]
    parts = report["parts"]
    assert report["fp"] == "binary64, no fast math or contraction, O2, one compilation child"
    costs = []
    for key, label, clean, edit in [
            ("c", "C", ["c_model", "c_server", "c_link"], ["c_dirty_server", "c_dirty_link"]),
            ("aether", "Aether", ["ath_platform", "ath_full"], ["ath_dirty"])]:
        row = [label]
        for case, stages in (("clean", clean), ("edit", edit)):
            ms = round(sum(parts[name]["ms"] for name in stages), 3)
            assert ms == report["wall_ms"][key][case]
            peak = max(parts[name]["sampled_tree_peak_bytes"] for name in stages)
            row.append(f"{ms:.2f} / {peak / MIB:.2f}")
        starts = [s["startup_ms"] for s in report["samples"] if s["impl"] == key]
        assert len(starts) == 10
        row.extend([f"{report['size'][key]:,}", f"{starts[0]:.2f}", f"{median(starts[1:]):.2f}"])
        costs.append(row)
    assert len(report["samples"]) == len(raw) == 24
    for head, sample in zip(report["samples"], raw):
        assert (head["impl"], head["batch"], head["requests"]) == (sample["impl"], sample["batch"], len(sample["us"]))
        assert percentiles(sample["us"]) == head["latency_us"]
        rate = head["requests"] / head["seconds"]
        assert math.isclose(head["requests_s"], rate) and math.isclose(head["rows_s"], rate * head["batch"])
    rows, single = [], {}
    for batch in (1, 16):
        for impl, label in (("c", "C"), ("aether", "Aether")):
            samples = [s for s in report["samples"] if s["impl"] == impl and s["batch"] == batch]
            lat = [t for r in raw if r["impl"] == impl and r["batch"] == batch for t in r["us"]]
            assert len(samples) == 5 and all(s["requests"] == 500 and s["warmup"] == 50 for s in samples)
            rates = [s["requests"] / s["seconds"] for s in samples]
            rate = len(lat) / sum(s["seconds"] for s in samples)
            peak = max(s["peak_sampled_rss"] for s in samples) / MIB
            if batch == 1:
                single[impl] = (rate, median(rates), *percentiles(lat).values())
            rows.append([f"{label} × {batch}", f"{rate:,.0f}", spread(rates, ",.0f"), f"{rate * batch:,.0f}",
                         values(percentiles(lat).values(), ".1f"), f"{peak:.2f}"])
    assert [a > c for a, c in zip(single["aether"], single["c"])] == [True, False, True, True, True]
    error = max(s["max_abs"] for s in report["samples"] if s["impl"] in ("c", "aether"))
    return [
        "## FP64 回环服务",
        f"短测用编译器 {report['compiler'][:8]}。单客户端，每次请求新建 TCP 连接，服务进程各有 1 个计算线程和 1 个 I/O 线程。"
        "C 只处理约定输入和停止请求，读取提取后的权重。Aether 校验 ANM1，加载两个模型并管理任务。",
        table(["实现", "全量 ms / 峰值 MiB", "修改 ms / 峰值 MiB", "原版产物 B", "首次启动 ms", "后 9 次启动中位数 ms"], costs),
        "O2 串行构建，关闭快速数学和浮点收缩。全量与修改输出格式后各测 1 次，列出耗时和进程树 RSS 采样峰值。"
        "C 全量含模型、服务编译及链接，Aether 全量含平台对象编译。启动计至服务就绪，含加载模型，单独统计。",
        table(["实现 × 每请求行数", "合计请求/s", "各轮中位数 [最小至最大] 请求/s", "合计行/s",
               "P50 / P95 / P99 µs", "服务 RSS 采样峰值 MiB"], rows),
        "上表只统计原版。每组交替顺序测 5 轮，每轮启动新进程，预热 50 次后计 500 次。"
        "合计吞吐按总请求数除以总秒数，含客户端解析、校验及 RSS 采样。延迟从连接到 EOF，合并每组 2,500 次后排序取第 ⌈np⌉ 项。"
        f"概率与特征相对 FP64 参考值的最大绝对误差为 {error:.2e}。"
        "每请求 1 行时，Aether 合计吞吐较高，单轮中位吞吐较低，三个延迟分位均较高。",
    ]


def soak(data):
    rows = []
    for name, title in (("service-hour", "普通"), ("protected-hour", "受保护")):
        record = data[name]
        h, logs, times = (record[k] for k in ("summary", "resources", "latency_us"))
        pct = percentiles(times)
        assert h["seconds"] >= 3600 and h["samples"] == len(times) and pct == h["latency_us"]
        assert h["native"]["workers"] == 2 and len(logs) == 61 and h["intervals"] == logs
        assert all(r["handles"] == 6 and not r["stats"]["errors"] for r in logs)
        total, last = h["accepted"], logs[-1]["stats"]
        assert total == len(times) + 2 + last["cancelled"] + last["timeouts"]
        assert h["final"] == dict(submitted=total, terminal=total, released=total, bytes=0, status="closed")
        rows.append([title, f"{total:,}", f"{len(times):,}", values((x/1000 for x in pct.values()), ".3f"),
                     values((logs[i]["rss"]/MIB for i in (0, -1)))])
    return [
        "另测两种 Aether 服务各 1 小时。2 个计算线程，交替推理与模拟，轮间等待约 50 ms。"
        "任务数含基准请求、主动取消及超时测试，结束时均已释放。每组 61 次采样均为 6 个文件描述符。结果仅反映限速下的稳定性。",
        table(["服务", "接受任务数", "计时样本数", "P50 / P95 / P99 ms", "首 / 末 RSS MiB"], rows),
    ]


def profile(p):
    assert p["status"] == "passed" and (p["steps"], p["samples"], p["repeats"]) == (128, 5, 12000)
    assert all(c["exit"] == 0 for c in p["commands"])
    calls = Counter(c["tag"] for c in p["commands"])
    times = {}
    for tag, sample in p["timing"].items():
        ns = sample["ns"]
        assert calls[tag] == 6 and len(ns) == 5 and min(ns) > 0 and median(ns) == sample["median_ns"]
        times[tag] = median(ns) / 1e6
    variants = [("base", "基线"), ("lto", "全量 LTO"), ("thin", "ThinLTO"), ("pgo", "PGO"),
                ("llvm", "LLVM IR"), ("scalar", "关闭向量化"), ("strict", "严格浮点")]
    rows = []
    for variant, label in variants:
        build = p["builds"][f"deploy-{variant}"]
        for app in ("tensor", "deploy"):
            flags = p["builds"][f"{app}-{variant}"]["flags"]
            assert "-O2" in flags and "-ffp-contract=off" in flags
            if variant == "pgo":
                assert any(x.startswith("-fprofile-instr-use=") for x in flags)
        durations = [times[f"{app}/{variant}/{mode}"] for app, mode in
                     (("tensor", "public"), ("tensor", "into"), ("deploy", "fp32"), ("deploy", "int8"))]
        assert durations[3] > durations[2]
        rows.append([label, *(f"{x:.3f}" for x in durations), f"{build['ms']:.1f}", f"{build['bytes']/1024:.1f}"])
    base, into = (times[f"tensor/base/{mode}"] for mode in ("public", "into"))
    alloc = [p["profile"][f"tensor-{mode}"]["calls"]["alloc_bytes"] for mode in ("public", "into")]
    ir = p["ir"]["tensor"]
    assert ir["base"]["fused"] == 0 and ir["base"]["vectorized_loops"] > 0 and not ir["scalar"]["vectorized_loops"]
    fp, quantized = (p["output"][name] for name in ("fp32", "int8"))
    assert all(o["rows"] == 128 and o["width"] == 3 for o in (fp, quantized))
    assert fp["probabilities"] != quantized["probabilities"]
    instrument = p["builds"]["deploy-instrument"]
    pgo = sum(instrument[k] for k in ("ms", "training_ms", "merge_ms")) + p["builds"]["deploy-pgo"]["ms"]
    commands = {c["tag"]: c for c in p["commands"]}
    assert math.isclose(instrument["training_ms"], sum(commands[f"deploy/{mode}/train"]["ms"]
                                                        for mode in ("fp32", "int8")))
    assert instrument["merge_ms"] == commands["deploy/merge"]["ms"]
    emit_c, emit_ir = (commands[f"deploy/emit-{name}"]["ms"] for name in ("c", "ir"))
    return [
        f"## 张量与推理（记录修订 {p['revision'][:8]}，编译器 {p['compiler'][:8]}）",
        "基线由 Aether 导出 C，Clang O2 开启向量化，关闭快速数学和浮点收缩。LLVM 行将 O0 导出的 IR 交给 Clang O2。"
        "各组预热 1 轮，随机顺序测 5 轮，取进程内计时中位数。FP64 张量为 256×256 连续数组，更新 128 步。"
        "宽度为 3 的 MLP 每批 128 行，加载和准备后先预热 1 批，再计 12,000 批总耗时。",
        table(["变体", "张量分步 ms", "张量预分配输出 ms", "FP32 推理 ms", "INT8 推理 ms",
               "推理编译链接 ms", "推理产物 KiB"], rows),
        f"基线使用 `tensor_mul_add_into` 写入预分配输出后，张量耗时降低 {1 - into/base:.1%}。"
        f"独立插桩统计的全程 `alloc_bytes` 调用从 {alloc[0]} 降至 {alloc[1]} 次。"
        "测试核对了各变体末步 FP64 输出与逐元素参考结果的哈希。",
        f"编译链接只计一次后端耗时。导出 C 和 IR 分别另需 {emit_c:.1f} 和 {emit_ir:.1f} ms。"
        f"推理程序的 PGO 计入插桩构建、训练、合并和最终编译共 {pgo:,.1f} ms。"
        "各变体的 INT8 推理中位数都高于 FP32。"
        f"INT8 预热批有 {quantized['clipped']} 个输入值被裁剪。各变体在同一精度内的概率哈希一致。"
        "此报告未保留逐项概率，无法从哈希与校验和复算跨精度最大误差。",
    ]


def checkpoint(ck):
    assert (ck["layers"], ck["width"], ck["threads"], ck["shared_result"]["partials"]) == (96, 4096, 1, 8192)
    assert set(ck["runs"]) == {"seed-c", "seed-llvm", "self-c", "self-llvm"}
    run = ck["runs"]["self-llvm"]
    for entry in ck["runs"].values():
        for mode in ("saved", "checkpoint"):
            rec = entry[mode]
            assert rec["output"].split()[5:] == ck["shared_result"]["loss_dotw_dotx_gw0"]
            assert len(rec["samples"]) == 9 and time_rss(rec["samples"])[0] == rec["median_ms"]
            assert rec["heap"]["live_after"] == 0 and rec["heap"] == run[mode]["heap"]
    before, after = run["saved"], run["checkpoint"]
    am, bm = (x["heap"]["peak_requested_bytes"] / MIB for x in (before, after))
    (at, ar), (bt, br) = (time_rss(x["samples"]) for x in (before, after))
    return [
        "## 自动微分检查点",
        f"另测 96 层、宽 4,096 的单线程 FP64 自动微分。自举 LLVM（{run['build']['compiler'][:8]}）"
        "从保存中间值改为检查点重算。每种模式预热 1 次，交替测 9 次。"
        f"含启动的耗时中位数 {at:.3f} → {bt:.3f} ms（{bt/at - 1:+.1%}），峰值 RSS 中位数 {ar:.2f} → {br:.2f} MiB。"
        f"另行插桩的峰值堆请求量 {am:.2f} → {bm:.2f} MiB（{bm/am - 1:+.1%}）。"
        "种子和自举编译器的 C、LLVM 后端均在两种模式下通过了 8,192 个偏导的哈希比对。",
    ]


def render(data):
    q, p, service = data["quality-final"], data["profile-final"], data["service-comparison"]
    tools = q["tools"]
    assert tools["native"]["sha256"] == p["compiler"] and tools["native"]["version"] == p["compiler_version"]
    assert p["system"] == q["system"] == service["report"]["host"] == data["checkpoint"]["host"]
    assert "apple-m4" in tools["opt"]["version"] and p["system"].startswith("macOS-27.3.1-arm64")
    assert tools["cc"]["version"].strip() == p["cc_version"].strip() == service["report"]["cc"].strip()
    assert p["cc_version"].startswith("Apple clang version 21.")
    parts = [
        "# AetherLang 0.4.0-dev 本机工程性能",
        "Apple M4，16 GiB，macOS 27.3.1 arm64，Apple Clang 21。只有首表直接比较两个版本的自举编译器。"
        "工具快照按 SHA-256 前缀区分。",
        *quality(q), *snapshots(data["seed-memory"], data["symbols"]),
        *builds(data["build-scale"], service["report"]), *services(service), *soak(data),
        *profile(p), *checkpoint(data["checkpoint"]),
        "## 离线复算",
        "在仓库根目录运行 `python3 -B tests/engineering04/metrics.py`，按[目录](catalog.json)核对 9 份报告的摘要，"
        "复算并校验本表。用 `--root DIR` 指定包含 `catalog.json` 和 `raw/` 的数据目录。"
        "用 `--output PATH` 另存，或用 `--write` 更新本表。复算只读取已有样本，不会重新运行基准。",
    ]
    return "\n\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=RESULTS, help="directory with catalog.json and raw/")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--write", action="store_true", help="update the repository's metrics.md")
    group.add_argument("--output", type=Path, help="write a separate Markdown file")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O. Data consistency checks require assertions.")
    content = render(load(args.root))
    if args.write or args.output:
        target = args.output or MARKDOWN
        target.write_bytes(content.encode("utf-8"))
        print(f"Wrote {target} from {len(INPUTS)} reports.")
    elif MARKDOWN.read_text(encoding="utf-8") != content:
        parser.error("metrics.md differs from the reports. Review with --output PATH or update with --write.")
    else:
        print(f"Verified metrics.md against {len(INPUTS)} reports.")


if __name__ == "__main__":
    main()
