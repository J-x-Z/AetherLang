"""Files shared by the POSIX and Windows Web development kits."""
import shutil

WEB_INPUTS = ("runtime/web", "examples/web", "src_aether/core", "scripts/web_build.py",
              "scripts/aether-web.py", "scripts/web_dist.py")


def stage_web(source, stage, files, *, windows=False):
    """Copy tracked files only, from the same revision as the rest of the kit."""
    for name in files:
        if not any(name == path or name.startswith(path + "/") for path in WEB_INPUTS):
            continue
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target)
    launcher = "aether-web.cmd" if windows else "aether-web"
    if windows:
        data = (source / "scripts" / launcher).read_bytes()
        (stage / launcher).write_bytes(data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    else:
        shutil.copy2(source / "scripts" / launcher, stage / launcher)
