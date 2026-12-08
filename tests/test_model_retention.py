"""Clock, provenance, retention and poll lifecycle regressions.

The explicit wall and monotonic clocks exercise long sessions without sleeping
or depending on the machine's current epoch.
"""

import threading
import unittest
from dataclasses import replace
from unittest.mock import patch

from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import (
    DEFAULT_MAX_HISTORY_SAMPLES,
    DEFAULT_MAX_RETIRED_RECORDS,
    MAX_HISTORY_PER_SENSOR,
    DemoThread,
    ReaderThread,
    TelemetryStore,
    demo_snapshot,
)


def reading(index=1, value=70.0, **changes):
    row = Reading(f"cpu:{index}", 1, 0, index, "CPU", f"Temperature {index}", "C", "temperature", value, 30.0, 90.0, 60.0)
    return replace(row, **changes)


def frame(sequence, *rows):
    return Snapshot(sequence, {row.key: row for row in rows})


class ClockSafetyTests(unittest.TestCase):
    def test_wall_clock_rollback_cannot_keep_stopped_provider_fresh(self):
        store = TelemetryStore(stale_after=5)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.time", return_value=5), patch(
            "hwinfo_term.model.time.monotonic", return_value=16
        ):
            records, status = store.snapshot()
            self.assertEqual(status.state, "stale")
            self.assertEqual(store.quality(records["cpu:1"]), "stale")
            self.assertEqual(store.sample_age(records["cpu:1"]), 6)

    def test_clock_correction_does_not_revive_a_sample_already_known_stale(self):
        store = TelemetryStore(stale_after=5)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.time", return_value=1000), patch(
            "hwinfo_term.model.time.monotonic", return_value=11
        ):
            self.assertEqual(store.snapshot()[1].state, "stale")
        with patch("hwinfo_term.model.time.time", return_value=101), patch(
            "hwinfo_term.model.time.monotonic", return_value=12
        ):
            records, status = store.snapshot()
            self.assertEqual(status.state, "stale")
            self.assertEqual(store.quality(records["cpu:1"]), "stale")
        store.ingest(frame(2, reading()), observed_at=102, monotonic_at=13)
        self.assertEqual(store.status.state, "connected")

    def test_gap_between_polled_samples_is_visible_even_if_ui_misses_it(self):
        store = TelemetryStore(stale_after=5)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        store.ingest(frame(2, reading()), observed_at=101, monotonic_at=20)
        self.assertEqual(store.status.state, "connected")
        self.assertEqual(store.status.interruption_count, 1)
        self.assertEqual(store.status.sample_count, 2)

    def test_a_single_stale_period_is_not_counted_each_frame(self):
        store = TelemetryStore(stale_after=5)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        for clock in (15, 16, 25):
            with patch("hwinfo_term.model.time.time", return_value=100), patch(
                "hwinfo_term.model.time.monotonic", return_value=clock
            ):
                self.assertEqual(store.snapshot()[1].state, "stale")
        self.assertEqual(store.status.interruption_count, 1)
        store.ingest(frame(2, reading()), observed_at=101, monotonic_at=26)
        with patch("hwinfo_term.model.time.time", return_value=102), patch(
            "hwinfo_term.model.time.monotonic", return_value=32
        ):
            store.snapshot()
        self.assertEqual(store.status.interruption_count, 2)

    def test_ingestion_after_wall_clock_reset_starts_an_ordered_chart_segment(self):
        store = TelemetryStore()
        store.ingest(frame(1, reading(value=70)), observed_at=100, monotonic_at=10)
        store.ingest(frame(2, reading(value=71)), observed_at=101, monotonic_at=11)
        store.ingest(frame(3, reading(value=72)), observed_at=50, monotonic_at=12)
        with patch("hwinfo_term.model.time.monotonic", return_value=12):
            self.assertEqual(store.history_for("cpu:1"), [(50, 72)])
        self.assertEqual(store.status.clock_reset_count, 1)
        self.assertEqual(store.status.interruption_count, 1)

    def test_nonfinite_times_are_rejected_without_mutating_state(self):
        for name in ("observed_at", "monotonic_at"):
            for value in (float("inf"), float("nan"), -float("inf")):
                with self.subTest(name=name, value=value):
                    store = TelemetryStore()
                    with self.assertRaisesRegex(ValueError, "finite"):
                        store.ingest(frame(1, reading()), **{name: value})
                    self.assertEqual(store.records, {})
                    self.assertEqual(store.status.sample_count, 0)


class HistoryDisabledTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.wall = 1000.0
        self.store = TelemetryStore(
            max_history_samples=0, max_retired_records=0,
            monotonic_clock=lambda: self.clock, wall_clock=lambda: self.wall,
        )

    def advance(self, seconds):
        self.clock += seconds
        self.wall += seconds

    def test_disabled_history_preserves_current_values_freshness_and_error_recovery(self):
        snap = frame(1, reading())
        self.assertTrue(self.store.ingest(snap))
        self.advance(1)
        self.assertFalse(self.store.ingest(snap))
        self.assertEqual(self.store.source_age(), 1)
        self.store.source_error("temporary source loss")
        rows, status = self.store.snapshot()
        self.assertEqual(self.store.quality(rows["cpu:1"]), "unavailable")
        self.assertEqual(status.sample_count, 1)
        self.advance(1)
        self.assertFalse(self.store.ingest(snap))
        rows, status = self.store.snapshot()
        self.assertEqual(status.state, "connected")
        self.assertEqual(rows["cpu:1"].value, 70)
        self.assertEqual(rows["cpu:1"].observed_at, 1000)
        self.advance(4)
        self.assertEqual(self.store.snapshot()[1].state, "stale")
        self.assertEqual(self.store.status.interruption_count, 2)
        self.assertTrue(self.store.ingest(frame(2, reading(value=75))))
        rows, status = self.store.snapshot()
        self.assertEqual(status.state, "connected")
        self.assertEqual(status.sample_count, 2)
        self.assertEqual(rows["cpu:1"].value, 75)
        self.assertEqual(self.store.source_age(), 0)
        self.assertEqual(self.store.history_sample_limit, 0)
        self.assertEqual(self.store.history_sample_count, 0)
        self.assertEqual(self.store.history_for("cpu:1"), [])
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [])
        self.assertEqual(self.store.history_segments_for("cpu:1"), [])

    def test_no_retired_cache_keeps_only_present_metadata_through_catalogue_churn(self):
        for sequence in range(20):
            self.store.ingest(frame(sequence, reading(sequence, label=f"Current {sequence}")))
            self.advance(1)
            self.assertEqual(set(self.store.snapshot()[0]), {f"cpu:{sequence}"})
            self.assertEqual(self.store.retired_record_count, 0)
            self.assertEqual(self.store.history_sample_count, 0)
        self.store.ingest(frame(21))
        self.assertEqual(self.store.snapshot()[0], {})

    def test_clock_corrections_missing_values_and_settings_remain_safe_without_buffers(self):
        self.store.ingest(frame(1, reading()))
        self.clock = 1
        self.wall = 500
        self.store.ingest(frame(2, reading(value=None, label="Changed", unit="V", kind="voltage")))
        rows, status = self.store.snapshot()
        self.assertEqual(status.clock_reset_count, 1)
        self.assertEqual(rows["cpu:1"].reading.label, "Changed")
        self.assertEqual(self.store.quality(rows["cpu:1"]), "missing")
        self.store.set_limits(30, 1)
        self.assertEqual(self.store.history_sample_count, 0)

    def test_observer_failure_does_not_change_history_disabled_source_truth(self):
        self.store.ingest(frame(1, reading()))
        def broken_observer():
            raise RuntimeError("observer failure")
        self.store.notify_update(broken_observer)
        self.assertEqual(self.store.snapshot()[1].state, "connected")
        self.assertIn("RuntimeError", self.store.status.notification_error)
        self.store.notify_update(lambda: self.store.snapshot())
        self.assertIsNone(self.store.status.notification_error)

    def test_replay_completion_preserves_stale_quality_without_chart_history(self):
        self.store.set_source_mode("replay")
        self.store.ingest(frame(1, reading()), recorded_fresh=True)
        self.advance(6)
        self.store.complete_replay()
        self.advance(100)
        self.assertEqual(self.store.source_age(), 6)
        rows, _ = self.store.snapshot()
        self.assertEqual(self.store.quality(rows["cpu:1"]), "stale")
        self.assertEqual(self.store.history_sample_count, 0)

    def test_status_only_read_returns_an_independent_copy_without_copying_sensor_records(self):
        self.store.ingest(frame(1, reading()))
        with patch("hwinfo_term.model.SensorRecord", side_effect=AssertionError("catalogue copy was requested")):
            status = self.store.source_status()
        self.assertEqual(status.state, "connected")
        self.assertEqual(status.sample_count, 1)
        status.state = "caller edited"
        status.notification_error = "caller edited"
        self.assertEqual(self.store.source_status().state, "connected")
        self.assertIsNone(self.store.source_status().notification_error)

    def test_status_only_read_refreshes_staleness_and_expires_removed_records(self):
        store = TelemetryStore(history_seconds=30, monotonic_clock=lambda: self.clock, wall_clock=lambda: self.wall)
        store.ingest(frame(1, reading(1), reading(2)))
        self.advance(1)
        store.ingest(frame(2, reading(1)))
        self.advance(5)
        status = store.source_status()
        self.assertEqual(status.state, "stale")
        self.assertEqual(status.interruption_count, 1)
        self.assertEqual(status, store.snapshot()[1])
        self.advance(30)
        self.assertEqual(store.source_status().state, "stale")
        self.assertEqual(store.retired_record_count, 0)
        self.assertEqual(store.history_sample_count, 0)
        self.assertEqual(set(store.records), {"cpu:1"})

    def test_status_only_read_keeps_final_replay_quality_and_observer_diagnostic(self):
        self.store.set_source_mode("replay")
        self.store.ingest(frame(1, reading()), recorded_fresh=True)
        self.store.source_error("recorded offline")
        def broken_observer():
            raise RuntimeError("observer failure")
        self.store.notify_update(broken_observer)
        self.store.complete_replay()
        self.advance(100)
        status = self.store.source_status()
        self.assertEqual(status.state, "replay_complete")
        self.assertIn("recorded offline", status.message)
        self.assertIn("RuntimeError", status.notification_error)
        self.assertEqual(status, self.store.snapshot()[1])


