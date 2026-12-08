"""Real Windows process-isolated publisher/reader coherence and recovery.

The publisher owns only uniquely named Local test objects. These fixtures never
open HWiNFO's real mapping, require no HWiNFO install, and do not establish live
vendor compatibility. All child processes and waits have bounded teardown.
"""

import ctypes
import mmap
import multiprocessing
import os
import struct
import threading
import time
import traceback
import unittest

from hwinfo_term import hwinfo
from hwinfo_term.hwinfo import ReadRecoveryGuard, SharedMemoryError
import test_reader_windows as native_tests


HEADER = hwinfo.HEADER_ALIGNED
ROW = hwinfo.READING_ALIGNED
SENSOR_SIZE = 264
READING_OFFSET = HEADER.size + SENSOR_SIZE


def _fixture(count, generation=0):
    data = bytearray(READING_OFFSET + count * ROW.size)
    HEADER.pack_into(data, 0, int.from_bytes(b"HWiS", "little"), 2, 1, generation,
                     HEADER.size, SENSOR_SIZE, 1, READING_OFFSET, ROW.size, count)
    struct.pack_into("<II", data, HEADER.size, 0xF000CAFE, 0)
    data[HEADER.size + 8:HEADER.size + 17] = b"Publisher"
    for index in range(count):
        ROW.pack_into(data, READING_OFFSET + index * ROW.size, 8, 0, index,
                      b"Coherence", b"Coherence", b"count", *(float(generation),) * 4)
    return bytes(data)


def _publish(mapping, count, generation, *, begin=0, end=None, header=True):
    if header:
        struct.pack_into("<q", mapping, 16, generation)
    for index in range(begin, count if end is None else end):
        struct.pack_into("<dddd", mapping, READING_OFFSET + index * ROW.size + ROW.size - 32,
                         *(float(generation),) * 4)


