"""Read unambiguous Unicode and key records from a native Windows console.

The CRT's getwch() uses the printable character U+00E0 as an extended-key
prefix. INPUT_RECORD retains the separate Unicode and virtual-key fields, so
ordinary text can never be mistaken for a scan code. Records are translated
into the same character/VT stream used by the other terminal backend.

Win32 layouts and semantics:
https://learn.microsoft.com/windows/console/input-record-str
https://learn.microsoft.com/windows/console/key-event-record-str
https://learn.microsoft.com/windows/console/mouse-event-record-str
"""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from typing import Any


# Fixed-width types keep these Windows layouts testable on every host. In
# particular, c_wchar and c_ulong have different widths on POSIX systems.
WORD = ctypes.c_uint16
DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
HANDLE = ctypes.c_void_p


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_int16), ("Y", ctypes.c_int16)]


class _CHAR(ctypes.Union):
    _fields_ = [("UnicodeChar", WORD), ("AsciiChar", ctypes.c_char)]


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", BOOL), ("wRepeatCount", WORD), ("wVirtualKeyCode", WORD),
        ("wVirtualScanCode", WORD), ("uChar", _CHAR), ("dwControlKeyState", DWORD),
    ]


class MOUSE_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("dwMousePosition", COORD), ("dwButtonState", DWORD),
        ("dwControlKeyState", DWORD), ("dwEventFlags", DWORD),
    ]


class _EVENT(ctypes.Union):
    _fields_ = [
        ("KeyEvent", KEY_EVENT_RECORD), ("MouseEvent", MOUSE_EVENT_RECORD),
        ("WindowBufferSizeEvent", COORD), ("MenuEvent", DWORD), ("FocusEvent", BOOL),
    ]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", WORD), ("Event", _EVENT)]


class _SMALL_RECT(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int16) for name in ("Left", "Top", "Right", "Bottom")]


class _SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", WORD),
        ("srWindow", _SMALL_RECT), ("dwMaximumWindowSize", COORD),
    ]


_KEY_SEQUENCES = {
    0x21: "5~", 0x22: "6~", 0x23: "F", 0x24: "H", 0x25: "D",
    0x26: "A", 0x27: "C", 0x28: "B", 0x2D: "2~", 0x2E: "3~",
    0x70: "P", 0x71: "Q", 0x72: "R", 0x73: "S", 0x74: "15~",
    0x75: "17~", 0x76: "18~", 0x77: "19~", 0x78: "20~",
    0x79: "21~", 0x7A: "23~", 0x7B: "24~",
}


