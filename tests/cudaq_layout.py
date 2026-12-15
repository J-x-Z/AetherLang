#!/usr/bin/env python3
"""Test optional adapter SDK discovery without importing a vendor package."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_cudaq import sdk_layout


def metadata(prefix, package, version):
    path = prefix / f"{package}-{version}.dist-info" / "METADATA"
    path.parent.mkdir()
    path.write_text(f"Name: {package}\nVersion: {version}\n")
    return path


class Layout(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sdk = Path(temp.name)
        (self.sdk / "lib").mkdir()

    def test_monolithic(self):
        self.assertEqual(sdk_layout(self.sdk), ([self.sdk], None, None))
        metadata(self.sdk, "cuda_quantum_cu13", "0.16.0")
        self.assertEqual(sdk_layout(self.sdk), ([self.sdk], "0.16.0", None))

    def test_split(self):
        metadata(self.sdk, "cuda_quantum_cu13", "0.17.0")
        with self.assertRaisesRegex(ValueError, "missing cudaq-core"):
            sdk_layout(self.sdk)
        core = self.sdk / "cudaq_core/cudaq/core"
        (core / "lib").mkdir(parents=True)
        meta = metadata(self.sdk, "cudaq_core", "0.16.0")
        with self.assertRaisesRegex(ValueError, "do not match"):
            sdk_layout(self.sdk)
        meta.write_text("Version: 0.17.0\n")
        self.assertEqual(sdk_layout(self.sdk), ([self.sdk, core], "0.17.0", "0.17.0"))

    def test_flat_and_ambiguous(self):
        metadata(self.sdk, "cuda_quantum_cu13", "0.17.0")
        flat = self.sdk / "cudaq/core"
        (flat / "lib").mkdir(parents=True)
        meta = metadata(self.sdk, "cudaq_core", "0.16.0")
        with self.assertRaisesRegex(ValueError, "do not match"):
            sdk_layout(self.sdk)
        meta.write_text("Version: 0.17.0\n")
        (self.sdk / "cudaq_core/cudaq/core/lib").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "multiple cudaq-core"):
            sdk_layout(self.sdk)
        self.assertEqual(sdk_layout(self.sdk, flat)[2], "0.17.0")

    def test_explicit_metadata(self):
        external = self.sdk / "separate"
        (external / "lib").mkdir(parents=True)
        metadata(self.sdk, "cuda_quantum_cu13", "0.17.0")
        meta = metadata(external, "cudaq_core", "0.16.0")
        with self.assertRaisesRegex(ValueError, "do not match"):
            sdk_layout(self.sdk, external)
        meta.write_text("Name: cudaq-core\n")
        with self.assertRaisesRegex(ValueError, "Version metadata"):
            sdk_layout(self.sdk, external)

    def test_explicit(self):
        external = self.sdk / "separate"
        with self.assertRaisesRegex(ValueError, "expected lib"):
            sdk_layout(self.sdk, external)
        (external / "lib").mkdir(parents=True)
        self.assertEqual(sdk_layout(self.sdk, external)[0], [self.sdk, external])


if __name__ == "__main__":
    unittest.main()
