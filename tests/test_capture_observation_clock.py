"""Capture processing delays cannot move provider observations or outages."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import TelemetryStore
from hwinfo_term.sessions import SessionReader, capture_session, inspect_session


class CaptureObservationClockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="hwinfo-capture-clock-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.elapsed = 0.0
        self.origin = 1_700_000_000.0
        self.row = Reading("cpu", 1, 0, 1, "CPU", "Temperature", "C", "temperature", 50.0, None, None, None)
        for name, function in (("monotonic", lambda: self.elapsed),
                               ("time", lambda: self.origin + self.elapsed), ("sleep", self.advance)):
            patcher = patch(f"hwinfo_term.sessions.time.{name}", side_effect=function)
            patcher.start()
            self.addCleanup(patcher.stop)

    def advance(self, seconds):
        self.elapsed += seconds

    def frame(self, token=1):
        return Snapshot(token, {self.row.key: self.row})

    def events(self, path):
        with SessionReader(path) as reader:
            return list(reader)

    def test_fresh_sample_keeps_its_observation_time_when_store_processing_is_delayed(self):
        original = TelemetryStore.ingest
        for provider in ("HWiNFO-SM2", "simulated-demo"):
            for stage in ("before", "after"):
                with self.subTest(provider=provider, pause=stage):
                    self.elapsed = 0.0
                    path = self.directory / f"{provider}-{stage}.jsonl"

                    def delayed_ingest(store, *args, **kwargs):
                        if stage == "before":
                            self.advance(6.0)
                        fresh = original(store, *args, **kwargs)
                        if stage == "after":
                            self.advance(6.0)
                        return fresh

                    with patch.object(TelemetryStore, "ingest", new=delayed_ingest):
                        result = capture_session(path, self.frame, provider=provider, samples=1)
                    events = self.events(path)
                    self.assertEqual((events[0].elapsed, events[0].observed_at), (0.0, self.origin))
                    self.assertTrue(events[0].fresh)
                    self.assertEqual(events[0].state, "demo" if provider == "simulated-demo" else "connected")
                    self.assertEqual((events[-1].elapsed, result.elapsed), (6.0, 6.0))
                    summary = inspect_session(path, include_statistics=True)
                    self.assertEqual((summary.last_state, summary.source_age_seconds), ("stale", 6.0))
                    self.assertEqual(summary.statistics[0]["covered_seconds"], 5.0)

    def test_unchanged_read_reports_state_at_the_read_without_refreshing_its_age_later(self):
        original = TelemetryStore.ingest
        calls = 0

        def delayed_second_ingest(store, *args, **kwargs):
            nonlocal calls
            calls += 1
            fresh = original(store, *args, **kwargs)
            if calls == 2:
                self.advance(6.0)
            return fresh

        path = self.directory / "unchanged.jsonl"
        with patch.object(TelemetryStore, "ingest", new=delayed_second_ingest):
            result = capture_session(path, self.frame, interval=0.25, samples=2)
        events = self.events(path)
        self.assertEqual([(event.elapsed, event.fresh, event.state) for event in events[:-1]],
                         [(0.0, True, "connected"), (0.25, False, "connected")])
        self.assertEqual(events[1].observed_at, self.origin + 0.25)
        self.assertEqual((result.elapsed, events[-1].elapsed), (6.25, 6.25))
        summary = inspect_session(path, include_statistics=True)
        self.assertEqual((summary.last_state, summary.source_age_seconds), ("stale", 6.25))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 5.0)

    def test_copying_the_returned_map_does_not_move_the_provider_receipt_time(self):
        advance = self.advance

        class DelayedRows(dict):
            # The explicit iterator makes dict() use the mapping interface,
            # allowing a deterministic pause during the private ownership copy.
            def __iter__(self):
                return super().__iter__()

            def keys(self):
                advance(6.0)
                return super().keys()

        path = self.directory / "copy-delay.jsonl"
        returned = Snapshot(1, DelayedRows({self.row.key: self.row}))
        result = capture_session(path, lambda: returned, samples=1)
        events = self.events(path)
        self.assertEqual((events[0].elapsed, events[0].observed_at, events[0].fresh),
                         (0.0, self.origin, True))
        self.assertEqual((result.elapsed, events[-1].elapsed), (6.0, 6.0))
        summary = inspect_session(path, include_statistics=True)
        self.assertEqual((summary.last_state, summary.source_age_seconds), ("stale", 6.0))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 5.0)

    def test_delayed_outage_processing_does_not_invent_coverage_before_the_error(self):
        original = TelemetryStore.source_error
        calls = 0

        def read():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise SharedMemoryError("provider disappeared")
            return self.frame()

        def delayed_error(store, *args, **kwargs):
            original(store, *args, **kwargs)
            self.advance(6.0)

        path = self.directory / "offline.jsonl"
        with patch.object(TelemetryStore, "source_error", new=delayed_error):
            result = capture_session(path, read, interval=0.25, samples=2)
        events = self.events(path)
        self.assertEqual((events[1].kind, events[1].elapsed, events[1].observed_at),
                         ("error", 0.25, self.origin + 0.25))
        self.assertEqual((result.elapsed, events[-1].elapsed), (6.25, 6.25))
        summary = inspect_session(path, include_statistics=True)
        self.assertEqual((summary.last_state, summary.source_age_seconds), ("unavailable", 6.25))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.25)

    def test_unchanged_recovery_after_a_delayed_error_stays_stale_until_new_evidence(self):
        original = TelemetryStore.source_error
        values = iter((self.frame(), SharedMemoryError("provider disappeared"), self.frame(), self.frame(2)))

        def read():
            value = next(values)
            if isinstance(value, Exception):
                raise value
            return value

        def delayed_error(store, *args, **kwargs):
            original(store, *args, **kwargs)
            self.advance(6.0)

        path = self.directory / "recovered.jsonl"
        with patch.object(TelemetryStore, "source_error", new=delayed_error):
            capture_session(path, read, interval=0.25, samples=4)
        events = self.events(path)
        self.assertEqual([(event.elapsed, event.kind, event.state, event.fresh) for event in events[:-1]],
                         [(0.0, "snapshot", "connected", True), (0.25, "error", "unavailable", False),
                          (6.5, "snapshot", "stale", False), (6.75, "snapshot", "connected", True)])
        summary = inspect_session(path, include_statistics=True)
        self.assertEqual((summary.last_state, summary.source_age_seconds), ("connected", 0.0))
        self.assertEqual(summary.statistics[0]["covered_seconds"], 0.25)
        self.assertEqual(summary.statistics[0]["samples"], 2)


if __name__ == "__main__":
    unittest.main()
