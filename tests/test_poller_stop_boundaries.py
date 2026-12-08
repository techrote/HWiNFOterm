"""Live and demo workers discard work queued when their bounded stop returns."""

import threading
import unittest
from unittest.mock import Mock, patch

from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import DemoThread, ReaderThread, TelemetryStore


class PollerStopBoundaryTests(unittest.TestCase):
    def setUp(self):
        row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 50.0, None, None, None)
        self.frame = Snapshot(1, {"cpu": row})

    def worker(self, cls):
        store = TelemetryStore()
        notify = Mock()
        worker = cls(store, interval=5.0, on_update=notify)
        self.addCleanup(worker.stop)
        return store, worker, notify

    def assert_no_publication(self, store, worker, notify):
        self.assertFalse(worker.thread.is_alive())
        rows, status = store.snapshot()
        self.assertEqual(rows, {})
        self.assertEqual((status.sample_count, status.interruption_count), (0, 0))
        self.assertNotEqual(status.state, "unavailable")
        self.assertIsNone(status.notification_error)
        notify.assert_not_called()

    def test_stop_wake_cannot_be_cleared_before_another_source_read_or_wait(self):
        for cls, target in ((ReaderThread, "read_snapshot"), (DemoThread, "demo_snapshot")):
            with self.subTest(worker=cls.__name__):
                store, worker, notify = self.worker(cls)
                clearing = threading.Event()
                release = threading.Event()
                self.addCleanup(release.set)
                original_clear = worker._wake_event.clear

                def delayed_clear():
                    clearing.set()
                    if not release.wait(timeout=5.0):
                        raise RuntimeError("test did not release wake clearing")
                    original_clear()

                with patch.object(worker._wake_event, "clear", side_effect=delayed_clear), \
                        patch(f"hwinfo_term.model.{target}", return_value=self.frame) as read:
                    worker.start()
                    self.assertTrue(clearing.wait(timeout=1.0))
                    worker.stop()
                    self.assertTrue(worker.thread.is_alive())
                    release.set()
                    worker.thread.join(timeout=1.0)
                    read.assert_not_called()
                self.assert_no_publication(store, worker, notify)

    def test_late_native_read_success_or_failure_cannot_publish_after_stop(self):
        for outcome in (self.frame, SharedMemoryError("provider disappeared")):
            with self.subTest(outcome=type(outcome).__name__):
                store, worker, notify = self.worker(ReaderThread)
                reading = threading.Event()
                release = threading.Event()
                self.addCleanup(release.set)

                def read():
                    reading.set()
                    if not release.wait(timeout=5.0):
                        raise RuntimeError("test did not release the native read")
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                with patch("hwinfo_term.model.read_snapshot", side_effect=read):
                    worker.start()
                    self.assertTrue(reading.wait(timeout=1.0))
                    worker.stop()
                    self.assertTrue(worker.thread.is_alive())
                    release.set()
                    worker.thread.join(timeout=1.0)
                self.assert_no_publication(store, worker, notify)

    def test_source_updates_and_errors_queued_behind_store_lock_are_cancelled(self):
        cases = ((ReaderThread, "read_snapshot", self.frame),
                 (ReaderThread, "read_snapshot", SharedMemoryError("provider disappeared")),
                 (DemoThread, "demo_snapshot", self.frame))
        for cls, target, outcome in cases:
            with self.subTest(worker=cls.__name__, outcome=type(outcome).__name__):
                store, worker, notify = self.worker(cls)
                waiting = threading.Event()
                original_lock = store.lock

                class ObservedLock:
                    def __getattr__(self, name):
                        return getattr(original_lock, name)

                    def __enter__(self):
                        if threading.current_thread() is worker.thread:
                            waiting.set()
                        original_lock.acquire()
                        return self

                    def __exit__(self, *_):
                        original_lock.release()

                store.lock = ObservedLock()
                with patch(f"hwinfo_term.model.{target}", side_effect=outcome if isinstance(outcome, Exception) else None,
                           return_value=outcome):
                    with store.lock:
                        worker.start()
                        self.assertTrue(waiting.wait(timeout=1.0))
                        worker.stop()
                        self.assertTrue(worker.thread.is_alive())
                        self.assertEqual((store.status.sample_count, store.status.interruption_count), (0, 0))
                    worker.thread.join(timeout=1.0)
                self.assert_no_publication(store, worker, notify)

    def test_observers_remain_outside_store_lock_and_can_stop_their_own_worker(self):
        for cls, target in ((ReaderThread, "read_snapshot"), (DemoThread, "demo_snapshot")):
            with self.subTest(worker=cls.__name__):
                store, worker, _ = self.worker(cls)
                checked = threading.Event()
                observations = []
                probes = []

                def notify():
                    def inspect():
                        store.source_status()
                        store.history_segments_for("cpu")
                        checked.set()

                    probe = threading.Thread(target=inspect, daemon=True)
                    probes.append(probe)
                    probe.start()
                    observations.append(checked.wait(timeout=1.0))
                    worker.stop()

                worker.on_update = notify
                with patch(f"hwinfo_term.model.{target}", return_value=self.frame):
                    worker.start()
                    worker.thread.join(timeout=2.0)
                for probe in probes:
                    probe.join(timeout=1.0)
                self.assertFalse(worker.thread.is_alive())
                self.assertEqual(observations, [True])
                self.assertEqual(store.source_status().sample_count, 1)
                self.assertIsNone(store.source_status().notification_error)


if __name__ == "__main__":
    unittest.main()
