"""Actionable Win32 failure reasons and coherent-copy lifecycle checks."""

import os
import struct
import threading
import types
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from hwinfo_term import hwinfo
from hwinfo_term.hwinfo import HEADER_ALIGNED, HEADER_PACKED, READING_ALIGNED, READING_PACKED, ReadRecoveryGuard, SharedMemoryError, Snapshot
from test_reader_reliability import mapping_bytes
import test_reader_windows as native_tests


def kernel_mock():
    kernel = Mock()
    kernel.OpenMutexW.return_value = 11
    kernel.OpenFileMappingW.return_value = 22
    kernel.WaitForSingleObject.return_value = 0
    kernel.MapViewOfFile.side_effect = [33, 44]
    kernel.UnmapViewOfFile.return_value = 1
    kernel.CloseHandle.return_value = 1
    kernel.ReleaseMutex.return_value = 1
    return kernel


class WindowsFailureDiagnosticsTests(unittest.TestCase):
    def invoke(self, kernel, *, error=0, copies=None):
        data = mapping_bytes()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(hwinfo, "os", types.SimpleNamespace(name="nt")))
        stack.enter_context(patch.object(hwinfo.ctypes, "WinDLL", return_value=kernel, create=True))
        stack.enter_context(patch.object(hwinfo.ctypes, "get_last_error", return_value=error, create=True))
        stack.enter_context(patch.object(hwinfo.ctypes, "string_at", side_effect=copies or [data[:48], data]))
        parsed = stack.enter_context(patch.object(hwinfo, "parse_mapping", return_value=Snapshot(123, {})))
        return parsed

    def test_missing_mutex_and_permission_failure_have_different_actionable_diagnostics(self):
        for code, phrase, reason in ((2, "enable Shared Memory", "unavailable"), (5, "Access denied", "access_denied")):
            with self.subTest(code=code):
                kernel = kernel_mock()
                kernel.OpenMutexW.return_value = 0
                self.invoke(kernel, error=code)
                with self.assertRaisesRegex(SharedMemoryError, phrase) as result:
                    hwinfo.read_snapshot()
                self.assertEqual(result.exception.reason, reason)
                self.assertEqual(result.exception.windows_error, code)
                kernel.WaitForSingleObject.assert_not_called()
                kernel.CloseHandle.assert_not_called()
                kernel.ReleaseMutex.assert_not_called()

    def test_permission_denied_mapping_still_releases_owned_mutex(self):
        kernel = kernel_mock()
        kernel.OpenFileMappingW.return_value = 0
        self.invoke(kernel, error=5)
        with self.assertRaisesRegex(SharedMemoryError, "Access denied.*mapping") as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "access_denied")
        kernel.ReleaseMutex.assert_called_once_with(11)
        kernel.CloseHandle.assert_called_once_with(11)
        kernel.MapViewOfFile.assert_not_called()

    def test_unknown_windows_error_keeps_its_code_instead_of_claiming_missing_provider(self):
        kernel = kernel_mock()
        kernel.OpenMutexW.return_value = 0
        self.invoke(kernel, error=6)
        with self.assertRaisesRegex(SharedMemoryError, "Could not open.*Windows error 6") as result:
            hwinfo.read_snapshot()
        self.assertNotIn("enable Shared", str(result.exception))
        self.assertEqual(result.exception.windows_error, 6)

    def test_os_error_opening_mutex_is_wrapped_as_a_recoverable_error(self):
        kernel = kernel_mock()
        kernel.OpenMutexW.side_effect = OSError("native call failed")
        self.invoke(kernel)
        with self.assertRaisesRegex(SharedMemoryError, "native call failed") as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "windows_api")
        kernel.CloseHandle.assert_not_called()

    def test_header_map_failure_closes_both_handles_without_unmapping_null(self):
        kernel = kernel_mock()
        kernel.MapViewOfFile.side_effect = [0, 0]
        self.invoke(kernel, error=8)
        with self.assertRaisesRegex(SharedMemoryError, "header.*Windows error 8"):
            hwinfo.read_snapshot()
        self.assertEqual(kernel.CloseHandle.call_count, 2)
        kernel.ReleaseMutex.assert_called_once_with(11)
        kernel.UnmapViewOfFile.assert_not_called()

    def test_second_map_failure_releases_header_view_and_owned_mutex(self):
        kernel = kernel_mock()
        kernel.MapViewOfFile.side_effect = [33, 0]
        self.invoke(kernel, error=87)
        with self.assertRaisesRegex(SharedMemoryError, "sensor readings.*Windows error 87"):
            hwinfo.read_snapshot()
        kernel.UnmapViewOfFile.assert_called_once_with(33)
        kernel.ReleaseMutex.assert_called_once_with(11)
        self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_packed_header_fallback_can_read_an_exactly_empty_mapping(self):
        data = HEADER_PACKED.pack(int.from_bytes(b"HWiS", "little"), 2, 1, 123,
                                  HEADER_PACKED.size, 264, 0, HEADER_PACKED.size, 316, 0)
        kernel = kernel_mock()
        kernel.MapViewOfFile.side_effect = [0, 33, 44]
        parsed = self.invoke(kernel, copies=[data, data])
        self.assertEqual(hwinfo.read_snapshot().poll_time, 123)
        parsed.assert_called_once_with(data)
        self.assertEqual(kernel.UnmapViewOfFile.call_count, 2)

    def test_header_change_during_copy_is_rejected_after_releasing_resources(self):
        original = mapping_bytes()
        changed = bytearray(original)
        struct.pack_into("<q", changed, 16, 124)
        kernel = kernel_mock()
        parsed = self.invoke(kernel, copies=[original[:48], bytes(changed)])
        with self.assertRaisesRegex(SharedMemoryError, "header changed") as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "inconsistent_snapshot")
        parsed.assert_not_called()
        kernel.ReleaseMutex.assert_called_once_with(11)
        self.assertEqual(kernel.CloseHandle.call_count, 2)
        self.assertEqual(kernel.UnmapViewOfFile.call_count, 2)

    def test_abandoned_mutex_rejects_rows_but_captures_token_and_releases_ownership(self):
        kernel = kernel_mock()
        kernel.WaitForSingleObject.return_value = 0x80
        parsed = self.invoke(kernel)
        with self.assertRaisesRegex(SharedMemoryError, "mutex was abandoned") as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "abandoned_mutex")
        self.assertEqual(result.exception.poll_time, 123)
        parsed.assert_not_called()
        kernel.MapViewOfFile.assert_called_once()
        kernel.UnmapViewOfFile.assert_called_once_with(33)
        kernel.ReleaseMutex.assert_called_once_with(11)
        self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_abandoned_mutex_with_invalid_header_retains_the_abandonment_reason(self):
        kernel = kernel_mock()
        kernel.WaitForSingleObject.return_value = 0x80
        parsed = self.invoke(kernel, copies=[b"DEAD" + bytes(44)])
        with self.assertRaises(SharedMemoryError) as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "abandoned_mutex")
        self.assertIsNone(result.exception.poll_time)
        parsed.assert_not_called()
        kernel.ReleaseMutex.assert_called_once_with(11)
        self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_malformed_mapping_and_platform_failures_expose_stable_reason_codes(self):
        with self.assertRaises(SharedMemoryError) as result:
            hwinfo.parse_mapping(b"HWiS")
        self.assertEqual(result.exception.reason, "invalid_mapping")
        with patch.object(hwinfo, "os", types.SimpleNamespace(name="posix")):
            with self.assertRaises(SharedMemoryError) as result:
                hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "platform")


