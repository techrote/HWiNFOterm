"""Cumulative analysis budgets do not invalidate bounded streaming workflows."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main
from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.sessions import SessionError, SessionReader, SessionWriter, export_csv, inspect_session


class SessionIdentityBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-session-inventory-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "churn.jsonl"
        self.row = Reading("key-0", 1, 0, 1, "Device 温度", "Temperature", "°C", "temperature",
                           50.0, None, None, None)
        with SessionWriter(self.source, "HWiNFO-SM2", 1.0, 5.0, created_at=1_700_000_000.0) as writer:
            for index in range(3):
                reading = replace(self.row, key=f"key-{index}", value=50.0 + index)
                writer.snapshot(Snapshot(index, {reading.key: reading}), float(index),
                                1_700_000_000.0 + index, "connected", True)
            writer.error("provider stopped", 2.5, 1_700_000_002.5)
            writer.finish(3.0, "complete")

    def test_uncollected_inventory_preserves_last_values_counts_and_final_outage(self):
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2):
            with SessionReader(self.source) as reader:
                self.assertEqual(len(list(reader)), 5)
                self.assertTrue(reader.complete)
            summary = inspect_session(self.source, collect_sensor_keys=False)
        self.assertIsNone(summary.sensor_keys, "uncollected must not claim an empty inventory")
        self.assertEqual((summary.snapshots, summary.fresh_samples, summary.errors), (3, 3, 1))
        self.assertEqual((summary.elapsed, summary.source_age_seconds), (3.0, 1.0))
        self.assertEqual((summary.complete, summary.reason, summary.last_state), (True, "complete", "unavailable"))
        self.assertEqual(summary.last_error, "provider stopped")
        self.assertEqual(set(summary.last_snapshot.readings), {"key-2"})
        self.assertEqual(summary.last_snapshot.readings["key-2"].value, 52.0)

    def test_default_inventory_retains_exact_counts_and_its_cumulative_budget(self):
        summary = inspect_session(self.source)
        self.assertEqual(summary.sensor_keys, {"key-0", "key-1", "key-2"})
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), self.assertRaisesRegex(SessionError, "distinct readings"):
            inspect_session(self.source)

    def test_selected_csv_export_does_not_inherit_the_summary_inventory_limit(self):
        destination = self.root / "selected.csv"
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2):
            count = export_csv(self.source, destination, keys=("key-0",))
        with destination.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(count, 2)
        self.assertEqual([(row["key"], row["source_state"]) for row in rows],
                         [("key-0", "connected"), ("", "unavailable")])
        self.assertEqual((rows[0]["sensor"], rows[0]["unit"]), ("Device 温度", "°C"))
        self.assertEqual(rows[1]["error"], "provider stopped")

    def test_uncollected_inventory_does_not_bypass_the_statistics_series_budget(self):
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), \
                patch("hwinfo_term.session_stats.MAX_READING_COUNT", 2), \
                self.assertRaisesRegex(SessionError, "key/unit/kind series"):
            inspect_session(self.source, collect_sensor_keys=False, include_statistics=True)

    def test_uncollected_inventory_still_validates_every_line_after_eof(self):
        with self.source.open("a", encoding="ascii") as stream:
            stream.write("{}\n")
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), self.assertRaisesRegex(SessionError, "content follows"):
            inspect_session(self.source, collect_sensor_keys=False)
        destination = self.root / "not-created" / "invalid.csv"
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), self.assertRaisesRegex(SessionError, "content follows"):
            export_csv(self.source, destination, keys=("key-0",))
        self.assertFalse(destination.parent.exists())

    def test_uncollected_inventory_still_bounds_each_individual_catalogue(self):
        source = self.root / "large-frame.jsonl"
        readings = {f"key-{index}": replace(self.row, key=f"key-{index}") for index in range(3)}
        with SessionWriter(source, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(Snapshot(1, readings), 0.0, 1_700_000_000.0, "connected", True)
            writer.finish(0.0, "complete")
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), self.assertRaisesRegex(SessionError, "at most 2"):
            inspect_session(source, collect_sensor_keys=False)

    def test_one_shot_and_scan_keep_final_state_without_collecting_all_old_identities(self):
        for mode in (["--once", "--json"], ["--scan"]):
            output, errors = io.StringIO(), io.StringIO()
            with self.subTest(mode=mode), patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), \
                    redirect_stdout(output), redirect_stderr(errors):
                self.assertEqual(main(["--replay", str(self.source), *mode]), 0, errors.getvalue())
                if mode[0] == "--once":
                    document = json.loads(output.getvalue())
                    self.assertEqual([row["key"] for row in document["readings"]], ["key-2"])
                    self.assertEqual((document["source_state"], document["source_error"], document["source_age_seconds"]),
                                     ("unavailable", "provider stopped", 1.0))
                else:
                    self.assertIn("key-2", output.getvalue())
                    self.assertIn("provider stopped", output.getvalue())

    def test_interactive_replay_preflight_accepts_valid_cumulative_churn(self):
        with patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                patch("hwinfo_term.cli.sys.stdin.isatty", return_value=True), \
                patch("hwinfo_term.cli.sys.stdout.isatty", return_value=True), \
                patch("hwinfo_term.cli.TUIApp") as app:
            app.return_value.run.return_value = 0
            self.assertEqual(main(["--replay", str(self.source), "--state-dir", str(self.root / "viewer")]), 0)
            self.assertEqual(app.call_args.kwargs["replay_path"], self.source)
            app.return_value.run.assert_called_once_with()
        self.assertFalse((self.root / "viewer").exists())

    def test_streaming_cli_paths_still_reject_invalid_trailing_content_before_startup(self):
        with self.source.open("a", encoding="ascii") as stream:
            stream.write("{}\n")
        for mode in (["--once", "--json"], ["--scan"], []):
            output, errors = io.StringIO(), io.StringIO()
            with self.subTest(mode=mode), patch("hwinfo_term.sessions.MAX_READING_COUNT", 2), \
                    redirect_stdout(output), redirect_stderr(errors), \
                    patch("hwinfo_term.cli.sys.stdin.isatty", return_value=True), \
                    patch("hwinfo_term.cli.sys.stdout.isatty", return_value=True), \
                    patch("hwinfo_term.cli.TUIApp") as app:
                self.assertEqual(main(["--replay", str(self.source), *mode]), 2)
                self.assertIn("content follows", errors.getvalue())
                app.assert_not_called()
            self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
