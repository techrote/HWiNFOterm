"""Cards and Recent stay readable and operable at the supported minimum size."""

import io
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
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class CompactCollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.now = [0.0]
        self.app.store = TelemetryStore(source_mode="demo", monotonic_clock=lambda: self.now[0],
                                       wall_clock=lambda: 1_700_000_000.0 + self.now[0])
        template = demo_snapshot(1).readings["demo:cpu_temp"]
        self.keys = [f"sensor:{index:03}" for index in range(40)]
        for elapsed in range(5):
            self.now[0] = float(elapsed)
            readings = {key: replace(template, key=key, label=f"Metric {index:03}", value=40.0 + elapsed)
                        for index, key in enumerate(self.keys)}
            self.app.store.ingest(Snapshot(elapsed, readings))
        self.app.config.update(cards_keys=self.keys.copy(), cards_initialized=True,
                               history_keys=self.keys.copy(), history_initialized=True)
        self.app.view = "cards"
        self.app.cards_selected_index = 0
        self.app.selected_sensor = self.keys[0]

    def draw(self, view="cards", width=40, height=10):
        self.app.view = view
        self.app.hits = []
        canvas = Canvas(width, height)
        records, _ = self.app.store.snapshot()
        if view == "cards":
            self.app._draw_cards_page(canvas, width, height, records)
        else:
            self.app._draw_recent_page(canvas, width, height, records)
        return canvas

    def key(self, key, **modifiers):
        self.app._handle_event(Event("key", key=key, **modifiers))

    def test_minimum_views_show_selection_value_history_and_position(self):
        for view in ("cards", "recent"):
            canvas = self.draw(view)
            text = screen(canvas)
            self.assertIn("Metric 000", text)
            self.assertIn("44.0 °C", text)
            self.assertIn("1/40 Samples", text)
            self.assertIn("›", text)
            self.assertTrue(any(character in text for character in "▁▂▃▄▅▆▇█"))
            self.assertNotIn("Resize the terminal", text)
            self.assertTrue(all(0 <= hit.x and hit.x + hit.width <= 40 and 0 <= hit.y and hit.y + hit.height <= 10
                                for hit in self.app.hits))

    def test_keyboard_boundaries_and_wheel_keep_separate_selection_and_viewport(self):
        for view, action in (("cards", "cards_card"), ("recent", "recent_metric_select")):
            self.draw(view)
            self.key("end")
            self.assertIn("Metric 039", screen(self.draw(view)))
            self.assertIn("40/40", screen(self.draw(view)))
            self.app._handle_event(Event("mouse", action="wheel", wheel=1, x=2, y=6))
            self.draw(view)
            visible = [hit.payload for hit in self.app.hits if hit.action == action]
            self.assertNotIn(39 if view == "cards" else self.keys[39], visible)
            self.assertEqual(self.app.selected_sensor, self.keys[39])
            self.key("up")
            self.assertIn("Metric 038", screen(self.draw(view)))
            self.key("home")
            self.assertIn("Metric 000", screen(self.draw(view)))

    def test_missing_card_is_explicit_and_pointer_assignment_preserves_its_slot(self):
        self.app.config["cards_keys"].append("missing:reading")
        self.key("end")
        text = screen(self.draw())
        self.assertIn("missing:reading", text)
        self.assertIn("MISSING", text)
        self.assertIn("41/41", text)
        hit = next(hit for hit in self.app.hits if hit.action == "cards_card")
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))
        self.app._handle_event(Event("mouse", action="release", button=0, x=hit.x, y=hit.y))
        self.assertEqual(self.app.overlay, "cards_edit")
        self.assertEqual(self.app.cards_edit_index, 40)
        self.app._assign_card(self.keys[2])
        self.assertEqual(len(self.app.config["cards_keys"]), 41)
        self.assertEqual(self.app.config["cards_keys"][-1], self.keys[2])

    def test_missing_recent_slot_keeps_history_target_and_can_be_removed(self):
        self.app.view = "recent"
        self.app.config["history_keys"].append("missing:reading")
        self.key("end")
        self.assertIn("MISSING", screen(self.draw("recent")))
        hit = next(hit for hit in self.app.hits if hit.action == "recent_metric_select")
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))
        self.key("enter")
        self.assertEqual(self.app.view, "history")
        self.assertEqual(self.app.selected_sensor, "missing:reading")
        self.app.view = "recent"
        self.key("delete")
        self.assertEqual(self.app.config["history_keys"], self.keys)

    def test_narrow_recent_toolbar_names_the_group_and_has_usable_controls(self):
        self.app.config["history_groups"] = [{"name": "Cooling", "metrics": self.keys[:2]}]
        self.app.config["active_history_group"] = "Cooling"
        text = screen(self.draw("recent"))
        self.assertIn("Group: Cooling", text)
        self.assertIn("[G groups]", text)
        self.assertIn("Enter history", text)
        self.assertNotIn("drag", text)
        self.assertTrue(any(hit.action == "command" and hit.payload == "history.group_manage" for hit in self.app.hits))

    def test_resizing_between_compact_lists_and_full_grids_reveals_selection(self):
        for view in ("cards", "recent"):
            self.draw(view, 120, 36)
            self.key("end")
            self.draw(view, 120, 36)
            self.assertIn("Metric 039", screen(self.draw(view)))
            self.assertIn("Metric 039", screen(self.draw(view, 120, 36)))
            self.assertEqual(self.app.config["cards_keys"], self.keys)
            self.assertEqual(self.app.config["history_keys"], self.keys)

    def test_compact_pointer_drag_and_keyboard_reorder_keep_card_commands(self):
        self.draw(height=12)
        hits = [hit for hit in self.app.hits if hit.action == "cards_card"]
        self.assertEqual([hit.payload for hit in hits], [0, 1])
        first, second = hits
        self.app._handle_event(Event("mouse", action="press", button=0, x=first.x, y=first.y))
        self.app._handle_event(Event("mouse", action="move", button=0, x=second.x, y=second.y))
        self.app._handle_event(Event("mouse", action="release", button=0, x=second.x, y=second.y))
        self.assertEqual(self.app.config["cards_keys"][:2], [self.keys[1], self.keys[0]])
        self.key("up", control=True)
        self.assertEqual(self.app.config["cards_keys"], self.keys)

    def test_unavailable_and_stale_states_cannot_look_like_current_values(self):
        self.app.store.source_error("Source stopped")
        for view in ("cards", "recent"):
            self.assertIn("OFFLINE", screen(self.draw(view)))
            self.assertNotIn("44.0 °C", screen(self.draw(view)))
        self.now[0] += 1
        self.app.store.ingest(Snapshot(9, {key: record.reading for key, record in self.app.store.records.items()}))
        self.now[0] += 10
        for view in ("cards", "recent"):
            self.assertIn("STALE", screen(self.draw(view)))
            self.assertNotIn("44.0 °C", screen(self.draw(view)))

    def test_full_frame_keeps_provenance_in_live_demo_and_replay_modes(self):
        for mode in ("live", "demo", "replay"):
            app = TUIApp(self.path / mode, deepcopy(self.app.config), demo=mode == "demo",
                         replay_path=self.path / "unused.jsonl" if mode == "replay" else None)
            app._save = Mock()
            app.store = TelemetryStore(source_mode=mode)
            app.store.ingest(Snapshot(1, {key: record.reading for key, record in self.app.store.records.items()}))
            app.cards_selected_index = 0
            app.selected_sensor = self.keys[0]
            for view in ("cards", "recent"):
                app.view = view
                with redirect_stdout(io.StringIO()):
                    app._render_frame(40, 10, *app.store.snapshot())
                text = "\n".join("".join(cell.char for cell in row) for row in app.previous_frame)
                self.assertIn({"live": "HWiNFO SM2", "demo": "SIMULATED DATA", "replay": "REPLAY"}[mode], text.splitlines()[0])
                self.assertIn("44.0 °C", text)
                if mode == "replay":
                    self.assertIn("REPLAY 1/40 Samples", text)


if __name__ == "__main__":
    unittest.main()
