"""Runtime settings stay transactional and usable in compact terminals."""

import io
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG, load_config
from hwinfo_term.model import SourceStatus
from hwinfo_term.terminal import Canvas, Event, TerminalSession
from hwinfo_term.tui import SETTINGS_FIELDS, TUIApp


class SettingsUITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.app = TUIApp(self.path, deepcopy(DEFAULT_CONFIG), demo=True)

    def key(self, key, **modifiers):
        self.app._handle_event(Event("key", key=key, **modifiers))

    def text(self, value):
        for char in value:
            self.app._handle_event(Event("text", text=char))

    def test_cancel_discards_draft_without_touching_runtime(self):
        before = deepcopy(self.app.config)
        self.key("f3")
        self.key("right")
        self.text("2.5")
        self.key("escape")
        self.assertEqual(self.app.config, before)
        self.assertEqual(self.app.reader.interval, 0.75)
        self.assertFalse((self.path / "config.json").exists())

    def test_apply_updates_reader_retention_and_display_and_persists_auto(self):
        self.key("f3")
        self.app.settings_draft.update(poll_interval="1.25", stale_after="10", history_seconds="3600", colour_mode="auto", ascii=True, mouse=False)
        self.app._terminal_session = Mock()
        self.key("enter")
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.reader.interval, 1.25)
        self.assertEqual((self.app.store.history_seconds, self.app.store.stale_after), (3600, 10.0))
        self.assertTrue(self.app.ascii_only)
        self.assertFalse(self.app.mouse_enabled)
        self.app._terminal_session.set_mouse_enabled.assert_called_once_with(False)
        config, error = load_config(self.path)
        self.assertIsNone(error)
        self.assertEqual(config["colour_mode"], "auto")
        self.assertEqual(config["poll_interval"], 1.25)
        self.assertTrue(config["ascii"])

    def test_invalid_numeric_value_rejects_entire_settings_update(self):
        self.key("f3")
        self.app.settings_draft.update(poll_interval="1.5", stale_after="inf", mouse=False)
        self.key("enter")
        self.assertEqual(self.app.overlay, "settings")
        self.assertEqual(self.app.settings_index, 1)
        self.assertEqual(self.app.reader.interval, 0.75)
        self.assertTrue(self.app.mouse_enabled)
        self.assertFalse((self.path / "config.json").exists())
        self.app.settings_draft.update(stale_after="10", history_seconds="30.5")
        self.key("enter")
        self.assertEqual(self.app.settings_index, 2)
        self.assertEqual(self.app.reader.interval, 0.75)

    def test_typing_replaces_numeric_value_then_allows_editing(self):
        self.key("f3")
        self.text("2.25")
        self.assertEqual(self.app.settings_draft["poll_interval"], "2.25")
        self.key("backspace")
        self.assertEqual(self.app.settings_draft["poll_interval"], "2.2")
        self.key("ctrl+a")
        self.text("1")
        self.key("tab")
        self.assertEqual(self.app.settings_index, 1)
        self.key("tab", shift=True)
        self.assertEqual(self.app.settings_index, 0)
        self.key("right")
        self.assertEqual(self.app.settings_draft["poll_interval"], "1.25")

    def test_settings_select_and_pointer_controls_fit_40_by_10(self):
        self.key("f3")
        for index in range(len(SETTINGS_FIELDS)):
            self.app.settings_index = index
            self.app.hits = []
            self.app._draw_settings(Canvas(40, 10), 40, 10)
            rows = [hit.payload for hit in self.app.hits if hit.action == "settings_field"]
            self.assertIn(index, rows)
            self.assertTrue(all(hit.x >= 0 and hit.y >= 0 and hit.x + hit.width <= 40 and hit.y + hit.height <= 10 for hit in self.app.hits))
            self.assertTrue(any(hit.action == "settings_save" for hit in self.app.hits))

    def test_minimum_terminal_keeps_command_palette_button_on_screen(self):
        self.app.hits = []
        self.app._draw_chrome(Canvas(40, 10), 40, 10, {}, SourceStatus())
        button = next(hit for hit in self.app.hits if hit.payload == "command_palette.open")
        self.assertLessEqual(button.x + button.width, 40)

    def test_retry_does_not_clear_source_error_before_new_read(self):
        self.app.store.source_error("provider unavailable")
        self.app._dispatch("source.retry")
        self.assertTrue(self.app.reader._wake_event.is_set())
        self.assertEqual(self.app.store.snapshot()[1].state, "unavailable")

    def test_failed_save_is_visible_with_hidden_chrome_after_success_message(self):
        with patch("hwinfo_term.tui.save_config", side_effect=OSError("disk is full")):
            self.assertFalse(self.app._save())
        self.app._message("Card order updated")
        canvas = Canvas(80, 10)
        self.app._draw_compact_chrome(canvas, 80)
        self.assertIn("Could not save settings", "".join(cell.char for cell in canvas.cells[0]))
        self.assertTrue(self.app._save())
        self.assertIsNone(self.app.save_error)

    def test_mouse_mode_can_change_in_an_active_terminal(self):
        session = TerminalSession(mouse=True)
        session._active = True
        with patch("hwinfo_term.terminal.sys.stdout", new_callable=io.StringIO) as output:
            session.set_mouse_enabled(False)
            self.assertIn("\x1b[?1006l", output.getvalue())
            session.set_mouse_enabled(True)
            self.assertIn("\x1b[?1006h", output.getvalue())
        self.assertTrue(session.mouse)

    def test_disabled_mouse_ignores_queued_clicks(self):
        self.app.mouse_enabled = False
        self.app._handle_mouse = Mock()
        self.app._handle_event(Event("mouse", action="press", x=0, y=0))
        self.app._handle_mouse.assert_not_called()


if __name__ == "__main__":
    unittest.main()
