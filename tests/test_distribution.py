"""Exercise the actual offline portable archive, launchers and provenance."""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_portable", ROOT / "scripts" / "build_portable.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)
VERIFY_SPEC = importlib.util.spec_from_file_location("verify_portable", ROOT / "scripts" / "verify_portable.py")
verifier = importlib.util.module_from_spec(VERIFY_SPEC)
VERIFY_SPEC.loader.exec_module(verifier)


class PortableDistributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="hwinfo portable ")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.root = Path(cls.temporary.name)
        cls.outputs = builder.build(ROOT, cls.root / "artifacts")
        cls.extracted = cls.root / "Extracted app & spaces !"
        with zipfile.ZipFile(cls.outputs["archive"]) as archive:
            archive.extractall(cls.extracted)

    def run_application(self, filename, *arguments):
        # -I makes inherited PYTHONPATH and the repository's modules unavailable.
        return subprocess.run(
            [sys.executable, "-I", str(self.extracted / filename), *arguments],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )

    def test_portable_zipapp_runs_without_source_checkout_or_installation(self):
        completed = self.run_application("hwinfo-term.pyz", "--demo", "--once", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        document = json.loads(completed.stdout)
        self.assertEqual(document["provider"], "simulated-demo")
        self.assertGreater(len(document["readings"]), 0)
        self.assertFalse((self.extracted / "src").exists())

    def test_portable_bootstrap_runs_outside_application_directory(self):
        completed = self.run_application("hwinfo-term.py", "--demo", "--once", "--json")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["provider"], "simulated-demo")

    def test_archive_and_module_hashes_match_manifest(self):
        manifest = json.loads(self.outputs["manifest"].read_text(encoding="utf-8"))
        with zipfile.ZipFile(self.outputs["archive"]) as archive:
            self.assertEqual(archive.read("manifest.json"), self.outputs["manifest"].read_bytes())
            self.assertEqual(set(archive.namelist()), set(manifest["files"]) | {"manifest.json"})
            for name, expected in manifest["files"].items():
                data = archive.read(name)
                self.assertEqual(hashlib.sha256(data).hexdigest(), expected["sha256"], name)
                self.assertEqual(len(data), expected["bytes"], name)
            with zipfile.ZipFile(io.BytesIO(archive.read("hwinfo-term.pyz"))) as modules:
                self.assertEqual(set(modules.namelist()), set(manifest["modules"]))
                for name, expected in manifest["modules"].items():
                    data = modules.read(name)
                    self.assertEqual(hashlib.sha256(data).hexdigest(), expected["sha256"], name)
                    self.assertEqual(len(data), expected["bytes"], name)
        digest, filename = self.outputs["checksums"].read_text(encoding="ascii").strip().split("  ")
        self.assertEqual(filename, self.outputs["archive"].name)
        self.assertEqual(digest, hashlib.sha256(self.outputs["archive"].read_bytes()).hexdigest())
        self.assertFalse(manifest["bundled_python"])
        self.assertFalse(manifest["bundled_hwinfo"])

    def test_repeated_builds_are_byte_identical(self):
        again = builder.build(ROOT, self.root / "repeat")
        for key in self.outputs:
            self.assertEqual(self.outputs[key].read_bytes(), again[key].read_bytes(), key)

    def test_independent_verifier_executes_actual_archive_and_checks_version(self):
        report = verifier.verify(self.outputs["archive"])
        self.assertEqual(report["result"], "pass")
        self.assertEqual(report["archive_sha256"], hashlib.sha256(self.outputs["archive"].read_bytes()).hexdigest())
        self.assertIn("hwinfo-term.pyz", report["verified_launchers"])
        self.assertEqual(set(report["verified_operations"]), {
            "read_only_diagnostics", "demo_capture", "session_summary", "historical_snapshot", "csv_export",
        })
        self.assertFalse(report["live_hwinfo_qualified"])

    def altered_archive(self, transform):
        with zipfile.ZipFile(self.outputs["archive"]) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        transform(files)
        result = self.root / "altered.zip"
        with zipfile.ZipFile(result, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return result

    def test_corrupted_payload_is_rejected_before_any_application_execution(self):
        archive = self.altered_archive(lambda files: files.update({"hwinfo-term.py": b"raise RuntimeError('tampered')\n"}))
        with patch.object(verifier.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "does not match manifest"):
                verifier.verify(archive)
        run.assert_not_called()

    def test_malformed_manifest_is_rejected_before_execution(self):
        for value in ([], None, {"schema_version": True, "application": "HWiNFOterm"}):
            with self.subTest(value=value):
                archive = self.altered_archive(lambda files: files.update({"manifest.json": json.dumps(value).encode()}))
                with patch.object(verifier.subprocess, "run") as run:
                    with self.assertRaisesRegex(ValueError, "Unsupported portable manifest"):
                        verifier.verify(archive)
                run.assert_not_called()

    def test_wrong_module_provenance_is_rejected_before_execution(self):
        def change_module_hash(files):
            manifest = json.loads(files["manifest.json"])
            manifest["modules"]["hwinfo_term/cli.py"]["sha256"] = "0" * 64
            files["manifest.json"] = json.dumps(manifest).encode()
        archive = self.altered_archive(change_module_hash)
        with patch.object(verifier.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "hwinfo_term/cli.py"):
                verifier.verify(archive)
        run.assert_not_called()

    def test_unexpected_archive_member_is_rejected_without_extraction(self):
        archive = self.altered_archive(lambda files: files.update({"../outside.py": b""}))
        with patch.object(verifier.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "unexpected or duplicate"):
                verifier.verify(archive)
        run.assert_not_called()

    def test_mismatched_application_version_cannot_pass_qualification(self):
        def change_version(files):
            manifest = json.loads(files["manifest.json"])
            manifest["version"] = "99.99.99"
            files["manifest.json"] = json.dumps(manifest).encode()
        archive = self.altered_archive(change_version)
        with self.assertRaisesRegex(ValueError, "version differs from manifest"):
            verifier.verify(archive)

    def test_unknown_or_dirty_source_cannot_claim_a_clean_release(self):
        for source in (
            {"commit": None, "tree": None, "dirty": None},
            {"commit": "a" * 40, "tree": "b" * 40, "dirty": True},
            {"commit": "a" * 40, "tree": "b" * 40, "dirty": None},
        ):
            with self.subTest(source=source), patch.object(builder, "_source_identity", return_value=source):
                with self.assertRaisesRegex(ValueError, "clean Git checkout"):
                    builder.build(ROOT, self.root / "not-created", require_clean=True)
        self.assertFalse((self.root / "not-created").exists())

    def test_portable_payload_contains_no_local_config_tests_or_bytecode(self):
        with zipfile.ZipFile(self.extracted / "hwinfo-term.pyz") as archive:
            for name in archive.namelist():
                self.assertTrue(name.endswith(".py"), name)
                self.assertNotIn("__pycache__", name)
                self.assertNotIn("test_", name)
                self.assertFalse(name.startswith(("/", "../")), name)
        self.assertFalse(any(self.extracted.rglob("config.json")))

    def test_missing_portable_application_fails_with_actionable_error(self):
        missing = self.root / "incomplete extraction"
        missing.mkdir(exist_ok=True)
        shutil.copy2(self.extracted / "hwinfo-term.py", missing)
        completed = subprocess.run(
            [sys.executable, "-I", str(missing / "hwinfo-term.py"), "--demo", "--once"],
            cwd=self.root, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("Extract the entire portable ZIP", completed.stderr)
        self.assertNotIn("Traceback", completed.stderr)

    def test_source_bootstrap_uses_this_checkout_from_another_directory(self):
        completed = subprocess.run(
            [sys.executable, "-I", str(ROOT / "hwinfo-term.py"), "--demo", "--once", "--json"],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["provider"], "simulated-demo")

    def test_source_and_portable_preserve_identical_recorded_json_and_csv(self):
        from test_cli_adversarial import recorded_fixture

        recording = self.root / "source parity recording.jsonl"
        recording.write_text("".join(json.dumps(row, ensure_ascii=True) + "\n" for row in recorded_fixture()), encoding="ascii")
        results = []
        for index, executable in enumerate((ROOT / "hwinfo-term.py", self.extracted / "hwinfo-term.pyz", self.extracted / "hwinfo-term.py")):
            prefix = [sys.executable, "-I", str(executable), "--replay", str(recording)]
            snapshot = subprocess.run([*prefix, "--once", "--json"], cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=20)
            summary = subprocess.run([*prefix, "--summary", "--json"], cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=20)
            destination = self.root / f"parity {index}.csv"
            export = subprocess.run([*prefix, "--export-csv", str(destination)], cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=20)
            for operation in (snapshot, summary, export):
                self.assertEqual(operation.returncode, 0, operation.stderr)
            document = json.loads(snapshot.stdout)
            self.assertEqual(document["source_state"], "unavailable")
            self.assertEqual(document["source_error"], "provider stopped")
            self.assertEqual(document["readings"][0]["sensor"], "CPU 温度")
            self.assertEqual(document["readings"][0]["value"], 70.0)
            self.assertTrue(document["historical"])
            self.assertEqual(document["provider"], "HWiNFO-SM2")
            results.append((snapshot.stdout, summary.stdout, destination.read_bytes()))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    @unittest.skipUnless(os.name == "nt", "requires native Windows command processor")
    def test_windows_launcher_supports_spaces_and_preserves_exit_code(self):
        launcher = self.extracted / "Start-HWiNFOterm.cmd"
        command_processor = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        # Explicit outer quotes preserve the quoted executable with cmd /s /c.
        for arguments, expected in (("--demo --once --json", 0), ("--definitely-invalid", 2)):
            with self.subTest(arguments=arguments):
                completed = subprocess.run(
                    f'"{command_processor}" /d /s /c ""{launcher}" {arguments}"',
                    cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                )
                self.assertEqual(completed.returncode, expected, completed.stderr + completed.stdout)
                if expected == 0:
                    self.assertEqual(json.loads(completed.stdout)["provider"], "simulated-demo")

    @unittest.skipUnless(os.name == "nt", "requires native Windows command processor")
    def test_windows_launcher_records_relative_to_the_callers_directory(self):
        launcher = self.extracted / "Start-HWiNFOterm.cmd"
        command_processor = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        caller = self.root / "Caller with spaces"
        caller.mkdir()
        arguments = '--demo --record "capture with spaces.jsonl" --samples 3 --poll-interval 0.25 --state-dir "local state"'
        completed = subprocess.run(
            f'"{command_processor}" /d /s /c ""{launcher}" {arguments}"',
            cwd=caller, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
        recording = caller / "capture with spaces.jsonl"
        self.assertTrue(recording.is_file())
        self.assertFalse((self.extracted / recording.name).exists())
        inspection = subprocess.run(
            [sys.executable, "-I", str(self.extracted / "hwinfo-term.pyz"), "--replay", str(recording), "--summary", "--json"],
            cwd=caller, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(inspection.returncode, 0, inspection.stderr)
        self.assertEqual(json.loads(inspection.stdout)["snapshots"], 3)


if __name__ == "__main__":
    unittest.main()
