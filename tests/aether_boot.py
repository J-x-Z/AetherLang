#!/usr/bin/env python3
"""Boot an isolated Aether checkout with a temporary AGT1 call before arch init."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
REF = "0a659fea92c14040f170aa736d27ca131d7c2742"
ENTRY = "e6672e4a233ca904ff54bfd7d442c78e7879ec19"
RESULT = b"ABUS v=1 bytes=64 read=4 denied=3 completed=385 stale=4 epoch=10"
BEFORE = '    screen_print!(system_table, "[BOOT] Log initialized");'
GLUE = r'''
#[repr(C)]
struct AgentBoot {
    magic:u32, version:u32, bytes:u32, flags:u32,
    page_size:u32, page_count:u32, frames:*mut u8,
}

extern "efiapi" { fn aether_agent_boot_v1(info: *const AgentBoot) -> i32; }

#[no_mangle]
pub extern "efiapi" fn guest_putc(c: u8) { early_serial_print(&[c]); }

fn check_agent(st: &SystemTable<Boot>) {
    use uefi::table::boot::{AllocateType, MemoryType};
    let bs=st.boot_services();
    let addr=bs.allocate_pages(AllocateType::AnyPages,MemoryType::LOADER_DATA,4).unwrap();
    let mut info=AgentBoot { magic:0x31544741, version:99, bytes:core::mem::size_of::<AgentBoot>() as u32,
      flags:0, page_size:4096, page_count:4, frames:addr as *mut u8 };
    let refused=unsafe { aether_agent_boot_v1(&info) };
    info.version=1;
    let result=unsafe { aether_agent_boot_v1(&info) };
    unsafe { bs.free_pages(addr,4).unwrap(); }
    if refused==47 && result==0 { early_serial_print(b"[AGT1] pages returned\r\n"); }
    else { early_serial_print(b"[AGT1] failed\r\n"); }
}
'''


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", required=True, type=Path)
    p.add_argument("--aether", required=True, type=Path, help=f"trusted source at {REF}")
    p.add_argument("--firmware", required=True, type=Path, help="edk2-x86_64-code.fd")
    p.add_argument("--vars", type=Path, help="EDK2 variable store template, copied before use")
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--cargo", default="cargo", help="nightly cargo with x86_64-unknown-uefi")
    p.add_argument("--offline", action="store_true")
    args = p.parse_args()
    upstream = args.aether.resolve(strict=True)
    entry = upstream/"src/main.rs"
    original = entry.read_bytes()
    if hashlib.sha1(f"blob {len(original)}\0".encode()+original).hexdigest() != ENTRY:
        p.error(f"Aether entry does not match {REF}, review the temporary hook first")
    out = args.work_dir.resolve()
    if out == upstream or upstream in out.parents:
        p.error("the work directory must be outside Aether")
    out.mkdir(exist_ok=True, parents=True)
    folder = Path(tempfile.mkdtemp(prefix="efi-", dir=out))
    build = folder/"source"
    firmware = args.firmware.resolve(strict=True)
    report = dict(passed=False, ref=REF, entry=ENTRY, firmware_sha256=sha(firmware), commands=[])
    print(folder, flush=True)
    shutil.copytree(upstream, build, ignore=shutil.ignore_patterns(".git","esp","target"))
    patched = original.decode()
    assert patched.count(BEFORE)==1
    (build/"src/main.rs").write_text(patched.replace(BEFORE, BEFORE+"\n    check_agent(&system_table);")+GLUE)
    obj = folder/"agent.obj"
    target = "x86_64-unknown-uefi"
    env = {**os.environ, "TMPDIR":str(folder), "CARGO_TARGET_DIR":str(out/"target"),
           "RUSTUP_TOOLCHAIN":os.environ.get("AETHER_EFI_TOOLCHAIN","nightly")}
    def run(command):
        command = list(map(str,command))
        report["commands"].append(command)
        with (folder/"build.log").open("a") as log:
            subprocess.run(command, cwd=build, check=True, stdout=log, stderr=log, env=env, timeout=240)
    try:
        run([args.seed.resolve(), ROOT/"examples/kernel/agent.aeth","--sysroot",ROOT,
             "--backend","llvm","--target","x86_64-pc-windows-msvc","-O2","--emit-obj","-o",obj])
        assert obj.read_bytes()[:2] == b"\x64\x86"
        run([args.cargo,"rustc","--locked", *(["--offline"] if args.offline else []),
             "--bin","aether","--release","--target",target,"--","-C","link-arg="+str(obj)])
        efi=folder/"esp/EFI/BOOT/BOOTX64.EFI"
        efi.parent.mkdir(parents=True)
        shutil.copyfile(out/"target"/target/"release/aether.efi",efi)
        report.update(boot_sha256=sha(efi),object_sha256=sha(obj))
        serial=folder/"serial.log"
        # Recent split EDK2 code images are not complete PC BIOS ROMs.
        variables=args.vars or firmware.with_name("edk2-i386-vars.fd")
        shutil.copyfile(variables,folder/"vars.fd")
        report["vars_template_sha256"]=sha(variables)
        cmd=["qemu-system-x86_64","-machine","q35,accel=tcg","-m","256M","-smp","1",
             "-drive",f"if=pflash,format=raw,unit=0,readonly=on,file={firmware}",
             "-drive","if=pflash,format=raw,unit=1,file=vars.fd",
             "-no-reboot","-nodefaults","-display","none","-device","VGA","-nic","none",
             "-drive",f"format=raw,file=fat:rw:{folder/'esp'}","-serial",f"file:{serial}"]
        report["commands"].append(cmd)
        proc=subprocess.Popen(cmd, cwd=folder, env=env)
        try:
            until=time.monotonic()+40
            while proc.poll() is None and time.monotonic()<until:
                if serial.exists():
                    data=serial.read_bytes()
                    if b"[BOOT] Initializing Arch" in data or b"[AGT1] failed" in data:
                        break
                time.sleep(.1)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if proc.returncode not in (0,-15):
            raise RuntimeError(f"QEMU stopped with {proc.returncode}")
        data=serial.read_bytes().replace(b"\r",b"")
        messages=[b"[BOOT] Log initialized",RESULT+b"\n",b"[AGT1] pages returned",b"[BOOT] Initializing Arch"]
        cursor=0
        for token in messages:
            found=data.find(token,cursor)
            assert found>=0,(token,data[-700:])
            cursor=found+len(token)
        report.update(passed=True,serial_sha256=sha(serial))
        print("Aether UEFI -> AGT1 reject + success -> ABUS -> pages returned -> arch init")
    finally:
        report["upstream_preserved"] = entry.read_bytes()==original
        (folder/"result.json").write_text(json.dumps(report,indent=2)+"\n")
        assert report["upstream_preserved"]


if __name__ == "__main__":
    main()
