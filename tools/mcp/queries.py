"""Project-scoped queries over aethc's checked source index."""
from bisect import bisect_right
from itertools import chain
from pathlib import Path
from threading import Thread
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import time


def executable(command):
    found = shutil.which(str(command))
    if not found:
        raise ValueError(f"Executable not found: {str(command)[:256]}")
    # Preserve symlink names. The installed tools may dispatch by argv[0].
    return os.path.abspath(found)


def stop_analysis(child):
    # JXZ execs the compiler on POSIX and waits for a compiler child on Windows.
    if os.name == "nt":
        taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
        try:
            subprocess.run([taskkill, "/pid", str(child.pid), "/t", "/f"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        finally:
            child.kill()
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def invoke(argv, root, env, stdout_limit, timeout=60):
    # Bound both streams and their wall time, including any compiler child
    # that still holds a pipe inherited from the project driver.
    with subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=os.name != "nt") as child:
        streams = {}
        overflow = []

        def read(name, pipe, limit):
            data = pipe.read(limit + 1)
            if len(data) > limit:
                overflow.append(name)
                stop_analysis(child)
            streams[name] = data

        readers = [Thread(target=read, args=(name, pipe, limit)) for name, pipe, limit in
                   (("stdout", child.stdout, stdout_limit), ("stderr", child.stderr, 256 * 1024))]
        deadline = time.monotonic() + timeout
        for reader in readers:
            reader.start()
        try:
            for reader in readers:
                reader.join(max(0, deadline - time.monotonic()))
            if any(reader.is_alive() for reader in readers):
                raise subprocess.TimeoutExpired(argv, timeout)
            child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            stop_analysis(child)
            for reader in readers:
                reader.join()
            raise ValueError(f"Compiler analysis exceeded {timeout} seconds.") from exc
        if overflow:
            raise ValueError("Compiler output exceeds the analysis limit; choose a smaller entry.")
        return child.returncode, streams["stdout"], streams["stderr"]

class Source:
    """Translate byte spans from either compiler through the actual UTF-8 file."""
    def __init__(self, path):
        self.data = path.read_bytes()
        self.starts = [0, *(i + 1 for i, b in enumerate(self.data) if b == 10)]

    def offset(self, line, character):
        if not 0 <= line < len(self.starts):
            raise ValueError("Line is outside the file.")
        start = self.starts[line]
        end = self.starts[line + 1] - 1 if line + 1 < len(self.starts) else len(self.data)
        if end > start and self.data[end - 1] == 13:
            end -= 1
        units = self.data[start:end].decode("utf-8").encode("utf-16-le")
        if not 0 <= 2 * character <= len(units):
            raise ValueError("Character is outside the line.")
        try:
            prefix = units[:2 * character].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise ValueError("Character splits a UTF-16 surrogate pair.") from exc
        return start + len(prefix.encode("utf-8"))

    def position(self, byte):
        if not 0 <= byte <= len(self.data):
            raise ValueError("Source changed during analysis; repeat the query.")
        line = bisect_right(self.starts, byte) - 1
        prefix = self.data[self.starts[line]:byte].decode("utf-8")
        return {"line": line, "character": len(prefix.encode("utf-16-le")) // 2}


class Locations:
    def __init__(self, root):
        self.root = root
        self.names = {}
        self.sources = {}

    def relative(self, name):
        if name not in self.names:
            path = (self.root / name).resolve()
            self.names[name] = path.relative_to(self.root).as_posix() if path.is_relative_to(self.root) else None
        return self.names[name]

    def source(self, name):
        if name not in self.sources:
            self.sources[name] = Source(self.root / name)
        return self.sources[name]

    def show(self, location):
        if location is None:
            return None
        name = self.relative(location["file"])
        if name is None:
            return {"external": True}
        if "utf16_column" in location and "end_utf16_column" in location:
            start = {"line": location["line"] - 1, "character": location["utf16_column"]}
            end = {"line": location["end_line"] - 1, "character": location["end_utf16_column"]}
        else:
            # The 0.1.0 Rust seed only serializes byte spans and scalar columns.
            source = self.source(name)
            start, end = source.position(location["start"]), source.position(location["end"])
        return {"file": name, "range": {"start": start, "end": end}}


def page(items, args, render):
    start, limit = args["offset"], args["limit"]
    end = start + limit
    return {"items": [render(item) for item in items[start:end]], "total": len(items),
            "nextOffset": end if end < len(items) else None}


def location_key(location):
    return location["file"], location["start"], location["end"]


def symbol_at(index, locs, file, byte):
    # Resolve the narrowest half-open occurrence, preferring references on a tie.
    candidates = chain(((ref["location"], ref["symbol"], 0) for ref in index["references"]),
                       ((sym["definition"], sym["id"], 1) for sym in index["symbols"]))
    matches = ((loc["end"] - loc["start"], rank, sid) for loc, sid, rank in candidates
               if loc["start"] <= byte < loc["end"] and locs.relative(loc["file"]) == file)
    return min(matches, default=(0, 0, None))[2]


def display_text(key, value, limit):
    if len(value) <= limit:
        return {key: value}
    return {key: value[:limit], key + "Truncated": True}


# Fixed commands and the native readers' size limits. A request supplies
# neither an executable nor a subcommand.
SYSTEMS_QUERIES = {
    "vdevice_check": ("vdevice", "check", ".json", 8 * 1024 * 1024),
    "protocol_check": ("protocol", "check", ".ap", 256 * 1024),
    "profile_analyze": ("profile", "analyze", ".avp", 64 * 1024 * 1024),
    "profile_select": ("profile", "select", ".avt", 12432),
}


SURFACE_QUERIES = {
    "wayland_check": ("protocol", "wayland check", ".xml", 4 * 1024 * 1024),
    "wayland_compat": ("protocol", "wayland compat", ".xml", 4 * 1024 * 1024),
    "input_check": ("input", "check", ".aip", 16384),
    "transport_check": ("transport", "check", ".ap", 256 * 1024),
}


def sdk_drivers(sdk, label, names):
    if sdk is None:
        return {}
    root = Path(sdk)
    if not root.is_absolute():
        raise ValueError(f"Use an absolute path to a trusted {label} SDK.")
    suffix = ".exe" if os.name == "nt" else ""
    return {name: executable(root / "bin" / ("aether-" + name + suffix))
            for name in names}


# These opt-in inputs are fixed by the operator. Take one snapshot before
# accepting requests. Never import a verifier or load an object from the SDK.
def trusted_path(path, label):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected an absolute regular file for {label}.")
    return path.resolve(strict=True)


def fixed_json(path, limit):
    def unique(items):
        values = dict(items)
        if len(values) != len(items):
            raise ValueError("Duplicate JSON key.")
        return values

    def number(text):
        n = float(text)
        if not math.isfinite(n):
            raise ValueError("Non-finite JSON number.")
        return n

    def whole(text):
        if len(text) > 21:
            raise ValueError("JSON integer out of range.")
        return int(text)

    with path.open("rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"Metadata exceeds {limit} bytes.")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_int=whole,
                           parse_float=number, parse_constant=number)
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid or ambiguous JSON metadata.") from exc
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value, hashlib.sha256(raw).hexdigest()


def toolchain_info(path, env):
    if not Path(path).is_absolute():
        raise ValueError("--toolchain needs an absolute path to a trusted aether04.")
    driver = executable(path)
    status, stdout, _ = invoke([driver, "--toolchain"], Path(driver).resolve().parent, env, 65536, timeout=5)
    if status:
        raise ValueError("The configured aether04 --toolchain failed.")
    fields = {}
    for line in stdout.decode("utf-8").splitlines():
        key, sep, value = line.partition("=")
        if not sep or not value or key in fields:
            raise ValueError("Malformed toolchain output.")
        fields[key] = value
    version = r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,8}"
    if (not re.fullmatch(version, fields.get("llvm", "")) or
            not re.fullmatch(version + "|unavailable", fields.get("seed_llvm", "")) or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", fields.get("target", "")) or
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", fields.get("cpu", "")) or
            not re.fullmatch(r"[^/\\\x00-\x1f]{1,256}", fields.get("compiler", "")) or
            not Path(fields.get("prefix", "")).is_absolute() or "clang" not in fields):
        raise ValueError("Incomplete toolchain information.")
    tools = {}
    for name in ("clang", "llvm-config", "opt", "llvm-as", "llvm-dis", "llc", "llvm-link", "llvm-mca",
                 "llvm-objdump", "llvm-size", "llvm-readobj", "llvm-profdata", "llvm-mc", "llvm-objcopy"):
        if name not in fields:
            continue
        value = fields[name]
        if value != "unavailable" and Path(value) != Path(fields["prefix"])/"bin"/name:
            raise ValueError("Unexpected toolchain component.")
        tools[name] = value != "unavailable"
    return dict(schemaVersion=1, compiler=fields["compiler"], seed_llvm=fields["seed_llvm"],
                llvm=fields["llvm"], target=fields["target"], cpu=fields["cpu"], tools=tools)


def composite_info(root):
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("--composite-sdk needs an absolute SDK directory.")
    root = root.resolve(strict=True)
    kit, digest = fixed_json(trusted_path(root/"sdk.json", "sdk.json"), 2 << 20)
    files, tools = kit.get("files"), kit.get("tools")
    if (kit.get("schema") != "aether.composite.sdk.v1" or type(kit.get("abi")) is not int or kit["abi"] != 1
            or kit.get("system") not in ("Darwin", "Linux") or kit.get("arch") not in ("aarch64", "x86_64")
            or kit.get("backend") not in ("llvm", "c") or kit.get("target") != "native"
            or not isinstance(kit.get("archives"), dict) or not kit["archives"].get("composite")
            or not isinstance(tools, dict) or not {"aether-codegen", "aether-opt"} <= tools.keys()
            or not isinstance(files, dict) or len(files) > 4096):
        raise ValueError("Unsupported Composite SDK manifest.")
    shared = "lib/libaether_composite." + ("dylib" if kit["system"] == "Darwin" else "so")
    headers = [f"include/ac_{part}.h" for part in ("plan", "host", "run", "bundle", "device")]
    libraries = ["lib/libaether_composite.a", shared]
    if not {*headers, *libraries, "bin/aether-codegen", "bin/aether-opt"} <= files.keys():
        raise ValueError("Missing required Composite SDK components.")
    remaining = 256 << 20
    mismatches = 0
    for name, expected in files.items():
        path = root/name
        if (not name or len(name) > 512 or Path(name).anchor or
                ".." in Path(name).parts or "\\" in name or ":" in name or "\x00" in name or
                Path(name).as_posix() != name or not isinstance(expected, str) or
                not re.fullmatch("[0-9a-f]{64}", expected)):
            raise ValueError("Invalid Composite SDK inventory entry.")
        if not path.is_file() or path.resolve() != path:
            mismatches += 1
            continue
        actual = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Composite SDK exceeds 256 MiB.")
                actual.update(chunk)
        mismatches += actual.hexdigest() != expected
    versions = summary_fields(tools, "aether-codegen aether-opt aether-cc aether-ir aethc-native llvm-select.sh")
    return dict(schemaVersion=1, abi=1, system=kit["system"], arch=kit["arch"], backend=kit["backend"],
                target=kit["target"], manifestSha256=digest, manifestMatches=not mismatches,
                mismatchCount=mismatches, files=len(files), headers=headers, libraries=libraries,
                tools=sorted(versions), toolVersions=versions,
                features=summary_fields(kit.get("features", {}), "cpu gpu pic"))


def bounded_list(value, count):
    if not isinstance(value, list) or len(value) > count:
        raise ValueError("Invalid competition list or limit exceeded.")
    return value


def unsigned(value, maximum=2**32-1):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError("Invalid unsigned report field.")
    return value


def label(text):
    if not isinstance(text, str) or not re.fullmatch(r"[\w.-]{1,128}", text):
        raise ValueError("Invalid competition identifier.")
    return text


def summary_fields(record, keys):
    # Project only known scalar fields. Never return raw command logs,
    # artifact paths, input samples, or arbitrary nested report content.
    if not isinstance(record, dict):
        raise ValueError("Expected a metadata record.")
    result = {}
    for key in keys.split():
        if key not in record:
            continue
        value = record[key]
        if isinstance(value, str):
            if "/" in value or "\\" in value:
                continue
            result.update(display_text(key, value, 256))
            continue
        elif value is not None and not isinstance(value, (int, float, bool)):
            raise ValueError("Invalid metadata field.")
        result[key] = value
    return result


class Competition:
    def __init__(self, path):
        report, self.digest = fixed_json(trusted_path(path, "--competition-report"), 16 << 20)
        if report.get("format") != "aether.competition.1":
            raise ValueError("Unsupported competition format.")
        self.metadata = summary_fields(report, "mode source_sha256")
        self.metadata["precision"] = summary_fields(report.get("precision", {}), "dtype max_device_ulp")
        self.toolchain = summary_fields(report["toolchain"], "llvm target cpu opt compiler compiler_sha256 "
                                        "generator_sha256 runtime_sha256 driver_sha256 os")
        self.hardware = summary_fields(report["hardware"], "architecture feature_bits cpu_model simd_bits "
                                       "sve_bits logical_cpus physical_cpus cache_line_bytes")
        self.hardware["features"] = [label(v) for v in bounded_list(report["hardware"].get("features", []), 64)]
        backends = report["backends"]
        self.backends = [label(b["name"] if isinstance(b, dict) else b)
                         for b in bounded_list(list(backends) if isinstance(backends, dict) else backends, 64)]
        self.graph = []
        for node in bounded_list(report["graph"], 128):
            if type(node["no_fuse"]) is not bool:
                raise ValueError("Invalid graph node.")
            self.graph.append(dict(function=label(node["function"]), x=unsigned(node["x"]),
                                   y=unsigned(node["y"]), no_fuse=node["no_fuse"]))
        self.candidates = {}
        for c in bounded_list(report["candidates"], 1024):
            k = unsigned(c["id"])
            if not k or k in self.candidates or type(c["verified"]) is not bool:
                raise ValueError("Invalid candidate identity or verification.")
            verification = summary_fields(c.get("verification", {}), "status scope bitwise max_ulp words reason verified")
            if "verified" in verification and verification["verified"] is not c["verified"]:
                raise ValueError("Inconsistent verification fields.")
            self.candidates[k] = dict(id=k, backend=label(c["backend"]), verified=c["verified"],
                                      functions=[label(v) for v in bounded_list(c["functions"], 128)],
                                      verification=verification,
                                      **summary_fields(c, "domain features lanes rewritten build_ns bytes "
                                                       "object_text_bytes sha256"))
        self.rejections = bounded_list(report["rejections"], 4096)
        self.shapes = report["shapes"]
        if (not self.graph or not isinstance(self.shapes, dict) or len(self.shapes) > 256
                or (not self.shapes and report.get("mode") not in ("verify", "inspect-ir"))
                or any(not re.fullmatch("[1-9][0-9]{0,9}", k) or int(k) > 2**32-1 for k in self.shapes)):
            raise ValueError("Invalid competition graph or shape keys.")
        self.sizes = sorted(map(int, self.shapes))

    def read_plan(self, plan):
        steps, selected = [], set()
        end = 0
        for i, step in enumerate(bounded_list(plan["steps"], 128)):
            k = unsigned(step["id"])
            if i < end:
                if k:
                    raise ValueError("Overlapping plan steps.")
                steps.append(dict(id=0, coveredBy=first))
                continue
            span = unsigned(step["span"], len(self.graph)-i)
            if (not span or k not in self.candidates or not self.candidates[k]["verified"]
                    or self.candidates[k]["functions"] != [n["function"] for n in self.graph[i:i+span]]):
                raise ValueError("Invalid candidate or span in the saved plan.")
            first, end = i, i+span
            selected.add(k)
            steps.append(dict(id=k, backend=self.candidates[k]["backend"], span=span,
                              **summary_fields(step, "domain flags start_ns finish_ns transfer_ns")))
        if len(steps) != len(self.graph):
            raise ValueError("Plan length differs from the graph.")
        costs = "cost latency_ns period_ns peak energy_pj transfer_ns groups transfers switches visited pruned rejected flags"
        totals = summary_fields(plan["totals"], costs)
        if not isinstance(plan["explanation"], str):
            raise ValueError("Invalid plan explanation.")
        info = dict(steps=steps, totals=totals, **display_text("explanation", plan["explanation"], 2048),
                    **summary_fields(plan, "policy objective metric hysteresis_ppm"))
        comparison = plan.get("comparison", {})
        info["comparison"] = {key: summary_fields(comparison[key], costs+" unavailable")
                              for key in ("portable", "node_local") if key in comparison}
        if "transfer_ns" in plan:
            matrix = bounded_list(plan["transfer_ns"], 9)
            if len(matrix) != 9:
                raise ValueError("Expected a three-domain transfer matrix.")
            info["transfer_ns"] = [unsigned(n, 2**64-1) for n in matrix]
        return info, selected

    def explain(self, args):
        size = args.get("shape", self.sizes[0] if self.sizes else None)
        if size is not None and str(size) not in self.shapes:
            raise ValueError("Unknown input shape.")
        shape = self.shapes[str(size)] if size is not None else {}
        measurements = shape["measurements"] if size is not None else {}
        if not isinstance(measurements, dict) or len(measurements) > 1024:
            raise ValueError("Invalid measurement table.")
        info, selected = self.read_plan(shape["plan"]) if size is not None else (None, set())
        entries = list(self.candidates.values())
        if "candidate" in args:
            if args["candidate"] not in self.candidates:
                raise ValueError("Unknown candidate.")
            entries = [self.candidates[args["candidate"]]]

        def candidate(c):
            sample = measurements.get(str(c["id"]))
            if sample is not None:
                times = [sample[key] for key in ("p50_ns", "p95_ns", "p99_ns")]
                if any(type(v) not in (int, float) or v < 0 for v in times) or times != sorted(times):
                    raise ValueError("Invalid measurement percentiles.")
                sample = summary_fields(sample, "p50_ns p95_ns p99_ns repeats resident")
            return dict(c, selected=c["id"] in selected, measurement=sample)

        def rejection(r):
            reason = r["reason"]
            if not isinstance(reason, str):
                raise ValueError("Invalid rejection reason.")
            if "/" in reason or "\\" in reason:
                reason = "[diagnostic containing a path omitted]"
            return dict(backend=label(r["backend"]), functions=[label(v) for v in bounded_list(r["functions"], 128)],
                        **display_text("reason", reason, 256))

        data = dict(schemaVersion=1, format="aether.competition.1", reportSha256=self.digest,
                    metadata=self.metadata, hardware=self.hardware, toolchain=self.toolchain, backends=self.backends,
                    graph=self.graph, shapes=self.sizes, shape=size, plan=info,
                    sampling=summary_fields(shape, "offset rounds warmup seed"),
                    candidateCount=len(self.candidates), verifiedCount=sum(c["verified"] for c in self.candidates.values()),
                    candidates=page(entries, args, candidate), rejections=page(self.rejections, args, rejection))
        if len(json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > 65536:
            raise ValueError("Explanation exceeds 64 KiB. Request a smaller page.")
        return data


def metadata_call(fn, *args):
    try:
        return fn(*args)
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("Incomplete or malformed competition metadata.") from exc


class Project:
    def __init__(self, root, compiler="aethc", entry=None, jxz="jxz", graphics=None, systems_sdk=None,
                 surface_sdk=None, toolchain=None, composite_sdk=None, competition_report=None):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Project root must be a directory.")
        self.compiler = executable(compiler)
        self.jxz = jxz
        self.graphics = executable(graphics) if graphics is not None else None
        self.systems = sdk_drivers(systems_sdk, "Systems", ("vdevice", "protocol", "profile"))
        self.surface = sdk_drivers(surface_sdk, "Surface", ("protocol", "transport", "input"))
        self.entry = entry
        self.env = {**os.environ, "AETHC": self.compiler}
        status, version, _ = invoke([self.compiler, "--version"], self.root, self.env, 4096)
        if status or not version.strip():
            raise ValueError("Could not identify the configured Aether compiler.")
        self.version = version.decode().strip()
        self.inspections = {}
        if toolchain is not None:
            self.inspections["llvm_toolchain"] = toolchain_info(toolchain, self.env)
        if composite_sdk is not None:
            self.inspections["composite_sdk"] = composite_info(composite_sdk)
        if competition_report is not None:
            self.inspections["competition_explain"] = metadata_call(Competition, competition_report)

    def source_name(self, value):
        path = Path(value)
        if path.is_absolute() or path.drive or ".." in path.parts:
            raise ValueError("Use a project-relative source path.")
        path = (self.root / path).resolve()
        if not path.is_relative_to(self.root) or not path.is_file() or path.suffix not in (".aeth", ".ath"):
            raise ValueError("Expected an existing .aeth or .ath file inside the project.")
        return path.relative_to(self.root).as_posix()

    def graphics_plan(self, args):
        if not self.graphics:
            raise ValueError("The graphics planner is disabled.")
        argv = [self.graphics, "plan", "--json"]
        for key, flag in (("srcWidth", "--src-width"), ("srcHeight", "--src-height"),
                          ("width", "--width"), ("height", "--height"),
                          ("ops", "--ops"), ("mode", "--mode"), ("budget", "--budget")):
            if key in args:
                argv.extend([flag, str(args[key])])
        status, stdout, stderr = invoke(argv, Path(self.graphics).parent, self.env, 65536, timeout=5)
        if status:
            raise ValueError(stderr.decode("utf-8", errors="replace")[:512].strip() or "Graphics planning failed.")
        result = json.loads(stdout)
        if (not isinstance(result, dict) or result.get("schemaVersion") != 1 or result.get("ok") is not True
                or not isinstance(result.get("dispatches"), list)
                or len(result["dispatches"]) != result.get("steps")):
            raise ValueError("Invalid graphics planner response.")
        return result

    def sdk_file(self, value, suffix, limit):
        path = Path(value)
        if path.anchor or ".." in path.parts or ":" in str(path) or path.suffix != suffix:
            raise ValueError(f"Use a project-relative {suffix} path.")
        try:
            path = (self.root / path).resolve(strict=True)
            valid = path.is_relative_to(self.root) and path.suffix == suffix and path.is_file()
            size = path.stat().st_size if valid else None
        except (OSError, RuntimeError):
            size = None
        if size is None:
            raise ValueError(f"Expected an existing {suffix} file inside the project.")
        if size > limit:
            raise ValueError(f"The {suffix} file exceeds {limit} bytes.")
        return path

    def sdk_query(self, name, args):
        if name in SURFACE_QUERIES:
            if not self.surface:
                raise ValueError("Surface queries are disabled.")
            tool, verb, suffix, limit = SURFACE_QUERIES[name]
            driver = self.surface[tool]
        else:
            if not self.systems:
                raise ValueError("Systems queries are disabled.")
            tool, verb, suffix, limit = SYSTEMS_QUERIES[name]
            driver = self.systems[tool]
        paths = [self.sdk_file(args["file"], suffix, limit)]
        if name == "transport_check":
            paths.append(self.sdk_file(args["routes"], ".atr", 65536))
        elif name == "wayland_compat":
            paths.append(self.sdk_file(args["revision"], suffix, limit))
        elif name == "wayland_check":
            paths.extend(self.sdk_file(dep, suffix, limit) for dep in args.get("dependencies", []))
        argv = [driver, *verb.split(), *map(str, paths)]
        if verb == "analyze":
            argv.extend(["--window-ns", str(args["windowNs"])])
        elif verb == "select":
            argv.append(args["goal"])
            if "basis" in args:
                argv.append("--" + args["basis"])
        status, stdout, stderr = invoke(argv, Path(driver).parent, self.env, 65536, timeout=5)
        if status:
            message = (stderr or stdout).decode("utf-8", errors="replace").strip()
            if verb == "check" or verb.startswith("wayland "):
                # Strip the native path prefix. Input diagnostics have no filename.
                if tool != "input":
                    message = next((message.partition(str(f))[2].lstrip(": ")
                                    for f in paths if str(f) in message), "")
            raise ValueError(message[:512] or f"{name} failed.")
        result = json.loads(stdout)
        if not isinstance(result, dict) or "error" in result:
            raise ValueError(f"Invalid {name} response.")
        return result

    def call(self, name, args):
        if name in self.inspections:
            result = self.inspections[name]
            return metadata_call(result.explain, args) if name == "competition_explain" else result
        if name in SYSTEMS_QUERIES or name in SURFACE_QUERIES:
            return self.sdk_query(name, args)
        if name == "graphics_plan":
            return self.graphics_plan(args)
        cmd = "check" if name == "aether_check" else "symbols"
        entry = args.get("entry", self.entry)
        file = self.source_name(args["file"]) if "file" in args else None
        locs = Locations(self.root)
        if file is not None:
            offset = locs.source(file).offset(args["line"], args["character"])
        if entry is not None:
            entry = self.source_name(entry)
        if (self.root / "Jxz.toml").is_file():
            argv = [executable(self.jxz), cmd]
            if entry is not None:
                argv.append(str(self.root / entry))
        else:
            if entry is None:
                entry = next((p for p in ("src/main.aeth", "main.aeth", "src/main.ath", "main.ath")
                              if (self.root / p).is_file()), None)
                if entry is None:
                    raise ValueError("Choose a project-relative entry or configure --entry.")
                entry = self.source_name(entry)
            argv = [self.compiler, cmd, "--error-format", "json", "--", str(self.root / entry)]
        status, stdout, stderr = invoke(argv, self.root, self.env, 32 * 1024 * 1024)
        result = {"schemaVersion": 1, "compiler": self.version, "positionEncoding": "utf-16",
                  "entry": entry, "ok": status == 0}
        if status:
            try:
                diagnostic = json.loads(stderr)
                if status != 1 or not isinstance(diagnostic, dict) or "message" not in diagnostic:
                    raise ValueError()
            except (UnicodeError, ValueError):
                message = (stderr or stdout).decode("utf-8", errors="replace").strip()[:1024]
                if status == 2 and "jxz: unknown command" in message:
                    raise ValueError("Select a JXZ with check and symbols support using --jxz.") from None
                raise ValueError(f"Analysis command failed ({status}): {message}") from None
            result["diagnostics"] = [{"code": diagnostic.get("code"), "severity": diagnostic.get("severity"),
                                      **display_text("message", diagnostic["message"], 2048), "location": locs.show(diagnostic.get("location"))}]
            return result
        if cmd == "check":
            return {**result, "diagnostics": []}

        index = json.loads(stdout)
        def describe(symbol):
            return {"name": symbol["name"], "kind": symbol["kind"], **display_text("type", symbol["type_name"], 512),
                    "definition": locs.show(symbol["definition"])}
        if name == "aether_symbols":
            term = args["query"].casefold()
            matches = [s for s in index["symbols"] if term in s["name"].casefold()
                       and locs.relative(s["definition"]["file"]) is not None]
            matches.sort(key=lambda s: (s["name"].casefold() != term, s["name"],
                                        *location_key(s["definition"])))
            return {**result, **page(matches, args, describe)}
        sid = symbol_at(index, locs, file, offset)
        symbol = next((s for s in index["symbols"] if s["id"] == sid), None)
        result["symbol"] = describe(symbol) if symbol is not None else None
        if name == "aether_references":
            refs = {location_key(r["location"]): r["location"] for r in index["references"]
                    if r["symbol"] == sid and locs.relative(r["location"]["file"]) is not None}
            result.update(page([refs[k] for k in sorted(refs)], args, locs.show))
        return result
