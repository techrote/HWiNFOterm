"""Small native ConPTY host for bounded Windows-only integration tests.

The API sequence follows Microsoft's public pseudoconsole documentation:
https://learn.microsoft.com/windows/console/creating-a-pseudoconsole-session
The host drains output on a separate thread throughout creation and teardown.
This is an actual Win32 console path, not a Windows Terminal GUI session.
"""

from __future__ import annotations

import ctypes as ct
import os
import subprocess
import textwrap
import threading
import time
from ctypes import wintypes as w


# CreateProcess can retain a noninteractive parent's standard handles even
# after ConPTY attachment. Bind both CRT descriptors and Win32 standard handles
# to that child's console; GetConsoleMode needs read access on output handles.
CONSOLE_STDIO_BOOTSTRAP = textwrap.dedent('''\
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


class COORD(ct.Structure):
    _fields_ = [("X", ct.c_short), ("Y", ct.c_short)]


class STARTUPINFOW(ct.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
        ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
        ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
        ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
        ("lpReserved2", ct.POINTER(w.BYTE)), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE),
    ]


class STARTUPINFOEXW(ct.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ct.c_void_p)]


class PROCESS_INFORMATION(ct.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class PseudoConsole:
    """Host one child with a bounded output buffer and explicit handle cleanup."""

    def __init__(self, command: list[str], cwd: str, *, columns: int = 120, rows: int = 40,
                 environment: dict[str, str] | None = None):
        if os.name != "nt":
            raise OSError("ConPTY requires Windows")
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.hpc = w.HANDLE()
        self.input_read, self.input_write = w.HANDLE(), w.HANDLE()
        self.output_read, self.output_write = w.HANDLE(), w.HANDLE()
        self.process = None
        self.thread_handle = None
        self.reader = None
        self.output = bytearray()
        self.changed = threading.Condition()
        self.closed = False
        self._bind()
        try:
            self._check(self.kernel.CreatePipe(ct.byref(self.input_read), ct.byref(self.input_write), None, 0), "CreatePipe(input)")
            self._check(self.kernel.CreatePipe(ct.byref(self.output_read), ct.byref(self.output_write), None, 0), "CreatePipe(output)")
            result = self.kernel.CreatePseudoConsole(COORD(columns, rows), self.input_read, self.output_write, 0, ct.byref(self.hpc))
            if result:
                raise OSError(f"CreatePseudoConsole failed: HRESULT 0x{result & 0xFFFFFFFF:08x}")
            self.reader = threading.Thread(target=self._read_output, daemon=True, name="conpty-output")
            self.reader.start()
            attribute_size = ct.c_size_t()
            self.kernel.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(attribute_size))
            if not attribute_size.value:
                raise OSError("InitializeProcThreadAttributeList returned no size")
            attributes = ct.create_string_buffer(attribute_size.value)
            self._check(self.kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ct.byref(attribute_size)), "InitializeProcThreadAttributeList")
            try:
                self._check(self.kernel.UpdateProcThreadAttribute(
                    attributes, 0, 0x00020016, self.hpc, ct.sizeof(self.hpc), None, None,
                ), "UpdateProcThreadAttribute(PSEUDOCONSOLE)")
                startup = STARTUPINFOEXW()
                startup.StartupInfo.cb = ct.sizeof(startup)
                startup.lpAttributeList = ct.cast(attributes, ct.c_void_p)
                process = PROCESS_INFORMATION()
                command_line = ct.create_unicode_buffer(subprocess.list2cmdline(command))
                environment_block = None
                flags = 0x00080000
                if environment is not None:
                    environment_block = ct.create_unicode_buffer(
                        "\0".join(f"{key}={value}" for key, value in sorted(environment.items(), key=lambda item: item[0].upper())) + "\0\0"
                    )
                    flags |= 0x00000400  # CREATE_UNICODE_ENVIRONMENT
                self._check(self.kernel.CreateProcessW(
                    None, command_line, None, None, False, flags, environment_block, cwd,
                    ct.byref(startup), ct.byref(process),
                ), "CreateProcessW")
                self.process, self.thread_handle = process.hProcess, process.hThread
            finally:
                self.kernel.DeleteProcThreadAttributeList(attributes)
            self._close_handle(self.input_read)
            self._close_handle(self.output_write)
        except BaseException:
            self.close()
            raise

    def _bind(self) -> None:
        specifications = {
            "CreatePipe": ([ct.POINTER(w.HANDLE), ct.POINTER(w.HANDLE), ct.c_void_p, w.DWORD], w.BOOL),
            "CreatePseudoConsole": ([COORD, w.HANDLE, w.HANDLE, w.DWORD, ct.POINTER(w.HANDLE)], ct.c_long),
            "ResizePseudoConsole": ([w.HANDLE, COORD], ct.c_long),
            "ClosePseudoConsole": ([w.HANDLE], None),
            "InitializeProcThreadAttributeList": ([ct.c_void_p, w.DWORD, w.DWORD, ct.POINTER(ct.c_size_t)], w.BOOL),
            "UpdateProcThreadAttribute": ([ct.c_void_p, w.DWORD, ct.c_size_t, ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.POINTER(ct.c_size_t)], w.BOOL),
            "DeleteProcThreadAttributeList": ([ct.c_void_p], None),
            "CreateProcessW": ([w.LPCWSTR, w.LPWSTR, ct.c_void_p, ct.c_void_p, w.BOOL, w.DWORD, ct.c_void_p, w.LPCWSTR, ct.POINTER(STARTUPINFOEXW), ct.POINTER(PROCESS_INFORMATION)], w.BOOL),
            "ReadFile": ([w.HANDLE, ct.c_void_p, w.DWORD, ct.POINTER(w.DWORD), ct.c_void_p], w.BOOL),
            "WriteFile": ([w.HANDLE, ct.c_void_p, w.DWORD, ct.POINTER(w.DWORD), ct.c_void_p], w.BOOL),
            "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
            "GetExitCodeProcess": ([w.HANDLE, ct.POINTER(w.DWORD)], w.BOOL),
            "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
            "CloseHandle": ([w.HANDLE], w.BOOL),
        }
        for name, (arguments, result) in specifications.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = arguments, result

    @staticmethod
    def _check(result: object, operation: str) -> None:
        if not result:
            raise OSError(ct.get_last_error(), f"{operation} failed")

    def _close_handle(self, handle: object) -> None:
        if handle:
            self.kernel.CloseHandle(handle)
            if isinstance(handle, ct.c_void_p):
                handle.value = None

    def _read_output(self) -> None:
        buffer = ct.create_string_buffer(16384)
        count = w.DWORD()
        while self.kernel.ReadFile(self.output_read, buffer, len(buffer), ct.byref(count), None) and count.value:
            with self.changed:
                # Keep draining even after the diagnostic buffer is full.
                remaining = max(0, 8 * 1024 * 1024 - len(self.output))
                self.output.extend(buffer.raw[:min(count.value, remaining)])
                self.changed.notify_all()
        with self.changed:
            self.changed.notify_all()

    def wait_for(self, text: str, timeout: float = 10.0) -> None:
        encoded = text.encode("utf-8")
        deadline = time.monotonic() + timeout
        with self.changed:
            while encoded not in self.output:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    code = w.DWORD()
                    self.kernel.GetExitCodeProcess(self.process, ct.byref(code))
                    raise AssertionError(f"ConPTY did not emit {text!r}; process status={code.value} (259=running); output tail: {bytes(self.output[-3000:])!r}")
                self.changed.wait(min(remaining, 0.2))

    def send(self, text: str) -> None:
        data = text.encode("utf-8")
        count = w.DWORD()
        self._check(self.kernel.WriteFile(self.input_write, data, len(data), ct.byref(count), None), "WriteFile(input)")
        if count.value != len(data):
            raise OSError("ConPTY input write was incomplete")

    def resize(self, columns: int, rows: int) -> None:
        result = self.kernel.ResizePseudoConsole(self.hpc, COORD(columns, rows))
        if result:
            raise OSError(f"ResizePseudoConsole failed: HRESULT 0x{result & 0xFFFFFFFF:08x}")

    def wait(self, timeout: float = 10.0) -> int:
        result = self.kernel.WaitForSingleObject(self.process, int(timeout * 1000))
        if result == 0x102:
            raise AssertionError(f"ConPTY child did not exit; output tail: {bytes(self.output[-3000:])!r}")
        if result != 0:
            raise OSError(ct.get_last_error(), "WaitForSingleObject failed")
        code = w.DWORD()
        self._check(self.kernel.GetExitCodeProcess(self.process, ct.byref(code)), "GetExitCodeProcess")
        return code.value

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.process and self.kernel.WaitForSingleObject(self.process, 0) == 0x102:
            self.kernel.TerminateProcess(self.process, 1)
            self.kernel.WaitForSingleObject(self.process, 2000)
        self._close_handle(self.input_write)
        self._close_handle(self.input_read)
        self._close_handle(self.output_write)
        if self.hpc:
            # ClosePseudoConsole may emit a final frame. Keep the output drainer
            # running and bound cleanup so a platform failure cannot hang CI.
            closing = threading.Thread(target=self.kernel.ClosePseudoConsole, args=(self.hpc,), daemon=True, name="conpty-close")
            closing.start()
            closing.join(timeout=3.0)
            self.hpc = w.HANDLE()
        if self.reader is not None:
            self.reader.join(timeout=2.0)
        self._close_handle(self.output_read)
        self._close_handle(self.thread_handle)
        self._close_handle(self.process)
        self.thread_handle = self.process = None
