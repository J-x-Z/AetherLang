#!/usr/bin/env python3
"""Package one Aether source for a static origin or offline, or build the native ABI oracle."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from web_build import RUNTIME, VERSION, compiler, digest, modules, native, write_manifest


UI_IMPORT = re.compile(r'^import \{([\w ,]+)\} from "\./([a-zA-Z0-9_-]+\.mjs)";$', re.M)


def link_ui(source, read):
    """Flat sibling modules with named exports. Keep their locals private."""
    def inline(match):
        names, module = match.groups()
        if module in ("app.mjs", "worker.mjs", "core.mjs", "gpu.mjs"):
            raise SystemExit(f"reserved UI module: {module}")
        child = read(module)
        if re.search(r"^import\s", child, flags=re.M):
            raise SystemExit("offline UI helpers must be independent: "+module)
        child = re.sub(r'^export (?=(?:async )?(?:function|const|class) )', '', child, flags=re.M)
        return "const {"+names+"}=(()=>{\n"+child+"\nreturn {"+names+"};\n})();"
    linked = UI_IMPORT.sub(inline, source)
    if re.search(r"^import\s", linked, flags=re.M):
        raise SystemExit('unsupported offline import: use named imports from "./aether.js" or sibling helpers')
    return linked


def embedded(folder, manifest):
    """Link our own small, flat ESM graph. No eval, runtime URL fetch or CDN."""
    def read(name):
        return (folder/name).read_text(encoding="utf-8")
    def strip_imports(src):
        return re.sub(r'^import .* from "\./(?:core\.mjs|aether\.js)";\n', '', src, flags=re.M)
    core = read("core.mjs")
    gpu = manifest["webgpu"]
    worker = core + "\n" + (strip_imports(read("gpu.mjs")) if gpu else "") + "\n"
    worker += strip_imports(read("worker.mjs")).replace('() => import("./gpu.mjs")',
                        'async () => ({openGpu})' if gpu else 'async () => ({})')
    # Local file origins are opaque. A classic Blob worker avoids a module
    # fetch from blob:null while retaining the same, import-free program.
    worker = '"use strict";\n' + re.sub(r'^export ', '', worker, flags=re.M)
    assets = {name:base64.b64encode((folder/name).read_bytes()).decode("ascii")
              for name in manifest["files"] if name.endswith((".wasm", ".wgsl"))}
    bundle = {"manifest": manifest, "worker": worker, "assets": assets}
    sdk = strip_imports(read("aether.js")).replace("embedded=options.bundle;", "embedded=inlinePackage;")
    app = link_ui(strip_imports(read("app.mjs")), read)
    script = "const inlinePackage="+json.dumps(bundle,separators=(',',':'))+";\n"+core+"\n"+sdk+"\n{\n"+app+"\n}"
    html = read("index.html")
    link = '<link rel="stylesheet" href="./style.css">'
    tag = '<script type="module" src="./app.mjs"></script>'
    if html.count(link)!=1 or html.count(tag)!=1:
        raise SystemExit("single-file UI needs the style.css and app.mjs tags from runtime/web/default")
    return html.replace(link,"<style>"+read("style.css")+"</style>").replace(tag,
        '<script type="module">'+re.sub(r'</script',r'<\\/script',script,flags=re.I)+'</script>')


def bundle(args, stage):
    entry = modules(args.source, stage, args.compiler, not args.scalar_only, args.include)
    gpu = args.profile=="quantum" and not args.scalar_only
    for name in ("core.mjs","worker.mjs","aether.js","aether.d.ts"):
        shutil.copyfile(RUNTIME/name,stage/name)
    if gpu:
        for name in ("gpu.mjs","statevector.wgsl"):
            shutil.copyfile(RUNTIME/name,stage/name)
    if args.playground:
        with tempfile.TemporaryDirectory() as tmp:
            modules(args.playground,Path(tmp),args.compiler,False,args.include)
            shutil.copyfile(Path(tmp)/"scalar.wasm",stage/"playground.wasm")
    for name in ("index.html","app.mjs","style.css"):
        shutil.copyfile(args.ui/name,stage/name)
    for _,name in UI_IMPORT.findall((stage/"app.mjs").read_text(encoding="utf-8")):
        if (stage/name).exists():
            raise SystemExit(f"duplicate or reserved module name: {name}")
        shutil.copyfile(args.ui/name,stage/name)
    return write_manifest(stage,dict(source_sha256=digest(args.source),entry=entry,profile=args.profile,
        webgpu=gpu,simd=not args.scalar_only,playground=bool(args.playground),
        minimum=["wasm32-mvp","dedicated-module-worker","es2022","bigint","little-endian"],
        limits={"initialBytes":2097152,"maxBytes":536870912,"inputBytes":1048576,"taskBytes":65536}))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version",action="version",version="aether-web "+VERSION)
    parser.add_argument("source",type=Path,help="a .aeth file with main() or an exported aether_run")
    parser.add_argument("--compiler",help="0.3.3-dev self-hosted compiler, defaults to WEB_COMPILER, adjacent SDK, then PATH")
    parser.add_argument("-I","--include",type=Path,action="append",default=[])
    parser.add_argument("--target",choices=["web","native"],default="web")
    parser.add_argument("--profile",choices=["plain","quantum"],default="plain",help="quantum activates the AWP1 adapter")
    parser.add_argument("--scalar-only",action="store_true",help="omit optional GPU and SIMD artifacts")
    parser.add_argument("--ui",type=Path,default=RUNTIME/"default",help="directory with index.html, style.css, app.mjs")
    parser.add_argument("--playground",type=Path,help="additional compiler source, loaded on demand in a separate Worker")
    parser.add_argument("--out-dir",type=Path,help="new directory, preserved on subsequent failures")
    parser.add_argument("--single-file",action="store_true",help="write an offline self-contained HTML via -o")
    parser.add_argument("-o","--output",type=Path,help="new .html or native output file")
    args=parser.parse_args()
    args.compiler=compiler(args.compiler)
    if args.target=="native":
        if not args.output or args.single_file or args.out_dir:parser.error("use --target native -o PROGRAM")
    elif bool(args.output)!=args.single_file or not(args.out_dir or args.single_file):
        parser.error("use --out-dir DIRECTORY and/or --single-file -o PAGE.html")
    if args.out_dir and args.output and (args.out_dir.resolve() in args.output.resolve().parents
                                        or args.output.resolve() in args.out_dir.resolve().parents):
        parser.error("use separate paths for the directory and the offline file")
    for dest in (args.output,args.out_dir):
        if dest:
            if dest.exists() or dest.is_symlink():parser.error(f"output already exists: {dest}")
            dest.parent.mkdir(parents=True,exist_ok=True)
    if args.out_dir and args.output and args.output.resolve()==args.out_dir.resolve():
        parser.error("directory and offline HTML must have different names")
    base=(args.out_dir or args.output).parent
    with tempfile.TemporaryDirectory(dir=base,prefix=".aether-web-") as tmp:
        stage=Path(tmp)/("dist.exe" if os.name=="nt" and args.target=="native" else "dist")
        if args.target=="native":
            native(args.source,stage,args.compiler,args.include)
            stage.rename(args.output)
            return
        stage.mkdir()
        meta=bundle(args,stage)
        if args.single_file:
            html=embedded(stage,meta)
            with tempfile.TemporaryDirectory(dir=args.output.parent,prefix=".aether-page-") as td:
                file=Path(td)/"page.html"
                file.write_bytes(html.encode())
                if os.name=="nt":
                    file.rename(args.output)  # Refuses existing paths on Windows.
                else:
                    os.link(file,args.output)
        if args.out_dir:
            stage.rename(args.out_dir)
        print(json.dumps({"source":str(args.source),"module":meta["files"]["scalar.wasm"],"entry":meta["entry"],
                          "offline_bytes":args.output.stat().st_size if args.output else None}))
if __name__=="__main__":
    main()
