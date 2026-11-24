"""Bundle the GNU/Linux seed's non-system ELF dependencies for relocation."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess


# The GNU system ABI stays on the host. In particular the ELF interpreter and
# glibc must agree, and the GCC runtimes are shared with native C++ software.
SYSTEM_LIBRARIES = frozenset({
    'ld-linux-x86-64.so.2', 'ld-linux-aarch64.so.1',
    'libc.so.6', 'libm.so.6', 'libmvec.so.1', 'libpthread.so.0', 'libdl.so.2',
    'librt.so.1', 'libresolv.so.2', 'libutil.so.1',
    'libgcc_s.so.1', 'libstdc++.so.6',
})


def is_system_library(name):
    return name in SYSTEM_LIBRARIES


def loader_paths(binary, env):
    """Resolve the trusted build output with the native loader, including indirect deps."""
    listing = subprocess.check_output(['ldd', binary], env=env, text=True)
    if '=> not found' in listing:
        raise ValueError(f'unresolved dependencies for {binary}:\n{listing}')
    resolved = {}
    for line in listing.splitlines():
        match = re.fullmatch(r'\s*(\S+) => (/.+?) \(0x[0-9a-f]+\)\s*', line)
        if match:
            name, path = match[1], Path(match[2]).resolve(strict=True)
            # Some glibc loaders trace their interpreter as an absolute alias
            # on both sides (e.g. /lib/ld-linux-aarch64.so.1 => /usr/lib/...).
            if os.path.isabs(name) and Path(name).name in ('ld-linux-x86-64.so.2', 'ld-linux-aarch64.so.1'):
                if Path(name).resolve(strict=True) != path:
                    raise ValueError(f'unexpected ELF interpreter resolution: {line}')
                name = Path(name).name
            resolved[name] = path
    return resolved, listing


def needed(binary, env):
    return subprocess.check_output(['patchelf', '--print-needed', binary], env=env,
                                   text=True).splitlines()


def set_search_path(binary, path, env):
    current = subprocess.check_output(['patchelf', '--print-rpath', binary], env=env,
                                      text=True).rstrip('\n')
    if current != path:
        flags = ['--set-rpath', path] if path else ['--remove-rpath']
        subprocess.run(['patchelf', *flags, binary], env=env, check=True)


def bundle_linux_llvm(seed):
    seed = Path(seed).resolve(strict=True)
    clean = {k: v for k, v in os.environ.items() if not k.startswith('LD_')}
    clean['LC_ALL'] = 'C'
    # A custom SDK may have been selected via LD_LIBRARY_PATH at build time.
    discovery = clean.copy()
    if 'LD_LIBRARY_PATH' in os.environ:
        discovery['LD_LIBRARY_PATH'] = os.environ['LD_LIBRARY_PATH']
    resolved, _ = loader_paths(seed, discovery)
    pending = needed(seed, clean)
    if len([name for name in pending if re.fullmatch(r'libLLVM[^/]*\.so(?:\..+)?', name)]) != 1:
        raise ValueError(f'expected one direct libLLVM dependency for {seed}')

    libdir = seed.parent / 'lib'
    libdir.mkdir()
    sources = {}
    while pending:
        name = pending.pop()
        if is_system_library(name) or name in sources:
            continue
        if name not in resolved or Path(name).name != name:
            raise ValueError(f'unresolved or nonportable ELF dependency: {name!r}')
        donor = resolved[name]
        soname = subprocess.check_output(['patchelf', '--print-soname', donor],
                                         env=clean, text=True).strip()
        if soname != name:
            raise ValueError(f'{donor}: expected ELF SONAME {name!r}, found {soname!r}')
        destination = libdir / name
        shutil.copyfile(donor, destination)
        destination.chmod(0o644)
        # Hash the actual copy before patching to bind build provenance to
        # the bytes transformed, even when the SDK is updated concurrently.
        with destination.open('rb') as stream:
            source_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        sources[name] = {'path': str(donor), 'sha256': source_hash}
        private_dependencies = [dep for dep in needed(destination, clean) if not is_system_library(dep)]
        pending.extend(private_dependencies)
        # DT_RUNPATH is local to each ELF object's own direct dependencies.
        set_search_path(destination, '$ORIGIN' if private_dependencies else '', clean)

    set_search_path(seed, '$ORIGIN/lib', clean)
    loaded, listing = loader_paths(seed, clean)
    private = {name: path for name, path in loaded.items() if not is_system_library(name)}
    if private != {name: libdir / name for name in sources}:
        raise ValueError(f'non-system dependencies must resolve within the package:\n{listing}')
    subprocess.run([seed, '--version'], env=clean, check=True)
    provenance = {'lib/' + name: record for name, record in sorted(sources.items())}
    return listing.replace(str(seed.parent), '$PACKAGE').splitlines(), provenance
