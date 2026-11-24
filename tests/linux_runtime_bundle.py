#!/usr/bin/env python3
"""Exercise LLVM-style indirect ELF lookup, relocation, and host fallback on Linux."""
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from linux_abi import check_runtime, inspect
from linux_runtime import bundle_linux_llvm


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class RuntimeBundleTest(unittest.TestCase):
    def test_transitive_closure_and_host_fallback(self):
        machine = {'aarch64': 'AArch64', 'x86_64': 'Advanced Micro Devices X86-64'}[platform.machine()]
        cc = os.environ.get('CC', 'cc')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            donor = root/'build libraries'
            stage = root/'package'
            donor.mkdir()
            stage.mkdir()
            # libz is part of the builder's normal loader cache. Deliberately use
            # its installed SONAME to test a dependency silently resolved by the host.
            chain = [
                ('libaether-test.so.1', 'extern const char *zlibVersion(void);\n'
                 'int fixture_leaf(void) { return zlibVersion()[0] != 0; }', ['-l:libz.so.1']),
                ('libLLVM-fixture.so.1', 'extern int fixture_leaf(void);\n'
                 'int fixture(void) { return fixture_leaf() + 41; }',
                 [str(donor/'libaether-test.so.1'), '-Wl,-rpath,' + str(donor)]),
            ]
            for name, source, links in chain:
                source_file = root/(name + '.c')
                source_file.write_text(source)
                subprocess.run([cc, '-fPIC', '-shared', '-Wl,-soname,' + name, '-o', donor/name,
                                source_file, *links], check=True)
            seed = stage/'aethc'
            entry = root/'main.c'
            entry.write_text('extern int fixture(void); int main(void) { return fixture() != 42; }')
            subprocess.run([cc, '-Wl,-rpath,$ORIGIN/lib', '-Wl,-rpath-link,' + str(donor),
                            '-o', seed, entry, donor/'libLLVM-fixture.so.1'], check=True)
            seed_before = digest(seed)
            with patch.dict(os.environ, {'LD_LIBRARY_PATH': str(donor)}):
                _, sources = bundle_linux_llvm(seed)
            self.assertEqual(digest(seed), seed_before)
            self.assertEqual(set(sources), {'lib/libLLVM-fixture.so.1', 'lib/libaether-test.so.1', 'lib/libz.so.1'})
            for record in sources.values():
                self.assertEqual(digest(Path(record['path'])), record['sha256'])
            donor.rename(root/'unavailable-build-libraries')
            package = stage.rename(root/'relocated install')
            clean = {k: v for k, v in os.environ.items() if not k.startswith('LD_')}

            def inspect_package():
                paths = [package/'aethc', *sorted((package/'lib').iterdir())]
                return {str(path.relative_to(package)): inspect(path, package, machine) for path in paths}

            subprocess.run([package/'aethc'], env=clean, check=True)
            complete = inspect_package()
            self.assertEqual(check_runtime(complete), 'libLLVM-fixture.so.1')
            self.assertEqual(complete['lib/libLLVM-fixture.so.1']['runpath'], ['$ORIGIN'])
            self.assertEqual(complete['lib/libaether-test.so.1']['runpath'], ['$ORIGIN'])
            (package/'lib/libz.so.1').unlink()
            subprocess.run([package/'aethc'], env=clean, check=True)
            incomplete = inspect_package()
            self.assertFalse(incomplete['aethc']['resolved']['libz.so.1'].startswith('$PACKAGE/'))
            with self.assertRaises(ValueError):
                check_runtime(incomplete)


if __name__ == '__main__':
    unittest.main()
