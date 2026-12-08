"""Native Windows pseudoconsole input, resize and lifecycle qualification.

These tests run a real console child and inspect its restored Win32 modes. They
do not claim manual acceptance of the Windows Terminal GUI or live HWiNFO.
"""

import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from windows_conpty import PseudoConsole


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "requires actual Windows ConPTY")
class WindowsTerminalIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="hwinfo native console ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.result = self.root / "result.json"

    def launch(self, script):
        child = self.root / "child.py"
        # CreateProcess may retain the noninteractive host's standard handles
        # even though the child is attached to ConPTY. Bind the child to its own
        # console devices before constructing Python's standard streams. Both
        # CRT descriptors and GetStdHandle must describe that same console.
        # GetConsoleMode requires read access even for an output handle.
        prefix = textwrap.dedent('''\
            import ctypes
            import msvcrt
            import os
            import sys
            from ctypes import wintypes as w
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.SetStdHandle.argtypes = [w.DWORD, w.HANDLE]
            kernel.SetStdHandle.restype = w.BOOL
            for descriptor, device, flags, standard in (
                (0, "CONIN$", os.O_RDWR | os.O_BINARY, 0xFFFFFFF6),
                (1, "CONOUT$", os.O_RDWR | os.O_BINARY, 0xFFFFFFF5),
                (2, "CONOUT$", os.O_RDWR | os.O_BINARY, 0xFFFFFFF4),
            ):
                opened = os.open(device, flags)
                try:
                    os.dup2(opened, descriptor)
                finally:
                    if opened != descriptor:
                        os.close(opened)
                if not kernel.SetStdHandle(standard, msvcrt.get_osfhandle(descriptor)):
                    raise OSError(ctypes.get_last_error(), "SetStdHandle failed")
            sys.stdin = sys.__stdin__ = open(0, "r", encoding="utf-8", closefd=False)
            sys.stdout = sys.__stdout__ = open(1, "w", encoding="utf-8", buffering=1, closefd=False)
            sys.stderr = sys.__stderr__ = open(2, "w", encoding="utf-8", buffering=1, closefd=False)
        ''')
        prefix += f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
        child.write_text(prefix + textwrap.dedent(script), encoding="utf-8")
        console = PseudoConsole([sys.executable, "-I", str(child)], str(self.root))
        self.addCleanup(console.close)
        return console

    def test_native_dashboard_resize_overlay_exit_and_console_mode_restoration(self):
        console = self.launch(f'''
            import ctypes
            import json
            import os
            from ctypes import wintypes as w
            from pathlib import Path
            from hwinfo_term.cli import main
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetStdHandle.argtypes = [w.DWORD]
            kernel.GetStdHandle.restype = w.HANDLE
            kernel.GetConsoleMode.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
            kernel.GetConsoleMode.restype = w.BOOL
            def modes():
                values = []
                for number in (0xFFFFFFF6, 0xFFFFFFF5):
                    value = w.DWORD()
                    if not kernel.GetConsoleMode(kernel.GetStdHandle(number), ctypes.byref(value)):
                        raise OSError(ctypes.get_last_error(), "GetConsoleMode failed")
                    values.append(value.value)
                return values
            before = modes()
            result = main(["--demo", "--ascii", "--no-mouse", "--state-dir", {str(self.root / 'state')!r}])
            size = os.get_terminal_size()
            Path({str(self.result)!r}).write_text(json.dumps({{"exit_code": result, "before": before, "after": modes(), "size": list(size)}}), encoding="utf-8")
            print("HWINFOTERM_NATIVE_DONE", flush=True)
            raise SystemExit(result)
        ''')
        console.wait_for("SIMULATED")
        console.send("8")
        console.wait_for("Cards")
        console.resize(68, 18)
        console.send("\x10")
        console.wait_for("COMMAND PALETTE")
        console.send("\x03")
        console.wait_for("HWINFOTERM_NATIVE_DONE")
        self.assertEqual(console.wait(), 0)
        report = json.loads(self.result.read_text(encoding="utf-8"))
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["before"], report["after"])
        self.assertEqual(report["size"], [68, 18])

    def test_native_unicode_text_and_arrow_are_distinct_events(self):
        console = self.launch(f'''
            import json
            import time
            from dataclasses import asdict
            from pathlib import Path
            from hwinfo_term.terminal import TerminalSession
            from hwinfo_term.windows_input import WindowsInput
            events = []
            records = []
            original_decode = WindowsInput.decode
            def traced_decode(reader, record):
                if record.EventType == 1 and len(records) < 256:
                    key = record.Event.KeyEvent
                    records.append({{"down": key.bKeyDown, "repeat": key.wRepeatCount, "virtual": key.wVirtualKeyCode, "scan": key.wVirtualScanCode, "unicode": key.uChar.UnicodeChar, "modifiers": key.dwControlKeyState}})
                return original_decode(reader, record)
            WindowsInput.decode = traced_decode
            with TerminalSession(mouse=False) as terminal:
                print("HWINFOTERM_INPUT_READY", flush=True)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    event = terminal.next_event(0.1)
                    if event is not None:
                        events.append(asdict(event))
                        if event.key == "enter":
                            break
            Path({str(self.result)!r}).write_text(json.dumps({{"events": events, "native_records": records}}), encoding="utf-8")
            print("HWINFOTERM_INPUT_DONE", flush=True)
        ''')
        console.wait_for("HWINFOTERM_INPUT_READY")
        console.send("\u00e0M\u6e29\u5ea6\U0001f525\x1b[C\r")
        console.wait_for("HWINFOTERM_INPUT_DONE")
        self.assertEqual(console.wait(), 0)
        report = json.loads(self.result.read_text(encoding="utf-8"))
        events = report["events"]
        self.assertEqual("".join(event["text"] for event in events if event["kind"] == "text"), "àM温度🔥", json.dumps(report, ensure_ascii=True))
        self.assertEqual([event["key"] for event in events if event["kind"] == "key"], ["right", "enter"])


if __name__ == "__main__":
    unittest.main()
