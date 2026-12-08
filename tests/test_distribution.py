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
        cls.extracted = cls.root / "Extracted app & spaces ! à温度🔥"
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
            "read_only_diagnostics", "demo_capture", "capture_selection_and_budget", "session_summary", "historical_snapshot", "csv_export",
        })
        self.assertFalse(report["live_hwinfo_qualified"])
        if os.name == "nt":
            native = report["native_console"]
            self.assertEqual(native["result"], "pass")
            self.assertTrue(native["terminal_restored"])
            self.assertIn("hwinfo_term.windows_input", native["loaded_application_modules"])
            self.assertFalse(native["manual_windows_terminal_qualified"])
        else:
            self.assertIsNone(report["native_console"])

    def test_archive_replacement_cannot_mislabel_the_executed_payload(self):
        archive = self.root / "replaced-portable.zip"
        original_bytes = self.outputs["archive"].read_bytes()
        archive.write_bytes(original_bytes)
        inspect = verifier.inspect_archive

        def replace_after_inspection(source):
            result = inspect(source)
            archive.write_bytes(b"Unvalidated replacement, not a ZIP.")
            return result

        with patch.object(verifier, "inspect_archive", side_effect=replace_after_inspection):
            report = verifier.verify(archive)
        self.assertEqual(report["result"], "pass")
        self.assertEqual(report["archive_sha256"], hashlib.sha256(original_bytes).hexdigest())
        self.assertNotEqual(report["archive_sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())

    def test_input_byte_limit_applies_even_to_trailing_non_payload_bytes(self):
        archive = self.root / "oversized-input.zip"
        archive.write_bytes(b"x" * 1025)
        with self.assertRaisesRegex(ValueError, "Archive input exceeds"):
            verifier._read_archive_bytes(archive, limit=1024)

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

    def wheel_archive(self, *, transform=None):
        manifest = json.loads(self.outputs["manifest"].read_text(encoding="utf-8"))
        with zipfile.ZipFile(self.extracted / "hwinfo-term.pyz") as archive:
            files = {name: archive.read(name) for name in archive.namelist() if name.startswith("hwinfo_term/")}
        metadata_root = f"hwinfo_term-{manifest['version']}.dist-info/"
        files[metadata_root + "METADATA"] = f"Metadata-Version: 2.1\nName: hwinfo-term\nVersion: {manifest['version']}\nRequires-Python: {manifest['python_requires']}\n\n".encode()
        files[metadata_root + "entry_points.txt"] = b"[console_scripts]\nhwinfo-term = hwinfo_term.cli:main\n"
        if transform is not None:
            transform(files, metadata_root)
        path = self.root / "candidate.whl"
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        return path, manifest

    def test_wheel_module_parity_and_identity_are_reported(self):
        wheel, manifest = self.wheel_archive()
        report = verifier._verify_wheel(wheel, manifest)
        self.assertEqual(report["sha256"], hashlib.sha256(wheel.read_bytes()).hexdigest())
        self.assertEqual(report["matched_application_modules"], len(manifest["modules"]) - 1)
        self.assertEqual(report["version"], manifest["version"])

    def test_wheel_replacement_cannot_mislabel_the_validated_modules(self):
        wheel, manifest = self.wheel_archive()
        original_bytes = wheel.read_bytes()
        archive_files = verifier._archive_files

        def replace_after_inspection(source, **kwargs):
            result = archive_files(source, **kwargs)
            wheel.write_bytes(b"Unvalidated replacement wheel.")
            return result

        with patch.object(verifier, "_archive_files", side_effect=replace_after_inspection):
            report = verifier._verify_wheel(wheel, manifest)
        self.assertEqual(report["sha256"], hashlib.sha256(original_bytes).hexdigest())
        self.assertNotEqual(report["sha256"], hashlib.sha256(wheel.read_bytes()).hexdigest())

    def test_wheel_module_mismatch_is_rejected_before_execution(self):
        for transform in (
            lambda files, root: files.update({"hwinfo_term/cli.py": b"raise RuntimeError('wrong build')\n"}),
            lambda files, root: files.pop("hwinfo_term/terminal.py"),
            lambda files, root: files.update({"hwinfo_term/unexpected.py": b""}),
        ):
            with self.subTest(transform=transform):
                wheel, _ = self.wheel_archive(transform=transform)
                with patch.object(verifier.subprocess, "run") as run:
                    with self.assertRaises(ValueError):
                        verifier.verify(self.outputs["archive"], wheel=wheel)
                run.assert_not_called()

    def test_wheel_metadata_cannot_redirect_the_command_or_add_runtime_dependencies(self):
        changes = (
            lambda files, root: files.update({root + "entry_points.txt": b"[console_scripts]\nhwinfo-term = another_package.cli:main\n"}),
            lambda files, root: files.update({root + "METADATA": files[root + "METADATA"].replace(b"Name: hwinfo-term", b"Name: unrelated")}),
            lambda files, root: files.update({root + "METADATA": files[root + "METADATA"].replace(b"\n\n", b"\nRequires-Dist: unexpected-runtime\n\n")}),
        )
        for change in changes:
            with self.subTest(change=change):
                wheel, manifest = self.wheel_archive(transform=change)
                with self.assertRaises(ValueError):
                    verifier._verify_wheel(wheel, manifest)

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
    def test_windows_launchers_ignore_poisoned_python_startup_environment(self):
        environment = dict(os.environ)
        poison = self.root / "poisoned startup modules"
        poison.mkdir()
        (poison / "sitecustomize.py").write_text("raise RuntimeError('External startup code must not run')\n", encoding="ascii")
        environment.update(PYTHONHOME=str(self.root / "nonexistent python home"), PYTHONPATH=str(poison), PYTHONINSPECT="1")
        command_processor = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        for launcher in (ROOT / "Start-HWiNFOterm.cmd", self.extracted / "Start-HWiNFOterm.cmd"):
            with self.subTest(launcher=str(launcher)):
                completed = subprocess.run(
                    f'"{command_processor}" /d /s /c ""{launcher}" --demo --once --json"',
                    cwd=self.root, env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=30,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
                self.assertEqual(json.loads(completed.stdout)["provider"], "simulated-demo")
                self.assertFalse(completed.stderr)

    @unittest.skipUnless(os.name == "nt", "requires native Windows command processor")
    def test_windows_launcher_records_relative_to_the_callers_directory(self):
        launcher = self.extracted / "Start-HWiNFOterm.cmd"
        command_processor = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        caller = self.root / "Caller with spaces à温度🔥"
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


@unittest.skipUnless(shutil.which("git"), "requires Git for real source-provenance fixtures")
class PortableSourceProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="hwinfo provenance ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "checkout"
        self.root.mkdir()
        for relative in (
            "pyproject.toml", "scripts/build_portable.py", "hwinfo-term.py",
            "Start-HWiNFOterm.cmd", "docs/monitoring-guide.md",
            "src/hwinfo_term/__init__.py", "src/hwinfo_term/cli.py",
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        (self.root / ".gitignore").write_text("dist/\nbuild/\n", encoding="ascii")
        self.git("init", "--quiet")
        self.git("config", "core.autocrlf", "false")
        self.git("add", ".")
        self.git("-c", "user.name=Portable test", "-c", "user.email=portable@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture")
        self.output = self.root / "dist"

    def git(self, *arguments):
        return subprocess.run(
            ["git", "-C", str(self.root), *arguments], check=True, capture_output=True,
            text=True, encoding="utf-8", timeout=15,
        ).stdout.strip()

    def hidden_module(self):
        path = self.root / "src/hwinfo_term/build/ignored.py"
        path.parent.mkdir()
        path.write_text("VALUE = 'not in this commit'\n", encoding="utf-8")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_clean_input_bytes_are_bound_to_the_committed_tree(self):
        outputs = builder.build(self.root, self.output, require_clean=True)
        source = json.loads(outputs["manifest"].read_text(encoding="utf-8"))["source"]
        self.assertEqual(source, {
            "commit": self.git("rev-parse", "HEAD"),
            "tree": self.git("rev-parse", "HEAD^{tree}"),
            "dirty": False,
        })

    def test_ignored_python_payload_cannot_claim_a_clean_revision(self):
        self.hidden_module()
        with self.assertRaisesRegex(ValueError, "build inputs differ"):
            builder.build(self.root, self.output, require_clean=True)
        self.assertFalse(self.output.exists())

    def test_normal_development_build_marks_hidden_payload_as_modified(self):
        self.hidden_module()
        outputs = builder.build(self.root, self.output)
        manifest = json.loads(outputs["manifest"].read_text(encoding="utf-8"))
        self.assertIs(manifest["source"]["dirty"], True)
        self.assertIn("-dirty-", outputs["archive"].name)
        self.assertIn("hwinfo_term/build/ignored.py", manifest["modules"])

    def test_index_hint_cannot_conceal_modified_build_inputs(self):
        for relative in (
            "src/hwinfo_term/cli.py", "scripts/build_portable.py", "hwinfo-term.py",
            "Start-HWiNFOterm.cmd", "docs/monitoring-guide.md", "pyproject.toml",
        ):
            with self.subTest(relative=relative):
                path = self.root / relative
                original = path.read_bytes()
                self.git("update-index", "--assume-unchanged", relative)
                try:
                    path.write_bytes(original + b"\n# Changed after commit\n")
                    self.assertEqual(self.git("status", "--porcelain"), "")
                    with self.assertRaisesRegex(ValueError, "build inputs differ"):
                        builder.build(self.root, self.output, require_clean=True)
                    self.assertFalse(self.output.exists())
                finally:
                    path.write_bytes(original)
                    self.git("update-index", "--no-assume-unchanged", relative)

    def test_index_hint_cannot_conceal_removed_package_modules(self):
        relative = "src/hwinfo_term/__init__.py"
        self.git("update-index", "--assume-unchanged", relative)
        (self.root / relative).unlink()
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(ValueError, "build inputs differ"):
            builder.build(self.root, self.output, require_clean=True)
        self.assertFalse(self.output.exists())

    def test_equivalent_windows_checkout_line_endings_remain_clean(self):
        relative = "src/hwinfo_term/cli.py"
        self.git("update-index", "--assume-unchanged", relative)
        path = self.root / relative
        content = path.read_text(encoding="utf-8")
        path.write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
        outputs = builder.build(self.root, self.output, require_clean=True)
        self.assertIs(json.loads(outputs["manifest"].read_text(encoding="utf-8"))["source"]["dirty"], False)


if __name__ == "__main__":
    unittest.main()