class HistoryRetentionTests(unittest.TestCase):
    def test_default_resource_bounds_are_explicit(self):
        store = TelemetryStore()
        self.assertEqual(store.max_history_samples, DEFAULT_MAX_HISTORY_SAMPLES)
        self.assertEqual(store.max_retired_records, DEFAULT_MAX_RETIRED_RECORDS)
        self.assertEqual(store.history_sample_limit, MAX_HISTORY_PER_SENSOR)

    def test_stalled_and_removed_histories_expire_without_new_valid_samples(self):
        store = TelemetryStore(history_seconds=30)
        store.ingest(frame(1, reading(1), reading(2)), observed_at=100, monotonic_at=10)
        store.ingest(frame(2, reading(1)), observed_at=101, monotonic_at=11)
        with patch("hwinfo_term.model.time.monotonic", return_value=42):
            self.assertEqual(store.history_for("cpu:1"), [])
            self.assertEqual(store.history_for("cpu:2"), [])
            records, _ = store.snapshot()
        self.assertIn("cpu:1", records, "present unavailable data is not a retired record")
        self.assertNotIn("cpu:2", records)

    def test_unchanged_poll_prunes_history_at_the_explicit_observation_time(self):
        store = TelemetryStore(history_seconds=30)
        snapshot = frame(1, reading())
        store.ingest(snapshot, observed_at=100, monotonic_at=10)
        self.assertFalse(store.ingest(snapshot, observed_at=131, monotonic_at=11))
        self.assertEqual(store.records["cpu:1"].history, __import__("collections").deque())
        self.assertEqual(store.status.sample_count, 1)

    def test_missing_values_do_not_retain_previous_history_beyond_window(self):
        store = TelemetryStore(history_seconds=30)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        store.ingest(frame(2, reading(value=None)), observed_at=131, monotonic_at=41)
        self.assertEqual(store.history_sample_count, 0)
        self.assertEqual(store.quality(store.records["cpu:1"], 131), "missing")

    def test_global_sample_budget_is_fair_across_present_readings(self):
        store = TelemetryStore(history_seconds=900, max_history_samples=12)
        rows = [reading(index) for index in range(4)]
        for sequence in range(50):
            store.ingest(frame(sequence, *rows), observed_at=100 + sequence, monotonic_at=10 + sequence)
            self.assertLessEqual(store.history_sample_count, 12)
        self.assertEqual(store.history_sample_limit, 3)
        for record in store.records.values():
            self.assertEqual(len(record.history), 3)
            self.assertEqual(record.history[0][0], 147)

    def test_catalogue_growth_rebalances_old_history_before_adding_new_samples(self):
        store = TelemetryStore(max_history_samples=8)
        for sequence in range(8):
            store.ingest(frame(sequence, reading(0)), observed_at=100 + sequence, monotonic_at=10 + sequence)
        self.assertEqual(store.history_sample_count, 8)
        store.ingest(frame(8, *(reading(i) for i in range(4))), observed_at=108, monotonic_at=18)
        self.assertEqual(store.history_sample_limit, 2)
        self.assertLessEqual(store.history_sample_count, 8)
        store.ingest(frame(9, *(reading(i) for i in range(4))), observed_at=109, monotonic_at=19)
        self.assertEqual({len(row.history) for row in store.records.values()}, {2})

    def test_budget_smaller_than_catalogue_still_has_a_hard_total_bound(self):
        store = TelemetryStore(max_history_samples=2)
        store.ingest(frame(1, *(reading(i) for i in range(3))), observed_at=100, monotonic_at=10)
        self.assertEqual(store.history_sample_limit, 0)
        self.assertEqual(store.history_sample_count, 0)
        self.assertEqual(len(store.records), 3)

    def test_retired_metadata_has_a_bounded_recent_cache(self):
        store = TelemetryStore(max_retired_records=2)
        for index in range(20):
            store.ingest(frame(index, reading(index)), observed_at=100 + index, monotonic_at=10 + index)
            self.assertLessEqual(store.retired_record_count, 2)
            self.assertLessEqual(len(store.records), 3)
        self.assertEqual(set(store.records), {"cpu:17", "cpu:18", "cpu:19"})
        self.assertIsNone(store.records["cpu:17"].value)
        self.assertEqual(store.records["cpu:19"].value, 70)

    def test_reappearing_record_restores_its_retained_history_and_leaves_retired_cache(self):
        store = TelemetryStore()
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        store.ingest(frame(2), observed_at=101, monotonic_at=11)
        store.ingest(frame(3, reading(value=71)), observed_at=102, monotonic_at=12)
        with patch("hwinfo_term.model.time.monotonic", return_value=12):
            self.assertEqual(store.history_for("cpu:1"), [(100, 70), (102, 71)])
        self.assertEqual(store.retired_record_count, 0)

    def test_unit_or_kind_changes_cannot_mix_in_one_history(self):
        for changes in ({"unit": "F"}, {"kind": "voltage"}):
            with self.subTest(changes=changes):
                store = TelemetryStore()
                store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
                store.ingest(frame(2, reading(value=80, **changes)), observed_at=101, monotonic_at=11)
                with patch("hwinfo_term.model.time.monotonic", return_value=11):
                    self.assertEqual(store.history_for("cpu:1"), [(101, 80)])

    def test_nonfinite_injected_data_never_enters_history_or_current_value(self):
        store = TelemetryStore()
        store.ingest(frame(1, reading(value=float("nan"), minimum=float("inf"))), observed_at=100, monotonic_at=10)
        record = store.records["cpu:1"]
        self.assertIsNone(record.value)
        self.assertIsNone(record.reading.minimum)
        self.assertEqual(store.history_sample_count, 0)

    def test_snapshot_dict_mutation_does_not_change_the_cached_comparison(self):
        store = TelemetryStore()
        data = {"cpu:1": reading()}
        snap = Snapshot(1, data)
        store.ingest(snap, observed_at=100, monotonic_at=10)
        data["cpu:1"] = reading(value=99)
        self.assertTrue(store.ingest(snap, observed_at=101, monotonic_at=11))
        self.assertEqual(store.records["cpu:1"].value, 99)

    def test_caller_mutation_after_frame_capture_cannot_change_accepted_catalogue(self):
        store = TelemetryStore(monotonic_clock=lambda: 0, wall_clock=lambda: 1000)
        data = {"cpu:1": reading()}
        snap = Snapshot(1, data)
        captured = threading.Event()
        continue_ingest = threading.Event()
        failures = []
        prepare = store._prepare_catalogue_locked

        def pause_before_application(*args):
            captured.set()
            if not continue_ingest.wait(timeout=2):
                raise AssertionError("test producer did not release ingestion")
            return prepare(*args)

        def ingest():
            try:
                store.ingest(snap)
            except Exception as exc:
                failures.append(exc)

        worker = threading.Thread(target=ingest, daemon=True)
        with patch.object(store, "_prepare_catalogue_locked", side_effect=pause_before_application):
            worker.start()
            try:
                self.assertTrue(captured.wait(timeout=2))
                # The producer reuses its mutable snapshot map after the
                # store has captured that observation, before application.
                data.clear()
            finally:
                continue_ingest.set()
                worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        rows, status = store.snapshot()
        self.assertEqual(set(rows), {"cpu:1"})
        self.assertEqual(rows["cpu:1"].value, 70)
        self.assertEqual(status.sample_count, 1)
        self.assertFalse(store.ingest(frame(1, reading())))
        self.assertEqual(set(store.snapshot()[0]), {"cpu:1"})

    def test_reduced_limits_expire_stalled_history_using_elapsed_time(self):
        store = TelemetryStore(history_seconds=900)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.monotonic", return_value=50):
            store.set_limits(30, 3)
        self.assertEqual(store.history_sample_count, 0)
        self.assertEqual(store.stale_after, 3)


