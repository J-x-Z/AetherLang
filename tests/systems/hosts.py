#!/usr/bin/env python3
"""Build offline external Rust, Swift and CMake applications against a staged SDK."""
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import sys

from support import Check, options

EXPECTED = "IR=33 MPSC=4 timer=20 sensor=305419896 devices=6"


def sdk_files(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def rust(t, examples):
    app = t.out/"Rust client"
    shutil.copytree(examples/"rust", app)
    manifest = app/"Cargo.toml"
    dep = json.dumps(str(t.sdk/"rust"), ensure_ascii=False)
    text = manifest.read_text()
    assert text.count('"../../../rust"') == 1
    manifest.write_text(text.replace('"../../../rust"', dep))
    cargo = ("cargo", "run", "--offline", "--release", "-j", "1", "--manifest-path")
    result = t.run(*cargo, manifest, "--locked", timeout=240).strip()
    assert result == EXPECTED, result

    # Restrict the default-feature build to a root with only libaether_ir.
    minimal = t.out/"IR only"
    (minimal/"lib").mkdir(parents=True)
    (minimal/"src").mkdir()
    shutil.copy2(t.sdk/"lib/libaether_ir.a", minimal/"lib")
    (minimal/"Cargo.toml").write_text(
        '[package]\nname="minimal-host"\nversion="0.1.0"\nedition="2021"\n'
        +'[dependencies]\naether-systems={path='+dep+'}\n')
    (minimal/"src/main.rs").write_text(
        'use aether_systems::{ir::Field, Width, Endian};\n'
        'fn main() { let f=Field::new(0,Width::U16,Endian::Big);'
        'assert_eq!(f.read(&[1,2]).unwrap(),258); println!("IR only"); }\n')
    slim = t.run(*cargo, minimal/"Cargo.toml", env={"AETHER_SYSTEMS_SDK":str(minimal)}, timeout=240)
    assert slim.strip() == "IR only"
    return dict(cargo=t.run("cargo","--version").strip(), rustc=t.run("rustc","--version").strip(),
                full=result, ir_only=True)


def swift(t, examples):
    app = t.out/"Swift client"
    shutil.copytree(examples/"swift", app)
    scratch = t.out/"swift-build"
    build = ("swift", "build", "--package-path", app, "--scratch-path", scratch,
             "--cache-path", t.out/"tmp/swift-cache", "--disable-automatic-resolution", "-j", "1", "-c", "release")
    t.run(*build, timeout=300)
    binary = Path(t.run(*build,"--show-bin-path").strip())/"Host"
    result = t.run(binary).strip()
    assert result == EXPECTED, result

    raw = t.out/"raw.swift"
    raw.write_text('import CAetherSystems\nprint(asys_abi(), aq_abi(), asdev_abi())\n')
    binary = t.out/"raw"
    t.run("swiftc", "-I", t.sdk/"include", raw, *(t.sdk/"lib"/("libaether_"+name+".a")
          for name in ("ir","queue","device")), "-o", binary)
    versions = t.run(binary).strip()
    assert versions=="1 1 1"
    return dict(compiler=t.run("swiftc","--version").strip(), full=result, raw_abis=versions)


def cmake(t, examples, graphics):
    out = t.out/("cmake-graphics" if graphics else "cmake-host")
    generator = "Ninja" if shutil.which("ninja") else "Unix Makefiles"
    flags = ["-DAETHER_SYSTEMS_SDK="+str(t.sdk)]
    expected = {"queue","devices","device","endpoint","region","protocol_io","protocol",
                "blocks","profile","dx","vector"}
    if graphics:
        archive=graphics/"lib/libaether_graphics.a"
        flags.append("-DAETHER_GRAPHICS_ARCHIVE="+str(archive.resolve(strict=True)))
        # The separate Graphics archive can target a later macOS release.
        if sys.platform=="darwin":
            flags.append("-DCMAKE_OSX_DEPLOYMENT_TARGET="+platform.mac_ver()[0])
        expected.add("graphics")
    else:
        expected.update(("pool","commands"))
    t.run("cmake","-G",generator,"-S",examples/"cmake","-B",out,"-DCMAKE_BUILD_TYPE=Release",*flags)
    observed = {}
    for target, libs, answer in (("ir_host",{"ir"},"packed=-7"),
                                 ("systems_host",expected,"timer=20 signal=1 pool=1")):
        link = t.run("cmake","--build",out,"--target",target,"--parallel","1","--verbose")
        names = set(re.findall(r"libaether_([a-z_]+)\.a\b", link))
        assert names == libs, (names, libs)
        result = t.run(out/target).strip()
        assert result==answer, result
        observed[target] = dict(libraries=sorted(names), output=result)
    return observed


def main():
    parser = options(__doc__)
    parser.add_argument("--host", choices=("rust","swift","cmake"), action="append",
                        help="select one or more clients, default all three")
    parser.add_argument("--graphics-sdk", type=Path, help="also link CMake with an existing Graphics SDK")
    args = parser.parse_args()
    if not args.sdk:
        parser.error("supply the staged Systems SDK with --sdk")
    selected = args.host or ["rust","swift","cmake"]
    if args.graphics_sdk and "cmake" not in selected:
        parser.error("--graphics-sdk requires the CMake client")
    t = Check(args)
    t.env.update(CARGO_HOME=str(t.out/"tmp/cargo-home"), CARGO_TARGET_DIR=str(t.out/"cargo-build"),
                 CARGO_NET_OFFLINE="true", AETHER_SYSTEMS_SDK=str(t.sdk))
    if sys.platform=="darwin":
        metadata=t.sdk/"sdk.json"
        default=json.loads(metadata.read_text()).get("deployment_target") if metadata.is_file() else None
        t.env.setdefault("MACOSX_DEPLOYMENT_TARGET",default or "12.0")
    before = sdk_files(t.sdk)
    examples=t.sdk/"examples/hosts"
    if not examples.is_dir():
        examples=t.sdk/"examples/systems/hosts"
    report = {"platform":platform.platform(), "sdk":str(t.sdk), "files":len(before)}
    if "rust" in selected:
        report["rust"] = rust(t,examples)
    if "swift" in selected:
        report["swift"] = swift(t,examples)
    if "cmake" in selected:
        report["cmake_version"] = t.run("cmake","--version").splitlines()[0]
        report["cmake"] = cmake(t,examples,None)
        if args.graphics_sdk:
            report["graphics"] = cmake(t,examples,args.graphics_sdk)
    assert sdk_files(t.sdk)==before, "SDK changed during client build"
    report["sdk_unchanged"]=True
    t.save("hosts",report)


if __name__=="__main__":
    main()