@unittest.skipUnless(os.name == "nt", "requires actual Win32 named mappings and mutexes")
class WindowsReaderBoundaryIntegrationTests(unittest.TestCase):
    # Reuse native-object setup without inheriting and rerunning its test cases.
    setUp = native_tests.WindowsSharedMemoryIntegrationTests.setUp
    create_mapping = native_tests.WindowsSharedMemoryIntegrationTests.create_mapping
    assert_mutex_available_to_another_thread = native_tests.WindowsSharedMemoryIntegrationTests.assert_mutex_available_to_another_thread

    def test_native_reader_accepts_each_supported_packed_aligned_and_utf8_layout(self):
        mapping = self.create_mapping(bytes(2048))
        for header in (HEADER_PACKED, HEADER_ALIGNED):
            for reading_format in (READING_PACKED, READING_ALIGNED):
                for extended in (False, True):
                    with self.subTest(header=header.size, reading=reading_format.size, utf8=extended):
                        data = mapping_bytes(header, reading_format, extended=extended)
                        mapping[:len(data)] = data
                        snap = hwinfo.read_snapshot()
                        self.assertEqual(snap.poll_time, 123)
                        self.assertEqual(next(iter(snap.readings.values())).value, 73.25)
                        self.assertEqual(mapping[:len(data)], data)
        self.assert_mutex_available_to_another_thread()

    def test_native_reader_accepts_empty_catalogues_without_inventing_readings(self):
        mapping = self.create_mapping(bytes(2048))
        for header in (HEADER_PACKED, HEADER_ALIGNED):
            with self.subTest(header=header.size):
                data = header.pack(int.from_bytes(b"HWiS", "little"), 2, 1, 123,
                                   header.size, 264, 0, header.size, 316, 0)
                mapping[:len(data)] = data
                self.assertEqual(hwinfo.read_snapshot().readings, {})
        self.assert_mutex_available_to_another_thread()

    def test_native_mapping_bounds_cannot_read_past_the_backing_section(self):
        data = bytearray(mapping_bytes())
        struct.pack_into("<I", data, 44, 20)  # Would require over 6 KiB, rather than one page.
        self.create_mapping(data)
        with self.assertRaisesRegex(SharedMemoryError, "Could not map HWiNFO sensor readings") as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "windows_api")
        self.assert_mutex_available_to_another_thread()

    def test_missing_native_mutex_is_reported_as_missing_not_access_denied(self):
        with patch.object(hwinfo, "MUTEX_NAME", self.mutex_name + "-missing"):
            with self.assertRaisesRegex(SharedMemoryError, "enable Shared Memory Support") as result:
                hwinfo.read_snapshot()
        self.assertEqual(result.exception.windows_error, 2)
        self.assertEqual(result.exception.reason, "unavailable")

    def test_native_mapping_is_reopened_after_provider_replacement(self):
        first = self.create_mapping(mapping_bytes())
        self.assertEqual(hwinfo.read_snapshot().poll_time, 123)
        first.close()
        replacement = bytearray(mapping_bytes(HEADER_PACKED, READING_PACKED, extended=True))
        struct.pack_into("<q", replacement, 12, 456)
        self.create_mapping(replacement)
        snap = hwinfo.read_snapshot()
        self.assertEqual(snap.poll_time, 456)
        self.assertEqual(next(iter(snap.readings.values())).label, "Temp")
        self.assert_mutex_available_to_another_thread()

    def test_abandoned_native_mutex_is_released_after_rejecting_the_interrupted_read(self):
        self.create_mapping(mapping_bytes())
        owned = []
        def abandon():
            owned.append(self.kernel.WaitForSingleObject(self.mutex, 500))
            # Native thread termination marks the mutex abandoned.
        owner = threading.Thread(target=abandon)
        owner.start()
        owner.join(2)
        self.assertFalse(owner.is_alive())
        self.assertEqual(owned, [0])
        with self.assertRaises(SharedMemoryError) as result:
            hwinfo.read_snapshot()
        self.assertEqual(result.exception.reason, "abandoned_mutex")
        self.assertEqual(result.exception.poll_time, 123)
        self.assert_mutex_available_to_another_thread()


