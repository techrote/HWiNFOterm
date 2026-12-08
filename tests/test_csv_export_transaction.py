"""CSV publication must not expose partial data or replace a competing file."""

import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hwinfo_term import sessions
from hwinfo_term.model import demo_snapshot


class CSVExportTransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.source = self.directory / "source.jsonl"
        self.destination = self.directory / "output.csv"
        with sessions.SessionWriter(self.source, "simulated-demo", 1.0, 5.0) as writer:
            writer.snapshot(demo_snapshot(1, now=1_700_000_000.0), 0.0, 1_700_000_000.0, "demo", True)
            writer.finish(1.0, "complete")

    def assert_no_temporary_files(self):
        self.assertEqual(list(self.directory.glob(".hwinfo-export-*.tmp")), [])

    def test_destination_becomes_visible_only_after_all_rows_are_written(self):
        original = sessions._csv_text

        def observe(value):
            self.assertFalse(self.destination.exists())
            return original(value)

        with patch.object(sessions, "_csv_text", side_effect=observe):
            self.assertEqual(sessions.export_csv(self.source, self.destination), 6)
        with self.destination.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(len(list(csv.reader(stream))), 7)
        self.assert_no_temporary_files()

    def test_source_changed_after_validation_leaves_no_partial_csv(self):
        original = sessions._validate_session_stream

        def change_after_validation(path):
            result = original(path)
            with path.open("a", encoding="utf-8") as stream:
                stream.write("{broken\n")
            return result

        with patch.object(sessions, "_validate_session_stream", side_effect=change_after_validation):
            with self.assertRaises(sessions.SessionError):
                sessions.export_csv(self.source, self.destination)
        self.assertFalse(self.destination.exists())
        self.assert_no_temporary_files()

    def test_write_failure_or_control_c_removes_incomplete_temporary_output(self):
        original = sessions._csv_text
        for failure in (OSError("disk full"), KeyboardInterrupt()):
            calls = [0]

            def fail_after_a_row(value):
                calls[0] += 1
                if calls[0] == 8:
                    raise failure
                return original(value)

            with self.subTest(failure=type(failure).__name__):
                with patch.object(sessions, "_csv_text", side_effect=fail_after_a_row):
                    with self.assertRaises(type(failure)):
                        sessions.export_csv(self.source, self.destination)
                self.assertFalse(self.destination.exists())
                self.assert_no_temporary_files()

    def test_destination_created_during_export_is_preserved_without_replacement(self):
        original = sessions._csv_text

        def create_competing_destination(value):
            if not self.destination.exists():
                self.destination.write_text("other export owns this path", encoding="utf-8")
            return original(value)

        with patch.object(sessions, "_csv_text", side_effect=create_competing_destination):
            with self.assertRaises(FileExistsError):
                sessions.export_csv(self.source, self.destination)
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "other export owns this path")
        self.assert_no_temporary_files()

    def test_failed_exclusive_publication_cleans_temporary_output(self):
        operation = "rename" if os.name == "nt" else "link"
        with patch(f"hwinfo_term.sessions.os.{operation}", side_effect=OSError("publication failed")):
            with self.assertRaisesRegex(OSError, "publication failed"):
                sessions.export_csv(self.source, self.destination)
        self.assertFalse(self.destination.exists())
        self.assert_no_temporary_files()


if __name__ == "__main__":
    unittest.main()