class HistoryContinuityTests(unittest.TestCase):
    def setUp(self):
        self.clock = 0.0
        self.store = TelemetryStore(
            history_seconds=30, monotonic_clock=lambda: self.clock,
            wall_clock=lambda: 1000 + self.clock,
        )

    def sample(self, sequence, value=70):
        self.store.ingest(frame(sequence, reading(value=value)))

    def test_short_source_error_splits_summary_history_but_keeps_chart_history(self):
        self.sample(1)
        self.clock = 1
        self.sample(2, 71)
        self.store.source_error("brief interruption")
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [])
        # Same-timestamp recovery must not accidentally include older samples.
        self.sample(3, 72)
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1001, 72)])
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70), (1001, 71), (1001, 72)])
        self.assertEqual(self.store.history_segments_for("cpu:1"), [[(1000, 70), (1001, 71)], [(1001, 72)]])

    def test_successful_identical_read_cannot_restore_summary_continuity(self):
        self.sample(1)
        self.store.source_error("brief interruption")
        self.assertFalse(self.store.ingest(frame(1, reading())))
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [])
        self.sample(2)
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1000, 70)])

    def test_missing_readings_and_removed_readings_each_break_continuity(self):
        self.sample(1)
        self.clock = 1
        self.sample(2, None)
        self.clock = 2
        self.sample(3, 72)
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1002, 72)])
        self.clock = 3
        self.store.ingest(frame(4))
        self.clock = 4
        self.sample(5, 74)
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1004, 74)])
        self.assertEqual(len(self.store.history_for("cpu:1")), 3)
        self.assertEqual(self.store.history_segments_for("cpu:1"), [[(1000, 70)], [(1002, 72)], [(1004, 74)]])

    def test_stale_gap_breaks_continuity_without_explicit_source_error(self):
        self.sample(1)
        self.clock = 6
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [])
        self.sample(2, 76)
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1006, 76)])
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70), (1006, 76)])
        self.assertEqual(self.store.history_segments_for("cpu:1"), [[(1000, 70)], [(1006, 76)]])

    def test_history_segment_boundaries_stay_aligned_after_age_eviction(self):
        for sequence in range(1, 4):
            self.clock = sequence
            self.sample(sequence, sequence)
        self.store.source_error("interrupt")
        for sequence in range(4, 35):
            self.clock = sequence
            self.sample(sequence, sequence)
        expected = [(1000 + sequence, sequence) for sequence in range(4, 35)]
        self.assertEqual(self.store.history_segments_for("cpu:1"), [expected])
        self.assertEqual(self.store.continuous_history_for("cpu:1"), expected)

    def test_segment_boundaries_wrap_with_the_fair_sample_budget(self):
        store = TelemetryStore(
            max_history_samples=3, monotonic_clock=lambda: self.clock,
            wall_clock=lambda: 1000 + self.clock,
        )
        for sequence in range(6):
            self.clock = sequence
            if sequence == 4:
                store.source_error("brief interruption")
            store.ingest(frame(sequence, reading(value=sequence)))
        self.assertEqual(store.history_segments_for("cpu:1"), [[(1003, 3)], [(1004, 4), (1005, 5)]])
        self.assertEqual(store.continuous_history_for("cpu:1"), [(1004, 4), (1005, 5)])

    def test_returned_segments_are_isolated_and_absent_keys_have_no_segments(self):
        self.sample(1)
        segments = self.store.history_segments_for("cpu:1")
        segments[0].clear()
        segments.append([(0, 999)])
        self.assertEqual(self.store.history_segments_for("cpu:1"), [[(1000, 70)]])
        self.assertEqual(self.store.history_segments_for("missing"), [])

    def test_pruned_history_never_resurrects_an_old_continuity_segment(self):
        self.sample(1)
        self.store.source_error("brief interruption")
        for sequence in range(2, 50):
            self.clock += 1
            self.sample(sequence, sequence)
        history = self.store.history_for("cpu:1")
        continuous = self.store.continuous_history_for("cpu:1")
        self.assertEqual(continuous, history)
        self.assertLessEqual(len(history), 31)
        continuous.clear()
        self.assertEqual(self.store.continuous_history_for("cpu:1"), history)


