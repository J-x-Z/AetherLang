"""Recompute the 0.4.1 host results from the checked-in measurements. No GPU required."""
from collections import Counter, defaultdict
import csv
import json
import os
from pathlib import Path
from statistics import median
import sys
from unittest.mock import patch

from vulkan_readback import verify

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package_quantum import package_environment, selected_vulkan

DATA = Path(__file__).resolve().parents[2] / "docs/results/consolidation041"


def load(name):
    with (DATA / (name + ".csv")).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def check_devices(report):
    ref = load("linux-reference")
    pairs = {(p, b) for p in ("1002", "10de", "cuda") for b in ("c", "llvm")}
    assert Counter((x["provider"], x["backend"], int(x["gates"])) for x in ref) == {
        (*pair, gates): 3 for pair in pairs for gates in (10, 22, 48)
    }
    for x in ref:
        assert int(x["amplitudes"]) == 2**22
        if int(x["gates"]) > 10:
            assert int(x["nonzero"]) == 2**22
    for key, peak in report["reference_max"].items():
        assert min(float(x[key]) for x in ref) >= 0
        assert max(float(x[key]) for x in ref) == peak < 5e-6

    scale = load("linux-scale")
    assert Counter((x["provider"], x["run"]) for x in scale) == {
        (provider, run): item["passed"]
        for provider, trials in report["scales"].items() for run, item in trials.items()
    }
    for x in scale:
        if x["kind"] not in ("cpu", "cpu-depth", "joint", "compact"):
            assert int(x["peak"]) > 0 and int(x["retained"]) == 0
        assert int(x["process_ns"]) > 0
        if x["run"] == "pressure":
            assert int(x["preflight_B"]) <= 2560 * 2**20
    tasks = load("linux-tasks")
    sizes = ((22, 1), (16, 64), (14, 256), (12, 1024), (17, 4), (22, 2))
    assert Counter((x["provider"], x["backend"], x["run"], int(x["q"]), int(x["count"])) for x in tasks) == {
        (*pair, run, q, n): 1 for pair in pairs for run in ("gate", "daily") for q, n in sizes
    }
    for x in tasks:
        n = int(x["count"])
        assert int(x["served"]) == n == int(x["branch0"]) + int(x["branch1"])
        assert int(x["state_bytes"]) == int(x["snapshot_bytes"]) == (8 << int(x["q"])) * n
        assert int(x["scheduling_read"]) == 0 and int(x["feedback_submits"]) == 1
        assert int(x["ones"]) == int(x["branch1"])
        assert int(x["cancelled"]) == int(x["recovered"]) == 1
        assert 0 < int(x["min_steps"]) <= int(x["max_steps"]) <= int(x["min_steps"]) + 2
    layers = load("linux-states")
    for x in layers:
        assert int(x["amplitudes"]) == 1 << int(x["q"])
        for key in ("l2", "norm", "tv", "x", "y", "z", "bins", "pre_scale"):
            assert 0 <= float(x[key]) < 5e-6
        assert 0 <= float(x["max_abs"]) < 2e-6 and 0 <= float(x["reduction"]) < 1e-6
        assert 0 <= float(x["max_prob"]) < 2e-6
        assert 0 <= float(x["infidelity"]) < 1e-10 and 0 <= float(x["ref_norm"]) < 1e-10
    for field, value in report["layer_max_22q"].items():
        assert max(float(x[field]) for x in layers if x["run"] == "daily" and x["q"] == "22") == value
    for p, b in pairs:
        group = [x for x in layers if (x["provider"], x["backend"]) == (p, b)]
        for run in ("gate", "daily"):
            deep = [int(x["gates"]) for x in group if x["kind"] == "deep" and x["run"] == run]
            assert deep == [29, 63, 64, 65, 128, 257, 384]
        if b == "llvm":
            assert [int(x["q"]) for x in group if x["kind"] == "analytic"] == [24, 26, 28]
    print(len(scale), "scale runs,", len(ref), "22q comparisons,", len(tasks), "task runs")


