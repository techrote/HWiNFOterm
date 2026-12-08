"""Bracketed clipboard text is framed data, never dashboard commands."""

import io
import queue
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.terminal import MAX_PASTE_CHARACTERS, MAX_QUEUED_CHARACTERS, Event, TerminalSession
from hwinfo_term.tui import TUIApp


class PasteInputTests(unittest.TestCase):
    def setUp(self):
        self.session = TerminalSession()

    def feed(self, text):
        for char in text:
            self.session._input_queue.put_nowait(char)

    def event(self):
        for _ in range(100):
            event = self.session.next_event(0)
            if event is not None:
                return event
            if self.session._input_queue.empty() and not self.session._pending_input:
                return None
        self.fail("paste did not complete within the bounded parser passes")

    def test_paste_payload_preserves_unicode_and_control_data_without_key_events(self):
        payload = "q\x03w\np 温度"
        self.feed("\x1b[200~" + payload + "\x1b[201~q")
        self.assertEqual(self.event(), Event("paste", text=payload))
        self.assertEqual(self.event(), Event("text", key="q", text="q"))

    def test_fragmented_paste_and_terminator_stay_framed(self):
        self.feed("\x1b[200~hello\x1b[20")
        self.assertIsNone(self.event())
        self.assertTrue(self.session._paste_active)
        self.feed("1~p")
        self.assertEqual(self.event(), Event("paste", text="hello"))
        self.assertEqual(self.event(), Event("text", key="p", text="p"))

    def test_escape_like_text_inside_paste_does_not_end_frame(self):
        payload = "gpu\x1b[31m q \x1b\x1b[20x"
        self.feed("\x1b[200~" + payload + "\x1b[201~")
        self.assertEqual(self.event(), Event("paste", text=payload))

    def test_oversized_paste_is_discarded_and_tail_cannot_run_as_commands(self):
        self.feed("\x1b[200~" + "x" * (MAX_PASTE_CHARACTERS + 100) + "qw\x1b[201~p")
        event = self.event()
        self.assertEqual(event, Event("paste", text="", truncated=True))
        self.assertLessEqual(len(self.session._paste_buffer), MAX_PASTE_CHARACTERS)
        self.assertEqual(self.event(), Event("text", key="p", text="p"))

    def test_incomplete_frame_keeps_late_payload_as_data_and_eof_exits(self):
        self.feed("\x1b[200~hello")
        self.assertIsNone(self.event())
        self.feed("q\x1b[201~")
        self.assertEqual(self.event(), Event("paste", text="helloq"))
        self.feed("\x1b[200~unfinished")
        self.session._input_queue.put_nowait(None)
        self.assertEqual(self.event(), Event("eof"))

    def test_input_backpressure_is_bounded_and_close_unblocks_producer(self):
        self.assertEqual(self.session._input_queue.maxsize, MAX_QUEUED_CHARACTERS)
        self.session._input_queue = queue.Queue(maxsize=1)
        self.session._input_queue.put_nowait("first")
        result = []
        worker = threading.Thread(target=lambda: result.append(self.session._enqueue_input("second")))
        worker.start()
        with patch("hwinfo_term.terminal.sys.stdout", new_callable=io.StringIO):
            self.session.close()
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [False])

    def test_close_restores_bracketed_paste_mode_even_when_mouse_disabled(self):
        self.session.mouse = False
        with patch("hwinfo_term.terminal.sys.stdout", new_callable=io.StringIO) as output:
            self.session.close()
        self.assertIn("\x1b[?2004l", output.getvalue())


class PasteBehaviorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = TUIApp(Path(directory.name), deepcopy(DEFAULT_CONFIG), demo=True)
        self.app._save = Mock()

    def paste(self, text, truncated=False):
        self.app._handle_event(Event("paste", text=text, truncated=truncated))

    def test_dashboard_paste_cannot_quit_navigate_or_mutate_configuration(self):
        before = deepcopy(self.app.config)
        self.paste("qwp8n\x03\n")
        self.assertFalse(self.app.quit_requested)
        self.assertEqual(self.app.view, "dashboard")
        self.assertIsNone(self.app.overlay)
        self.assertEqual(self.app.config, before)

    def test_search_paste_is_plain_text_and_does_not_auto_submit(self):
        self.app._dispatch("sensor.filter")
        self.paste("sensor:GPU\nkind:temperature\x03")
        self.assertEqual(self.app.overlay_query, "sensor:GPU kind:temperature")
        self.assertEqual(self.app.overlay, "filter")
        self.assertEqual(self.app.filter_text, "")
        self.assertFalse(self.app.quit_requested)

    def test_numeric_settings_accept_whole_finite_value_without_applying(self):
        self.app._open_settings()
        self.paste("1.25\n")
        self.assertEqual(self.app.settings_draft["poll_interval"], "1.25")
        self.assertEqual(self.app.reader.interval, 0.75)
        self.paste("nan")
        self.assertEqual(self.app.settings_draft["poll_interval"], "1.25")
        self.paste("q")
        self.assertFalse(self.app.quit_requested)

    def test_palette_hex_paste_is_validated_without_commit(self):
        self.app.overlay = "theme_hex"
        self.paste("#12aB9f")
        self.assertEqual(self.app.theme_colour_draft, "#12aB9f")
        self.assertEqual(self.app.overlay, "theme_hex")
        self.paste("qqqqqq")
        self.assertEqual(self.app.theme_colour_draft, "#12aB9f")

    def test_overflow_never_inserts_a_partial_query(self):
        self.app._dispatch("sensor.filter")
        self.app.overlay_query = "existing"
        self.paste("partial", truncated=True)
        self.assertEqual(self.app.overlay_query, "existing")


if __name__ == "__main__":
    unittest.main()
