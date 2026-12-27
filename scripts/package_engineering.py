"""Curated source inputs of the 0.4 developer kit shared by both packagers."""
import shutil
from pathlib import Path

# Enumerated by Git, never by copying a writable project or the test work
# directory. No user model, generated certificate, database or key belongs here.
INPUTS=("tools/verify","runtime/tasks","examples/verified","examples/learning",
        "examples/inference","examples/security","examples/education",
        "examples/language04","runtime/graphics/gfx_pool.h","runtime/graphics/gfx_transfer.h",
        "examples/error_handling.aeth","docs/GUIDE.md","docs/LANGUAGE.md","docs/EDITOR04.md",
        "docs/AETHER_SCRIPT_SPEC.md","docs/LANGUAGE04.md","docs/PLAYGROUND04.md",
        "scripts/build_inference.sh","scripts/hybrid_fixture.py","docs/VERIFY.md",
        "docs/BB84.md","docs/PROTECTED_RELEASES.md","docs/TENSOR04.md",
        "docs/LEARNING04.md","docs/TASKS04.md","docs/ASYNC04.md","docs/TASK_COMPUTE04.md")


# Offline POSIX kit exercises. The compiler and runtime don't import them.
POSIX_CHECKS=tuple("tests/engineering04/"+n+".py" for n in (
    "measure","incremental","service","training","joint","shots",
    "provider","locker","hybrid_web","smoke","verification_cost","ordinary_language","numerical_language",
    "contract_language","deployment_types","type_language"))+(
    "tests/consolidation041/library_contracts.py","tests/consolidation041/ordered.aeth",
    "tests/consolidation041/secret_scope.py","tests/consolidation041/secret_scope.aeth",
    "tests/consolidation041/secret_watch.c",
    "tests/consolidation041/stream.aeth","tests/consolidation041/stream.py",
    "tests/consolidation041/provider.aeth","tests/consolidation041/provider.py","tests/fileveil/openssl_kat.aeth",
    "tests/consolidation041/pqkat.aeth","tests/consolidation041/pqkat.py","tests/consolidation041/pqkat.json",
    "tests/engineering04/hybrid_web.mjs","tests/regressions/language04/typed.aeth",
    "tests/regressions/language04/evaluation.aeth","tests/regressions/script04/precedence.ath",
    "tests/regressions/learning04/joint.aeth","tests/regressions/learning04/shots.aeth",
    "tests/regressions/security04/pair_snapshot.aeth","tests/regressions/tasks04/queue.aeth",
    "tests/regressions/verify04/views.aeth","tests/regressions/verify04/finite.aeth")


def stage_engineering(root,stage,names,*,windows=False):
    names=set(names)
    if "tools/verify/aether-verify" not in names:
        if windows:  # Frozen pre-0.4 revision
            return
        raise ValueError("missing verification companion")
    if not {"tools/verify/kernel.py","tools/verify/machine.py"}<=names:
        raise ValueError("incomplete verification companion")
    extra=() if windows else POSIX_CHECKS
    missing=set(extra)-names
    if missing:
        raise ValueError("missing kit exercise inputs: "+", ".join(sorted(missing)))
    for name in sorted(names):
        if name not in extra and not any(name==entry or name.startswith(entry+"/") for entry in INPUTS):
            continue
        if Path(name).suffix not in {".aeth",".ath",".c",".h",".py",".sh",".toml",".html",".css",
                                      ".mjs",".md",".json"} and name!="tools/verify/aether-verify":
            continue
        path=root/name
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid kit input "+name)
        dest=stage/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(path,dest)
    if not windows:
        shutil.copy2(root/"scripts/aether-verify",stage/"aether-verify")
