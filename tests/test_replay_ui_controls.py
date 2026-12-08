"""Replay controls manipulate a real recorded source and preserve its workspace."""

import tempfile
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.sessions import SessionWriter
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class ReplayUIControlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.recording = self.path / "recording.jsonl"
        with SessionWriter(self.recording, "simulated-demo", 0.75, 5.0, created_at=1_700_000_000.0) as writer:
            for sequence, at in enumerate((0.0, 20.0), start=1):
                writer.snapshot(demo_snapshot(sequence), at, 1_700_000_000.0 + at, "demo", True)
            writer.finish(21.0, "complete")
        self.app = TUIApp(self.path / "state", deepcopy(DEFAULT_CONFIG), replay_path=self.recording)
        self.app._save = Mock()
        ready = threading.Event()

        def updated():
            self.app._source_updated.set()
            ready.set()

        self.app.reader.on_update = updated
        self.addCleanup(lambda: self.app.reader.stop())
        self.app.reader.start()
        self.assertTrue(ready.wait(2.0))
        self.assertEqual(self.app.store.snapshot()[1].sample_count, 1)

    def test_f4_freezes_recorded_time_inside_editor_without_consuming_its_text(self):
        self.app.overlay = "filter"
        self.app.overlay_query = "kind:temperature"
        self.app._handle_event(Event("key", key="f4"))
        self.assertTrue(self.app.reader.paused)
        position, age = self.app.reader.position, self.app.store.source_age()
        time.sleep(.02)
        self.assertEqual(self.app.reader.position, position)
        self.assertEqual(self.app.store.source_age(), age)
        self.assertEqual(self.app.overlay_query, "kind:temperature")
        self.assertEqual(self.app.overlay, "filter")
        self.app.config["history_x_axis"] = "time"
        self.assertEqual(self.app._refresh_delay(self.app.store.snapshot()[1]), 1.0)
        self.app._handle_event(Event("key", key="f4"))
        self.assertFalse(self.app.reader.paused)
        self.assertLessEqual(self.app._refresh_delay(self.app.store.snapshot()[1]), .25)

    def test_paused_provenance_and_source_controls_fit_minimum_size(self):
        self.app.reader.set_paused(True)
        self.app._message("Transient message may fill all remaining width")
        records, status = self.app.store.snapshot()
        compact = Canvas(40, 10)
        self.app._draw_compact_chrome(compact, 40, status)
        self.assertIn("REPLAY PAUSED", screen(compact).splitlines()[0])
        normal = Canvas(40, 10)
        self.app._draw_chrome(normal, 40, 10, records, status)
        self.assertIn("REPLAY · PAUSED", screen(normal).splitlines()[0])
        self.app.hits = []
        source = Canvas(40, 10)
        self.app._draw_source_page(source, 40, 10, records, status)
        controls = [hit for hit in self.app.hits if hit.action == "command"]
        self.assertEqual({hit.payload for hit in controls}, {"replay.toggle_pause", "replay.slower", "replay.faster", "replay.restart"})
        for hit in controls:
            self.assertGreaterEqual(hit.x, 0)
            self.assertLessEqual(hit.x + hit.width, 40)
        hit = next(hit for hit in controls if hit.payload == "replay.toggle_pause")
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))
        self.assertFalse(self.app.reader.paused)

    def test_speed_commands_use_current_rate_and_keep_paused_position(self):
        self.app.reader.set_paused(True)
        self.app.reader.set_speed(1.3)
        position = self.app.reader.position
        self.app._dispatch("replay.faster")
        self.assertEqual(self.app.reader.speed, 2.0)
        self.app._dispatch("replay.slower")
        self.assertEqual(self.app.reader.speed, 1.0)
        for _ in range(15):
            self.app._dispatch("replay.slower")
        self.assertEqual(self.app.reader.speed, .1)
        for _ in range(15):
            self.app._dispatch("replay.faster")
        self.assertEqual(self.app.reader.speed, 100.0)
        self.assertEqual(self.app.reader.position, position)
        self.app.reader.set_speed(.5)
        canvas = Canvas(120, 40)
        self.app._draw_source_page(canvas, 120, 40, *self.app.store.snapshot())
        self.assertIn("Playback speed: 0.5×", screen(canvas))
        self.assertIn(f"Recorded elapsed: {position:g} s", screen(canvas))

    def test_source_speed_keys_match_pointer_controls_without_changing_layout(self):
        self.app.reader.set_paused(True)
        self.app.view = "source"
        position = self.app.reader.position
        layout = (self.app.column_ratio, self.app.row_ratio)
        for key, speed in (("+", 2.0), ("=", 4.0), ("-", 2.0)):
            self.app._handle_event(Event("text", text=key))
            self.assertEqual(self.app.reader.speed, speed)
            self.assertEqual(self.app.view, "source")
            self.assertEqual((self.app.column_ratio, self.app.row_ratio), layout)
            self.assertEqual(self.app.reader.position, position)
        self.app.overlay = "filter"
        self.app.overlay_query = ""
        self.app._handle_event(Event("text", text="-"))
        self.app._handle_event(Event("text", text="+"))
        self.assertEqual(self.app.overlay_query, "-+")
        self.assertEqual(self.app.reader.speed, 2.0)
        self.app.overlay = None
        self.app.view = "cards"
        self.app._handle_event(Event("text", text="+"))
        self.assertEqual(self.app.reader.speed, 2.0)

    def test_source_footer_describes_active_replay_controls_and_one_settings_hint(self):
        self.app.view = "source"
        for paused, action in ((False, "F4 pause"), (True, "F4 resume")):
            self.app.reader.set_paused(paused)
            canvas = Canvas(40, 10)
            self.app._draw_footer(canvas, 40, 10, *self.app.store.snapshot())
            hint = screen(canvas).splitlines()[-1]
            self.assertIn(action, hint)
            self.assertIn("-/+ speed", hint)
            self.assertIn("↑↓ scroll", hint)
            self.assertNotIn("retry", hint)
        self.app.reader.set_speed(100.0)
        self.app.reader.set_paused(False)
        self.app.reader.thread.join(2.0)
        self.assertTrue(self.app.reader.finished)
        canvas = Canvas(200, 10)
        self.app._draw_footer(canvas, 200, 10, *self.app.store.snapshot())
        hint = screen(canvas).splitlines()[-1]
        self.assertIn("Restart button", hint)
        self.assertNotIn("retry", hint)
        self.assertEqual(hint.count("F3 settings"), 1)
        for demo in (False, True):
            app = TUIApp(self.path / "other", deepcopy(DEFAULT_CONFIG), demo=demo)
            app.view = "source"
            canvas = Canvas(200, 10)
            app._draw_footer(canvas, 200, 10, *app.store.snapshot())
            hint = screen(canvas).splitlines()[-1]
            self.assertIn("Ctrl+R retry", hint)
            self.assertNotIn("F4", hint)
            self.assertEqual(hint.count("F3 settings"), 1)

    def test_restart_uses_fresh_store_and_preserves_selection_and_configuration(self):
        self.app.reader.set_speed(100.0)
        self.app.reader.thread.join(2.0)
        self.assertTrue(self.app.reader.finished)
        self.app.reader.set_speed(4.0)
        old_reader, old_store = self.app.reader, self.app.store
        self.app.config.update(cards_keys=["demo:fan", "demo:cpu_temp"], cards_initialized=True,
                               history_keys=["demo:fan"], history_initialized=True,
                               history_groups=[{"name": "Cooling", "metrics": ["demo:fan"]}])
        self.app.selected_sensor = "demo:fan"
        before = deepcopy(self.app.config)
        self.app._dispatch("replay.restart")
        deadline = time.monotonic() + 2.0
        while not self.app.store.snapshot()[1].sample_count and time.monotonic() < deadline:
            self.app._source_updated.wait(.02)
            self.app._source_updated.clear()
        self.assertIsNot(self.app.reader, old_reader)
        self.assertIsNot(self.app.store, old_store)
        self.assertFalse(old_reader.thread.is_alive())
        self.assertEqual(self.app.reader.speed, 4.0)
        self.assertFalse(self.app.reader.paused)
        self.assertEqual(self.app.selected_sensor, "demo:fan")
        self.assertEqual(self.app.config, before)
        self.assertEqual(len(self.app.store.history_for("demo:fan")), 1)
        self.assertEqual(len(old_store.history_for("demo:fan")), 2)
        self.assertEqual(self.app.store.source_mode, "replay")

    def test_finished_f4_does_not_resurrect_or_append_history(self):
        self.app.reader.set_speed(100.0)
        self.app.reader.thread.join(2.0)
        before = self.app.store.history_for("demo:fan")
        self.app._handle_event(Event("key", key="f4"))
        self.assertTrue(self.app.reader.finished)
        self.assertFalse(self.app.reader.paused)
        self.assertEqual(self.app.store.history_for("demo:fan"), before)
        self.assertIn("Restart", self.app.status_message)
        canvas = Canvas(40, 10)
        self.app._draw_compact_chrome(canvas, 40)
        self.assertIn("REPLAY ENDED", screen(canvas))

    def test_replay_controls_never_pause_or_restart_live_or_demo_readers(self):
        for demo in (False, True):
            app = TUIApp(self.path / "other", deepcopy(DEFAULT_CONFIG), demo=demo)
            app.reader = Mock()
            store = app.store
            for command in ("replay.toggle_pause", "replay.slower", "replay.faster", "replay.restart"):
                app._dispatch(command)
                self.assertIs(app.store, store)
            self.assertFalse(app.reader.mock_calls)

    def test_hidden_chrome_keeps_live_and_demo_faults_visible_during_toasts(self):
        for demo in (False, True):
            app = TUIApp(self.path / "other", deepcopy(DEFAULT_CONFIG), demo=demo)
            now = [0.0]
            app.store = TelemetryStore(stale_after=1.0, source_mode="demo" if demo else "live",
                                       monotonic_clock=lambda: now[0], wall_clock=lambda: now[0] + 1000.0)
            app.store.ingest(demo_snapshot(1))
            app._message("Transient message may fill all remaining width")
            now[0] = 2.0
            canvas = Canvas(40, 10)
            app._draw_compact_chrome(canvas, 40)
            self.assertIn("STALE", screen(canvas).splitlines()[0])
            app.store.source_error("publisher disappeared")
            canvas = Canvas(40, 10)
            app._draw_compact_chrome(canvas, 40)
            self.assertIn("OFFLINE", screen(canvas).splitlines()[0])
            self.assertIn("DEMO" if demo else "SM2", screen(canvas).splitlines()[0])


if __name__ == "__main__":
    unittest.main()
