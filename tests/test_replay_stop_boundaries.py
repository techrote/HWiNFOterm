"""Stopping replay must not publish a later parser outcome or EOF state."""

import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.model import TelemetryStore
from hwinfo_term.sessions import ReplayThread, SessionReader, SessionWriter


class ReplayStopBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-replay-stop-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "capture.jsonl"
        self.origin = 1_700_000_000.0
        self.row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 50.0, None, None, None)

    def record(self, *, end=False, malformed=False):
        with SessionWriter(self.path, "HWiNFO-SM2", 0.25, 5.0, created_at=self.origin) as writer:
            writer.snapshot(Snapshot(1, {"cpu": self.row}), 0.0, self.origin, "connected", True)
            if end:
                writer.finish(0.0, "complete")
        if malformed:
            with self.path.open("ab") as output:
                output.write(b"{not-json}\n")

    def runner(self):
        store = TelemetryStore()
        runner = ReplayThread(store, self.path, speed=100.0)
        self.addCleanup(runner.stop)
        return store, runner

    def assert_stopped(self, store, runner, notifications, expected=1):
        self.assertFalse(runner.thread.is_alive())
        self.assertFalse(runner.finished)
        self.assertIsNone(runner.info.complete)
        self.assertEqual(runner.info.end_reason, "")
        self.assertEqual(len(notifications), expected)
        rows, status = store.snapshot()
        self.assertEqual((status.state, status.sample_count), ("replay", 1))
        self.assertEqual(store.quality(rows["cpu"]), "historical")
        self.assertIsNone(status.notification_error)
        self.assertEqual(store.history_for("cpu"), [(self.origin, 50.0)])
        self.assertEqual((runner.position, store.source_age()), (0.0, 0.0))

    def stop_callback(self, store, runner, notifications, *, at=1):
        def updated():
            # Exercise the public lock order while a callback is in flight.
            # Retention can obtain the virtual clock, and neither that read
            # nor stopping this same worker may require a self-join.
            with store.lock:
                store.set_limits(30, store.stale_after)
            store.history_segments_for("cpu")
            store.continuous_history_for("cpu")
            notifications.append(store.source_status().state)
            if len(notifications) == at:
                runner.stop()

        return updated

    def test_self_stop_does_not_parse_or_publish_a_malformed_next_record(self):
        self.record(malformed=True)
        store, runner = self.runner()
        notifications = []
        runner.on_update = self.stop_callback(store, runner, notifications)
        runner.start()
        runner.thread.join(timeout=2.0)
        self.assert_stopped(store, runner, notifications)

    def test_self_stop_at_last_observation_does_not_complete_an_unended_prefix(self):
        self.record()
        store, runner = self.runner()
        notifications = []
        runner.on_update = self.stop_callback(store, runner, notifications)
        runner.start()
        runner.thread.join(timeout=2.0)
        self.assert_stopped(store, runner, notifications)

    def test_self_stop_at_end_marker_keeps_validation_unknown(self):
        self.record(end=True, malformed=True)
        store, runner = self.runner()
        notifications = []
        runner.on_update = self.stop_callback(store, runner, notifications, at=2)
        runner.start()
        runner.thread.join(timeout=2.0)
        self.assert_stopped(store, runner, notifications, expected=2)

    def test_late_parse_failure_after_stop_return_cannot_change_frozen_state(self):
        self.record(malformed=True)
        store, runner = self.runner()
        notifications = []
        runner.on_update = lambda: notifications.append(store.source_status().state)
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        original = SessionReader.__iter__

        def delayed_records(reader):
            iterator = original(reader)
            yield next(iterator)
            entered.set()
            if not release.wait(timeout=5.0):
                raise RuntimeError("test did not release the simulated blocked read")
            yield from iterator

        with patch.object(SessionReader, "__iter__", delayed_records):
            runner.start()
            self.assertTrue(entered.wait(timeout=2.0))
            # A file read cannot always be cancelled. stop() has a bounded join
            # and must still prevent a late read outcome from mutating state.
            runner.stop()
            self.assertTrue(runner.thread.is_alive())
            before = (store.source_status().state, runner.info, list(notifications))
            release.set()
            runner.thread.join(timeout=2.0)
        self.assertEqual((store.source_status().state, runner.info, notifications), before)
        self.assert_stopped(store, runner, notifications)

    def test_update_queued_behind_store_lock_is_cancelled_after_stop_returns(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 0.25, 5.0, created_at=self.origin) as writer:
            writer.snapshot(Snapshot(1, {"cpu": self.row}), 0.0, self.origin, "connected", True)
            writer.snapshot(Snapshot(2, {"cpu": replace(self.row, value=60.0)}),
                            0.1, self.origin + 0.1, "connected", True)
            writer.finish(0.1, "complete")
        store, runner = self.runner()
        notifications = []
        runner.on_update = lambda: notifications.append(store.source_status().state)
        between_records = threading.Event()
        release_reader = threading.Event()
        contention_armed = threading.Event()
        blocked_on_store = threading.Event()
        self.addCleanup(release_reader.set)
        original_iterator = SessionReader.__iter__
        original_lock = store.lock

        class ObservedLock:
            def __getattr__(self, name):
                return getattr(original_lock, name)

            def __enter__(self):
                if threading.current_thread() is runner.thread and contention_armed.is_set():
                    blocked_on_store.set()
                original_lock.acquire()
                return self

            def __exit__(self, *_):
                original_lock.release()

        store.lock = ObservedLock()

        def delayed_records(reader):
            iterator = original_iterator(reader)
            yield next(iterator)
            between_records.set()
            if not release_reader.wait(timeout=5.0):
                raise RuntimeError("test did not release the next recording event")
            yield from iterator

        with patch.object(SessionReader, "__iter__", delayed_records):
            runner.start()
            self.assertTrue(between_records.wait(timeout=2.0))
            with store.lock:
                # This is real contention on the store's RLock, not a delayed
                # ingest mock. Observe the worker attempting the lock so the
                # same witness applies when cancellation moves inside it.
                contention_armed.set()
                release_reader.set()
                self.assertTrue(blocked_on_store.wait(timeout=2.0))
                runner.stop()
                self.assertTrue(runner.thread.is_alive())
                before = (store.records["cpu"].value, store.status.sample_count, list(notifications))
            runner.thread.join(timeout=2.0)
        self.assertFalse(runner.thread.is_alive())
        self.assertEqual((store.records["cpu"].value, store.status.sample_count, notifications), before)
        self.assertEqual(before, (50.0, 1, ["replay"]))
        self.assertFalse(runner.finished)
        self.assertIsNone(runner.info.complete)
        self.assertEqual(store.history_for("cpu"), [(self.origin, 50.0)])


if __name__ == "__main__":
    unittest.main()
