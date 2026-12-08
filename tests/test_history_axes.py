"""Source interruptions and elapsed-time bins remain visible chart facts."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG, normalize
from hwinfo_term.history import HistorySamples, sample_columns, time_columns
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


class HistoryColumnsTests(unittest.TestCase):
    def test_sample_mode_preserves_one_observation_per_column(self):
        samples = [(float(index), float(index * 10)) for index in range(6)]
        self.assertEqual(sample_columns(samples, 3, 5.0), [(0, 30.0, 30.0, 30.0), (1, 40.0, 40.0, 40.0), (2, 50.0, 50.0, 50.0)])

    def test_explicit_short_and_same_timestamp_gaps_get_a_separate_column(self):
        samples = HistorySamples([[(0.0, 1.0), (1.0, 2.0)], [(1.0, 3.0)]])
        columns = sample_columns(samples, 8, 5.0)
        self.assertEqual([item[0] for item in columns], [0, 1, 3])
        self.assertEqual(columns.gaps, {2})
        tail = sample_columns(samples, 2, 5.0)
        self.assertEqual(tail.gaps, {0})
        self.assertEqual(tail, [(1, 3.0, 3.0, 3.0)])

    def test_timestamp_gap_is_marked_even_without_segment_metadata(self):
        columns = sample_columns([(0.0, 1.0), (6.0, 2.0)], 10, 5.0)
        self.assertEqual(columns.gaps, {1})

    def test_time_bins_preserve_irregular_timing_and_extrema(self):
        samples = [(0.0, 0.0), (0.1, 100.0), (0.2, 10.0), (7.0, -20.0), (10.0, 5.0)]
        columns = time_columns(samples, 10, 10.0, 10.0, 20.0)
        self.assertEqual(columns, [(0, 0.0, 100.0, 10.0), (7, -20.0, -20.0, -20.0), (9, 5.0, 5.0, 5.0)])
        self.assertFalse(any(item[0] in range(1, 7) for item in columns), "unknown intervals must not be interpolated")

    def test_time_bins_mark_short_outage_inside_one_terminal_column(self):
        samples = HistorySamples([[(0.0, 1.0)], [(0.1, 2.0)]])
        columns = time_columns(samples, 10, 60.0, 60.0, 5.0)
        self.assertEqual(columns, [(0, 1.0, 2.0, 2.0)])
        self.assertEqual(columns.gaps, {0})

    def test_time_window_excludes_old_future_and_empty_observations(self):
        samples = [(-1.0, 1.0), (0.0, 2.0), (10.0, 3.0), (11.0, 4.0)]
        self.assertEqual(time_columns(samples, 10, 10.0, 10.0, 20.0), [(0, 2.0, 2.0, 2.0), (9, 3.0, 3.0, 3.0)])
        self.assertEqual(time_columns(samples, 10, 10.0, 100.0, 20.0), [])
        self.assertEqual(time_columns(samples, 0, 10.0, 10.0, 20.0), [])


class HistoryAxisUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.clock = [0.0]
        self.app.store = TelemetryStore(source_mode="replay", history_seconds=900, stale_after=5.0)
        self.app.store.set_replay_clock(lambda: self.clock[0], lambda: 1_700_000_000.0 + self.clock[0])
        self.reading = demo_snapshot(1).readings["demo:cpu_temp"]
        self.app.selected_sensor = self.reading.key
        self.app.config.update(cards_initialized=True, cards_keys=[self.reading.key], cards_columns=1, history_initialized=True, history_keys=[self.reading.key])

    def sample(self, at, value):
        self.clock[0] = at
        reading = replace(self.reading, value=value)
        self.app.store.ingest(Snapshot(int(at * 100) + 1, {reading.key: reading}))

    def test_axis_shortcuts_and_settings_persist_without_changing_default(self):
        self.assertEqual(self.app.config["history_x_axis"], "samples")
        self.app.view = "history"
        self.app._handle_event(Event("text", text="z"))
        self.assertEqual(self.app.config["history_x_axis"], "time")
        self.app._handle_event(Event("text", text="}"))
        self.assertEqual(self.app.config["history_chart_seconds"], 120)
        self.app._handle_event(Event("text", text="{"))
        self.assertEqual(self.app.config["history_chart_seconds"], 60)
        self.app.view = "sensors"
        self.app._handle_event(Event("text", text="z"))
        self.assertEqual(self.app.config["history_x_axis"], "time")
        config, error = normalize(self.app.config)
        self.assertIsNone(error)
        self.assertEqual((config["history_x_axis"], config["history_chart_seconds"]), ("time", 60))

    def test_plot_gap_marker_survives_short_provider_failure(self):
        self.sample(0.0, 20.0)
        self.sample(1.0, 30.0)
        self.app.store.source_error("mapping disappeared")
        self.sample(1.1, 40.0)
        samples = self.app._history_values(self.reading.key)
        self.assertEqual(samples.breaks, {2})
        for mode in ("samples", "time"):
            self.app.config["history_x_axis"] = mode
            canvas = Canvas(60, 8)
            self.app._draw_history_chart(canvas, 0, 0, 60, 8, samples)
            self.assertIn("!", "".join(cell.char for row in canvas.cells for cell in row))

    def test_elapsed_time_axis_stays_on_old_recording_after_eof(self):
        self.sample(0.0, 20.0)
        self.sample(1.0, 30.0)
        self.app.config.update(history_x_axis="time", history_chart_seconds=10)
        self.app.store.complete_replay()
        samples = self.app._history_values(self.reading.key)
        expected = self.app._history_columns(samples, 20)
        self.clock[0] = 10000.0
        self.assertEqual(self.app._history_columns(samples, 20), expected)
        self.assertTrue(expected)

    def test_empty_time_window_renders_without_guessing_axis_range(self):
        self.sample(0.0, 20.0)
        self.app.config.update(history_x_axis="time", history_chart_seconds=10)
        self.clock[0] = 20.0
        records, _ = self.app.store.snapshot()
        canvas = Canvas(120, 32)
        self.app._draw_history_graph(canvas, 1, 1, 118, 30, records)
        text = "".join(cell.char for row in canvas.cells for cell in row)
        self.assertIn("No observations in this time window", text)
        self.app._draw_cards_page(Canvas(120, 32), 120, 32, records)

    def test_time_bin_envelope_preserves_a_spike_when_last_value_is_low(self):
        self.app.config.update(history_x_axis="time", history_chart_seconds=10)
        self.sample(0.0, 0.0)
        self.sample(0.1, 100.0)
        self.sample(0.2, 0.0)
        self.clock[0] = 10.0
        samples = self.app._history_values(self.reading.key)
        canvas = Canvas(10, 8)
        self.app._draw_history_chart(canvas, 0, 0, 10, 8, samples, unit="%")
        self.assertNotEqual(canvas.cells[0][0].char, " ", "the peak envelope must reach the top row")


if __name__ == "__main__":
    unittest.main()
