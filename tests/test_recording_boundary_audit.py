"""Independent witnesses for serialization delays and the exact EOF allowance."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hwinfo_term import sessions
from hwinfo_term.hwinfo import Reading, Snapshot


class RecordingBoundaryAuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-record-boundary-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.elapsed = 0.0
        self.sequence = 0
        self.row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 50.0, None, None, None)

    def sleep(self, seconds):
        self.elapsed += seconds

    def capture(self, path, read, **options):
        with patch("hwinfo_term.sessions.time.monotonic", side_effect=lambda: self.elapsed), patch(
            "hwinfo_term.sessions.time.time", side_effect=lambda: 1_700_000_000.0 + self.elapsed
        ), patch("hwinfo_term.sessions.time.sleep", side_effect=self.sleep):
            return sessions.capture_session(path, read, interval=0.25, max_bytes=1024, **options)

    def test_slow_serialization_of_a_discarded_frame_does_not_age_the_stored_prefix(self):
        path = self.directory / "slow.jsonl"
        original = sessions.snapshot_document
        documents = 0

        def read():
            self.sequence += 1
            return Snapshot(self.sequence, {self.row.key: self.row})

        def slow_document(*args):
            nonlocal documents
            documents += 1
            if documents == 2:
                self.elapsed += 7.0  # Exceeds the source's stale timeout.
            return original(*args)

        with patch("hwinfo_term.sessions.snapshot_document", side_effect=slow_document):
            result = self.capture(path, read)
        summary = sessions.inspect_session(path, include_statistics=True)
        self.assertEqual((result.reason, result.snapshots, result.attempts), ("size", 1, 2))
        self.assertEqual(result.elapsed, 7.25)
        self.assertEqual((result.recorded_elapsed, summary.elapsed, summary.source_age_seconds), (0.0, 0.0, 0.0))
        self.assertEqual(summary.last_state, "connected")
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.0)
        self.assertEqual(result.bytes_written, path.stat().st_size)

    def test_filtered_empty_frames_still_preserve_freshness_and_the_last_written_boundary(self):
        path = self.directory / "empty.jsonl"

        def read():
            self.sequence += 1
            # Fresh source observations can become identical empty filtered
            # payloads; their recorded freshness must still be respected.
            return Snapshot(self.sequence, {self.row.key: self.row})

        result = self.capture(path, read, query="sensor:never-matches")
        summary = sessions.inspect_session(path, include_statistics=True)
        self.assertGreater(result.snapshots, 1)
        self.assertEqual(summary.fresh_samples, result.snapshots)
        self.assertEqual(summary.last_snapshot.readings, {})
        self.assertEqual(summary.statistics, [])
        self.assertEqual(summary.source_age_seconds, 0.0)
        self.assertEqual(summary.elapsed, (result.snapshots - 1) * 0.25)
        self.assertEqual(result.recorded_elapsed, summary.elapsed)
        self.assertGreater(result.elapsed, result.recorded_elapsed)
        self.assertEqual(summary.header.capture_selection, {"query": "sensor:never-matches", "keys": []})

    def test_exact_reserved_boundary_fits_every_end_reason_with_ascii_encoded_unicode(self):
        for reason in ("complete", "samples", "duration", "interrupted", "size"):
            with self.subTest(reason=reason):
                path = self.directory / f"reserve-{reason}.jsonl"
                with patch("hwinfo_term.sessions.time.time", return_value=4_102_444_800.123456):
                    with sessions.SessionWriter(path, "HWiNFO-SM2", 0.25, 5.0, created_at=1_700_000_000.0,
                                                max_bytes=1024, query="label:🔥") as writer:
                        document = {"type": "error", "elapsed": 0.0, "observed_at": 1_700_000_000.0, "message": "🔥"}
                        base_size = len((json.dumps(document, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8"))
                        filler = 1024 - sessions.END_RECORD_RESERVE_BYTES - writer.bytes_written - base_size
                        self.assertGreaterEqual(filler, 0)
                        writer.error("🔥" + "x" * filler, 0.0, 1_700_000_000.0)
                        self.assertEqual(writer.bytes_written, 1024 - sessions.END_RECORD_RESERVE_BYTES)
                        writer.finish(1_234_567_890.1234567, reason)
                        byte_count = writer.bytes_written
                contents = path.read_bytes()
                self.assertEqual(len(contents), byte_count)
                self.assertLessEqual(len(contents), 1024)
                self.assertTrue(contents.isascii())
                self.assertLessEqual(len(contents.splitlines(keepends=True)[-1]), sessions.END_RECORD_RESERVE_BYTES)
                summary = sessions.inspect_session(path)
                self.assertTrue(summary.complete)
                self.assertEqual(summary.reason, reason)


if __name__ == "__main__":
    unittest.main()
