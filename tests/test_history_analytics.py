"""History math uses complete time windows and survives every finite float."""

import math
import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.analytics import chart_fraction, finite_mean, time_weighted_average
from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.terminal import Canvas
from hwinfo_term.tui import TUIApp


class HistoryMathTests(unittest.TestCase):
    def test_extreme_range_preserves_endpoints_and_midpoint(self):
        maximum = float.fromhex("0x1.fffffffffffffp+1023")
        for low, high in ((-maximum, maximum), (-1e308, 1e308), (0.0, maximum), (0.0, 5e-324)):
            with self.subTest(bounds=(low, high)):
                self.assertEqual(chart_fraction(low, low, high), 0.0)
                self.assertEqual(chart_fraction(high, low, high), 1.0)
        self.assertEqual(chart_fraction(0.0, -maximum, maximum), 0.5)
        self.assertEqual(chart_fraction(7.0, 7.0, 7.0), 0.5)

    def test_normalization_is_monotone_across_wide_dynamic_ranges(self):
        values = [-1e308, -1e200, -1e100, -1.0, 0.0, 1.0, 1e100, 1e200, 1e308]
        fractions = [chart_fraction(value, values[0], values[-1]) for value in values]
        self.assertEqual(fractions, sorted(fractions))
        self.assertTrue(all(math.isfinite(value) and 0 <= value <= 1 for value in fractions))

    def test_mean_does_not_overflow_or_invent_missing_values(self):
        maximum = float.fromhex("0x1.fffffffffffffp+1023")
        self.assertEqual(finite_mean([maximum] * 1800), maximum)
        self.assertEqual(finite_mean([-maximum, maximum] * 900), 0.0)
        self.assertEqual(finite_mean([0.0, 0.0]), 0.0)
        self.assertIsNone(finite_mean([]))
        self.assertIsNone(finite_mean([float("nan")]))

    def test_variable_cadence_average_weights_elapsed_time(self):
        # 20°C for nine seconds then 80°C for one second, not a 50°C sample mean.
        samples = [(0.0, 20.0), (9.0, 80.0), (10.0, 80.0)]
        self.assertEqual(time_weighted_average(samples, 0.0, 10.0, 20.0), 26.0)
        self.assertEqual(time_weighted_average(samples, 5.0, 10.0, 20.0), 32.0)

    def test_partial_stale_or_nonmonotone_windows_are_unavailable(self):
        for samples, start, end, gap in (
            ([(1.0, 1.0), (10.0, 1.0)], 0.0, 10.0, 20.0),
            ([(0.0, 1.0), (10.0, 1.0)], 0.0, 20.0, 10.0),
            ([(0.0, 1.0), (10.0, 1.0)], 0.0, 10.0, 10.0),
            ([(0.0, 1.0), (9.0, 1.0), (8.0, 1.0)], 0.0, 10.0, 20.0),
            ([(0.0, 1.0), (11.0, 1.0)], 0.0, 10.0, 20.0),
        ):
            with self.subTest(samples=samples, bounds=(start, end, gap)):
                self.assertIsNone(time_weighted_average(samples, start, end, gap))

    def test_time_average_survives_finite_extremes_and_duplicate_times(self):
        samples = [(0.0, 1e308), (0.0, -1e308), (1.0, 1e308), (2.0, 1e308)]
        self.assertEqual(time_weighted_average(samples, 0.0, 2.0, 5.0), 0.0)
        self.assertEqual(time_weighted_average([(0.0, 1e308), (1.0, 1e308)], 0.0, 1.0, 5.0), 1e308)


class HistoryRenderingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.clock = [0.0]
        self.app.store = TelemetryStore(history_seconds=900, stale_after=5.0, source_mode="replay")
        self.app.store.set_replay_clock(lambda: self.clock[0], lambda: 1_700_000_000.0 + self.clock[0])
        self.reading = demo_snapshot(1).readings["demo:cpu_temp"]
        self.app.selected_sensor = self.reading.key
        self.app.config.update(history_keys=[self.reading.key], history_initialized=True, history_show_averages=True, cards_keys=[self.reading.key], cards_initialized=True)

    def sample(self, at, value, unit="°C"):
        self.clock[0] = float(at)
        reading = replace(self.reading, value=value, unit=unit, maximum=value, minimum=value)
        self.app.store.ingest(Snapshot(int(at) + 1, {reading.key: reading}))

    def test_all_chart_styles_render_signed_extremes_at_small_and_large_sizes(self):
        for unit in ("°C", "%", "V"):
            for index, value in enumerate((-1e308, 1e308, 1e308), 1):
                self.sample(index, value, unit)
            records, _ = self.app.store.snapshot()
            record = records[self.reading.key]
            samples = self.app.store.history_for(record.reading.key)
            for style in ("block", "stem", "point"):
                self.app.config["history_chart_styles"][record.reading.key] = style
                for width, height in ((40, 10), (200, 60)):
                    with self.subTest(unit=unit, style=style, size=(width, height)):
                        canvas = Canvas(width, height)
                        self.app._draw_history_graph(canvas, 1, 1, width - 2, height - 2, records)
                        self.app._draw_history_chart(canvas, 0, 0, width, height, samples, style=style, unit=unit)
                        self.app._draw_sparkline(canvas, 0, 0, width, samples, style=style, unit=unit)
                        self.app._sparkline_for_height([value for _, value in samples], width, height)
                        self.assertTrue(canvas.render(self.app.theme)[0])

    def test_rolling_averages_use_recorded_clock_and_full_uninterrupted_window(self):
        for at in range(61):
            self.sample(at, 20.0)
        record = self.app.store.snapshot()[0][self.reading.key]
        values = dict(self.app._history_stats_values(record, self.app.store.history_for(record.reading.key), 20))
        self.assertEqual(values["Avg 1m"], "20.0 °C")
        self.assertEqual(values["Avg 5m"], "—")
        self.app.store.source_error("brief outage")
        self.sample(61, 80.0)
        record = self.app.store.snapshot()[0][self.reading.key]
        self.assertEqual(len(self.app.store.history_for(record.reading.key)), 62)
        values = dict(self.app._history_stats_values(record, self.app.store.history_for(record.reading.key), 20))
        self.assertEqual(values["Avg 1m"], "—")

    def test_stale_average_disappears_and_replay_completion_freezes_average(self):
        for at in range(61):
            self.sample(at, 20.0)
        self.app.store.complete_replay()
        samples = self.app.store.continuous_history_for(self.reading.key)
        self.clock[0] = 1000.0
        self.assertEqual(self.app._rolling_average(samples, 60.0), 20.0)

    def test_missing_history_and_extreme_formatting_are_explicit(self):
        self.sample(1, None)
        self.app.config["cards_columns"] = 1
        records, _ = self.app.store.snapshot()
        canvas = Canvas(80, 24)
        self.app._draw_cards_page(canvas, 80, 24, records)
        self.assertIn("Waiting for sensor", "".join(cell.char for row in canvas.cells for cell in row))
        self.assertEqual(self.app._format_value(1e308, "V"), "1e+308 V")
        self.assertNotEqual(self.app._format_value(5e-324), "0.0")


if __name__ == "__main__":
    unittest.main()
