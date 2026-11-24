#!/usr/bin/env python3
"""Regressions for installed notices and their binding to Linux release libraries."""
from subprocess import CompletedProcess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import package_notices as notices


class LinuxNotices(unittest.TestCase):
    def test_seal_keeps_exact_owners_copyright_and_common_license(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'lib').mkdir()
            share = root/'usr/share'
            (share/'doc/libsample1').mkdir(parents=True)
            (share/'common-licenses').mkdir()
            (share/'doc/libsample1/copyright').write_text('See /usr/share/common-licenses/Apache-2.0.')
            (share/'common-licenses/Apache-2.0').write_text('shared license')
            records = {}
            for lib in ('libsample.so.1', 'libdata.so.1'):
                path = root/'lib'/lib
                path.write_bytes(lib.encode())
                records['lib/'+lib] = dict(binary_package='libsample1', binary_version='2:1.0-2+b1',
                    architecture='arm64', source_package='sample', source_version='2:1.0-2',
                    source_sha256='c'*64, deb_url='https://example.org/pool/s/sample/test.deb')
            with self.assertRaisesRegex(ValueError, 'missing or extra'):
                notices.stage_runtime_notices(root, {}, share)
            index = notices.stage_runtime_notices(root, records, share)
            self.assertEqual(len(index['packages']), 1)
            self.assertEqual(index['packages']['libsample1']['source_pool_candidate'],
                             'https://example.org/pool/s/sample/sample_1.0-2.dsc')
            self.assertEqual(set(index['notice_files_sha256']), {'libsample1/copyright','common-licenses/Apache-2.0'})
            files = [dict(name=p.relative_to(root).as_posix(), sha256=notices.digest(p))
                     for p in (root/'lib').rglob('*') if p.is_file()]
            self.assertEqual(notices.runtime_notice_index(root, dict(artifacts=files))['file'], notices.RUNTIME_NOTICES)
            missing = [f for f in files if not f['name'].endswith('/Apache-2.0')]
            with self.assertRaisesRegex(ValueError, 'unmanifested runtime notice'):
                notices.runtime_notice_index(root, dict(artifacts=missing))
            with self.assertRaisesRegex(ValueError, 'requires manifested'):
                notices.runtime_notice_index(root, dict(artifacts=[dict(name='lib/libdata.so.1',sha256='a'*64)]))

    def test_merged_usr_dpkg_owner(self):
        with patch('package_notices.subprocess.run') as run:
            run.side_effect = [CompletedProcess([], 1, ''),
                               CompletedProcess([], 0, 'libsample1:arm64: /lib/libsample.so.1\n')]
            self.assertEqual(notices.debian_owner(Path('/usr/lib/libsample.so.1')), 'libsample1:arm64')
            self.assertEqual(run.call_args.args[0][-1], '/lib/libsample.so.1')


if __name__ == '__main__':
    unittest.main()
