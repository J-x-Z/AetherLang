"""Project-scoped queries over aethc's checked source index."""
from bisect import bisect_right
from itertools import chain
from pathlib import Path
from threading import Thread
import json
import os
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


class Project:
    def __init__(self, root, compiler="aethc", entry=None, jxz="jxz", graphics=None, systems_sdk=None,
                 surface_sdk=None):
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