class SourceProvenanceTests(unittest.TestCase):
    def test_reader_selects_live_mode_before_accepting_any_samples(self):
        store = TelemetryStore(source_mode="demo")
        reader = ReaderThread(store, interval=0.25)
        self.assertEqual(store.source_mode, "live")
        self.assertEqual(store.status.state, "connecting")
        self.assertFalse(reader.thread.is_alive())

    def test_reader_rejects_populated_demo_or_replay_stores(self):
        for mode in ("demo", "replay"):
            with self.subTest(mode=mode):
                store = TelemetryStore(source_mode=mode)
                store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
                with self.assertRaises(ValueError):
                    ReaderThread(store, interval=0.25)
                self.assertEqual(store.source_mode, mode)

    def test_attached_replay_clock_prevents_switching_an_empty_store(self):
        store = TelemetryStore(source_mode="replay")
        store.set_replay_clock(lambda: 0, lambda: 1000)
        store.set_source_mode("replay")  # Same-mode selection is idempotent.
        self.assertEqual(store.observation_time(), 1000)
        for mode in ("live", "demo"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "replay timeline"):
                store.set_source_mode(mode)
        with self.assertRaisesRegex(ValueError, "replay timeline"):
            ReaderThread(store, interval=0.25)
        self.assertEqual(store.records, {})
        self.assertEqual(store.source_mode, "replay")

    def test_constructor_replay_clock_also_prevents_source_changes(self):
        store = TelemetryStore(source_mode="replay", monotonic_clock=lambda: 0, wall_clock=lambda: 1000)
        with self.assertRaisesRegex(ValueError, "replay timeline"):
            store.set_source_mode("live")
        self.assertEqual(store.source_mode, "replay")

    def test_empty_completed_replay_cannot_change_source_mode(self):
        store = TelemetryStore(source_mode="replay")
        store.complete_replay()
        store.set_source_mode("replay")
        self.assertEqual(store.status.state, "replay_complete")
        for mode in ("live", "demo"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "replay timeline"):
                store.set_source_mode(mode)
        self.assertEqual(store.source_mode, "replay")
        self.assertEqual(store.status.sample_count, 0)

    def test_invalid_poller_interval_does_not_change_an_empty_store_provenance(self):
        for source_mode, cls in (("live", DemoThread), ("demo", ReaderThread)):
            with self.subTest(poller=cls.__name__):
                store = TelemetryStore(source_mode=source_mode)
                with self.assertRaisesRegex(ValueError, "finite"):
                    cls(store, interval=float("nan"))
                self.assertEqual(store.source_mode, source_mode)

    def test_demo_stays_demo_through_ingest_failure_and_recovery(self):
        store = TelemetryStore(source_mode="demo")
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        self.assertEqual(store.status.state, "demo")
        store.source_error("sample unavailable", now=101)
        store.ingest(frame(2, reading()), observed_at=102, monotonic_at=12)
        self.assertEqual(store.status.state, "demo")
        self.assertIn("SIMULATED", store.status.message)

    def test_source_mode_cannot_change_after_accepting_data(self):
        store = TelemetryStore()
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with self.assertRaisesRegex(ValueError, "before reading"):
            store.set_source_mode("demo")
        self.assertEqual(store.source_mode, "live")

    def test_unknown_source_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "source mode"):
            TelemetryStore(source_mode="automatic-demo")

    def test_replay_data_never_reports_good_or_connected(self):
        store = TelemetryStore(source_mode="replay")
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.time", return_value=101), patch(
            "hwinfo_term.model.time.monotonic", return_value=11
        ):
            records, status = store.snapshot()
            self.assertEqual(status.state, "replay")
            self.assertEqual(store.quality(records["cpu:1"]), "historical")

    def test_replay_end_freezes_chart_window_and_historical_values(self):
        store = TelemetryStore(source_mode="replay", history_seconds=30)
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.monotonic", return_value=11), patch(
            "hwinfo_term.model.time.time", return_value=101
        ):
            store.complete_replay()
        with patch("hwinfo_term.model.time.time", return_value=9000), patch(
            "hwinfo_term.model.time.monotonic", return_value=9000
        ):
            records, status = store.snapshot()
            self.assertEqual(status.state, "replay_complete")
            self.assertEqual(store.quality(records["cpu:1"]), "historical")
            self.assertEqual(store.history_for("cpu:1"), [(100, 70)])

    def test_replay_end_does_not_revive_a_failed_final_source(self):
        store = TelemetryStore(source_mode="replay")
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        with patch("hwinfo_term.model.time.monotonic", return_value=11):
            store.source_error("recorded mapping offline", now=101)
            store.complete_replay()
        self.assertEqual(store.status.state, "replay_complete")
        self.assertIn("ended unavailable", store.status.message)
        self.assertEqual(store.quality(store.records["cpu:1"]), "unavailable")

    def test_completed_replay_retains_missing_quality_and_rejects_later_ingest(self):
        store = TelemetryStore(source_mode="replay")
        store.ingest(frame(1, reading()), observed_at=100, monotonic_at=10)
        store.ingest(frame(2), observed_at=101, monotonic_at=11)
        store.complete_replay()
        self.assertEqual(store.quality(store.records["cpu:1"]), "missing")
        with self.assertRaisesRegex(ValueError, "completed replay"):
            store.ingest(frame(3, reading()), observed_at=102, monotonic_at=12)

    def test_demo_reading_id_is_stable_across_provider_samples(self):
        first, second = demo_snapshot(1, now=100), demo_snapshot(2, now=101)
        self.assertNotEqual(first.poll_time, second.poll_time)
        for key in first.readings:
            self.assertEqual(first.readings[key].reading_id, second.readings[key].reading_id)