def _publisher(mapping_name, mutex_name, count, continuous, initial_generation, connection):
    """Spawn entry point; every row in a completed generation has one value."""
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
    kernel.CreateMutexW.restype = w.HANDLE
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.ReleaseMutex.argtypes = [w.HANDLE]
    kernel.ReleaseMutex.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    mutex = None
    mapping = None
    try:
        mutex = kernel.CreateMutexW(None, False, mutex_name)
        if not mutex:
            raise OSError(f"CreateMutexW failed: {ctypes.get_last_error()}")
        data = _fixture(count, initial_generation)
        mapping = mmap.mmap(-1, len(data), tagname=mapping_name, access=mmap.ACCESS_WRITE)

        def acquire():
            result = kernel.WaitForSingleObject(mutex, 2000)
            if result not in (0, 0x80):
                raise RuntimeError(f"publisher could not acquire test mutex: {result}")

        acquire()
        try:
            mapping[:] = data
        finally:
            kernel.ReleaseMutex(mutex)
        generation = initial_generation
        connection.send({"event": "ready", "pid": os.getpid()})
        while True:
            command = connection.recv() if not continuous or connection.poll() else None
            if command is not None and command[0] == "stop":
                break
            if command is not None and command[0] == "partial":
                generation = command[1]
                acquire()
                try:
                    _publish(mapping, count, generation, end=count // 2)
                    connection.send({"event": "partial", "generation": generation})
                    followup = connection.recv()
                    if followup[0] == "stop":
                        break
                    if followup[0] != "finish":
                        raise RuntimeError("partial write requires finish command")
                    _publish(mapping, count, generation, begin=count // 2, header=False)
                finally:
                    kernel.ReleaseMutex(mutex)
                connection.send({"event": "published", "generation": generation})
                continue
            if command is not None and command[0] == "abandon":
                generation = command[1]
                failed = []
                def leave_half_written():
                    try:
                        acquire()
                        _publish(mapping, count, generation, end=count // 2)
                        # This native thread ends while owning the mutex. Its
                        # syntactically valid mapping contains two generations.
                    except Exception:
                        failed.append(traceback.format_exc())
                thread = threading.Thread(target=leave_half_written)
                thread.start()
                thread.join(3)
                if thread.is_alive() or failed:
                    raise RuntimeError(f"abandonment setup failed: {failed}")
                connection.send({"event": "abandoned", "generation": generation})
                continue
            generation = command[1] if command is not None else generation + 1
            acquire()
            try:
                _publish(mapping, count, generation)
            finally:
                kernel.ReleaseMutex(mutex)
            if command is not None:
                connection.send({"event": "published", "generation": generation})
            else:
                # A short synthetic cadence prevents one process from taking
                # the mutex continuously, while keeping actual reads concurrent.
                time.sleep(0.001)
        connection.send({"event": "stopped"})
    except BaseException:
        try:
            connection.send({"event": "error", "traceback": traceback.format_exc()})
        except (BrokenPipeError, EOFError, OSError):
            pass
        raise
    finally:
        if mapping is not None:
            mapping.close()
        if mutex:
            kernel.CloseHandle(mutex)
        connection.close()


@unittest.skipUnless(os.name == "nt", "requires actual Windows processes, named mappings and mutexes")
class WindowsProcessPublisherTests(unittest.TestCase):
    setUp = native_tests.WindowsSharedMemoryIntegrationTests.setUp
    create_mapping = native_tests.WindowsSharedMemoryIntegrationTests.create_mapping
    assert_mutex_available_to_another_thread = native_tests.WindowsSharedMemoryIntegrationTests.assert_mutex_available_to_another_thread

    def receive(self, connection, expected):
        self.assertTrue(connection.poll(10), f"publisher did not send {expected!r} within ten seconds")
        result = connection.recv()
        self.assertEqual(result.get("event"), expected, result)
        return result

    def start_publisher(self, count, *, continuous=False, initial_generation=0):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        process = context.Process(
            target=_publisher,
            args=(self.mapping_name, self.mutex_name, count, continuous, initial_generation, child),
            daemon=True,
        )
        process.start()
        child.close()
        self.addCleanup(process.close)
        self.addCleanup(self.stop_publisher, process, parent)
        ready = self.receive(parent, "ready")
        self.assertNotEqual(ready["pid"], os.getpid())
        return process, parent

    def stop_publisher(self, process, connection):
        if process.is_alive():
            try:
                connection.send(("stop",))
            except (BrokenPipeError, EOFError, OSError):
                pass
            process.join(3)
            if process.is_alive():
                process.terminate()
                process.join(3)
        connection.close()
        self.assertFalse(process.is_alive(), "test publisher did not terminate")

    def assert_generation(self, snapshot, count, generation=None):
        self.assertEqual(len(snapshot.readings), count)
        expected = float(snapshot.poll_time if generation is None else generation)
        if generation is not None:
            self.assertEqual(snapshot.poll_time, generation)
        for row in snapshot.readings.values():
            self.assertEqual((row.value, row.minimum, row.maximum, row.average), (expected,) * 4)

    def test_concurrent_process_publishing_never_exposes_mixed_row_generations(self):
        count = 1024
        process, connection = self.start_publisher(count, continuous=True)
        generations = set()
        for _ in range(64):
            snapshot = hwinfo.read_snapshot(timeout_ms=2000)
            self.assert_generation(snapshot, count)
            generations.add(snapshot.poll_time)
        self.assertGreater(len(generations), 1, "reader must observe actual publisher progress")
        self.stop_publisher(process, connection)
        self.assertEqual(process.exitcode, 0)
        self.assert_mutex_available_to_another_thread()

    def test_half_written_generation_is_unreadable_until_the_publisher_releases_mutex(self):
        count = 128
        process, connection = self.start_publisher(count)
        connection.send(("partial", 42))
        self.receive(connection, "partial")
        with self.assertRaises(SharedMemoryError) as result:
            hwinfo.read_snapshot(timeout_ms=1)
        self.assertEqual(result.exception.reason, "busy")
        connection.send(("finish",))
        self.receive(connection, "published")
        self.assert_generation(hwinfo.read_snapshot(), count, 42)
        self.stop_publisher(process, connection)
        self.assertEqual(process.exitcode, 0)
        self.assert_mutex_available_to_another_thread()

    def test_replacement_process_with_the_same_object_names_is_read_fresh(self):
        count = 64
        first, channel = self.start_publisher(count, initial_generation=1)
        self.assert_generation(hwinfo.read_snapshot(), count, 1)
        self.stop_publisher(first, channel)
        self.assertEqual(first.exitcode, 0)
        with self.assertRaises(SharedMemoryError):
            hwinfo.read_snapshot()
        second, channel = self.start_publisher(count, initial_generation=1000)
        self.assert_generation(hwinfo.read_snapshot(), count, 1000)
        self.stop_publisher(second, channel)
        self.assertEqual(second.exitcode, 0)

    def test_abandoned_partial_update_is_quarantined_until_a_new_completed_poll(self):
        count = 128
        # An independent viewer retaining the mapping is a realistic reason the
        # crashed publisher's old data can remain accessible under its name.
        mapping = self.create_mapping(_fixture(count, 1))
        process, connection = self.start_publisher(count, initial_generation=1)
        guard = ReadRecoveryGuard()
        self.assert_generation(guard.read(hwinfo.read_snapshot), count, 1)
        connection.send(("abandon", 42))
        self.receive(connection, "abandoned")
        raw = hwinfo.parse_mapping(mapping[:])
        self.assertEqual({row.value for row in raw.readings.values()}, {1.0, 42.0})
        with self.assertRaises(SharedMemoryError) as result:
            guard.read(hwinfo.read_snapshot)
        self.assertEqual(result.exception.reason, "abandoned_mutex")
        self.assertEqual(result.exception.poll_time, 42)
        self.assert_mutex_available_to_another_thread()
        with self.assertRaises(SharedMemoryError) as result:
            guard.read(hwinfo.read_snapshot)
        self.assertEqual(result.exception.reason, "waiting_for_poll")
        connection.send(("publish", 43))
        self.receive(connection, "published")
        self.assert_generation(guard.read(hwinfo.read_snapshot), count, 43)
        self.assertFalse(guard.waiting_for_new_poll)
        self.stop_publisher(process, connection)
        self.assertEqual(process.exitcode, 0)
        self.assert_mutex_available_to_another_thread()


if __name__ == "__main__":
    unittest.main()
