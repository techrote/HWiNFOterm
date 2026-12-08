"""Interaction regressions for large saved card workspaces and missing sensors."""

import tempfile
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.hwinfo import Snapshot
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


class DashboardNavigationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        template = demo_snapshot(1).readings["demo:cpu_temp"]
        readings = {
            f"sensor:{index:03}": replace(template, key=f"sensor:{index:03}", label=f"Metric {index:03}")
            for index in range(40)
        }
        self.app.store.ingest(Snapshot(1, readings))
        self.keys = list(readings)
        self.app.config.update(
            cards_keys=self.keys.copy(), cards_initialized=True, cards_columns=3,
            history_keys=self.keys.copy(), history_initialized=True,
            history_chart_rows={key: 8 if index % 3 else 1 for index, key in enumerate(self.keys)},
        )
        self.app.view = "cards"
        self.app.cards_selected_index = 0

    def draw(self, view="cards", width=100, height=28):
        canvas = Canvas(width, height)
        self.app.hits = []
        records, _ = self.app.store.snapshot()
        if view == "cards":
            self.app._draw_cards_page(canvas, width, height, records)
        else:
            self.app._draw_recent_page(canvas, width, height, records)
        return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)

    def key(self, key, **modifiers):
        self.app._handle_event(Event("key", key=key, **modifiers))

    def test_keyboard_card_assignment_edits_existing_slot(self):
        self.app.cards_selected_index = 4
        self.key("enter")
        self.assertEqual(self.app.overlay, "cards_edit")
        self.assertFalse(self.app.cards_edit_append)
        self.app._assign_card("sensor:010")
        self.assertEqual(len(self.app.config["cards_keys"]), 40)
        self.assertEqual(self.app.config["cards_keys"][4], "sensor:010")
        self.assertEqual(self.app.selected_sensor, "sensor:010")

    def test_add_remove_and_reorder_are_keyboard_accessible(self):
        self.app._handle_event(Event("text", text="n"))
        self.assertEqual(self.app.overlay, "cards_edit")
        self.assertTrue(self.app.cards_edit_append)
        self.app._assign_card("sensor:003")
        self.assertEqual(self.app.cards_selected_index, 40)
        self.key("up", control=True)
        self.assertEqual(self.app.cards_selected_index, 39)
        self.assertEqual(self.app.config["cards_keys"][39:], ["sensor:003", "sensor:039"])
        self.key("delete")
        self.assertEqual(self.app.config["cards_keys"], self.keys)

    def test_move_preserves_relative_order_of_intervening_cards(self):
        self.app._reorder_card(1, 4)
        self.assertEqual(self.app.config["cards_keys"][:6], [
            "sensor:000", "sensor:002", "sensor:003", "sensor:004", "sensor:001", "sensor:005",
        ])
        self.assertEqual(self.app.cards_selected_index, 4)

    def test_keyboard_selected_card_stays_visible_across_variable_heights(self):
        for _ in range(27):
            self.key("down")
        self.draw()
        visible = [hit.payload for hit in self.app.hits if hit.action == "cards_card"]
        self.assertIn(27, visible)
        self.assertEqual(self.app.selected_sensor, "sensor:027")
        self.key("home")
        self.draw()
        visible = [hit.payload for hit in self.app.hits if hit.action == "cards_card"]
        self.assertIn(0, visible)
        self.key("end")
        self.draw()
        visible = [hit.payload for hit in self.app.hits if hit.action == "cards_card"]
        self.assertIn(39, visible)

    def test_recent_selection_stays_visible_and_mouse_scroll_is_independent(self):
        self.app.view = "recent"
        self.app.selected_sensor = "sensor:000"
        self.key("end")
        self.draw("recent")
        visible = [hit.payload for hit in self.app.hits if hit.action == "recent_metric_select"]
        self.assertIn("sensor:039", visible)
        self.app.tile_scroll["recent"] = 0
        self.app._scroll(1, tile="recent")
        self.draw("recent")
        self.assertEqual(self.app.tile_scroll["recent"], 3)

    def test_missing_card_remains_visible_selectable_and_reassignable(self):
        self.app.config["cards_keys"] = ["disconnected:key", "sensor:001"]
        self.app.cards_selected_index = 0
        screen = self.draw()
        self.assertIn("disconnected:key", screen)
        self.assertTrue(any(hit.action == "cards_card" and hit.payload == 0 for hit in self.app.hits))
        self.key("enter")
        self.app._assign_card("sensor:002")
        self.assertEqual(self.app.config["cards_keys"], ["sensor:002", "sensor:001"])

    def test_missing_recent_metric_retains_its_place(self):
        self.app.config["history_keys"] = ["disconnected:key", "sensor:001"]
        self.app.view = "recent"
        self.draw("recent")
        keys = [hit.payload for hit in self.app.hits if hit.action == "recent_metric_select"]
        self.assertEqual(keys, ["disconnected:key", "sensor:001"])

    def test_arrow_selection_synchronizes_watch_and_pin_target(self):
        self.key("right")
        self.assertEqual(self.app.selected_sensor, "sensor:001")
        self.key("left")
        self.assertEqual(self.app.selected_sensor, "sensor:000")
        self.app._dispatch("watch.add")
        self.assertEqual(self.app.watch_form["sensor"], "sensor:000")

    def test_cards_commands_do_not_capture_keys_in_other_views(self):
        self.app.view = "sensors"
        self.app._handle_event(Event("text", text="n"))
        self.assertIsNone(self.app.overlay)
        self.app.selected_sensor = "sensor:001"
        self.key("enter")
        self.assertEqual(self.app.view, "history")

    def test_overscroll_clamps_saved_grid_offset(self):
        self.app.tile_scroll["cards"] = 999999
        self.draw()
        self.assertEqual(self.app.tile_scroll["cards"], 13)
        self.assertTrue(any(hit.action == "cards_card" and hit.payload == 39 for hit in self.app.hits))


if __name__ == "__main__":
    unittest.main()
