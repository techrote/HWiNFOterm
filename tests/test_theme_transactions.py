"""Palette drafts survive navigation and display changes without stealing keys."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import demo_snapshot
from hwinfo_term.terminal import Canvas, Event
from hwinfo_term.tui import TUIApp


def screen(canvas):
    return "\n".join("".join(cell.char for cell in row) for row in canvas.cells)


class ThemeTransactionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True, colour_mode="truecolor")
        self.app._save = Mock(wraps=self.app._save)
        self.app.store.ingest(demo_snapshot(1))
        records, _ = self.app.store.snapshot()
        self.keys = [record.reading.key for record in self.app._ordered_records(records)]
        self.app.selected_sensor = self.keys[0]
        self.original_lut = self.app.theme.lut.copy()
        self.app._open_theme_editor()
        self.app.theme_anchor_index = 1
        self.app._edit_theme("theme.hue_up")
        self.draft = deepcopy(self.app.theme_working)
        self.preview_lut = self.app.theme.lut.copy()
        self.assertNotEqual(self.preview_lut, self.original_lut)

    def key(self, key):
        self.app._handle_event(Event("key", key=key))

    def test_sensor_arrows_and_enter_navigate_without_editing_or_committing_draft(self):
        self.app._dispatch("view.sensors")
        self.key("down")
        self.assertEqual(self.app.selected_sensor, self.keys[1])
        self.assertEqual(self.app.theme_working, self.draft)
        self.key("enter")
        self.assertEqual(self.app.view, "history")
        self.assertTrue(self.app.theme_editing)
        self.assertEqual(self.app.theme_custom, {})
        self.app._save.assert_not_called()

    def test_other_view_shortcuts_do_not_invoke_hidden_editor_commands(self):
        self.app._dispatch("view.history")
        self.app._handle_event(Event("text", text="a"))
        self.assertTrue(self.app.config["history_show_averages"])
        self.assertEqual(self.app.theme_working, self.draft)
        self.app._dispatch("view.sensors")
        self.app._handle_event(Event("text", text="l"))
        self.assertEqual(self.app.config["sensor_quality"], "available")
        self.assertEqual(self.app.theme_working, self.draft)
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved["theme_document"], {})

    def test_returning_to_theme_and_reopening_editor_preserve_same_draft(self):
        draft_object = self.app.theme_working
        self.app._dispatch("view.sensors")
        self.app._dispatch("view.theme")
        self.assertEqual(self.app.theme.lut, self.preview_lut)
        self.assertEqual(self.app.theme_working, self.draft)
        self.app._dispatch("view.dashboard")
        self.app._dispatch("theme.editor")
        self.assertIs(self.app.theme_working, draft_object)
        self.assertEqual(self.app.theme_anchor_index, 1)
        self.assertEqual(self.app.theme.lut, self.preview_lut)

    def test_cancel_after_navigation_restores_committed_palette(self):
        self.app._dispatch("view.sensors")
        self.key("down")
        self.app._dispatch("view.theme")
        self.key("escape")
        self.assertFalse(self.app.theme_editing)
        self.assertIsNone(self.app.theme_working)
        self.assertEqual(self.app.theme_custom, {})
        self.assertEqual(self.app.theme.lut, self.original_lut)

    def test_explicit_commit_command_remains_available_from_another_view(self):
        self.app._dispatch("view.sensors")
        self.app._dispatch("command_palette.open")
        self.app.overlay_query = "Commit palette preview"
        self.key("enter")
        self.assertEqual(self.app.view, "sensors")
        self.assertFalse(self.app.theme_editing)
        self.assertEqual(self.app.theme_custom, self.draft)
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved["theme_document"], self.draft)

    def test_display_settings_preserve_preview_and_cancel_uses_new_capability(self):
        self.app._dispatch("view.sensors")
        self.key("f3")
        self.assertEqual(self.app.overlay, "settings")
        self.app.settings_draft.update(colour_mode="16", ascii=True)
        self.key("enter")
        self.assertTrue(self.app.theme_editing)
        self.assertTrue(self.app.ascii_only)
        self.assertEqual(self.app.theme.colour_mode, "16")
        self.assertEqual(self.app.theme.lut, self.preview_lut)
        self.assertEqual(self.app.theme_working, self.draft)
        saved, _ = load_config(self.path)
        self.assertEqual(saved["theme_document"], {})
        self.app._dispatch("view.theme")
        self.key("escape")
        self.assertEqual(self.app.theme.lut, self.original_lut)
        self.assertEqual(self.app.theme.colour_mode, "16")
        self.assertTrue(self.app.ascii_only)

    def test_display_settings_and_later_commit_persist_both_preferences_and_draft(self):
        self.key("f3")
        self.app.settings_draft.update(colour_mode="mono", ascii=True)
        self.key("enter")
        self.app._dispatch("view.dashboard")
        self.app._dispatch("theme.commit")
        saved, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(saved["colour_mode"], "mono")
        self.assertTrue(saved["ascii"])
        self.assertEqual(saved["theme_document"], self.draft)

    def test_preview_reminder_and_source_provenance_survive_toasts_in_small_headers(self):
        for mode in ("live", "demo", "replay"):
            app = TUIApp(self.path / mode, deepcopy(DEFAULT_CONFIG), demo=mode == "demo",
                         replay_path=self.path / "unopened.jsonl" if mode == "replay" else None)
            if mode == "replay":
                app.reader.set_paused(True)
            app._open_theme_editor()
            app._dispatch("view.sensors")
            app._message("A long transient message that fills all available header space")
            app.store.source_error("Provider unavailable")
            records, status = app.store.snapshot()
            for compact in (False, True):
                with self.subTest(mode=mode, compact=compact):
                    canvas = Canvas(40, 10)
                    if compact:
                        app._draw_compact_chrome(canvas, 40, status)
                    else:
                        app._draw_chrome(canvas, 40, 10, records, status)
                    first_line = screen(canvas).splitlines()[0]
                    self.assertIn("PREVIEW", first_line)
                    self.assertIn({"live": "SM2", "demo": "DEMO", "replay": "REPLAY"}[mode], first_line)
                    if mode == "replay":
                        self.assertIn("PAUSED", first_line)
                    if compact:
                        self.assertIn("OFFLINE", first_line)


if __name__ == "__main__":
    unittest.main()