class WindowsInput:
    """Poll bounded record batches without a blocking read during shutdown."""

    def __init__(self, kernel: Any, handle: Any, mouse_enabled: Callable[[], bool]):
        self.kernel = kernel
        self.handle = handle
        self.mouse_enabled = mouse_enabled
        self._high_surrogate = 0
        self._buttons = 0
        self._records = (INPUT_RECORD * 64)()
        kernel.GetNumberOfConsoleInputEvents.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
        kernel.GetNumberOfConsoleInputEvents.restype = BOOL
        kernel.ReadConsoleInputW.argtypes = [HANDLE, ctypes.POINTER(INPUT_RECORD), DWORD, ctypes.POINTER(DWORD)]
        kernel.ReadConsoleInputW.restype = BOOL
        kernel.GetConsoleScreenBufferInfo.argtypes = [HANDLE, ctypes.POINTER(_SCREEN_BUFFER_INFO)]
        kernel.GetConsoleScreenBufferInfo.restype = BOOL

    def read(self) -> str:
        count = DWORD()
        if not self.kernel.GetNumberOfConsoleInputEvents(self.handle, ctypes.byref(count)):
            raise OSError("Cannot inspect the Windows console input buffer")
        if not count.value:
            return ""
        received = DWORD()
        if not self.kernel.ReadConsoleInputW(self.handle, self._records, min(count.value, len(self._records)), ctypes.byref(received)):
            raise OSError("Cannot read the Windows console input buffer")
        return "".join(self.decode(record) for record in self._records[:received.value])

    def decode(self, record: INPUT_RECORD) -> str:
        if record.EventType == 1:
            key = record.Event.KeyEvent
            char = key.uChar.UnicodeChar
            # ConPTY can synthesize Unicode through Alt+numpad: the Unicode
            # value belongs to the VK_MENU release, not the digit presses.
            # Keep ordinary key-up records ignored to avoid duplicate text or
            # letting the key-up half of a surrogate poison the next pair.
            # https://github.com/microsoft/terminal/issues/18094
            if not key.bKeyDown and not (key.wVirtualKeyCode == 0x12 and char):
                return ""
            shift = bool(key.dwControlKeyState & 0x10)
            if char and not (char == 9 and shift):
                return "".join(self._unicode(char) for _ in range(max(1, key.wRepeatCount)))
            sequence = "Z" if char == 9 and shift else _KEY_SEQUENCES.get(key.wVirtualKeyCode)
            if not sequence:
                return ""
            modifiers = self._modifiers(key.dwControlKeyState)
            if modifiers:
                sequence = (sequence[:-1] if sequence.endswith("~") else "1") + f";{modifiers + 1}" + sequence[-1]
            result = "\x1b[" + sequence
            return self._flush_surrogate() + result * key.wRepeatCount
        if record.EventType == 2:
            return self._mouse(record.Event.MouseEvent)
        if record.EventType == 16:
            return "\x1b[I" if record.Event.FocusEvent else "\x1b[O"
        # Resize records need no synthetic key: the renderer queries the size.
        return ""

    @staticmethod
    def _modifiers(state: int) -> int:
        return int(bool(state & 0x10)) | (2 if state & 0x03 else 0) | (4 if state & 0x0C else 0)

    def _unicode(self, value: int) -> str:
        if 0xDC00 <= value <= 0xDFFF and self._high_surrogate:
            value = 0x10000 + ((self._high_surrogate - 0xD800) << 10) + value - 0xDC00
            self._high_surrogate = 0
            return chr(value)
        prefix = self._flush_surrogate()
        if 0xD800 <= value <= 0xDBFF:
            self._high_surrogate = value
            return prefix
        return prefix + ("\ufffd" if 0xDC00 <= value <= 0xDFFF else chr(value))

    def _flush_surrogate(self) -> str:
        if not self._high_surrogate:
            return ""
        self._high_surrogate = 0
        return "\ufffd"

    def _mouse(self, mouse: MOUSE_EVENT_RECORD) -> str:
        buttons = mouse.dwButtonState & 7
        previous, self._buttons = self._buttons, buttons
        if not self.mouse_enabled():
            return ""
        x, y = mouse.dwMousePosition.X, mouse.dwMousePosition.Y
        viewport = _SCREEN_BUFFER_INFO()
        output = self.kernel.GetStdHandle(0xFFFFFFF5)
        if self.kernel.GetConsoleScreenBufferInfo(output, ctypes.byref(viewport)):
            x -= viewport.srWindow.Left
            y -= viewport.srWindow.Top
        if x < 0 or y < 0:
            return ""
        modifiers = self._modifiers(mouse.dwControlKeyState) << 2

        def packet(button: int, release: bool = False) -> str:
            return f"\x1b[<{button | modifiers};{x + 1};{y + 1}{'m' if release else 'M'}"

        if mouse.dwEventFlags & 8:  # Horizontal wheel is not vertical scrolling.
            return ""
        if mouse.dwEventFlags & 4:
            delta = ctypes.c_int16(mouse.dwButtonState >> 16).value
            return packet(64 if delta > 0 else 65) * max(1, abs(delta) // 120) if delta else ""
        mapping = ((1, 0), (4, 1), (2, 2))
        if mouse.dwEventFlags & 1:
            return next((packet(32 | button) for bit, button in mapping if buttons & bit), "")
        return "".join(
            packet(button, not bool(buttons & bit))
            for bit, button in mapping
            if (buttons ^ previous) & bit or (mouse.dwEventFlags & 2 and buttons & bit)
        )
