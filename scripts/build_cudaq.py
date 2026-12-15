#!/usr/bin/env python3
"""Build the optional CUDA-Q v1 adapter using an existing SDK.

For split wheels point --sdk at site-packages. For legacy wheels missing
headers use the matching --source tree and any required --include roots.
This tool never installs packages, imports CUDA-Q or probes for devices.
"""
import argparse
from email.parser import Parser
import json
import os
from pathlib import Path
import platform
import subprocess


def wheel_version(root, package):
    versions = {
        Parser().parsestr(meta.read_text())["Version"]
        for meta in root.glob(package + "-*.dist-info/METADATA")
    }
    if versions and not all(versions):
        raise ValueError(f"missing {package} Version metadata in {root}")
    if len(versions) > 1:
        raise ValueError(f"conflicting {package} versions in {root}")
    return next(iter(versions), None)


def sdk_layout(sdk, core=None):
    # 0.17 ships builder and simulator plugins in the frontend wheel,
    # but headers, NVQIR and MLIR in cudaq_core/cudaq/core.
    version = wheel_version(sdk, "cuda_quantum_cu*")
    if core is None:
        choices = {p.resolve() for p in (sdk / "cudaq_core/cudaq/core", sdk / "cudaq/core")
                   if (p / "lib").is_dir()}
        if len(choices) > 1:
            raise ValueError("multiple cudaq-core layouts, select --core <prefix>")
        core = next(iter(choices), sdk)
    if not (core / "lib").is_dir() or not (sdk / "lib").is_dir():
        raise ValueError("expected lib/ in both --sdk and --core prefixes")
    # Locate metadata relative to the chosen core. Never infer the
    # frontend version for an explicit, independently installed core.
    core_root = core
    if core.parts[-3:] == ("cudaq_core", "cudaq", "core"):
        core_root = core.parents[2]
    elif core.parts[-2:] == ("cudaq", "core"):
        core_root = core.parents[1]
    core_version = wheel_version(core_root, "cudaq_core") if core != sdk else None
    if version and core_version and version != core_version:
        raise ValueError(f"CUDA-Q {version} and cudaq-core {core_version} do not match")
    if version and version.split(".")[:2] == ["0", "17"] and core == sdk and not (sdk / "include/cudaq").is_dir():
        raise ValueError("missing cudaq-core for split CUDA-Q SDK, pass --core <prefix>")
    return list(dict.fromkeys([sdk, core])), version, core_version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--core", type=Path, help="separate prefix containing include/cudaq and lib")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--include", action="append", type=Path, default=[])
    parser.add_argument("--runtime-path", action="append", type=Path, default=[])
    parser.add_argument("--backend", choices=["qpp", "custatevec-fp64", "stim", "custabilizer"], default="qpp")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cxx", default=os.environ.get("CXX", "clang++"))
    a = parser.parse_args()
    sdk, out = a.sdk.resolve(), a.output.resolve()
    try:
        prefixes, version, core_version = sdk_layout(sdk, a.core.resolve() if a.core else None)
    except ValueError as e:
        parser.error(str(e))
    out.parent.mkdir(parents=True, exist_ok=True)
    root = Path(__file__).resolve().parent.parent
    mac = platform.system() == "Darwin"
    cmd = [a.cxx, "-std=c++20", "-O2", "-fPIC", "-dynamiclib" if mac else "-shared",
           str(root / "runtime/cudaq/bridge.cpp")]
    kinds = {"qpp": "AQ_QPP", "custatevec-fp64": "AQ_CUSTATEVEC",
             "stim": "AQ_STIM", "custabilizer": "AQ_CUSTABILIZER"}
    cmd += ["-DAQ_TARGET=" + kinds[a.backend], '-DAQ_NAME="' + a.backend + '"',
            '-DAQ_SDK="' + (version or "unknown") + '"']
    if a.backend in ("stim", "custabilizer"):
        if not any(any((p / "lib").glob(f"libnvqir-{a.backend}.*")) for p in prefixes):
            parser.error(f"NVQIR target {a.backend} is unavailable in this SDK")
        cmd += ["-DAQ_SAMPLER"]
    include = [p / "include" for p in prefixes] + a.include
    if a.source:
        include += [a.source / "runtime", a.source / "runtime/include", a.source / "cudaq/include"]
    for path in include:
        cmd += ["-I", str(path.resolve())]
    libraries = [p / "lib" for p in prefixes]
    for path in libraries:
        cmd += ["-L", str(path)]
    for path in libraries + a.runtime_path:
        cmd += ["-Wl,-rpath," + str(path.resolve())]
    cmd += ["-lcudaq-builder", "-lcudaq", "-lcudaq-common", "-lcudaq-platform-default",
            "-lcudaq-em-default", "-lnvqir", "-lnvqir-" + a.backend]
    if a.backend in ("stim", "custabilizer"):
        # sample() instantiates the launching and logging templates in the
        # adapter. 0.17 moved parts of these APIs into new shared libraries.
        for name in ["cudaq-mlir-runtime", "cudaq-logger", "cudaq-operator"]:
            if any(any(path.glob("lib" + name + ".*")) for path in libraries):
                cmd.append("-l" + name)
    if mac:
        cmd += ["-Wl,-install_name," + str(out)]
    cmd += ["-o", str(out)]
    r = subprocess.run(cmd, text=True, capture_output=True)
    record = dict(command=cmd, exit=r.returncode, stdout=r.stdout, stderr=r.stderr,
                  sdk=str(sdk), backend=a.backend, version=version,
                  core=str(prefixes[-1]), core_version=core_version)
    out.with_suffix(out.suffix + ".build.json").write_text(json.dumps(record, indent=2))
    print(r.stdout, end="")
    print(r.stderr, end="")
    if r.returncode:
        raise SystemExit(r.returncode)
    print(out)


if __name__ == "__main__":
    main()
