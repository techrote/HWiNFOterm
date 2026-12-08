"""Large observations obey byte limits before materializing their whole JSON."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term import sessions
from hwinfo_term.hwinfo import Reading, Snapshot


class RecordingEncodingBudgetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-encoding-budget-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "capture.jsonl"
        self.row = Reading("cpu", 1, 0, 1, "CPU 温度", "Package 🔥\t", "°C", "temperature",
                           -0.0, -1e308, 1e308, 5e-324)

    def frame(self, count):
        readings = [replace(self.row, key=f"cpu:{index}", reading_id=index) for index in range(count)]
        return Snapshot(1, {row.key: row for row in readings})

    def writer(self, **kwargs):
        return sessions.SessionWriter(self.path, "HWiNFO-SM2", 1, 5, created_at=1700000000, **kwargs)

    def document(self, frame):
        document = sessions.snapshot_document(frame, "HWiNFO-SM2", 1700000001)
        document.pop("provider")
        document.update(type="snapshot", elapsed=1, state="connected", fresh=True)
        return document

    def test_large_record_matches_original_ascii_wire_bytes_and_roundtrips(self):
        frame = self.frame(12000)
        document = self.document(frame)
        expected = json.dumps(document, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        with self.writer(max_bytes=8 * 1024**2) as writer:
            self.assertEqual(writer._encode(document), expected)
            writer.write(document)
            writer.finish(2, "complete")
            self.assertEqual(writer.bytes_written, self.path.stat().st_size)
        summary = sessions.inspect_session(self.path)
        self.assertTrue(summary.complete)
        self.assertEqual(summary.last_snapshot, frame)
        self.assertIn(b"\\ud83d\\udd25", self.path.read_bytes())

    def test_size_refusal_stops_before_consuming_the_entire_large_catalogue(self):
        row = sessions.reading_document(self.row)
        visited = []

        class GuardedRows(list):
            def __iter__(self):
                for index in range(12000):
                    if index >= 10:
                        raise AssertionError("Encoder consumed omitted catalogue tail")
                    visited.append(index)
                    yield dict(row, key=f"cpu:{index}")

        document = self.document(self.frame(1))
        document["readings"] = GuardedRows([None] * 12000)
        with self.writer(max_bytes=1024) as writer:
            before = self.path.read_bytes()
            with self.assertRaises(sessions._RecordingLimitReached):
                writer.write(document)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(writer.progress.snapshots, 0)
            writer.finish(0, "size")
        self.assertTrue(visited)
        self.assertLess(len(visited), 10)
        summary = sessions.inspect_session(self.path)
        self.assertTrue(summary.complete)
        self.assertEqual((summary.snapshots, summary.reason), (0, "size"))

    def test_expanded_labels_in_a_small_catalogue_use_bounded_encoding(self):
        frame = self.frame(288)
        frame = Snapshot(frame.poll_time, {key: replace(row, label="🔥" * 4096) for key, row in frame.readings.items()})
        with self.writer(max_bytes=1024) as writer:
            before = self.path.read_bytes()
            with patch("hwinfo_term.sessions.json.dumps", side_effect=AssertionError("Unbounded string encoding")):
                with self.assertRaises(sessions._RecordingLimitReached):
                    writer.snapshot(frame, 1, 1700000001, "connected", True)
            self.assertEqual(self.path.read_bytes(), before)
            writer.finish(0, "size")
        self.assertTrue(sessions.inspect_session(self.path).complete)

    def test_file_budget_still_precedes_line_limit_without_retaining_overlong_text(self):
        document = self.document(self.frame(12000))
        for budget, expected in ((1024, sessions._RecordingLimitReached), (8 * 1024**2, sessions.SessionError), (None, sessions.SessionError)):
            with self.subTest(budget=budget):
                writer = self.writer(max_bytes=budget)
                with patch("hwinfo_term.sessions.MAX_LINE_BYTES", 400):
                    with self.assertRaises(expected) as caught:
                        writer._encode(document)
                self.assertIs(type(caught.exception), expected)
        self.assertFalse(self.path.exists())

    def test_large_selection_header_refuses_budget_before_creating_output(self):
        keys = tuple(f"sensor:{index}:🔥" for index in range(3000))
        with self.assertRaises(sessions._RecordingLimitReached):
            with self.writer(max_bytes=1024, keys=keys):
                self.fail("Oversized header should not be published")
        self.assertFalse(self.path.exists())

    def test_nonfinite_tail_in_a_record_that_fits_cannot_publish_partial_output(self):
        frame = self.frame(12000)
        document = self.document(frame)
        document["readings"][-1]["value"] = float("nan")
        with self.writer(max_bytes=8 * 1024**2) as writer:
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                writer.write(document)
            self.assertEqual(self.path.read_bytes(), before)
            writer.finish(0, "interrupted")
        self.assertTrue(sessions.inspect_session(self.path).complete)

    def test_interrupted_incremental_encoding_leaves_a_finalizable_prefix(self):
        frame = self.frame(12000)
        original = json.JSONEncoder.iterencode

        def interrupted(encoder, document, *args, **kwargs):
            for index, piece in enumerate(original(encoder, document, *args, **kwargs)):
                if index == 20:
                    raise KeyboardInterrupt
                yield piece

        with self.writer() as writer:
            before = self.path.read_bytes()
            with patch.object(json.JSONEncoder, "iterencode", interrupted):
                with self.assertRaises(KeyboardInterrupt):
                    writer.snapshot(frame, 1, 1700000001, "connected", True)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertFalse(writer._pending_write)
            writer.finish(0, "interrupted")
        summary = sessions.inspect_session(self.path)
        self.assertEqual((summary.complete, summary.reason, summary.snapshots), (True, "interrupted", 0))


if __name__ == "__main__":
    unittest.main()
