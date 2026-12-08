"""Check console report provenance with a controlled process boundary.

These tests never execute the synthetic archive or interpreter. The hosted
Windows gate separately exercises the real packaged application and ConPTY.
"""

import ast
import hashlib
import importlib
import json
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
    qualifier = importlib.import_module("qualify_windows_console")
finally:
    sys.path.pop(0)


class PackagedConsoleEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-console-evidence-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.application = self.root / "application.pyz"
        self.application.write_bytes(b"Original application identity; never executed")
        self.executable = self.root / "python.exe"
        self.executable.write_bytes(b"Synthetic interpreter identity; never executed")
        self.replace_application = False
        self.change_frozen = False
        self.change_interpreter = False
        self.outside_origin = False
        self.closed = False

    def controlled_console(self, command, cwd, environment=None):
        self.assertEqual(command[:2], [str(self.executable.resolve()), "-I"])
        tree = ast.parse(Path(command[2]).read_text(encoding="utf-8"))
        insert = next(node for node in ast.walk(tree) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute) and node.func.attr == "insert")
        self.child_application = Path(ast.literal_eval(insert.args[1]))
        self.imported_application = self.child_application.read_bytes()
        if self.replace_application:
            self.application.write_bytes(b"Replacement application; never imported")
        result_path = Path(cwd) / "console-result.json"

        def send(text):
            if text != "\x03":
                return
            origin = self.child_application
            if self.outside_origin:
                origin = origin.with_name(origin.name + "-other")
            report = {
                "exit_code": 0, "before": [7, 3], "after": [7, 3],
                "size": [68, 18], "version": "fixture", "python": "fixture",
                "executable": command[0],
                "origins": {
                    "hwinfo_term": str(origin / "hwinfo_term/__init__.py"),
                    "hwinfo_term.windows_input": str(origin / "hwinfo_term/windows_input.py"),
                },
            }
            result_path.write_text(json.dumps(report), encoding="utf-8")
            if self.change_frozen:
                self.child_application.write_bytes(b"Changed private copy")
            if self.change_interpreter:
                self.executable.write_bytes(b"Changed interpreter")

        def close():
            self.closed = True

        return types.SimpleNamespace(wait_for=lambda text: None, send=send,
                                     resize=lambda width, height: None,
                                     wait=lambda: 0, close=close)

    def qualify(self):
        # Patch this module's platform/import facades rather than os.name or
        # importlib globally; pathlib and temporary directories stay native.
        platform = types.SimpleNamespace(name="nt", path=os.path, sep=os.sep)
        spec = types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda module: None))
        harness = types.SimpleNamespace(CONSOLE_STDIO_BOOTSTRAP="", PseudoConsole=self.controlled_console)
        imports = types.SimpleNamespace(util=types.SimpleNamespace(
            spec_from_file_location=lambda *args: spec,
            module_from_spec=lambda selected: harness,
        ))
        with patch.object(qualifier, "os", platform), patch.object(qualifier, "importlib", imports):
            return qualifier.qualify(self.application, python_executable=self.executable)

    def test_replaced_input_does_not_relabel_the_executed_snapshot(self):
        original = self.application.read_bytes()
        self.replace_application = True
        report = self.qualify()
        self.assertEqual(self.imported_application, original)
        self.assertEqual(report["application_sha256"], hashlib.sha256(original).hexdigest())
        self.assertNotEqual(report["application_sha256"], hashlib.sha256(self.application.read_bytes()).hexdigest())
        self.assertTrue(self.closed)
        self.assertFalse(self.child_application.exists())

    def test_sibling_archive_cannot_claim_a_qualified_module(self):
        self.outside_origin = True
        with self.assertRaisesRegex(ValueError, "outside the qualified zipapp"):
            self.qualify()
        self.assertTrue(self.closed)
        self.assertFalse(self.child_application.exists())

    def test_changed_private_application_is_rejected(self):
        self.change_frozen = True
        with self.assertRaisesRegex(ValueError, "Frozen application changed"):
            self.qualify()
        self.assertTrue(self.closed)

    def test_changed_interpreter_is_rejected(self):
        self.change_interpreter = True
        with self.assertRaisesRegex(ValueError, "Native interpreter changed"):
            self.qualify()
        self.assertTrue(self.closed)


if __name__ == "__main__":
    unittest.main()
