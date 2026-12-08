"""Whole-record size budgets and retained capture-selection provenance."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.cli import main
from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.sessions import MAX_RECORDING_BYTES, SessionError, SessionReader, SessionWriter, capture_session, inspect_session


class RecordingLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "capture.jsonl"
        self.elapsed = 0.0
        self.sequence = 0
        for name, function in (("monotonic", lambda: self.elapsed), ("time", lambda: 1_700_000_000.0 + self.elapsed), ("sleep", self.advance)):
            patcher = patch(f"hwinfo_term.sessions.time.{name}", side_effect=function)
            patcher.start()
            self.addCleanup(patcher.stop)

    def advance(self, seconds):
        self.elapsed += seconds

    def read(self):
        self.sequence += 1
        return demo_snapshot(self.sequence, now=1_700_000_000.0 + self.elapsed)

    def test_each_budget_ends_at_a_complete_record_within_the_exact_byte_bound(self):
        for budget in (1024, 2048, 4096, 8192):
            with self.subTest(budget=budget):
                path = self.directory / f"{budget}.jsonl"
                result = capture_session(path, self.read, provider="simulated-demo", interval=0.25, max_bytes=budget)
                contents = path.read_bytes()
                self.assertLessEqual(len(contents), budget)
                self.assertEqual(result.bytes_written, len(contents))
                self.assertEqual(result.reason, "size")
                summary = inspect_session(path)
                self.assertTrue(summary.complete)
                self.assertEqual(summary.reason, "size")
                self.assertEqual(summary.snapshots, result.snapshots)
                self.assertEqual(summary.header.max_bytes, budget)
                # Version1 readers that do not understand the optional limit
                # extension still recognize a valid completed recording.
                last = json.loads(contents.splitlines()[-1])
                self.assertEqual((last["reason"], last["limit"]), ("complete", "size"))

    def test_outage_records_use_the_same_budget_and_leave_room_for_the_end(self):
        read = Mock(side_effect=SharedMemoryError("Disconnected · " * 100))
        result = capture_session(self.path, read, interval=0.25, max_bytes=4096)
        summary = inspect_session(self.path)
        self.assertGreater(result.errors, 0)
        self.assertEqual(summary.errors, result.errors)
        self.assertEqual(summary.snapshots, 0)
        self.assertTrue(summary.complete)
        self.assertEqual(summary.reason, "size")
        self.assertLessEqual(self.path.stat().st_size, 4096)

    def test_sample_and_duration_bounds_can_finish_before_the_size_budget(self):
        for options, reason in (({"samples": 1}, "samples"), ({"duration": 0.3}, "duration")):
            with self.subTest(reason=reason):
                path = self.directory / f"{reason}.jsonl"
                result = capture_session(path, self.read, interval=0.25, max_bytes=16_384, **options)
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.recorded_elapsed, result.elapsed)
                self.assertEqual(inspect_session(path).reason, reason)
                self.assertNotIn("limit", json.loads(path.read_bytes().splitlines()[-1]))

    def test_size_stop_does_not_extend_coverage_through_a_discarded_observation(self):
        reading = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 70.0, 50.0, 90.0, 65.0)
        for omitted in (Snapshot(2, {"cpu": replace(reading, value=None)}), Snapshot(2, {"cpu": reading}), SharedMemoryError("offline " * 500)):
            with self.subTest(omitted=type(omitted).__name__):
                self.elapsed = 0.0
                path = self.directory / f"prefix-{len(list(self.directory.iterdir()))}.jsonl"
                observations = iter((Snapshot(1, {"cpu": reading}), omitted))

                def read():
                    self.advance(1.0)
                    result = next(observations)
                    if isinstance(result, Exception):
                        raise result
                    return result

                result = capture_session(path, read, interval=0.25, max_bytes=1024)
                summary = inspect_session(path, include_statistics=True)
                self.assertEqual((result.attempts, result.snapshots, result.reason), (2, 1, "size"))
                self.assertEqual(result.recorded_elapsed, 1.0)
                self.assertEqual(summary.elapsed, 1.0)
                self.assertGreater(result.elapsed, summary.elapsed)
                self.assertEqual(summary.statistics[0]["covered_seconds"], 0.0)
                self.assertEqual(summary.statistics[0]["samples"], 1)
                self.assertEqual(summary.source_age_seconds, 0.0)

    def test_first_observation_too_large_leaves_a_zero_duration_completed_prefix(self):
        def read():
            self.advance(2.0)
            return self.read()

        result = capture_session(self.path, read, interval=0.25, max_bytes=1024)
        summary = inspect_session(self.path, include_statistics=True)
        self.assertEqual((result.elapsed, result.recorded_elapsed), (2.0, 0.0))
        self.assertEqual((summary.snapshots, summary.elapsed, summary.reason), (0, 0.0, "size"))
        self.assertTrue(summary.complete)
        self.assertEqual(summary.statistics, [])

    def test_file_budget_stops_cleanly_before_an_oversized_record_is_serialized_to_disk(self):
        # A file budget smaller than the reader's per-line limit still takes
        # precedence when the next observation exceeds both limits.
        with patch("hwinfo_term.sessions.MAX_LINE_BYTES", 1024):
            result = capture_session(self.path, self.read, max_bytes=1024)
            summary = inspect_session(self.path)
        self.assertEqual(result.reason, "size")
        self.assertTrue(summary.complete)
        self.assertEqual(summary.snapshots, 0)

    def test_invalid_capture_timing_is_rejected_before_creating_a_file_or_reading(self):
        cases = ({"stale_after": value} for value in (0.1, 121, True, float("nan"), "5", None))
        for options in cases:
            with self.subTest(options=options):
                read = Mock()
                with self.assertRaises(SessionError):
                    capture_session(self.path, read, samples=1, **options)
                read.assert_not_called()
                self.assertFalse(self.path.exists())

    def test_writer_metadata_always_satisfies_its_readers_timing_and_date_contract(self):
        path = self.directory / "new-directory" / "capture.jsonl"
        invalid = (
            {"poll_interval": 0.1}, {"poll_interval": 6}, {"poll_interval": True},
            {"stale_after": 0.5}, {"stale_after": 121}, {"stale_after": float("nan")},
            {"created_at": 1e300}, {"created_at": False}, {"created_at": "today"},
        )
        for change in invalid:
            options = dict(poll_interval=1.0, stale_after=5.0, created_at=1_700_000_000.0)
            options.update(change)
            with self.subTest(change=change), self.assertRaises(SessionError):
                with SessionWriter(path, "HWiNFO-SM2", **options):
                    self.fail("invalid metadata must not open a recording")
            self.assertFalse(path.parent.exists())
        for interval, stale in ((0.25, 1.0), (5.0, 120.0)):
            valid = self.directory / f"valid-{interval}.jsonl"
            with SessionWriter(valid, "HWiNFO-SM2", interval, stale) as writer:
                writer.finish(0.0, "complete")
            header = inspect_session(valid).header
            self.assertEqual((header.poll_interval, header.stale_after), (interval, stale))

    def test_interruption_keeps_a_valid_end_record_inside_the_size_budget(self):
        with patch("hwinfo_term.sessions.time.sleep", side_effect=KeyboardInterrupt):
            result = capture_session(self.path, self.read, interval=0.25, max_bytes=4096)
        self.assertEqual(result.reason, "interrupted")
        self.assertTrue(inspect_session(self.path).complete)
        self.assertLessEqual(self.path.stat().st_size, 4096)

    def test_header_too_large_for_budget_fails_before_creating_output_or_reading_source(self):
        path = self.directory / "new-directory" / "capture.jsonl"
        read = Mock(side_effect=AssertionError("provider must not be called"))
        with self.assertRaises(SessionError):
            capture_session(path, read, query="x" * 4096, max_bytes=1024)
        self.assertFalse(path.parent.exists())
        read.assert_not_called()

    def test_invalid_budget_fails_before_any_file_or_provider_action(self):
        for budget in (True, False, -1, 0, 1023, 1024.0, MAX_RECORDING_BYTES + 1):
            with self.subTest(budget=budget):
                read = Mock()
                with self.assertRaises(SessionError):
                    capture_session(self.path, read, max_bytes=budget)
                self.assertFalse(self.path.exists())
                read.assert_not_called()

    def test_capture_selection_is_preserved_even_when_no_reading_matches(self):
        query = 'sensor:"不存在" kind:temperature'
        keys = ("demo:cpu_temp", "demo:cpu_temp", "demo:gpu_temp")
        capture_session(self.path, self.read, samples=1, query=query, keys=keys, max_bytes=4096)
        summary = inspect_session(self.path)
        self.assertEqual(summary.header.selection_query, query)
        self.assertEqual(summary.header.selection_keys, ("demo:cpu_temp", "demo:gpu_temp"))
        self.assertEqual(summary.last_snapshot.readings, {})
        for option in ("--summary", "--doctor"):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--replay", str(self.path), option, "--json"]), 0)
            document = json.loads(output.getvalue())
            if option == "--doctor":
                document = document["source"]
            self.assertEqual(document["capture_selection"]["query"], query)
            self.assertEqual(document["recording_max_bytes"], 4096)

    def test_old_headers_without_selection_or_budget_remain_readable(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.finish(0.0, "complete")
        documents = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        documents[0].pop("selection")
        self.path.write_text("\n".join(json.dumps(document) for document in documents) + "\n", encoding="utf-8")
        with SessionReader(self.path) as reader:
            self.assertEqual(reader.header.selection_query, "")
            self.assertEqual(reader.header.selection_keys, ())
            self.assertIsNone(reader.header.max_bytes)
            self.assertFalse(reader.header.selection_known)
            self.assertIsNone(reader.header.capture_selection)
            self.assertEqual(len(list(reader)), 1)
        for option in ("--summary", "--doctor"):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["--replay", str(self.path), option, "--json"]), 0)
            document = json.loads(output.getvalue())
            self.assertIsNone((document["source"] if option == "--doctor" else document)["capture_selection"])

    def test_new_unfiltered_capture_records_an_explicit_all_readings_selection(self):
        capture_session(self.path, self.read, samples=1)
        header = inspect_session(self.path).header
        self.assertTrue(header.selection_known)
        self.assertEqual(header.capture_selection, {"query": "", "keys": []})

    def test_malformed_optional_metadata_and_inconsistent_end_limits_are_rejected(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.finish(0.0, "complete")
        original = self.path.read_bytes()
        changes = [
            (0, {"max_bytes": True}), (0, {"max_bytes": 1}), (0, {"selection": None}),
            (0, {"selection": {"query": []}}), (0, {"selection": {"keys": "cpu"}}),
            (0, {"selection": {"keys": [None]}}), (0, {"selection": {"query": "\ud800"}}),
            (1, {"limit": []}), (1, {"limit": "invented"}), (1, {"limit": "size", "reason": "samples"}),
        ]
        for index, change in changes:
            with self.subTest(change=change):
                documents = [json.loads(line) for line in original.splitlines()]
                documents[index].update(change)
                self.path.write_text("\n".join(json.dumps(document) for document in documents) + "\n", encoding="utf-8")
                with self.assertRaises(SessionError):
                    inspect_session(self.path)

    def test_cli_rejects_size_budget_without_recording_before_side_effects(self):
        for arguments in (["--max-size-mib", "1"], ["--record", str(self.path), "--max-size-mib", "0"],
                          ["--record", str(self.path), "--max-size-mib", "1048577"]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                main(arguments)
            self.assertEqual(caught.exception.code, 2)
            self.assertFalse(self.path.exists())

    def test_cli_converts_mib_to_bytes_and_prints_the_actual_written_size(self):
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["--demo", "--record", str(self.path), "--samples", "1", "--max-size-mib", "1"]), 0)
        summary = inspect_session(self.path)
        self.assertEqual(summary.header.max_bytes, 1024**2)
        self.assertIn(f"{self.path.stat().st_size:,} bytes", error.getvalue())


if __name__ == "__main__":
    unittest.main()
