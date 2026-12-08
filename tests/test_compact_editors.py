"""Small terminals keep dialog actions and selected palette/group rows reachable."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.theme import theme_names
from hwinfo_term.tui import TUIApp


class CompactEditorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()
        self.app.store.ingest(demo_snapshot(1))
        self.records, _ = self.app.store.snapshot()
        self.keys = list(self.records)
        self.app.config.update(history_keys=self.keys.copy(), history_initialized=True,
                               history_groups=[{"name": "Thermals", "metrics": []}],
                               active_history_group="Thermals")

    def draw(self, width=40, height=10):
        canvas = Canvas(width, height)
        self.app.hits = []
        if self.app.overlay:
            self.app._draw_overlay(canvas, width, height, self.records)
        else:
            self.app._draw_theme_page(canvas, width, height)
        for hit in self.app.hits:
            with self.subTest(hit=hit):
                self.assertGreaterEqual(hit.x, 0)
                self.assertGreaterEqual(hit.y, 0)
                self.assertLessEqual(hit.x + hit.width, width)
                self.assertLessEqual(hit.y + hit.height, height)
        return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def click(self, action, payload=None):
        hit = next(hit for hit in self.app.hits if hit.action == action and (payload is None or hit.payload == payload))
        self.app._handle_event(Event("mouse", action="press", button=0, x=hit.x, y=hit.y))

    def test_group_manager_shows_membership_at_minimum_size(self):
        self.app._open_history_group_manager()
        self.draw()
        actions = {hit.payload for hit in self.app.hits if hit.action == "history_group_action"}
        self.assertEqual(actions, {"new", "rename", "delete", "done"})
        self.click("history_group_metric", self.keys[0])
        self.assertIn(self.keys[0], self.app.config["history_groups"][0]["metrics"])
        self.key("end")
        self.draw()
        self.assertTrue(any(hit.action == "history_group_metric" and hit.payload == self.keys[-1] for hit in self.app.hits))
        self.key("enter")
        self.assertIn(self.keys[-1], self.app.config["history_groups"][0]["metrics"])
        self.key("home")
        self.draw()
        self.assertEqual(self.app.group_metric_index, 0)

    def test_group_name_save_and_cancel_both_fit_and_work(self):
        self.app._open_history_group_name("new")
        text = self.draw()
        self.assertIn("[Save Enter]", text)
        self.assertIn("[Cancel Esc]", text)
        self.click("history_group_name_cancel")
        self.assertEqual(self.app.overlay, "history_groups")
        self.app._open_history_group_name("new")
        self.app.overlay_query = "Cooling"
        self.draw()
        self.click("history_group_name_save")
        self.assertEqual(self.app.config["active_history_group"], "Cooling")

    def test_group_delete_keep_and_confirm_both_fit_and_work(self):
        self.app._request_history_group_delete()
        text = self.draw()
        self.assertIn("[Keep Esc]", text)
        self.click("history_group_delete_cancel")
        self.assertEqual(len(self.app.config["history_groups"]), 1)
        self.app._request_history_group_delete()
        self.draw()
        self.click("history_group_delete_confirm")
        self.assertFalse(self.app.config["history_groups"])

    def test_exact_colour_apply_and_cancel_both_fit(self):
        self.app._open_theme_editor()
        self.app.theme_working["palette"]["anchors"][0]["locked"] = False
        self.app._edit_theme("theme.anchor_edit")
        text = self.draw()
        self.assertIn("[Apply Enter]", text)
        self.assertIn("[Cancel Esc]", text)
        self.click("theme_hex_cancel")
        self.assertIsNone(self.app.overlay)

    def test_all_32_anchors_can_be_selected_and_seen(self):
        self.app._open_theme_editor()
        self.app.theme_working["palette"]["anchors"] = [
            {"position": index / 31, "colour": "#123456", "locked": False, "label": f"Stop {index + 1}"}
            for index in range(32)
        ]
        for width, height in ((40, 10), (80, 24), (200, 60)):
            for index in (0, 7, 15, 31):
                with self.subTest(size=(width, height), index=index):
                    self.app.theme_anchor_index = index
                    text = self.draw(width, height)
                    self.assertIn(f"{index + 1:2} {index / 31:.3f} #123456", text)
                    self.assertTrue(any(hit.action == "theme_anchor" and hit.payload == index and hit.y >= 5 for hit in self.app.hits))
                    for action in ("theme_commit", "theme_cancel"):
                        hit = next(hit for hit in self.app.hits if hit.action == action)
                        self.assertLess(hit.y, height - 2)

    def test_theme_and_anchor_navigation_stays_in_theme_view(self):
        self.app.view = "theme"
        sensor_before = self.app.selected_sensor
        self.key("end")
        self.assertEqual(self.app.theme_name, theme_names()[-1])
        self.assertIn(theme_names()[-1], self.draw())
        self.key("up")
        self.assertEqual(self.app.theme_name, theme_names()[-2])
        self.assertEqual(self.app.selected_sensor, sensor_before)
        self.app._open_theme_editor()
        self.key("end")
        count = len(self.app.theme_working["palette"]["anchors"])
        self.assertEqual(self.app.theme_anchor_index, count - 1)
        self.app._handle_event(Event("mouse", action="wheel", wheel=1, x=4, y=5))
        self.assertEqual(self.app.theme_anchor_index, count - 2)
        self.key("home")
        self.assertEqual(self.app.theme_anchor_index, 0)

    def test_clicking_current_theme_preserves_committed_custom_palette(self):
        self.app.view = "theme"
        self.app.theme_custom = {"theme": self.app.theme_name, "palette": {"variation": 20}}
        before = deepcopy(self.app.theme_custom)
        self.draw()
        self.click("theme_select", self.app.theme_name)
        self.assertEqual(self.app.theme_custom, before)
        self.app._save.assert_not_called()

    def test_locked_anchor_rejects_exact_colour_edit_and_commit(self):
        self.app._open_theme_editor()
        anchor = self.app.theme_working["palette"]["anchors"][0]
        anchor["locked"] = True
        before = anchor["colour"]
        self.app._edit_theme("theme.anchor_edit")
        self.assertIsNone(self.app.overlay)
        self.assertIn("Unlock", self.app.status_message)
        self.app.theme_colour_draft = "#12abef"
        self.app._commit_theme_hex()
        self.assertEqual(anchor["colour"], before)
        self.app._edit_theme("theme.anchor_lock")
        self.app._commit_theme_hex()
        self.assertEqual(anchor["colour"], "#12abef")

    def test_compact_command_palette_preserves_command_label_space(self):
        self.app.overlay = "palette"
        self.app.overlay_query = "Next theme"
        self.assertIn("Next theme", self.draw())


if __name__ == "__main__":
    unittest.main()
