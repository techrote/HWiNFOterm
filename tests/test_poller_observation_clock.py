"""Provider receipt times survive a delayed publication lock acquisition."""

import threading
import unittest
from unittest.mock import patch

from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import DemoThread, ReaderThread, TelemetryStore


class PollerObservationClockTests(unittest.TestCase):
    def setUp(self):
        row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 70.0, None, None, None)
        self.frame = Snapshot(1, {row.key: row})

    def delayed_publication(self, worker_type, outcome, delay, *, seed=False):
        clock = [100.0]
        epoch = 1_700_000_000.0
        store = TelemetryStore(monotonic_clock=lambda: clock[0], wall_clock=lambda: epoch + clock[0])
        worker = worker_type(store, 0.25)
        self.addCleanup(worker.stop)
        if seed:
            store.ingest(self.frame, observed_at=epoch + 98.0, monotonic_at=98.0)
        waiting = threading.Event()
        original_lock = store.lock
        receipts, observations = [], []
        original_error = store.source_error

        def source_error(message, now=None):
            receipts.append(now)
            original_error(message, now=now)

        store.source_error = source_error

        class ObservedLock:
            def __enter__(self):
                if threading.current_thread() is worker.thread:
                    waiting.set()
                original_lock.acquire()
                return self

            def __exit__(self, *_):
                original_lock.release()

        store.lock = ObservedLock()

        def notify():
            records, status = store.snapshot()
            record = records.get("cpu")
            observations.append((records, status, store.source_age(),
                                 store.quality(record) if record is not None else None,
                                 store.history_for("cpu")))
            worker.stop()

        worker.on_update = notify
        target = "read_snapshot" if worker_type is ReaderThread else "demo_snapshot"
        with patch(f"hwinfo_term.model.{target}",
                   side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome):
            with original_lock:
                worker.start()
                self.assertTrue(waiting.wait(timeout=1.0), "worker never queued its publication")
                clock[0] += delay
            worker.thread.join(timeout=1.0)
        self.assertFalse(worker.thread.is_alive())
        self.assertEqual(len(observations), 1)
        self.assertIsNone(store.source_status().notification_error)
        return store, observations[0], receipts

    def test_live_and_demo_readings_keep_injected_receipt_clocks_across_contention(self):
        for worker_type in (ReaderThread, DemoThread):
            for delay in (2.0, 6.0):
                with self.subTest(worker=worker_type.__name__, delay=delay):
                    store, (records, status, age, quality, history), _ = self.delayed_publication(
                        worker_type, self.frame, delay)
                    record = records["cpu"]
                    self.assertEqual((record.observed_at, record.observed_monotonic), (1_700_000_100.0, 100.0))
                    self.assertEqual((status.last_read, status.last_read_monotonic), (1_700_000_100.0, 100.0))
                    self.assertEqual((status.last_change, status.last_change_monotonic), (1_700_000_100.0, 100.0))
                    self.assertEqual(history, [(1_700_000_100.0, 70.0)])
                    self.assertEqual(age, delay)
                    self.assertEqual(quality, "stale" if delay >= store.stale_after else "good")
                    self.assertEqual(status.state, "stale" if delay >= store.stale_after
                                     else "demo" if worker_type is DemoThread else "connected")

    def test_failed_reads_keep_receipt_wall_time_without_reviving_cached_samples(self):
        for outcome in (SharedMemoryError("publisher unavailable"), OSError("mapping closed")):
            with self.subTest(error=type(outcome).__name__):
                _, (records, status, age, quality, history), receipts = self.delayed_publication(
                    ReaderThread, outcome, 6.0, seed=True)
                self.assertEqual(receipts, [1_700_000_100.0])
                self.assertEqual((status.state, quality), ("unavailable", "unavailable"))
                self.assertEqual((status.last_read, records["cpu"].observed_monotonic), (1_700_000_098.0, 98.0))
                self.assertEqual(age, 8.0)
                self.assertEqual(history, [(1_700_000_098.0, 70.0)])

    def test_provider_monotonic_accessor_uses_injected_time_and_freezes_replay(self):
        clock = [20.0]
        for mode in ("live", "demo", "replay"):
            with self.subTest(mode=mode):
                store = TelemetryStore(source_mode=mode, monotonic_clock=lambda: clock[0],
                                       wall_clock=lambda: 1_700_000_000 + clock[0])
                self.assertEqual(store.observation_monotonic(), clock[0])
                clock[0] += 1.0
                self.assertEqual(store.observation_monotonic(), clock[0])
                if mode == "replay":
                    store.complete_replay()
                    final = clock[0]
                    clock[0] += 10.0
                    self.assertEqual(store.observation_monotonic(), final)


if __name__ == "__main__":
    unittest.main()
