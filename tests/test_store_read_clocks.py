"""Status refresh observes the time after its publication lock becomes available."""

import threading
import unittest

from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.model import TelemetryStore


class StoreReadClockTests(unittest.TestCase):
    def delayed_read(self, operation, delay, *, completed_replay=False):
        clock = [100.0]
        store = TelemetryStore(history_seconds=30, source_mode="replay" if completed_replay else "live",
                               monotonic_clock=lambda: clock[0], wall_clock=lambda: 1_700_000_000 + clock[0])
        row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 70.0, None, None, None)
        store.ingest(Snapshot(1, {row.key: row}))
        if completed_replay:
            store.complete_replay()
        original_lock = store.lock
        waiting = threading.Event()
        result = []

        class ObservedLock:
            def __enter__(self):
                if threading.current_thread() is worker:
                    waiting.set()
                original_lock.acquire()
                return self

            def __exit__(self, *_):
                original_lock.release()

        store.lock = ObservedLock()

        def read():
            value = getattr(store, operation)()
            result.append(value[1] if operation == "snapshot" else value)

        worker = threading.Thread(target=read, daemon=True)
        with original_lock:
            worker.start()
            self.assertTrue(waiting.wait(timeout=1.0), "status read never queued for the store lock")
            clock[0] += delay
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(result), 1)
        return store, result[0]

    def test_refresh_uses_lock_acquisition_time_for_quality_and_retention(self):
        for operation in ("snapshot", "source_status"):
            for delay in (6.0, 31.0):
                with self.subTest(operation=operation, delay=delay):
                    store, status = self.delayed_read(operation, delay)
                    self.assertEqual(status.state, "stale")
                    self.assertEqual(status.interruption_count, 1)
                    self.assertEqual(store.source_age(), delay)
                    self.assertEqual(store.history_sample_count, 0 if delay > 30 else 1)

    def test_completed_replay_remains_frozen_across_a_delayed_status_read(self):
        for operation in ("snapshot", "source_status"):
            with self.subTest(operation=operation):
                store, status = self.delayed_read(operation, 31.0, completed_replay=True)
                self.assertEqual(status.state, "replay_complete")
                self.assertEqual(status.interruption_count, 0)
                self.assertEqual(store.source_age(), 0.0)
                self.assertEqual(store.history_sample_count, 1)


if __name__ == "__main__":
    unittest.main()
