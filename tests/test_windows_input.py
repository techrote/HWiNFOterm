"""Native console record translation, including the historical àM collision."""

import ctypes
import os
import unittest
from unittest.mock import Mock, patch

from hwinfo_term.terminal import Event, TerminalSession
from hwinfo_term.windows_input import INPUT_RECORD, KEY_EVENT_RECORD, MOUSE_EVENT_RECORD, WindowsInput


def key(char="", virtual=0, modifiers=0, repeat=1, down=True):
    record = INPUT_RECORD()
    record.EventType = 1
    value = record.Event.KeyEvent
    value.bKeyDown = down
    value.wRepeatCount = repeat
    value.wVirtualKeyCode = virtual
    value.uChar.UnicodeChar = ord(char) if char else 0
    value.dwControlKeyState = modifiers
    return record


def mouse(buttons=0, flags=0, modifiers=0, x=12, y=4):
    record = INPUT_RECORD()
    record.EventType = 2
    value = record.Event.MouseEvent
    value.dwMousePosition.X, value.dwMousePosition.Y = x, y
    value.dwButtonState = buttons
    value.dwControlKeyState = modifiers
    value.dwEventFlags = flags
    return record


class WindowsInputTests(unittest.TestCase):
    def setUp(self):
        self.kernel = Mock()
        self.kernel.GetConsoleScreenBufferInfo.return_value = 0
        self.enabled = True
        self.input = WindowsInput(self.kernel, 10, lambda: self.enabled)
        self.terminal = TerminalSession()
        self.terminal._windows_input = self.input

    def events(self, records):
        for record in records:
            for char in self.input.decode(record):
                self.terminal._input_queue.put_nowait(char)
        result = []
        with patch.object(os, "name", "nt"):
            for _ in range(200):
                event = self.terminal.next_event(0)
                if event is not None:
                    result.append(event)
                if self.terminal._input_queue.empty() and not self.terminal._pending_input:
                    return result
        self.fail("native records did not finish within bounded parser passes")

    def test_fixed_width_layout_matches_win32_abi_on_every_host(self):
        self.assertEqual(ctypes.sizeof(INPUT_RECORD), 20)
        self.assertEqual(INPUT_RECORD.Event.offset, 4)
        self.assertEqual(ctypes.sizeof(KEY_EVENT_RECORD), 16)
        self.assertEqual(KEY_EVENT_RECORD.uChar.offset, 10)
        self.assertEqual(KEY_EVENT_RECORD.dwControlKeyState.offset, 12)
        self.assertEqual(ctypes.sizeof(MOUSE_EVENT_RECORD), 16)

    def test_printable_scan_prefix_is_text_and_native_arrow_is_a_key(self):
        events = self.events([key("à"), key("M"), key("温"), key("度"), key(virtual=0x27), key("\r")])
        self.assertEqual("".join(event.text for event in events), "àM温度")
        self.assertEqual([event.key for event in events if event.kind == "key"], ["right", "enter"])

    def test_surrogate_pair_combines_across_poll_batches_and_key_up(self):
        self.assertEqual(self.events([key("\ud83d")]), [])
        self.assertEqual(self.events([key("\ud83d", down=False), key("\udd25")]), [Event("text", key="🔥", text="🔥")])
        self.assertEqual(self.events([key("x", repeat=3)]), [Event("text", key="x", text="x")] * 3)

    def test_invalid_surrogates_become_replacement_without_eating_following_keys(self):
        events = self.events([key("\ud83d"), key("M"), key("\udd25"), key(virtual=0x2E)])
        self.assertEqual("".join(event.text for event in events), "�M�")
        self.assertEqual(events[-1], Event("key", key="delete"))

    def test_alt_numpad_unicode_commit_is_retained_on_menu_key_release(self):
        records = []
        for char in "\ud83d\udd25":
            records.extend([
                key(virtual=0x12, modifiers=2),
                key(virtual=0x66, modifiers=2), key(virtual=0x66, modifiers=2, down=False),
                key(virtual=0x63, modifiers=2), key(virtual=0x63, modifiers=2, down=False),
                key(char, virtual=0x12, down=False),
            ])
        self.assertEqual(self.events(records), [Event("text", key="🔥", text="🔥")])
        self.assertEqual(self.events([key("à", virtual=0x12, down=False, repeat=0)]), [Event("text", key="à", text="à")])

    def test_virtual_key_modifiers_and_shift_tab_use_common_parser(self):
        events = self.events([key(virtual=0x26, modifiers=0x18), key(virtual=0x71), key("\t", virtual=9, modifiers=0x10)])
        self.assertEqual(events, [Event("key", key="up", control=True, shift=True), Event("key", key="f2"), Event("key", key="tab", shift=True)])

    def test_vt_input_and_bracketed_unicode_paste_remain_framed(self):
        text = "\x1b[200~àM\ud83d\udd25q\x03\n\x1b[201~\x1b[C"
        events = self.events([key(char) for char in text])
        self.assertEqual(events, [Event("paste", text="àM🔥q\x03\n"), Event("key", key="right")])

    def test_mouse_press_drag_release_and_wheel_preserve_coordinates(self):
        events = self.events([mouse(1, modifiers=0x18), mouse(1, flags=1), mouse(), mouse(120 << 16, flags=4), mouse(0xFF880000, flags=4)])
        self.assertEqual(events, [
            Event("mouse", x=12, y=4, button=0, action="press", control=True, shift=True),
            Event("mouse", x=12, y=4, button=0, action="move"),
            Event("mouse", x=12, y=4, button=0, action="release"),
            Event("mouse", x=12, y=4, action="wheel", wheel=1),
            Event("mouse", x=12, y=4, action="wheel", wheel=-1),
        ])

    def test_mouse_uses_visible_viewport_and_ignores_disabled_or_horizontal_events(self):
        def viewport(handle, result):
            result._obj.srWindow.Left, result._obj.srWindow.Top = 2, 3
            return 1

        self.kernel.GetConsoleScreenBufferInfo.side_effect = viewport
        self.assertEqual(self.events([mouse(1)]), [Event("mouse", x=10, y=1, button=0, action="press")])
        self.enabled = False
        self.assertEqual(self.events([mouse(), mouse(1)]), [])
        self.enabled = True
        self.assertEqual(self.events([mouse(120 << 16, flags=8)]), [])

    def test_empty_poll_never_calls_blocking_read_and_reads_are_bounded(self):
        def available(handle, count):
            count._obj.value = 0
            return 1

        self.kernel.GetNumberOfConsoleInputEvents.side_effect = available
        self.assertEqual(self.input.read(), "")
        self.kernel.ReadConsoleInputW.assert_not_called()

        def ready(handle, count):
            count._obj.value = 1000
            return 1

        def read(handle, records, requested, received):
            self.assertEqual(requested, 64)
            records[0] = key("à")
            records[1] = key("M")
            received._obj.value = 2
            return 1

        self.kernel.GetNumberOfConsoleInputEvents.side_effect = ready
        self.kernel.ReadConsoleInputW.side_effect = read
        self.assertEqual(self.input.read(), "àM")

    def test_native_read_error_becomes_eof_instead_of_an_unhandled_thread_error(self):
        self.kernel.GetNumberOfConsoleInputEvents.return_value = 0
        with patch.object(os, "name", "nt"):
            self.terminal._read_loop()
            self.assertEqual(self.terminal.next_event(0), Event("eof"))


if __name__ == "__main__":
    unittest.main()
