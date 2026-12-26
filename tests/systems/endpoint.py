"""Exercise one checked guest-to-GPU command and one shared-window request from installed archives."""
import json
from pathlib import Path
from support import Check, options


def main():
    p=options(__doc__)
    p.add_argument("--graphics-sdk",type=Path)
    p.add_argument("--hardware",choices=("none","metal","vulkan","both"),default="none")
    p.add_argument("--vulkan-include",type=Path)
    args=p.parse_args()
    if not args.sdk or (args.hardware!="none" and not args.graphics_sdk):
        p.error("pass --sdk, plus --graphics-sdk for hardware replay")
    t=Check(args)
    libs=lambda names:[t.sdk/"lib"/("libaether_"+name+".a") for name in names.split()]
    results={}
    for key in ("plan","metal","vulkan"):
        if key!="plan" and args.hardware not in (key,"both"):
            continue
        flags=[]
        inputs=[]
        link=libs("endpoint devices device region")
        if key=="plan":
            link+=libs("commands pool")
        else:
            gfx=args.graphics_sdk.resolve(strict=True)
            flags+=["-DAV_"+key.upper(),"-I",gfx/"include"]
            if key=="vulkan" and args.vulkan_include:
                flags+=["-I",args.vulkan_include.resolve(strict=True)]
            inputs=[gfx/"kernels"/("gfx_image."+("metal" if key=="metal" else "spv"))]
            link+=["-L",gfx/"lib","-laether_graphics","-Wl,-rpath,"+str(gfx/"lib")]
        exe=t.out/("doorbell-"+key)
        t.run(*t.cc,*flags,t.sdk/"examples/doorbell.c",*link,"-o",exe)
        r=json.loads(t.run(exe,*inputs))
        assert r["backend"]==key and r["command_bytes"]==120 and r["fence"]==12345
        assert r["pixels"]==(0 if key=="plan" else 191*109)
        results[key]=r
    t.save("endpoint",results)


if __name__=="__main__":
    main()
