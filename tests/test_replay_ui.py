"""Recorded data stays usable and visibly historical throughout the TUI."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.model import demo_snapshot
from hwinfo_term.sessions import ReplayThread, SessionWriter
from hwinfo_term.terminal import Canvas
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class ReplayUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.recording = self.path / "session.jsonl"
        with SessionWriter(self.recording, "simulated-demo", 0.75, 5.0, created_at=1_700_000_000.0) as writer:
            writer.snapshot(demo_snapshot(1, now=1_700_000_000.0), 0.0, 1_700_000_000.0, "connected", True)
            writer.finish(0.1, "samples")
        self.app = TUIApp(self.path / "state", deepcopy(DEFAULT_CONFIG), replay_path=self.recording, replay_speed=100.0)
        self.app._save = Mock()
        with patch("hwinfo_term.model.read_snapshot") as read:
            self.app.reader.start()
            self.app.reader.thread.join(timeout=2.0)
            self.assertFalse(self.app.reader.thread.is_alive())
            read.assert_not_called()
        self.records, self.status = self.app.store.snapshot()

    def test_constructor_selects_replay_and_keeps_historical_values_visible(self):
        self.assertIsInstance(self.app.reader, ReplayThread)
        self.assertEqual(self.status.state, "replay_complete")
        record = self.records["demo:cpu_load"]
        self.assertEqual(self.app.store.quality(record), "historical")
        self.assertIn("%", self.app._current_value(record))
        self.assertNotEqual(self.app._current_value(record), "OFFLINE")

    def test_provenance_survives_hidden_chrome_and_transient_messages(self):
        self.app._message("Card assigned")
        for compact in (False, True):
            canvas = Canvas(80, 24)
            if compact:
                self.app._draw_compact_chrome(canvas, 80)
            else:
                self.app._draw_chrome(canvas, 80, 24, self.records, self.status)
            self.assertIn("REPLAY", screen(canvas).splitlines()[0])

    def test_cards_and_sensor_rows_are_individually_labelled_replay(self):
        self.app.view = "cards"
        self.app.config.update(cards_initialized=True, cards_keys=["demo:cpu_load"])
        canvas = Canvas(80, 24)
        self.app._draw_cards_page(canvas, 80, 24, self.records)
        self.assertIn("REPLAY", screen(canvas))
        canvas = Canvas(80, 24)
        self.app._draw_sensor_table(canvas, 1, 3, 78, 18, self.records)
        self.assertIn("REPLAY", screen(canvas))

    def test_source_page_describes_recording_without_live_mapping_claims(self):
        canvas = Canvas(100, 34)
        self.app._draw_source_page(canvas, 100, 34, self.records, self.status)
        text = screen(canvas)
        self.assertIn("REPLAY", text)
        self.assertIn("session.jsonl", text)
        self.assertIn("Disabled during replay", text)
        self.assertNotIn("HWiNFO_SENS_SM2", text)

    def test_replay_and_demo_cannot_share_one_dashboard_source(self):
        with self.assertRaisesRegex(ValueError, "separate sources"):
            TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True, replay_path=self.recording)

    def test_source_diagnostic_exposes_observer_failure_without_losing_values(self):
        self.app.store.notify_update(Mock(side_effect=RuntimeError("observer failure")))
        records, status = self.app.store.snapshot()
        canvas = Canvas(120, 40)
        self.app._draw_source_page(canvas, 120, 40, records, status)
        self.assertIn("Update callback failed: RuntimeError", screen(canvas))
        self.assertEqual(self.app.store.quality(records["demo:cpu_load"]), "historical")
        self.assertNotEqual(self.app._current_value(records["demo:cpu_load"]), "OFFLINE")


if __name__ == "__main__":
    unittest.main()
