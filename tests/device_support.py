"""Out-of-tree builders for the typed workgroup tests."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
DEVICE_BACKENDS = {"metal": 2, "vulkan": 3, "cuda": 4}


def options(p, *, compiler_required=True, devices=("metal", "vulkan")):
    p.add_argument("--compiler", type=Path, required=compiler_required)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
    p.add_argument("--devicec", type=Path)
    p.add_argument("--device", choices=devices)
    p.add_argument("--provider", type=Path)
    p.add_argument("--spirv", action="store_true", help="require glslc even for the CPU suite")


class Runner:
    """Record all commands, including runs on machines with no development tools."""
    def __init__(self, args):
        self.args = args
        self.device = args.device
        self.records = []
        self.out = args.work_dir.resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "TMPDIR": str(self.out)}

    def run(self, command, status=0, needle=None, extra_env=None, *, stdin=None, timeout=180, cwd=ROOT):
        command = list(map(str, command))
        start = time.monotonic()
        r = subprocess.run(command, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout,
                           env={**self.env, **(extra_env or {})})
        self.records.append(dict(command=command, status=r.returncode, stdout=r.stdout,
                                 stderr=r.stderr, seconds=time.monotonic()-start))
        (self.out / "results.json").write_text(json.dumps(self.records, indent=2))
        if status!=r.returncode or (needle and needle not in r.stdout+r.stderr):
            raise AssertionError(f"{command} returned {r.returncode}, expected {status} {needle}\n"
                                 f"{r.stdout[-650:]}\n{r.stderr[-1600:]}")
        return r.stdout


class Tools(Runner):
    def __init__(self, args):
        super().__init__(args)
        if getattr(args, "bin_dir", None):
            args.bin_dir = args.bin_dir.resolve(strict=True)
            args.devicec = args.bin_dir / "devicec"
            if self.device and not args.provider:
                name = {"metal": "metal.dylib", "cuda": "cuda.so",
                        "vulkan": "vulkan.dll" if os.name == "nt" else "vulkan.so"}[self.device]
                args.provider = (args.bin_dir / "runtime/device" / name).resolve(strict=True)
        self.sysroot = getattr(args, "bin_dir", None) or ROOT
        self.driver = self.sysroot / "aether-device" if self.sysroot != ROOT else self.out / "aether-device"
        self.cc = self.env.get("CC", "clang")
        self.compiler = args.compiler.resolve()
        if self.sysroot == ROOT:
            self.build("tools/device/pack.aeth", self.driver, args.backends[0], link=False)
            shutil.copyfile(ROOT/"runtime/compute/device_cpu.h", self.out/"device_cpu.h")
        self.loader = self.out / "loader.o"
        self.link = ["--link-object", self.loader] + ([] if sys.platform in ("darwin","win32") else ["-l", "dl"])
        self.run([self.cc, "-std=c11", "-O2", "-c", self.sysroot / "runtime/compute/loader.c", "-o", self.loader])
        if args.devicec:
            self.devicec = args.devicec.resolve()
        else:
            self.devicec = self.out / "devicec"
            self.build("src_aether/core/devicec.aeth", self.devicec, args.backends[0], link=False)
        if self.device:
            if args.provider:
                self.provider = args.provider.resolve()
            elif self.device == "metal" and sys.platform == "darwin":
                self.provider = self.out / "metal.dylib"
                self.run([self.cc, "-O2", "-fobjc-arc", "-dynamiclib", self.sysroot / "runtime/metal/provider.m",
                          self.sysroot / "runtime/metal/bridge.m", "-framework", "Foundation", "-framework",
                          "Metal", "-o", self.provider])
            elif self.device == "vulkan":
                self.provider = self.out / ("vulkan.dylib" if sys.platform=="darwin" else "vulkan.dll" if os.name=="nt" else "vulkan.so")
                cmd = [sys.executable, "-B", self.sysroot / "scripts/build_vulkan.py", "--output", self.provider]
                self.vulkan_link = ["-lvulkan-1" if os.name == "nt" else "-lvulkan"]
                if sys.platform == "darwin":
                    prefix = Path(os.environ.get("HOMEBREW_PREFIX", "/opt/homebrew" if platform.machine()=="arm64" else "/usr/local"))
                    headers, library = prefix / "include", prefix / "lib/libMoltenVK.dylib"
                    cmd += ["--include", headers, "--library", library]
                    self.vulkan_link = ["-I", headers, library]
                self.run(cmd)
            else:
                raise RuntimeError(f"{self.device} needs a real provider")

    def build(self, source, target, backend, link=True):
        self.run([self.compiler, "build", ROOT/source, "--sysroot", self.sysroot, "--backend", backend, "-O2",
                  *(self.link if link else []), "-o", target])

    def quantum_kernel(self, name):
        """Installed runs must exercise the shipped ADK, even on a development host."""
        source = self.sysroot / "runtime/device"
        if getattr(self.args, "bin_dir", None):
            return (source / f"{name}-{self.device}.adk").resolve(strict=True)
        return self.kernel(source / (name + ".aeth"))[0]

    def kernel(self, source, target=None, suffix="", device_id=0):
        target = target or self.device
        suffixes = {"cpu": ".dylib" if sys.platform=="darwin" else ".so", "metal": ".adk", "vulkan": ".adk"}
        source = ROOT / source
        output = self.out / (source.stem + "-" + target + suffix + suffixes[target])
        emitted = output.with_suffix({"cpu":".c", "metal":".metal", "vulkan":".comp"}[target])
        info = json.loads(self.run([self.driver, source, "--target", target,
                                    "--devicec", self.devicec, "--device-id", device_id, "-o", output, "--emit-source", emitted]))
        return output, info


def cpu_dispatch(path, layout, buffers, groups=1, status=0):
    """One pass of the code emitted by Core for a 64-lane CPU workgroup."""
    import ctypes as c
    uint = c.c_uint32
    func = c.CDLL(str(path)).aether_device_reference_v1
    func.argtypes = [c.POINTER(c.c_void_p), c.POINTER(uint), uint, uint, uint]
    n = len(buffers)
    params = (c.c_void_p * n)(*map(c.addressof, buffers))
    sizes = (uint * n)(*map(len, buffers))
    ret = func(params, sizes, n, layout, groups)
    if ret != status:
        raise AssertionError(f"{path} CPU dispatch returned {ret}, expected {status}")
