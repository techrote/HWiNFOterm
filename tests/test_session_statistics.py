import io
import json
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main
from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.sessions import SessionError, SessionWriter, inspect_session


class SessionStatisticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "session.jsonl"
        self.reading = Reading("cpu:temp", 1, 0, 1, "CPU", "Package", "°C", "temperature", 10.0, -50.0, 200.0, 75.0)

    def write(self, events, end, *, stale_after=5.0):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, stale_after, created_at=1_700_000_000.0) as writer:
            token = 0
            for elapsed, value, fresh, extra in events:
                if value == "error":
                    writer.error("source unavailable", elapsed, 1_700_000_000.0 + elapsed)
                    continue
                token += int(fresh)
                if value == "absent":
                    readings = {}
                else:
                    reading = replace(self.reading, value=value, **extra)
                    readings = {reading.key: reading}
                writer.snapshot(Snapshot(token, readings), elapsed, 1_700_000_000.0 + elapsed, "connected", fresh)
            writer.finish(end, "complete")

    def stats(self):
        return inspect_session(self.path, include_statistics=True).statistics

    def test_time_mean_uses_only_covered_intervals_and_fresh_observations(self):
        self.write([(0, 10.0, True, {}), (1, 10.0, False, {}), (2, 20.0, True, {}),
                    (5, "error", False, {}), (8, 20.0, False, {}), (9, 30.0, True, {})], 11)
        row, = self.stats()
        self.assertEqual(row["samples"], 3)
        self.assertEqual(row["covered_seconds"], 7)
        self.assertEqual(row["time_weighted_mean"], 20.0)
        self.assertEqual(row["sample_mean"], 20.0)
        self.assertAlmostEqual(row["coverage_fraction"], 7 / 11)
        self.assertEqual(row["observed_minimum"], 10.0)
        self.assertEqual(row["observed_maximum"], 30.0)

    def test_unequal_sample_spacing_changes_time_mean_but_not_sample_mean(self):
        self.write([(0, 10.0, True, {}), (1, 30.0, True, {})], 4)
        row, = self.stats()
        self.assertEqual(row["sample_mean"], 20.0)
        self.assertEqual(row["time_weighted_mean"], 25.0)
        self.assertEqual(row["covered_seconds"], 4.0)

    def test_stale_tail_is_not_carried_to_the_recording_end(self):
        self.write([(0, 10.0, True, {})], 10)
        row, = self.stats()
        self.assertEqual(row["covered_seconds"], 5.0)
        self.assertEqual(row["coverage_fraction"], 0.5)

    def test_missing_and_removed_readings_stop_coverage(self):
        for missing in (None, "absent"):
            with self.subTest(missing=missing):
                if self.path.exists():
                    self.path.unlink()
                self.write([(0, 10.0, True, {}), (2, missing, True, {}), (4, 30.0, True, {})], 6)
                row, = self.stats()
                self.assertEqual(row["covered_seconds"], 4.0)
                self.assertEqual(row["time_weighted_mean"], 20.0)
                self.assertEqual(row["missing_samples"], 1 if missing is None else 0)

    def test_unit_and_kind_changes_are_separate_statistical_series(self):
        self.write([(0, 1000.0, True, {"unit": "MHz", "kind": "clock"}),
                    (1, 1.0, True, {"unit": "GHz", "kind": "clock"}),
                    (2, 1.5, True, {"unit": "GHz", "kind": "other"})], 3)
        rows = self.stats()
        self.assertEqual(len(rows), 3)
        self.assertEqual({(row["unit"], row["kind"], row["time_weighted_mean"]) for row in rows},
                         {("MHz", "clock", 1000.0), ("GHz", "clock", 1.0), ("GHz", "other", 1.5)})
        self.assertTrue(all(row["covered_seconds"] == 1 for row in rows))

    def test_all_missing_values_remain_null_not_zero(self):
        self.write([(0, None, True, {}), (1, None, True, {})], 2)
        row, = self.stats()
        self.assertEqual(row["samples"], 0)
        self.assertEqual(row["missing_samples"], 2)
        self.assertIsNone(row["observed_minimum"])
        self.assertIsNone(row["observed_maximum"])
        self.assertIsNone(row["sample_mean"])
        self.assertIsNone(row["time_weighted_mean"])
        self.assertEqual(row["coverage_fraction"], 0)

    def test_zero_duration_keeps_observed_values_without_inventing_time_coverage(self):
        self.write([(0, 42.0, True, {})], 0)
        row, = self.stats()
        self.assertEqual(row["samples"], 1)
        self.assertEqual(row["sample_mean"], 42.0)
        self.assertIsNone(row["time_weighted_mean"])
        self.assertIsNone(row["coverage_fraction"])

    def test_extreme_finite_values_do_not_overflow_either_mean(self):
        maximum = float.fromhex("0x1.fffffffffffffp+1023")
        for values in ((maximum, maximum), (maximum, -maximum), (maximum, -maximum / 2)):
            with self.subTest(values=values):
                if self.path.exists():
                    self.path.unlink()
                self.write([(0, values[0], True, {}), (1, values[1], True, {})], 2)
                row, = self.stats()
                self.assertTrue(math.isfinite(row["sample_mean"]))
                self.assertTrue(math.isfinite(row["time_weighted_mean"]))
                json.dumps(row, allow_nan=False)

    def test_summary_filter_and_exact_key_apply_to_statistics(self):
        self.write([(0, 20.0, True, {})], 1)
        summary = inspect_session(self.path, include_statistics=True, query="kind:temperature -sensor:gpu", keys=("cpu:temp",))
        self.assertEqual(len(summary.statistics), 1)
        self.assertEqual(inspect_session(self.path, include_statistics=True, query="kind:power").statistics, [])
        self.assertEqual(inspect_session(self.path, include_statistics=True, keys=("absent",)).statistics, [])
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(["--replay", str(self.path), "--summary", "--json", "--sensor", "cpu:temp"])
        self.assertEqual(result, 0)
        self.assertEqual(len(json.loads(output.getvalue())["statistics"]), 1)

    def test_label_filter_excludes_renamed_intervals_before_matching_again(self):
        self.write([(0, 10.0, True, {"label": "Selected temperature"}),
                    (2, 1000.0, True, {"label": "Unrelated temperature"}),
                    (4, 30.0, True, {"label": "Selected temperature"})], 6)
        summary = inspect_session(self.path, include_statistics=True, query="label:selected")
        row, = summary.statistics
        self.assertEqual(summary.snapshots, 3)
        self.assertEqual(summary.fresh_samples, 3)
        self.assertEqual(row["samples"], 2)
        self.assertEqual((row["observed_minimum"], row["observed_maximum"]), (10.0, 30.0))
        self.assertEqual(row["covered_seconds"], 4.0)
        self.assertEqual(row["sample_mean"], 20.0)
        self.assertEqual(row["time_weighted_mean"], 20.0)
        self.assertAlmostEqual(row["coverage_fraction"], 4 / 6)

    def test_last_nonmatching_label_does_not_erase_earlier_matching_statistics(self):
        self.write([(0, 10.0, True, {"label": "Selected temperature"}),
                    (2, 1000.0, True, {"label": "Unrelated temperature"})], 4)
        summary = inspect_session(self.path, include_statistics=True, query="label:selected")
        row, = summary.statistics
        self.assertEqual(row["label"], "Selected temperature")
        self.assertEqual(row["samples"], 1)
        self.assertEqual(row["covered_seconds"], 2.0)
        self.assertEqual(row["time_weighted_mean"], 10.0)
        # Filtering analysis does not rewrite the recording's final snapshot.
        self.assertEqual(summary.last_snapshot.readings["cpu:temp"].label, "Unrelated temperature")

    def test_nonfresh_matching_payload_cannot_reenter_an_excluded_interval(self):
        self.write([(0, 10.0, True, {"label": "Selected temperature"}),
                    (1, 20.0, True, {"label": "Unrelated temperature"}),
                    (2, 999.0, False, {"label": "Selected temperature"}),
                    (3, 30.0, True, {"label": "Selected temperature"})], 4)
        row, = inspect_session(self.path, include_statistics=True, query="label:selected").statistics
        self.assertEqual(row["samples"], 2)
        self.assertEqual(row["covered_seconds"], 2.0)
        self.assertEqual(row["time_weighted_mean"], 20.0)
        self.assertEqual(row["observed_maximum"], 30.0)

    def test_summary_records_analysis_selection_separately_from_capture_policy(self):
        self.write([(0, 20.0, True, {}), (1, 68.0, True, {"unit": "°F"})], 2)
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(["--replay", str(self.path), "--summary", "--json",
                           "--filter", "kind:temperature", "--sensor", "cpu:temp", "--sensor", "cpu:temp"])
        document = json.loads(output.getvalue())
        self.assertEqual(result, 0)
        self.assertEqual(document["capture_selection"], {"query": "", "keys": []})
        self.assertEqual(document["analysis_selection"], {"query": "kind:temperature", "keys": ["cpu:temp"]})
        self.assertEqual((document["distinct_readings"], document["selected_readings"], document["selected_series"]), (1, 1, 2))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--replay", str(self.path), "--summary", "--filter", "kind:power"]), 0)
        self.assertIn("Analysed: 0 readings", output.getvalue())
        self.assertIn("No fresh readings matched", output.getvalue())

    def test_statistics_bound_separate_series_even_if_one_key_changes_units_repeatedly(self):
        self.write([(index, 10.0, True, {"unit": f"unit{index}"}) for index in range(3)], 3)
        with patch("hwinfo_term.session_stats.MAX_READING_COUNT", 2), self.assertRaisesRegex(SessionError, "series"):
            self.stats()

    def test_stale_and_fresh_flags_cannot_disagree(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(Snapshot(1, {self.reading.key: self.reading}), 0.0, 1_700_000_000.0, "stale", True)
        with self.assertRaisesRegex(SessionError, "stale observation"):
            self.stats()


if __name__ == "__main__":
    unittest.main()
