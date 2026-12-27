"""Nonpersistent OS capabilities. Never request user items or store credentials."""
import argparse
import ctypes as C
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from cpu import HERE, checksum, identity
from provider import Rig


def windows():
    # Use a fixed public test message only. Never accept externally supplied
    # ciphertext, and never persist the returned protected blob.
    class Blob(C.Structure):
        _fields_=[("n",C.c_uint32), ("p",C.c_void_p)]
    api=C.WinDLL("crypt32.dll",winmode=0x800)
    release=C.WinDLL("kernel32.dll",winmode=0x800).LocalFree
    release.argtypes=[C.c_void_p]
    release.restype=C.c_void_p
    data=C.create_string_buffer(b"AetherLang disposable public DPAPI check")
    plain=Blob(C.sizeof(data),C.addressof(data))
    blob=Blob()
    recovered=Blob()
    try:
        for op,src,dst in [(api.CryptProtectData,plain,blob),
                           (api.CryptUnprotectData,blob,recovered)]:
            op.argtypes=[C.POINTER(Blob),C.c_void_p,C.c_void_p,C.c_void_p,C.c_void_p,
                         C.c_uint32,C.POINTER(Blob)]
            op.restype=C.c_int
            # CRYPTPROTECT_UI_FORBIDDEN, current account, no optional entropy.
            if not op(C.byref(src),None,None,None,None,1,C.byref(dst)):
                raise RuntimeError("noninteractive DPAPI unavailable")
            if not dst.p or not dst.n:
                raise ValueError("DPAPI output missing")
        if recovered.n!=plain.n or C.string_at(recovered.p,recovered.n)!=data.raw:
            raise ValueError("DPAPI round trip failed")
    finally:
        for item in (recovered,blob):
            if item.p:
                C.memset(item.p,0,item.n)
                release(item.p)
    return dict(dpapi_user_roundtrip=True,ui=False,persistent=False)


def linux():
    # No search for items, service activation, collection unlock or bus startup.
    try:
        lib=C.CDLL("libsecret-1.so.0")
        available=hasattr(lib,"secret_service_get_sync")
    except OSError:
        available=False
    bus=None
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS") and shutil.which("gdbus"):
        p=subprocess.run(["gdbus","call","--session","--dest","org.freedesktop.DBus",
                          "--object-path","/org/freedesktop/DBus","--method",
                          "org.freedesktop.DBus.NameHasOwner","org.freedesktop.secrets"],
                         capture_output=True,timeout=5,env=dict(os.environ,LC_ALL="C"))
        if not p.returncode:
            bus={b"(true,)":True,b"(false,)":False}.get(p.stdout.strip())
    return dict(libsecret=available,secret_service_running=bus,
                scope="library and session bus availability",persistent=False)


def mac(a,w):
    provider=w/"provider"
    peer=w/"peer"
    compiler=a.compiler.resolve(strict=True)
    root=(a.sysroot or compiler.parent).resolve(strict=True)
    lib=a.libcrypto.resolve(strict=True)
    env=dict(os.environ)
    for k in ("AETHC","AETHER_PATH","AETHER_SYSROOT","AETHER_BACKEND"):
        env.pop(k,None)
    subprocess.run([compiler,"build",root/"examples/security/provider.aeth",
                    "--backend",a.backend,"-O2","--sysroot",root,
                    "--link-object",lib,"-o",provider],check=True,env=env)
    subprocess.run(["xcrun","swiftc","-module-cache-path",a.work_dir/"swift-cache",
                    HERE/"oskeys.swift","-o",peer],check=True)
    r=Rig(w,a.openssl.resolve(strict=True),provider)
    (w/"message").write_bytes(b"Ed25519\0public message\n")
    (w/"wrong").write_bytes(b"Ed25519\0public message\r\n")
    r.op("sign","message","aether.sig",data=r.generate("ED25519","aether.pub"))
    r.call(peer)
    r.op("verify","apple.pub","message","apple.sig")
    r.op("verify","apple.pub","wrong","apple.sig",code=64)
    return dict(compiler=identity(compiler),backend=a.backend,crypto=checksum(lib),
                openssl=r.op("version").decode().strip(),security_transient_p256=True,
                cryptokit_ed25519_both_ways=True,wrong_message_rejected=True,
                persistent=False,keychain_access=False,secure_enclave="unverified")


def main():
    if not __debug__:
        raise SystemExit("run without -O")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backend",choices=("llvm","c"),default="llvm")
    for name in ("compiler","openssl","libcrypto","sysroot"):
        p.add_argument("--"+name,type=Path,required=platform.system()=="Darwin" and name!="sysroot")
    a=p.parse_args()
    a.work_dir=a.work_dir.resolve()
    a.work_dir.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(dir=a.work_dir,prefix="oskeys-"))
    with tempfile.TemporaryDirectory(dir=out) as td:
        caps={"Darwin":lambda:mac(a,Path(td)),"Linux":linux,"Windows":windows}[platform.system()]()
    (out/"result.json").write_text(json.dumps(dict(host=platform.platform(),**caps),indent=2)+"\n")
    print(out)


if __name__=="__main__":
    main()