def check_readback(report):
    runs = defaultdict(list)
    for row in load("linux-readback"):
        runs[row.pop("provider"), row.pop("backend"), row.pop("session")].append(row)
    savings = defaultdict(list)
    samples = defaultdict(list)
    for (tag, backend, _), entries in runs.items():
        meta = {tuple(r[k] for k in ("device_id", "first_large", "path", "remaining")) for r in entries}
        (device, first, path, remaining), = meta
        rows = [{"type": "device", "id": int(device)}]
        rows.extend(dict(type="read", **{k: int(v) for k, v in r.items() if k != "path"}) for r in entries)
        rows.append({"type": "ok", "remaining": int(remaining)})
        assert path == report["readback"][tag]["path"]
        small, large = verify(rows, int(tag[:4], 16), path == "staged", int(first), tag.endswith("-tight"))
        savings[tag, backend].append(100 * (1 - large / small))
        for r in rows[1:-1]:
            if r["round"]:
                samples[tag, backend, r["window"] >> 20].append(r["ns"])
    assert len(runs) == 26
    for (tag, backend), changes in sorted(savings.items()):
        times = [median(samples[tag, backend, size]) for size in (1, 4)]
        assert times == [report["readback"][tag]["median_ns"][f"{backend}-{n}MiB"] for n in (1, 4)]
        print(tag, backend, len(changes), "sessions, pooled ms", [round(t / 1e6, 3) for t in times],
              "median paired reduction %.2f%%" % median(changes))


def check_windows(update):
    win, kit = update["windows_native"], update["windows_rebuild"]
    assert win["source_commit"] == kit["source_commit"]
    assert win["manifest_sha256"] == kit["manifest_sha256"]
    assert win["verified_files"] + 2 == kit["files"]  # manifest and checksum list
    assert len(set(win["checks"])) == 15
    assert win["terminal"]["versions"] == ["0.4.1", "0.3.3", "0.4.1"]
    assert win["assets"]["executions"] == 60 and win["assets"]["expected_exit"]["tag"] != 0
    devices = win["vulkan"]
    assert set(devices) == {"10de", "1002"}
    # A cleaned package environment used to discard GPU selection and test
    # the default card twice. Exercise both selection paths without a driver.
    ambient = {"AETHER_VK_VENDOR": "1002", "AETHER_VK_HEAP": "shared",
               "AETHER_VK_INDEX": "0", "AETHER_PATH": "outside-sdk"}
    with patch.dict(os.environ, ambient, clear=True):
        amd = package_environment("vulkan")
        nv = package_environment("vulkan", 0x10de, "default")
        assert not any(k.startswith("AETHER_") for k in package_environment(None))
    assert amd["AETHER_VK_VENDOR"] == "1002" and amd["AETHER_VK_HEAP"] == "shared"
    assert "AETHER_PATH" not in amd and "AETHER_VK_INDEX" not in nv and "AETHER_VK_HEAP" not in nv
    for vendor, env in (("1002", amd), ("10de", nv)):
        card = devices[vendor]
        run = {"candidates": [dict(engine="vulkan", **card)]}
        assert selected_vulkan(run, env)["device_id"] >> 32 == int(vendor, 16)
        assert card["heap"] == env.get("AETHER_VK_HEAP", "default")
        assert card["bell_counts"] == [2098, 0, 0, 1998]
        assert min(card["sample_observe_submits"]) > 0 and min(card["state_submits"].values()) > 0
        try:
            selected_vulkan(run, nv if vendor == "1002" else amd)
        except RuntimeError as e:
            assert "wrong Vulkan vendor" in str(e)
        else:
            raise AssertionError("mismatched vendor accepted")

    rows = load("windows-daily-reference")
    expected = Counter((v, b, g, e, r) for v in devices for b in ("llvm", "c")
                       for g in (10, 22, 48) for e, r in ((1, 0), (3, 0), (3, 1)))
    assert Counter((x["vendor"], x["backend"], int(x["gates"]), int(x["engine"]),
                    int(x["repeat"])) for x in rows) == expected
    for x in rows:
        assert int(x["amplitudes"]) == 2**22
        if int(x["gates"]) >= 22:
            assert x["nonzero"] == x["amplitudes"]
        assert 0 <= float(x["component"]) < 2e-6 and 0 <= float(x["norm"]) < 1e-5
        for key in ("probability_l1", "x_error", "z_error", "p1_reduction"):
            assert 0 <= float(x[key]) < 5e-6
    print("Windows SDK, GPU selection and 22q comparisons checked", len(rows))


