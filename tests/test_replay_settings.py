"""Display changes cannot rewrite the source semantics of a recorded session."""

import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.sessions import SessionWriter
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class ReplaySettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        recording = self.path / "recording.jsonl"
        snapshot = demo_snapshot(1)
        with SessionWriter(recording, "simulated-demo", 1.25, 10.0, created_at=1_700_000_000.0) as writer:
            writer.snapshot(snapshot, 0.0, 1_700_000_000.0, "demo", True)
            writer.snapshot(snapshot, 6.0, 1_700_000_006.0, "demo", False)
            writer.finish(20.0, "complete")
        self.app = TUIApp(self.path / "state", deepcopy(DEFAULT_CONFIG), replay_path=recording, replay_speed=100.0)
        # Opening before the worker reads its header must be safe as well.
        self.app._open_settings()
        self.assertEqual(self.app.settings_draft["stale_after"], "5")
        ready = threading.Event()

        def updated():
            self.app._source_updated.set()
            if self.app.reader.elapsed >= 6.0:
                if not self.app.reader.paused:
                    self.app.reader.set_paused(True)
                ready.set()

        self.app.reader.on_update = updated
        self.addCleanup(self.app.reader.stop)
        self.app.reader.start()
        self.assertTrue(ready.wait(2.0), "replay did not reach its second recorded observation")
        self.assertEqual(self.app.store.stale_after, 10.0)
        self.assertEqual(self.app.store.source_age(), 6.0)
        self.assertEqual(self.app.store.quality(self.app.store.records["demo:fan"]), "historical")

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def test_unrelated_display_and_retention_changes_keep_recorded_freshness(self):
        self.app.settings_draft.update(ascii=True, colour_mode="16", history_seconds="3600")
        self.key("enter")
        self.assertIsNone(self.app.overlay)
        self.assertTrue(self.app.ascii_only)
        self.assertEqual(self.app.colour_mode, "16")
        self.assertEqual(self.app.store.history_seconds, 3600)
        self.assertEqual(self.app.store.stale_after, 10.0)
        self.assertEqual(self.app.store.source_age(), 6.0)
        self.assertEqual(self.app.store.quality(self.app.store.records["demo:fan"]), "historical")
        self.assertEqual(self.app.reader.speed, 100.0)
        config, error = load_config(self.path / "state")
        self.assertIsNone(error)
        self.assertEqual(config["stale_after"], DEFAULT_CONFIG["stale_after"])
        self.assertEqual(config["poll_interval"], DEFAULT_CONFIG["poll_interval"])
        self.assertTrue(config["ascii"])
        self.assertEqual(config["history_seconds"], 3600)

    def test_fixed_source_settings_reject_all_editor_input_paths(self):
        for index, field in ((0, "poll_interval"), (1, "stale_after")):
            with self.subTest(field=field):
                self.app.settings_index = index
                before = self.app.settings_draft[field]
                for key in ("left", "right", "backspace", "ctrl+a"):
                    self.key(key)
                self.app._handle_event(Event("text", text="1"))
                self.app._handle_event(Event("paste", text="99"))
                self.assertEqual(self.app.settings_draft[field], before)
                self.assertFalse(self.app.settings_editing)

    def test_recorded_values_and_fixed_controls_fit_minimum_terminal(self):
        for index in (0, 1):
            self.app.settings_index = index
            self.app.hits = []
            canvas = Canvas(40, 10)
            self.app._draw_settings(canvas, 40, 10)
            text = screen(canvas)
            self.assertIn("Recorded", text)
            self.assertIn("10 s", text)
            self.assertIn("fixed", text)
            self.assertIn("Replay keeps recorded timing", text)
            self.assertFalse(any(hit.action == "settings_adjust" and hit.payload[0] in (0, 1) for hit in self.app.hits))
            self.assertTrue(any(hit.action == "settings_save" for hit in self.app.hits))
            self.assertTrue(all(0 <= hit.x and hit.x + hit.width <= 40 and 0 <= hit.y and hit.y + hit.height <= 10
                                for hit in self.app.hits))
        self.key("escape")
        self.key("f3")
        self.assertEqual(self.app.settings_draft["stale_after"], "10")

    def test_fixed_values_are_not_validated_or_persisted_even_if_draft_is_old(self):
        self.app.settings_draft.update(poll_interval="nan", stale_after="-999", ascii=True)
        self.key("enter")
        self.assertIsNone(self.app.overlay)
        self.assertTrue(self.app.ascii_only)
        self.assertEqual(self.app.store.stale_after, 10.0)
        self.assertEqual(self.app.config["stale_after"], DEFAULT_CONFIG["stale_after"])
        self.assertEqual(self.app.config["poll_interval"], DEFAULT_CONFIG["poll_interval"])


if __name__ == "__main__":
    unittest.main()
