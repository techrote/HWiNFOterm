"""Playback controls preserve recorded time under pauses and rate changes."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.model import TelemetryStore
from hwinfo_term.sessions import ReplayThread, SessionError, SessionWriter


class ReplayControlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "recording.jsonl"
        self.origin = 1_700_000_000.0
        self.key = "1:0:1"
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 20.0, created_at=self.origin) as writer:
            for token, elapsed in enumerate((0.0, 10.0, 20.0), start=1):
                row = Reading(self.key, 1, 0, 1, "CPU", "Temperature", "°C", "temperature", 50.0 + token, None, None, None)
                writer.snapshot(Snapshot(token, {row.key: row}), elapsed, self.origin + elapsed, "connected", True)
            writer.finish(21.0, "complete")

    def test_pause_and_rate_changes_preserve_history_age_and_exact_cursor(self):
        now = [0.0]
        phase = ["initial"]
        store = TelemetryStore()
        runner = ReplayThread(store, self.path)

        def updated():
            # Reentrant observer reads and controls must not deadlock against
            # TelemetryStore's lock or rewrite an already recorded sample.
            _, status = store.snapshot()
            if status.sample_count == 1 and phase[0] == "initial":
                phase[0] = "paused"
                runner.set_paused(True)
            elif status.sample_count == 2 and phase[0] == "resumed":
                phase[0] = "slowed"
                before = runner.position
                runner.set_speed(0.5)
                self.assertEqual(runner.position, before)

        runner.on_update = updated

        class Wait:
            def wait(inner, delay):
                if phase[0] == "paused":
                    age, position, history = store.source_age(), runner.position, store.history_for(self.key)
                    now[0] += 3600.0
                    self.assertEqual(runner.position, position)
                    self.assertEqual(store.source_age(), age)
                    self.assertEqual(store.history_for(self.key), history)
                    runner.set_speed(4.0)
                    self.assertEqual(runner.position, position)
                    phase[0] = "resumed"
                    self.assertFalse(runner.toggle_pause())
                else:
                    now[0] += delay
                return False

        runner.stop_event = Wait()
        with patch("hwinfo_term.sessions.time.monotonic", side_effect=lambda: now[0]), patch.object(runner.thread, "start", runner._run):
            runner.start()
            self.assertTrue(runner.finished)
            self.assertFalse(runner.paused)
            self.assertEqual(runner.position, 21.0)
            self.assertEqual(store.source_age(), 1.0)
            self.assertEqual(store.history_for(self.key), [(self.origin + offset, 51.0 + index) for index, offset in enumerate((0.0, 10.0, 20.0))])
            self.assertAlmostEqual(now[0], 3600.0 + 10.0 / 4.0 + 11.0 / 0.5)
            # An ended recording remains a stable review surface.
            self.assertFalse(runner.set_paused(True))
            runner.set_speed(100.0)
            now[0] += 100.0
            self.assertEqual(runner.position, 21.0)
            self.assertEqual(store.source_age(), 1.0)

    def test_pause_before_start_blocks_even_the_first_event_and_stop_is_prompt(self):
        store = TelemetryStore()
        runner = ReplayThread(store, self.path, speed=100.0)
        self.addCleanup(runner.stop)
        runner.set_paused(True)
        observed_wait = threading.Event()
        original_wait = runner.stop_event.wait

        def waiting(delay):
            observed_wait.set()
            return original_wait(delay)

        with patch.object(runner.stop_event, "wait", side_effect=waiting):
            runner.start()
            self.assertTrue(observed_wait.wait(timeout=2.0))
            self.assertEqual(store.snapshot()[0], {})
            self.assertEqual(runner.position, 0.0)
            runner.stop()
        self.assertFalse(runner.thread.is_alive())
        self.assertFalse(runner.finished)

    def test_update_observer_can_stop_its_own_worker_without_joining_itself(self):
        store = TelemetryStore()
        runner = ReplayThread(store, self.path, speed=100.0)
        self.addCleanup(runner.stop)
        runner.on_update = runner.stop
        runner.start()
        runner.thread.join(timeout=2.0)
        self.assertFalse(runner.thread.is_alive())
        rows, status = store.snapshot()
        self.assertEqual(len(rows), 1)
        self.assertEqual(status.sample_count, 1)
        self.assertIsNone(status.notification_error)

    def test_invalid_controls_leave_the_current_rate_and_pause_state_intact(self):
        runner = ReplayThread(TelemetryStore(), self.path)
        for value in (True, False, None, "2", 0.0, 101.0, float("nan"), float("inf")):
            with self.subTest(speed=value), self.assertRaises(SessionError):
                runner.set_speed(value)
        with self.assertRaises(ValueError):
            runner.set_paused(1)
        self.assertEqual(runner.speed, 1.0)
        self.assertFalse(runner.paused)


if __name__ == "__main__":
    unittest.main()