def check_update(base):
    """Tie the corrected SDKs to the actual measurement builds, without retiming them."""
    update = json.loads((DATA / "daily-update.json").read_text())
    assert update["schema"] == "aether.consolidation041.update/1"
    rev = update["source_commit"]
    assert len(rev) == 40 and len(bytes.fromhex(rev)) == 20
    for platform, key, device, mode in (
        ("macos", "mac_daily", "metal-branch", 13),
        ("linux", "daily", "cuda-branch", 18),
    ):
        old = base["packages"][key]
        sdk = update[platform]
        assert sdk["commit"] == rev and sdk["version"] == old["version"]
        assert sdk["measured_manifest_sha256"] == old["manifest_sha256"]
        assert len(bytes.fromhex(sdk["manifest_sha256"])) == 32
        assert sdk["manifest_sha256"] != old["manifest_sha256"]
        assert all(sdk[k] == old[k] for k in ("files", "status", "review", "signatures"))
        changed = set(sdk["changed_payloads"])
        assert {"aethc", "aethc-native", "src_aether/core/parser.aeth"} <= changed
        # Only provenance sidecars can differ under runtime/. A kernel or stdlib
        # change requires new device measurements, even within the same version.
        assert all(k.endswith(".adk.json") for k in changed if k.startswith("runtime/"))
        assert not any(k.startswith(("stdlib/", "llvm/")) for k in changed)
        assert changed.isdisjoint({"jxz", "vqobserve", "vqsample", "aether-schedule"})
        assert sdk["smoke"] == dict(backend=device, mode=mode, counts=[2098, 0, 0, 1998], retained=0)
    win = update["windows_rebuild"]
    assert win["same_commit"] and win["source_commit"] == rev and not win["differing"]
    assert win["files"] == base["windows_rebuild"]["files"]
    check_windows(update)
    web = update["web"]
    assert web["measured_catalog_sha256"] == base["web"]["catalog_sha256"]
    assert web["changed_payloads"] == [
        "build.json", "native/editor", "offline/lab.html", "public/lab/manifest.json", "public/lab/playground.wasm"
    ]
    assert web["browsers"] == base["web"]["browsers"]
    assert web["editor"]["native"] and web["editor"]["editor"]["live"] == 0
    assert {(r["engine"], r["backend"], r["steps"]) for r in web["replay"]} == {
        ("chromium", "simd", 192), ("firefox", "simd", 192), ("webkit", "simd", 192),
        ("chromium", "webgpu", 48),
    }
    assert all(r["countsMismatch"] == 0 for r in web["replay"])
    print("SDK receipt links and smoke results checked", rev[:12])


def main():
    if not __debug__:
        raise SystemExit("Assertions required")
    d = json.loads((DATA / "daily.json").read_text())
    check_update(d)
    check_devices(d["linux"])
    check_readback(d["linux"])
    for platform, run, path in [("macos", "daily", "mac"), ("linux", "daily", "linux"), ("linux", "gate", "linux")]:
        s = d[platform]["schedule"]
        summary = (s if path == "mac" else s[run])["summary"]
        rows = [x for x in load(path + "-schedule") if x.get("run", "daily") == run]
        assert len({r["id"] for r in rows}) == len(rows) == summary["cases"] == 60
        assert Counter(x["engine"] for x in rows) == summary["selected"]
        assert sum(x["best"] != x["engine"] for x in rows) == summary["slower_choices"]
        for k in ("auto_ns", "cpu_ns", "best_ns"):
            assert sum(int(x[k]) for x in rows) == summary["sum_" + k]
        print(platform, run, "slower choices", summary["slower_choices"])


if __name__ == "__main__":
    main()
