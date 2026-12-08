"""Standalone structure/provenance fixtures; no fake interpreter is executed.

The real pinned CPython runtime is separately exercised by verify_standalone.py
on Windows. These small synthetic archives test rejection before execution.
"""

import hashlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    builder = importlib.import_module("build_standalone")
    verifier = importlib.import_module("verify_standalone")
    portable = importlib.import_module("build_portable")
finally:
    sys.path.pop(0)


class RuntimePathContainmentTests(unittest.TestCase):
    def test_common_prefix_is_not_runtime_containment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "runtime"
            root.mkdir()
            self.assertTrue(verifier._inside(str(root / "python314.zip" / "json" / "__init__.pyc"), root))
            self.assertFalse(verifier._inside(str(root.with_name("runtime-other") / "json.py"), root))
            self.assertFalse(verifier._inside(str(root / ".." / "outside.py"), root))

    @unittest.skipIf(os.name == "nt", "Windows short-name aliases are covered by native bundled-runtime qualification")
    def test_real_directory_aliases_and_zip_module_suffixes_are_resolved_symmetrically(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            real = root / "real directory"
            real.mkdir()
            alias = root / "alias"
            alias.symlink_to(real, target_is_directory=True)
            (real / "library.zip").write_bytes(b"archive identity fixture")
            for source, expected in ((alias, real), (real, alias)):
                self.assertTrue(verifier._inside(str(source / "library.zip" / "json" / "__init__.pyc"), expected))
                self.assertEqual(verifier._canonical(source / "library.zip"), verifier._canonical(expected / "library.zip"))


class StandaloneDistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="hwinfo standalone tests ")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.portable = portable.build(ROOT, cls.root / "small")["archive"]
        runtime = {"python.exe": b"Synthetic executable fixture - never run", "python314._pth": b"python314.zip\r\n.\r\n",
                   "python314.zip": b"Synthetic library fixture", "LICENSE.txt": b"Synthetic license fixture"}
        payload = portable._zip_bytes(runtime)
        cls.runtime = cls.root / "synthetic-runtime.zip"
        cls.runtime.write_bytes(payload)
        cls.lock = {"schema_version": 1, "implementation": "CPython", "version": "3.14.10", "architecture": "amd64", "platform": "win32",
                    "source_page": "https://www.python.org/downloads/release/python-31410/", "url": "https://www.python.org/fixture.zip",
                    "filename": cls.runtime.name, "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
                    "files": {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for name, content in runtime.items()}}
        for module in (builder, verifier):
            patcher = patch.object(module, "runtime_lock", return_value=cls.lock)
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        cls.outputs = builder.build(cls.portable, cls.runtime, cls.root / "bundle")

    def altered(self, change, *, rehash=False):
        with zipfile.ZipFile(self.outputs["archive"]) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        change(files)
        if rehash:
            manifest = json.loads(files["manifest-standalone.json"])
            manifest["files"] = {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
                                 for name, content in files.items() if name != "manifest-standalone.json"}
            files["manifest-standalone.json"] = json.dumps(manifest).encode("ascii")
        path = self.root / "altered.zip"
        path.write_bytes(portable._zip_bytes(files))
        return path

    def test_structural_report_never_claims_that_the_interpreter_ran(self):
        with patch.object(verifier.subprocess, "run") as run:
            report = verifier.qualify(self.outputs["archive"], inspect_only=True)
        self.assertEqual(report["result"], "structure-pass")
        self.assertIs(report["runtime_executed"], False)
        self.assertEqual(report["verified_runtime_files"], len(self.lock["files"]))
        run.assert_not_called()

    def test_input_replacement_cannot_change_the_digest_of_validated_bytes(self):
        archive = self.root / "replace-after-inspection.zip"
        original_bytes = self.outputs["archive"].read_bytes()
        archive.write_bytes(original_bytes)
        inspect = verifier.inspect_archive

        def replace_after_inspection(source):
            result = inspect(source)
            archive.write_bytes(b"Replacement input, never validated and not a ZIP.")
            return result

        with patch.object(verifier, "inspect_archive", side_effect=replace_after_inspection):
            report = verifier.qualify(archive, inspect_only=True)
        self.assertEqual(report["result"], "structure-pass")
        self.assertEqual(report["archive_sha256"], hashlib.sha256(original_bytes).hexdigest())
        self.assertNotEqual(report["archive_sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())

    def test_inner_application_and_every_runtime_byte_are_preserved(self):
        files, manifest = verifier.inspect_archive(self.outputs["archive"])
        inner = {name.removeprefix("application/"): content for name, content in files.items() if name.startswith("application/")}
        self.assertEqual(portable._zip_bytes(inner), self.portable.read_bytes())
        with zipfile.ZipFile(self.runtime) as archive:
            for name in archive.namelist():
                self.assertEqual(files["runtime/" + name], archive.read(name), name)
        self.assertEqual(manifest["runtime"]["sha256"], self.lock["sha256"])
        self.assertEqual(manifest["runtime"]["license"]["sha256"], self.lock["files"]["LICENSE.txt"]["sha256"])

    def test_identical_inputs_produce_identical_standalone_bytes(self):
        repeated = builder.build(self.portable, self.runtime, self.root / "repeat")
        for name, path in self.outputs.items():
            self.assertEqual(path.read_bytes(), repeated[name].read_bytes(), name)

    def test_corrupt_upstream_download_fails_before_creating_outputs(self):
        wrong = self.root / "wrong-runtime.zip"
        wrong.write_bytes(self.runtime.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "pinned official"):
            builder.build(self.portable, wrong, self.root / "not-created")
        self.assertFalse((self.root / "not-created").exists())

    def test_rehashed_runtime_tampering_still_fails_the_independent_pin(self):
        for name in ("runtime/python.exe", "runtime/LICENSE.txt", "runtime/python314._pth"):
            with self.subTest(name=name):
                path = self.altered(lambda files: files.update({name: b"changed"}), rehash=True)
                with patch.object(verifier.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "does not match manifest"):
                    verifier.qualify(path)
                run.assert_not_called()

    def test_missing_or_unsafe_members_are_rejected_before_extraction(self):
        for change in (lambda files: files.pop("runtime/LICENSE.txt"), lambda files: files.update({"../outside.exe": b"bad"})):
            path = self.altered(change)
            with patch.object(verifier.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "unexpected or duplicate"):
                verifier.qualify(path)
            run.assert_not_called()

    def test_rehashed_launcher_cannot_introduce_system_python_fallback(self):
        path = self.altered(lambda files: files.update({"Start-HWiNFOterm.cmd": b"@python application\\hwinfo-term.py %*\r\n"}), rehash=True)
        with patch.object(verifier.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "explicit bundled-interpreter"):
            verifier.qualify(path)
        run.assert_not_called()

    def test_rehashed_application_change_cannot_claim_original_archive_identity(self):
        path = self.altered(lambda files: files.update({"application/hwinfo-term.py": b"raise RuntimeError('wrong app')\n"}), rehash=True)
        with patch.object(verifier.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "original portable archive"):
            verifier.qualify(path)
        run.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "requires native Windows command processor")
    def test_missing_runtime_launcher_fails_even_when_system_python_exists(self):
        directory = self.root / "Incomplete & bundle ! à温度🔥"
        directory.mkdir()
        launcher = directory / "Start-HWiNFOterm.cmd"
        launcher.write_bytes(builder.LAUNCHER)
        command = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/cmd.exe"
        completed = subprocess.run(f'"{command}" /d /s /c ""{launcher}" --demo --once --json"', cwd=self.root,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        self.assertEqual(completed.returncode, 2)
        self.assertIn("Extract the entire Windows bundle", completed.stderr)
        self.assertFalse(completed.stdout)


if __name__ == "__main__":
    unittest.main()