class ReadRecoveryGuardTests(unittest.TestCase):
    def test_normal_reads_are_not_quarantined(self):
        guard = ReadRecoveryGuard()
        expected = Snapshot(123, {})
        self.assertIs(guard.read(lambda: expected), expected)
        self.assertFalse(guard.waiting_for_new_poll)

    def test_abandoned_token_remains_blocked_until_identity_changes(self):
        guard = ReadRecoveryGuard()
        read = Mock(side_effect=[
            SharedMemoryError("abandoned", reason="abandoned_mutex", poll_time=123),
            Snapshot(123, {}), Snapshot(123, {"changed contents": object()}), Snapshot(0, {}),
        ])
        with self.assertRaises(SharedMemoryError):
            guard.read(read)
        for _ in range(2):
            with self.assertRaises(SharedMemoryError) as result:
                guard.read(read)
            self.assertEqual(result.exception.reason, "waiting_for_poll")
        self.assertEqual(guard.read(read).poll_time, 0, "a reset token need not be numerically greater")
        self.assertFalse(guard.waiting_for_new_poll)
        self.assertIsNone(guard.blocked_poll_time)

    def test_unknown_interrupted_token_requires_two_later_distinct_poll_tokens(self):
        guard = ReadRecoveryGuard()
        read = Mock(side_effect=[
            SharedMemoryError("abandoned", reason="abandoned_mutex"),
            Snapshot(0, {}), Snapshot(0, {}), Snapshot(-1, {}),
        ])
        for _ in range(3):
            with self.assertRaises(SharedMemoryError):
                guard.read(read)
        self.assertEqual(guard.blocked_poll_time, 0)
        self.assertEqual(guard.read(read).poll_time, -1)
        self.assertFalse(guard.waiting_for_new_poll)

    def test_other_failures_do_not_erase_an_existing_quarantine(self):
        guard = ReadRecoveryGuard()
        read = Mock(side_effect=[
            SharedMemoryError("abandoned", reason="abandoned_mutex", poll_time=123),
            SharedMemoryError("mapping missing"), Snapshot(123, {}), Snapshot(124, {}),
        ])
        for _ in range(3):
            with self.assertRaises(SharedMemoryError):
                guard.read(read)
        self.assertEqual(guard.read(read).poll_time, 124)

    def test_quarantine_state_is_local_to_each_consumer(self):
        first, second = ReadRecoveryGuard(), ReadRecoveryGuard()
        with self.assertRaises(SharedMemoryError):
            first.read(Mock(side_effect=SharedMemoryError("abandoned", reason="abandoned_mutex", poll_time=1)))
        self.assertEqual(second.read(lambda: Snapshot(1, {})).poll_time, 1)
        self.assertTrue(first.waiting_for_new_poll)
        self.assertFalse(second.waiting_for_new_poll)


if __name__ == "__main__":
    unittest.main()
