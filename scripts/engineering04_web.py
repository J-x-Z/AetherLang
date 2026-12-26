"""Collect only the three tested, self-contained pages from a web profile."""
import argparse
import json
from pathlib import Path
import re
import tempfile

from web_build import VERSION, digest
from web_dist import inventory

TEMPLATE = Path(__file__).with_name("engineering04_index.html")


def label(report):
    # Always identify the measured tree, even when collecting on another branch.
    head = report.get("head")
    if head is not None and not re.fullmatch(r"[0-9a-f]{40}", head):
        raise ValueError("invalid source commit")
    name = head[:7] if head else "archive"
    return VERSION + " · " + name + ("+dirty" if report.get("dirty") else "")


def index(report):
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("{build}") != 1:
        raise ValueError("expected one build label in offline index")
    return template.replace("{build}", label(report)).encode()


def collect(run, out, report):
    def read(name):
        return json.loads((run / name).read_bytes())

    steps = report["steps"]
    # Tool preparation may add steps before the browser tests.
    tests = ["bb84", "hybrid_web", "playground04"]
    if (report["profile"] != "web" or [s["name"] for s in steps[-len(tests):]] != tests
            or any(s.get("exit") != 0 for s in steps)):
        raise ValueError("expected all three successful web tests")
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"choose an unused output directory: {out}")
    bb84 = read("bb84/bb84.json")
    model = read("hybrid_web/hybrid.json")
    editor = read("playground04/playground04.json")
    compiler = report["tools"]["compiler"]["sha256"]
    # The original comparison reports predate compiler_sha256. In both formats
    # the test process prints the measured page digest into the session log.
    with (run / "hybrid_web.log").open("rb") as output:
        if output.read(65) != (model["html_sha256"] + " ").encode():
            raise ValueError("comparison report differs from the web run")
    if (bb84["compiler_sha256"] != compiler or editor["sha256"] != compiler
            or model.get("compiler_sha256", compiler) != compiler
            or any(s["status"] != "passed" for s in (bb84, editor))
            or ("head" in report and any(s.get("commit") != report["head"] for s in (bb84, editor)))):
        raise ValueError("web reports are from different builds")
    pages = {"bb84/bb84.html": bb84["web"]["html_sha256"],
             "hybrid_web/compare.html": model["html_sha256"],
             "playground04/playground04.html": editor["page"]["sha256"]}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".web-", dir=out.parent) as tmp:
        stage = Path(tmp)
        for source, expected in pages.items():
            page = stage / Path(source).name
            page.write_bytes((run / source).read_bytes())
            if digest(page) != expected:
                raise ValueError(f"page differs from tested bytes: {source}")
            inline = page.read_text(encoding="utf-8").partition("const inlinePackage=")[2]
            package, _ = json.JSONDecoder().raw_decode(inline)
            if package["manifest"]["version"] != VERSION:
                raise ValueError(f"incompatible web version: {source}")
        (stage / "index.html").write_bytes(index(report))
        files = inventory(stage)
        if "offline" in report and files != report["offline"]:
            raise ValueError("offline bundle differs from the original run")
        lines = (f"{h}  {name}\n" for name, h in files.items())
        (stage / "SHA256SUMS").write_bytes("".join(lines).encode())
        stage.rename(out)
        return files


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    metadata = json.loads((args.run / "run.json").read_bytes())
    if metadata.get("status") != "passed":
        cli.error("web run did not pass")
    collect(args.run, args.out, metadata)
    print(args.out / "index.html")