class ReplayClockTests(unittest.TestCase):
    def setUp(self):
        self.elapsed = 0.0
        self.store = TelemetryStore(source_mode="replay", history_seconds=60)
        self.store.set_replay_clock(lambda: self.elapsed, lambda: 1000.0 + self.elapsed)

    def test_history_spacing_and_age_use_recorded_time_not_playback_wall_clock(self):
        self.store.ingest(frame(1, reading()))
        self.elapsed = 30
        self.store.ingest(frame(2, reading(value=71)))
        # The real UI clock can be many years later. Explicit now arguments
        # from ordinary display routines must not leak into replay freshness.
        with patch("hwinfo_term.model.time.time", return_value=9_000_000), patch(
            "hwinfo_term.model.time.monotonic", return_value=8_000_000
        ):
            records, status = self.store.snapshot()
            self.assertEqual(status.state, "replay")
            self.assertEqual(self.store.quality(records["cpu:1"], now=9_000_000), "historical")
            self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70), (1030, 71)])
            self.assertEqual(self.store.source_age(), 0)

    def test_long_final_idle_interval_remains_stale_without_any_ui_frame(self):
        self.store.ingest(frame(1, reading()))
        self.elapsed = 6
        self.store.complete_replay()
        self.assertEqual(self.store.status.state, "replay_complete")
        self.assertIn("stale", self.store.status.message)
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "stale")
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [])

    def test_explicit_recorded_stale_is_distinct_from_offline_even_at_eof(self):
        self.store.ingest(frame(1, reading()))
        self.elapsed = 1
        self.store.source_stale("REPLAY: recorded provider was stale")
        self.assertEqual(self.store.status.state, "stale")
        self.assertEqual(self.store.snapshot()[1].message, "REPLAY: recorded provider was stale")
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "stale")
        self.store.complete_replay()
        self.elapsed = 999
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "stale")

    def test_fresh_filtered_recording_updates_even_with_identical_token_and_values(self):
        snap = frame(1, reading())
        self.store.ingest(snap, recorded_fresh=True)
        self.elapsed = 3
        self.assertTrue(self.store.ingest(snap, recorded_fresh=True))
        self.assertEqual(self.store.status.sample_count, 2)
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70), (1003, 70)])
        self.assertEqual(self.store.source_age(), 0)
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "historical")

    def test_recorded_nonfresh_event_does_not_advance_history_or_accept_changed_values(self):
        self.store.ingest(frame(1, reading()), recorded_fresh=True)
        self.elapsed = 3
        self.assertFalse(self.store.ingest(frame(2, reading(value=99)), recorded_fresh=False))
        self.assertEqual(self.store.status.sample_count, 1)
        self.assertEqual(self.store.records["cpu:1"].value, 70)
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70)])
        self.assertEqual(self.store.source_age(), 3)

    def test_initial_error_then_nonfresh_read_returns_to_waiting_without_accepting_values(self):
        self.store.source_error("recorded access failure")
        self.elapsed = 1
        self.store.ingest(frame(1, reading(value=99)), recorded_fresh=False)
        rows, status = self.store.snapshot()
        self.assertEqual(rows, {})
        self.assertEqual(status.state, "replay")
        self.assertIn("waiting", status.message)
        self.assertNotIn("access failure", status.message)
        self.assertEqual(status.sample_count, 0)
        self.assertIsNone(self.store.source_age())
        self.store.complete_replay()
        self.assertNotIn("unavailable", self.store.status.message)

    def test_initial_explicit_stale_survives_error_then_nonfresh_recovery(self):
        self.store.source_stale("recorded provider was already stale")
        self.store.source_error("recorded access failure")
        self.elapsed = 1
        self.store.ingest(frame(1, reading(value=99)), recorded_fresh=False)
        rows, status = self.store.snapshot()
        self.assertEqual(rows, {})
        self.assertEqual(status.state, "stale")
        self.assertEqual(status.message, "recorded provider was already stale")
        self.store.complete_replay()
        self.assertIn("stale", self.store.status.message)

    def test_initial_nonfresh_reads_do_not_replace_an_explicit_stale_state(self):
        self.store.source_stale("")
        for elapsed in (0, 1, 100):
            self.elapsed = elapsed
            self.store.ingest(frame(1, reading()), recorded_fresh=False)
            self.assertEqual(self.store.snapshot()[1].state, "stale")
        self.assertEqual(self.store.status.sample_count, 0)

    def test_explicit_stale_needs_a_fresh_observation_to_recover(self):
        snap = frame(1, reading())
        self.store.ingest(snap, recorded_fresh=True)
        self.store.source_stale("recorded stale")
        self.elapsed = 1
        self.store.ingest(snap, recorded_fresh=False)
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "stale")
        self.elapsed = 2
        self.store.ingest(snap, recorded_fresh=True)
        self.assertEqual(self.store.status.state, "replay")
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "historical")
        self.assertEqual(self.store.continuous_history_for("cpu:1"), [(1002, 70)])
        self.assertEqual(self.store.history_segments_for("cpu:1"), [[(1000, 70)], [(1002, 70)]])

    def test_recorded_fresh_override_is_replay_only_and_strictly_boolean(self):
        with self.assertRaisesRegex(ValueError, "replay source"):
            TelemetryStore().ingest(frame(1, reading()), recorded_fresh=True)
        for value in (0, 1, "false"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "boolean"):
                self.store.ingest(frame(1, reading()), recorded_fresh=value)
        self.assertEqual(self.store.status.sample_count, 0)

    def test_virtual_stale_gap_and_age_pruning_are_preserved_at_any_playback_speed(self):
        self.store.ingest(frame(1, reading()))
        self.elapsed = 6
        self.assertEqual(self.store.snapshot()[1].state, "stale")
        self.elapsed = 61
        self.assertEqual(self.store.history_for("cpu:1"), [])
        self.store.ingest(frame(2, reading(value=72)))
        self.assertEqual(self.store.status.state, "replay")
        self.assertEqual(self.store.status.interruption_count, 1)
        self.assertEqual(self.store.history_for("cpu:1"), [(1061, 72)])

    def test_source_failure_and_completion_use_the_same_virtual_clock(self):
        self.store.ingest(frame(1, reading()))
        self.elapsed = 2
        self.store.source_error("recorded interruption")
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70)])
        self.store.complete_replay()
        self.elapsed = 1000
        self.store.complete_replay()  # Completion is idempotent, not a new age.
        self.assertEqual(self.store.source_age(), 2)
        self.assertEqual(self.store.observation_time(), 1002)
        self.assertEqual(self.store.history_for("cpu:1"), [(1000, 70)])
        self.assertEqual(self.store.quality(self.store.records["cpu:1"]), "unavailable")

    def test_replay_clock_cannot_be_changed_after_samples_or_attached_to_live_store(self):
        self.store.ingest(frame(1, reading()))
        with self.assertRaisesRegex(ValueError, "before reading"):
            self.store.set_replay_clock(lambda: 1, lambda: 1)
        with self.assertRaisesRegex(ValueError, "replay source mode"):
            TelemetryStore().set_replay_clock(lambda: 1, lambda: 1)

    def test_constructor_clocks_support_deterministic_live_duration_tests(self):
        store = TelemetryStore(monotonic_clock=lambda: self.elapsed, wall_clock=lambda: 1000 + self.elapsed)
        store.ingest(frame(1, reading()))
        self.elapsed = 7
        self.assertEqual(store.snapshot()[1].state, "stale")
        self.assertEqual(store.source_age(), 7)
        self.assertEqual(store.sample_age(store.records["cpu:1"]), 7)


