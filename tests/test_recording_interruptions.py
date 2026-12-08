"""Independent interruption witnesses at recording commit boundaries."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term import sessions
from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot


class InterruptingFile:
    """Interrupt one physical record write without bypassing writer recovery."""

    def __init__(self, stream, kind, occurrence=1, *, advance=lambda: None, fail_rollback=False):
        self.stream = stream
        self.kind = kind
        self.occurrence = occurrence
        self.advance = advance
        self.fail_rollback = fail_rollback
        self.matches = 0
        self.interrupted = False

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, data):
        document = json.loads(data if isinstance(data, str) else bytes(data))
        if document["type"] == self.kind:
            self.matches += 1
            if self.matches == self.occurrence:
                self.interrupted = True
                self.stream.write(data[:max(1, len(data) // 2)])
                self.stream.flush()
                self.advance()
                raise KeyboardInterrupt
        return self.stream.write(data)

    def truncate(self, *args):
        if self.interrupted and self.fail_rollback:
            raise OSError("rollback refused by test storage")
        return self.stream.truncate(*args)


class RecordingInterruptionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-interrupt-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "capture.jsonl"
        self.elapsed = 0.0
        self.sequence = 0
        self.row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 1.0, None, None, None)
        for name, function in (("monotonic", lambda: self.elapsed),
                               ("time", lambda: 1_700_000_000.0 + self.elapsed),
                               ("sleep", self.advance)):
            patcher = patch(f"hwinfo_term.sessions.time.{name}", side_effect=function)
            patcher.start()
            self.addCleanup(patcher.stop)

    def advance(self, seconds):
        self.elapsed += seconds

    def read(self):
        self.sequence += 1
        return Snapshot(self.sequence, {"cpu": replace(self.row, value=float(self.sequence))})

    def capture(self, read=None, **options):
        return sessions.capture_session(self.path, read or self.read, interval=0.25, samples=3, **options)

    def interrupt_file(self, kind, occurrence=1, **options):
        original = sessions.SessionWriter.__enter__

        def enter(writer):
            result = original(writer)
            writer.file = InterruptingFile(writer.file, kind, occurrence, **options)
            return result

        return patch.object(sessions.SessionWriter, "__enter__", enter)

    def assert_completed(self, result, *, snapshots, fresh, errors, recorded_elapsed):
        summary = sessions.inspect_session(self.path, include_statistics=True)
        self.assertTrue(summary.complete)
        self.assertEqual((result.reason, summary.reason), ("interrupted", "interrupted"))
        self.assertEqual((result.snapshots, result.fresh_samples, result.errors), (snapshots, fresh, errors))
        self.assertEqual((summary.snapshots, summary.fresh_samples, summary.errors), (snapshots, fresh, errors))
        self.assertEqual((result.recorded_elapsed, summary.elapsed), (recorded_elapsed, recorded_elapsed))
        self.assertEqual(result.elapsed, self.elapsed)
        self.assertEqual(result.bytes_written, self.path.stat().st_size)
        documents = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        self.assertEqual(sum(document["type"] == "end" for document in documents), 1)
        self.assertEqual(documents[-1]["type"], "end")
        return summary

    def test_partial_snapshot_write_is_rolled_back_before_the_interrupted_end(self):
        with self.interrupt_file("snapshot", 2, advance=lambda: self.advance(2.0)):
            result = self.capture()
        summary = self.assert_completed(result, snapshots=1, fresh=1, errors=0, recorded_elapsed=0.0)
        self.assertEqual((result.attempts, result.elapsed), (2, 2.25))
        self.assertEqual(summary.last_snapshot.readings["cpu"].value, 1.0)
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.0)

    def test_first_interrupt_while_marking_write_pending_enters_the_rollback_scope(self):
        interrupted = False

        def interrupt_pending(writer, name, value):
            nonlocal interrupted
            object.__setattr__(writer, name, value)
            # Model an asynchronous interrupt immediately after the ordinary
            # attribute assignment, before the first physical byte is written.
            if name == "_pending_write" and value is True and not interrupted and writer.progress.snapshots == 1:
                interrupted = True
                raise KeyboardInterrupt

        with patch.object(sessions.SessionWriter, "__setattr__", new=interrupt_pending):
            result = self.capture()
        self.assertTrue(interrupted)
        self.assert_completed(result, snapshots=1, fresh=1, errors=0, recorded_elapsed=0.0)
        self.assertEqual((result.attempts, result.elapsed), (2, 0.25))

    def test_second_interrupt_before_rollback_keeps_the_pending_guard_latched(self):
        interrupts = 0

        def interrupt_pending(writer, name, value):
            nonlocal interrupts
            object.__setattr__(writer, name, value)
            if name == "_pending_write" and value is True and interrupts < 2 and writer.progress.snapshots == 1:
                interrupts += 1
                raise KeyboardInterrupt

        with patch.object(sessions.SessionWriter, "__setattr__", new=interrupt_pending):
            with self.assertRaisesRegex(OSError, "incomplete; cannot append"):
                self.capture()
        self.assertEqual(interrupts, 2)
        self.assertNotIn(b'"type":"end"', self.path.read_bytes())
        summary = sessions.inspect_session(self.path)
        self.assertFalse(summary.complete)
        self.assertEqual(summary.snapshots, 1)

    def test_completed_snapshot_before_caller_interrupt_is_counted_once(self):
        original = sessions.SessionWriter.snapshot

        def snapshot(writer, frame, *args, **kwargs):
            original(writer, frame, *args, **kwargs)
            if frame.poll_time == 2:
                raise KeyboardInterrupt

        with patch.object(sessions.SessionWriter, "snapshot", snapshot):
            result = self.capture()
        summary = self.assert_completed(result, snapshots=2, fresh=2, errors=0, recorded_elapsed=0.25)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(summary.last_snapshot.readings["cpu"].value, 2.0)
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.25)

    def test_completed_error_before_caller_interrupt_is_counted_once(self):
        original = sessions.SessionWriter.error

        def error(writer, *args, **kwargs):
            original(writer, *args, **kwargs)
            raise KeyboardInterrupt

        def read():
            if self.sequence:
                raise SharedMemoryError("publisher stopped")
            return self.read()

        with patch.object(sessions.SessionWriter, "error", error):
            result = self.capture(read)
        summary = self.assert_completed(result, snapshots=1, fresh=1, errors=1, recorded_elapsed=0.25)
        self.assertEqual((result.attempts, summary.last_state), (2, "unavailable"))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.25)

    def test_serialization_interrupt_clips_coverage_to_the_last_committed_event(self):
        original = sessions.snapshot_document

        def document(frame, *args, **kwargs):
            if frame.poll_time == 2:
                self.advance(7.0)
                raise KeyboardInterrupt
            return original(frame, *args, **kwargs)

        with patch.object(sessions, "snapshot_document", document):
            result = self.capture()
        summary = self.assert_completed(result, snapshots=1, fresh=1, errors=0, recorded_elapsed=0.0)
        self.assertEqual(result.elapsed, 7.25)
        self.assertEqual((summary.last_state, summary.source_age_seconds), ("connected", 0.0))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.0)

    def test_rollback_failure_propagates_instead_of_reporting_completed_capture(self):
        with self.interrupt_file("snapshot", 2, fail_rollback=True):
            with self.assertRaises(OSError):
                self.capture()
        contents = self.path.read_bytes()
        self.assertNotIn(b'"type":"end"', contents)
        with self.assertRaises(sessions.SessionError):
            sessions.inspect_session(self.path)

    def test_first_observation_interrupt_leaves_only_header_and_a_valid_end(self):
        with self.interrupt_file("snapshot", advance=lambda: self.advance(1.0)):
            result = self.capture()
        summary = self.assert_completed(result, snapshots=0, fresh=0, errors=0, recorded_elapsed=0.0)
        self.assertEqual((result.attempts, result.elapsed), (1, 1.0))
        self.assertEqual((summary.last_state, summary.last_snapshot, summary.statistics), ("empty", None, []))

    def test_first_end_write_interrupt_is_rolled_back_and_retried_once(self):
        with self.interrupt_file("end", advance=lambda: self.advance(1.0)):
            result = self.capture(max_bytes=4096)
        self.assert_completed(result, snapshots=3, fresh=3, errors=0, recorded_elapsed=0.5)
        self.assertEqual((result.attempts, result.elapsed), (3, 1.5))
        self.assertLessEqual(result.bytes_written, 4096)

    def test_interrupt_after_committed_end_does_not_append_another_end(self):
        original = sessions.SessionWriter.finish

        def finish(writer, *args, **kwargs):
            original(writer, *args, **kwargs)
            raise KeyboardInterrupt

        with patch.object(sessions.SessionWriter, "finish", finish):
            result = self.capture()
        summary = sessions.inspect_session(self.path)
        self.assertEqual((result.reason, summary.reason), ("samples", "samples"))
        self.assertEqual((result.snapshots, result.fresh_samples, result.errors), (3, 3, 0))
        self.assertEqual(result.bytes_written, self.path.stat().st_size)
        self.assertEqual((result.recorded_elapsed, summary.elapsed), (0.5, 0.5))
        self.assertTrue(summary.complete)
        documents = [json.loads(line) for line in self.path.read_bytes().splitlines()]
        self.assertEqual(sum(document["type"] == "end" for document in documents), 1)


if __name__ == "__main__":
    unittest.main()
