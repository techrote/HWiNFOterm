"""Exercise fixture-provenance boundaries without claiming native execution.

The subprocess boundary is replaced with a controlled report. Real Windows
mapping and mutex execution remains the hosted bundled-runtime gate.
"""

import ast
import hashlib
import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    reader = importlib.import_module("qualify_windows_reader")
finally:
    sys.path.pop(0)


class PackagedReaderEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-reader-evidence-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "tests").mkdir()
        self.original = {"test_reader_windows.py": b"# original Windows fixture\r\n",
                         "test_reader_reliability.py": b"# original helper fixture\r\n"}
        for name, data in self.original.items():
            (self.root / "tests" / name).write_bytes(data)
        self.application = self.root / "application.pyz"
        self.application.write_bytes(b"Synthetic identity fixture; never executed")
        self.test_names = ["test_reader_windows.WindowsSharedMemoryIntegrationTests." + name for name in (
            "test_real_mapping_can_be_read_and_all_mutex_ownership_is_released",
            "test_missing_mapping_releases_mutex",
            "test_invalid_mapping_bounds_are_rejected_and_mutex_released",
            "test_parse_failure_releases_mutex_and_allows_recovery",
            "test_contended_mutex_returns_timeout_without_stealing_ownership",
        )]
        self.imported_bytes = {}

    def simulated_child(self, command, arguments, cwd, environment):
        # Read the path the generated child would actually import. The test
        # still parses that entire generated program with Python's real parser.
        tree = ast.parse(Path(command[2]).read_text(encoding="utf-8"))
        append = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute) and node.func.attr == "append")
        fixtures = Path(ast.literal_eval(append.args[0]))
        self.imported_bytes = {name: (fixtures / name).read_bytes() for name in self.original}
        for name in self.original:
            (self.root / "tests" / name).write_bytes(b"# changed while child was running\n")
        return {"successful": True, "tests_run": 5, "skipped": 0, "test_names": self.test_names,
                "python": sys.version.split()[0], "executable": sys.executable, "version": "fixture",
                "fixture_origins": {name.removesuffix(".py"): str(fixtures / name) for name in self.original},
                "origins": {"hwinfo_term": str(self.application / "hwinfo_term/__init__.py"),
                            "hwinfo_term.hwinfo": str(self.application / "hwinfo_term/hwinfo.py")}}

    def qualify(self, child=None):
        # Patch only this module's platform facade, not os.name globally or any
        # real Windows API. Path/tempfile and the subprocess mock remain native.
        facade = types.SimpleNamespace(name="nt", path=os.path, sep=os.sep)
        with patch.object(reader, "ROOT", self.root), patch.object(reader, "os", facade), \
                patch.object(reader, "_json_cli", side_effect=child or self.simulated_child):
            return reader.qualify(self.application)

    def test_report_hashes_the_fixture_bytes_imported_before_checkout_changes(self):
        report = self.qualify()
        expected = {name: content.replace(b"\r\n", b"\n") for name, content in self.original.items()}
        self.assertEqual(self.imported_bytes, expected)
        self.assertEqual(report["fixture_source_sha256"], {name: hashlib.sha256(content).hexdigest() for name, content in expected.items()})
        self.assertTrue(report["fixture_imports_from_captured_copy"])
        for name, content in expected.items():
            self.assertNotEqual((self.root / "tests" / name).read_bytes(), content)

    def test_same_count_cannot_substitute_an_unrelated_fixture(self):
        self.test_names[-1] = "test_reader_windows.WindowsSharedMemoryIntegrationTests.test_unrelated"
        with self.assertRaisesRegex(ValueError, "every required native fixture"):
            self.qualify()

    def test_checkout_module_origin_cannot_claim_to_be_the_frozen_fixture(self):
        def outside(*args):
            report = self.simulated_child(*args)
            report["fixture_origins"]["test_reader_windows"] = str(self.root / "tests/test_reader_windows.py")
            return report
        with self.assertRaisesRegex(ValueError, "outside the captured source snapshot"):
            self.qualify(outside)


if __name__ == "__main__":
    unittest.main()