class PollLifecycleTests(unittest.TestCase):
    def test_abandoned_provider_recovery_cannot_publish_partial_rows_with_same_token(self):
        store = TelemetryStore()
        complete = threading.Event()
        observations = []
        reader = ReaderThread(store, interval=0.25)
        def notify():
            records, status = store.snapshot()
            observations.append((status.state, records["cpu:1"].value, status.sample_count))
            if len(observations) == 5:
                reader.stop()
                complete.set()
            else:
                reader.retry_now()
        reader.on_update = notify
        sequence = [
            frame(1, reading(value=70)),
            SharedMemoryError("publisher crashed while updating", reason="abandoned_mutex", poll_time=2),
            frame(2, reading(value=999)), frame(2, reading(value=888)), frame(3, reading(value=71)),
        ]
        with patch("hwinfo_term.model.read_snapshot", side_effect=sequence):
            reader.start()
            try:
                self.assertTrue(complete.wait(2))
            finally:
                reader.stop()
        self.assertEqual(observations, [
            ("connected", 70, 1), ("unavailable", 70, 1), ("unavailable", 70, 1),
            ("unavailable", 70, 1), ("connected", 71, 2),
        ])
        self.assertEqual([value for _, value in store.history_for("cpu:1")], [70, 71])

    def test_failed_observer_is_visible_without_mislabeling_valid_telemetry(self):
        store = TelemetryStore()
        store.ingest(frame(1, reading()))
        def fail():
            raise ValueError("observer rejected display update")
        store.notify_update(fail)
        records, status = store.snapshot()
        self.assertEqual(status.state, "connected")
        self.assertEqual(store.quality(records["cpu:1"]), "good")
        self.assertEqual(status.notification_error, "Update callback failed: ValueError")
        store.notify_update(None)
        self.assertIsNotNone(store.status.notification_error)
        store.notify_update(lambda: None)
        self.assertIsNone(store.status.notification_error)

    def test_successful_observer_does_not_clear_an_actual_provider_failure(self):
        store = TelemetryStore()
        store.source_error("provider offline")
        store.notify_update(lambda: None)
        self.assertEqual(store.status.state, "unavailable")
        self.assertEqual(store.status.message, "provider offline")

    def test_runtime_observer_failure_does_not_kill_live_polling(self):
        store = TelemetryStore()
        recovered = threading.Event()
        calls = []
        reader = ReaderThread(store, interval=0.25)
        def notify():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("broken observer")
            reader.stop()
            recovered.set()
        reader.on_update = notify
        with patch("hwinfo_term.model.read_snapshot", side_effect=[frame(1, reading()), frame(2, reading(value=71))]):
            reader.start()
            try:
                self.assertTrue(recovered.wait(2))
            finally:
                reader.stop()
        self.assertFalse(reader.thread.is_alive())
        self.assertEqual(store.status.sample_count, 2)
        self.assertEqual(store.status.state, "connected")
        self.assertIsNone(store.status.notification_error)

    def test_failed_source_poll_notifies_observers_immediately(self):
        store = TelemetryStore()
        notified = threading.Event()
        reader = ReaderThread(store, interval=5)
        observed = []
        def notify():
            observed.append(store.snapshot()[1].state)
            reader.stop()
            notified.set()
        reader.on_update = notify
        with patch("hwinfo_term.model.read_snapshot", side_effect=SharedMemoryError("provider offline")):
            reader.start()
            try:
                self.assertTrue(notified.wait(1), "failure should notify before ten-second retry backoff")
            finally:
                reader.stop()
        self.assertEqual(observed, ["unavailable"])

    def test_runtime_observer_failure_does_not_kill_explicit_demo(self):
        store = TelemetryStore()
        finished = threading.Event()
        reader = DemoThread(store, interval=0.25)
        calls = []
        def notify():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("observer failed")
            reader.stop()
            finished.set()
        reader.on_update = notify
        reader.start()
        try:
            self.assertTrue(finished.wait(2))
        finally:
            reader.stop()
        self.assertFalse(reader.thread.is_alive())
        self.assertEqual(store.status.state, "demo")
        self.assertEqual(store.status.sample_count, 2)
        self.assertIsNone(store.status.notification_error)

    def test_manual_retry_wakes_failure_backoff_and_only_success_restores_source(self):
        store = TelemetryStore()
        failed = threading.Event()
        recovered = threading.Event()
        calls = []
        def read():
            calls.append(1)
            if len(calls) == 1:
                failed.set()
                raise SharedMemoryError("provider offline")
            return frame(len(calls), reading())
        def notify():
            if store.status.state == "connected":
                recovered.set()
        reader = ReaderThread(store, interval=5, on_update=notify)
        with patch("hwinfo_term.model.read_snapshot", side_effect=read):
            reader.start()
            try:
                self.assertTrue(failed.wait(1))
                # Wait for the store transition, without polling on a sleep.
                with store.lock:
                    pass
                reader.retry_now()
                self.assertTrue(recovered.wait(1), "manual retry should bypass ten-second backoff")
                self.assertEqual(store.status.state, "connected")
            finally:
                reader.stop()
        self.assertFalse(reader.thread.is_alive())
        self.assertGreaterEqual(len(calls), 2)

    def test_stop_wakes_long_backoff(self):
        reader = ReaderThread(TelemetryStore(), interval=5)
        failed = threading.Event()
        def read():
            failed.set()
            raise SharedMemoryError("offline")
        with patch("hwinfo_term.model.read_snapshot", side_effect=read):
            reader.start()
            self.assertTrue(failed.wait(1))
            reader.stop()
        self.assertFalse(reader.thread.is_alive())

    def test_interval_validation_and_clamping_are_shared_by_both_pollers(self):
        for poller in (ReaderThread, DemoThread):
            with self.subTest(poller=poller.__name__):
                reader = poller(TelemetryStore(), interval=5)
                reader.set_interval(0.01)
                self.assertEqual(reader.interval, 0.25)
                reader.set_interval(100)
                self.assertEqual(reader.interval, 5)
                for value in (float("nan"), float("inf")):
                    with self.assertRaisesRegex(ValueError, "finite"):
                        reader.set_interval(value)
                self.assertEqual(reader.interval, 5)
                reader.stop()

    def test_reader_callback_can_stop_its_own_thread(self):
        store = TelemetryStore()
        reader = ReaderThread(store, interval=1)
        stopped = threading.Event()
        def finish():
            reader.stop()
            stopped.set()
        reader.on_update = finish
        with patch("hwinfo_term.model.read_snapshot", return_value=frame(1, reading())):
            reader.start()
            self.assertTrue(stopped.wait(1))
            reader.thread.join(1)
        self.assertFalse(reader.thread.is_alive())
        self.assertEqual(store.status.state, "connected")


if __name__ == "__main__":
    unittest.main()
