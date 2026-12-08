"""Single-reading inspection keeps a real chart at the minimum terminal size."""

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.sessions import SessionWriter
from hwinfo_term.terminal import Event
from hwinfo_term.tui import TUIApp


class CompactHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.now = [0.0]
        self.app.store = TelemetryStore(source_mode="demo", monotonic_clock=lambda: self.now[0],
                                       wall_clock=lambda: 1_700_000_000.0 + self.now[0])
        self.reading = demo_snapshot(1).readings["demo:cpu_temp"]
        for sequence, value in enumerate((10.0, 50.0, 20.0)):
            self.now[0] = float(sequence)
            if sequence == 2:
                self.app.store.source_error("brief synthetic interruption")
            self.app.store.ingest(self.snapshot(sequence, value))
        self.app.view, self.app.selected_sensor = "history", self.reading.key

    def snapshot(self, sequence, value):
        return Snapshot(sequence, {self.reading.key: replace(self.reading, value=value)})

    def draw(self, width=40, height=10):
        with redirect_stdout(io.StringIO()):
            self.app._render_frame(width, height, *self.app.store.snapshot())
        return ["".join(cell.char for cell in row) for row in self.app.previous_frame]

    def test_compact_detail_shows_label_current_value_plot_range_and_gap(self):
        rows = self.draw()
        self.assertIn("CPU Package", rows[4])
        self.assertIn("20.0 °C", rows[5])
        self.assertIn("DEMO", rows[5])
        self.assertIn("!", rows[6])
        self.assertTrue(any(character in rows[6] for character in "▁▂▃▄▅▆▇█"))
        self.assertIn("Y 10.0–50.0", rows[7])
        self.assertIn("3 samples", rows[7])

    def test_time_window_reports_empty_observations_without_discarding_retained_history(self):
        self.app.config.update(history_x_axis="time", history_chart_seconds=10)
        self.now[0] = 30.0
        rows = self.draw()
        self.assertIn("STALE", rows[5])
        self.assertIn("No observations in window", rows[6])
        self.assertIn("3 retained samples", rows[7])
        self.app._handle_event(Event("text", text="z"))
        rows = self.draw()
        self.assertIn("STALE", rows[5])
        self.assertIn("!", rows[6])
        self.assertIn("Y 10.0–50.0", rows[7])
        self.assertEqual(len(self.app.store.history_for(self.reading.key)), 3)

    def test_current_outage_and_missing_values_are_explicit_with_retained_history(self):
        self.app.store.source_error("publisher unavailable")
        self.assertIn("OFFLINE", self.draw()[5])
        self.app.selected_sensor = "absent:reading"
        rows = self.draw()
        self.assertIn("absent:reading", rows[4])
        self.assertIn("MISSING", rows[5])
        self.assertIn("No retained samples", rows[6])

    def test_finite_extremes_remain_renderable_in_narrow_and_wide_short_terminals(self):
        for sequence, value in enumerate((-sys.float_info.max, sys.float_info.max), start=3):
            self.now[0] = float(sequence)
            self.app.store.ingest(self.snapshot(sequence, value))
        for width in (40, 200):
            rows = self.draw(width, 10)
            self.assertIn("1.8e+308", rows[5])
            self.assertIn("Y -1.8e+308–1.8e+308", rows[7])
            self.assertNotIn("nan", "\n".join(rows).lower())

    def test_actual_replay_axis_zoom_and_gap_inspection_work_with_both_chrome_modes(self):
        recording = self.path / "session.jsonl"
        with SessionWriter(recording, "simulated-demo", .75, 5, created_at=1_700_000_000.0) as writer:
            writer.snapshot(self.snapshot(1, 10.0), 0.0, 1_700_000_000.0, "demo", True)
            writer.error("brief interruption", .5, 1_700_000_000.5)
            writer.snapshot(self.snapshot(2, 30.0), 1.0, 1_700_000_001.0, "demo", True)
            writer.finish(1.0, "complete")
        self.app = TUIApp(self.path / "replay-state", deepcopy(DEFAULT_CONFIG), replay_path=recording, replay_speed=100.0)
        self.app._save = Mock()
        self.addCleanup(self.app.reader.stop)
        self.app.reader.start()
        self.app.reader.thread.join(2.0)
        self.assertFalse(self.app.reader.thread.is_alive())
        self.app.view, self.app.selected_sensor = "history", self.reading.key
        for hidden in (False, True):
            self.app.config.update(chrome_hidden=hidden, history_x_axis="samples", history_chart_seconds=60)
            self.app._handle_event(Event("text", text="z"))
            self.assertEqual(self.app.config["history_x_axis"], "time")
            self.app._handle_event(Event("text", text="{"))
            self.assertEqual(self.app.config["history_chart_seconds"], 30)
            rows = self.draw()
            self.assertIn("REPLAY", rows[0])
            self.assertIn("Time 30s", "\n".join(rows))
            self.assertIn("CPU Package", "\n".join(rows))
            self.assertIn("30.0 °C", "\n".join(rows))
            self.assertIn("!", rows[8 if hidden else 6])
            self.app._handle_event(Event("text", text="}"))
            self.assertEqual(self.app.config["history_chart_seconds"], 60)
            self.app._handle_event(Event("text", text="z"))
            self.assertEqual(self.app.config["history_x_axis"], "samples")
            self.assertIn("!", self.draw()[8 if hidden else 6])
        self.assertEqual(len(self.app.store.history_for(self.reading.key)), 2)


if __name__ == "__main__":
    unittest.main()
