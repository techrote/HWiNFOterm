import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main


class DiagnosticPathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def doctor(self, path):
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.read_snapshot") as live:
            result = main(["--demo", "--doctor", "--json", "--state-dir", str(path)])
        live.assert_not_called()
        report = json.loads(output.getvalue())
        check = next(item for item in report["checks"] if item["name"] == "settings_path")
        return result, report, check

    def test_regular_file_cannot_be_reported_as_a_usable_settings_directory(self):
        path = self.root / "state"
        path.write_bytes(b"unrelated sentinel")
        result, report, check = self.doctor(path)
        self.assertEqual(result, 2)
        self.assertFalse(report["ok"])
        self.assertEqual(check["status"], "error")
        self.assertIn("non-directory", check["message"])
        self.assertEqual(path.read_bytes(), b"unrelated sentinel")
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_intermediate_regular_file_is_an_error_without_modifying_it(self):
        blocker = self.root / "file"
        blocker.write_bytes(b"keep")
        result, _, check = self.doctor(blocker / "nested" / "state")
        self.assertEqual(result, 2)
        self.assertEqual(check["status"], "error")
        self.assertEqual(blocker.read_bytes(), b"keep")
        self.assertEqual(list(self.root.iterdir()), [blocker])

    def test_missing_directory_is_informational_and_not_created(self):
        path = self.root / "missing" / "nested" / "state"
        result, report, check = self.doctor(path)
        self.assertEqual(result, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(check["status"], "info")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_existing_directory_is_checked_without_creating_configuration(self):
        result, _, check = self.doctor(self.root)
        self.assertEqual(result, 0)
        self.assertEqual(check["status"], "ok")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_broken_directory_symlink_is_preserved_and_reported(self):
        path = self.root / "broken"
        try:
            path.symlink_to(self.root / "absent", target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"Directory symlinks unavailable: {exc}")
        result, report, check = self.doctor(path)
        self.assertEqual(result, 2)
        self.assertFalse(report["ok"])
        self.assertEqual(check["status"], "error")
        self.assertIn("symbolic link", check["message"])
        self.assertTrue(path.is_symlink())
        self.assertFalse((self.root / "absent").exists())


if __name__ == "__main__":
    unittest.main()
