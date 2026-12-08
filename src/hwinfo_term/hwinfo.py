"""Read the HWiNFO SM2 shared-memory mapping without modifying the provider."""

from __future__ import annotations

import ctypes
import math
import os
import struct
from dataclasses import dataclass
from typing import Callable


MAPPING_NAME = "Global\\HWiNFO_SENS_SM2"
MUTEX_NAME = "Global\\HWiNFO_SM2_MUTEX"
HEADER_PACKED = struct.Struct("<IIIqIIIIII")
HEADER_ALIGNED = struct.Struct("<III4xqIIIIII")
HEADER_SIZE = HEADER_PACKED.size
HEADER_MAX_SIZE = max(HEADER_PACKED.size, HEADER_ALIGNED.size)
READING_PACKED = struct.Struct("<III128s128s16sdddd")
READING_ALIGNED = struct.Struct("<III128s128s16s4xdddd")
MAX_MAPPING_BYTES = 64 * 1024 * 1024
MAX_SENSOR_COUNT = 10_000
MAX_READING_COUNT = 100_000
# Logical limits shared by recordings and saved assignments. Native SM2 buffer
# widths remain defined by the layouts above.
MAX_READING_KEY_LENGTH = 128
MAX_READING_UNIT_LENGTH = 128
MAX_READING_KIND_LENGTH = 64
SENSOR_MIN_SIZE = 264
READING_MIN_SIZE = READING_PACKED.size

READING_KINDS = {
    0: "none",
    1: "temperature",
    2: "voltage",
    3: "fan",
    4: "current",
    5: "power",
    6: "clock",
    7: "usage",
    8: "other",
}


class SharedMemoryError(RuntimeError):
    """A recoverable HWiNFO connection or mapping error."""

    def __init__(self, message: str, *, reason: str = "unavailable", windows_error: int | None = None, poll_time: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.windows_error = windows_error
        self.poll_time = poll_time


@dataclass(frozen=True, slots=True)
class Reading:
    key: str
    sensor_id: int
    sensor_instance: int
    reading_id: int
    sensor: str
    label: str
    unit: str
    kind: str
    value: float | None
    minimum: float | None
    maximum: float | None
    average: float | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    poll_time: int
    readings: dict[str, Reading]


class ReadRecoveryGuard:
    """Per-consumer recovery after an interrupted publisher update.

    A mutex abandoned by its owning thread says nothing about whether that
    thread finished updating every sensor row. Keep the untrusted poll token
    quarantined until the provider publishes a different token. Tokens are
    compared as identities, without assuming an epoch or numeric ordering.
    """

    def __init__(self):
        self.waiting_for_new_poll = False
        self.blocked_poll_time: int | None = None

    def read(self, reader: Callable[[], Snapshot]) -> Snapshot:
        try:
            snapshot = reader()
        except SharedMemoryError as exc:
            if exc.reason == "abandoned_mutex":
                self.waiting_for_new_poll = True
                self.blocked_poll_time = exc.poll_time
            raise
        if self.waiting_for_new_poll:
            if self.blocked_poll_time is None:
                self.blocked_poll_time = snapshot.poll_time
            if snapshot.poll_time == self.blocked_poll_time:
                raise SharedMemoryError(
                    "Waiting for a new HWiNFO provider poll after an abandoned mutex",
                    reason="waiting_for_poll", poll_time=snapshot.poll_time,
                )
            self.waiting_for_new_poll = False
            self.blocked_poll_time = None
        return snapshot


def _text(data: bytes, start: int, length: int, encoding: str | None = None) -> str:
    return _decode_text(data[start : start + length], encoding)


def _decode_text(raw: bytes, encoding: str | None = None) -> str:
    if encoding is None:
        encoding = "mbcs" if os.name == "nt" else "latin1"
    return raw.split(b"\0", 1)[0].decode(encoding, errors="replace").strip()


def _layout(data: bytes) -> tuple[int, int, int, int, int, int, int, int]:
    if len(data) < HEADER_SIZE:
        raise SharedMemoryError("HWiNFO shared-memory header is incomplete", reason="invalid_mapping")
    if data[:4] != b"HWiS":
        raise SharedMemoryError("HWiNFO shared memory is inactive", reason="inactive")
    version = struct.unpack_from("<I", data, 4)[0]
    if version != 2:
        raise SharedMemoryError(f"Unsupported HWiNFO shared-memory version {version}; expected SM2 version 2", reason="unsupported_layout")

    candidates = []
    for header in (HEADER_PACKED, HEADER_ALIGNED):
        if len(data) < header.size:
            continue
        signature, candidate_version, revision, poll_time, sensor_offset, sensor_size, sensor_count, reading_offset, reading_size, reading_count = header.unpack_from(data)
        del signature, revision
        if candidate_version != 2:
            continue
        if sensor_count > MAX_SENSOR_COUNT or reading_count > MAX_READING_COUNT:
            continue
        if sensor_size < SENSOR_MIN_SIZE or reading_size < READING_MIN_SIZE:
            continue
        if sensor_offset < header.size or reading_offset < header.size:
            continue

        sensor_end = sensor_offset + sensor_size * sensor_count
        reading_end = reading_offset + reading_size * reading_count
        if reading_offset < sensor_end or reading_end > MAX_MAPPING_BYTES:
            continue
        candidates.append((reading_offset != sensor_end, header.size, (
            poll_time, sensor_offset, sensor_size, sensor_count,
            reading_offset, reading_size, reading_count, reading_end,
        )))

    if not candidates:
        raise SharedMemoryError("HWiNFO reported invalid or unsupported section descriptors", reason="invalid_mapping")
    candidates.sort(key=lambda candidate: (candidate[0], candidate[1]))
    best_adjacency = candidates[0][0]
    best_candidates = [candidate for candidate in candidates if candidate[0] == best_adjacency]
    if len(best_candidates) > 1 and best_candidates[0][2] != best_candidates[1][2]:
        raise SharedMemoryError("HWiNFO shared-memory header layout is ambiguous", reason="unsupported_layout")
    return best_candidates[0][2]


def _reading_format(stride: int) -> struct.Struct:
    """Select only known row descriptors; sensor values are not layout evidence."""
    known_formats = {
        READING_PACKED.size: READING_PACKED,
        READING_ALIGNED.size: READING_ALIGNED,
        READING_PACKED.size + 144: READING_PACKED,
        READING_ALIGNED.size + 144: READING_ALIGNED,
    }
    try:
        return known_formats[stride]
    except KeyError:
        raise SharedMemoryError(
            f"Unsupported HWiNFO reading row size {stride}; expected 316, 320, 460, or 464 bytes",
            reason="unsupported_layout",
        ) from None


def parse_mapping(data: bytes) -> Snapshot:
    """Parse one copied SM2 mapping using the supported reading row descriptors."""
    poll_time, sensor_offset, sensor_size, sensor_count, reading_offset, reading_size, reading_count, required_size = _layout(data)
    if len(data) < required_size:
        raise SharedMemoryError("HWiNFO shared-memory sections are incomplete", reason="invalid_mapping")

    reading_format = _reading_format(reading_size)
    has_utf8_fields = reading_size in (460, 464)
    sensors: list[tuple[int, int, str]] = []
    for index in range(sensor_count):
        base = sensor_offset + index * sensor_size
        sensor_id, instance = struct.unpack_from("<II", data, base)
        utf8_name = _text(data, base + SENSOR_MIN_SIZE, 128, "utf-8") if sensor_size >= SENSOR_MIN_SIZE + 128 else ""
        name = utf8_name or _text(data, base + 136, 128) or _text(data, base + 8, 128)
        sensors.append((sensor_id, instance, name or f"Sensor {sensor_id:08X}"))

    readings: dict[str, Reading] = {}
    for index in range(reading_count):
        base = reading_offset + index * reading_size
        reading_type, sensor_index, reading_id, original_label, user_label, ansi_unit, value, minimum, maximum, average = reading_format.unpack_from(data, base)
        if sensor_index >= len(sensors):
            raise SharedMemoryError("HWiNFO reading refers to an unknown sensor", reason="invalid_mapping")
        sensor_id, instance, sensor_name = sensors[sensor_index]
        key = f"{sensor_id:08x}:{instance}:{reading_id:08x}"
        if key in readings:
            raise SharedMemoryError(f"HWiNFO reported a duplicate reading identity: {key}", reason="invalid_mapping")
        label = _text(data, base + reading_format.size, 128, "utf-8") if has_utf8_fields else ""
        unit = _text(data, base + reading_format.size + 128, 16, "utf-8") if has_utf8_fields else ""
        label = label or _decode_text(user_label) or _decode_text(original_label) or key
        unit = unit or _decode_text(ansi_unit)
        readings[key] = Reading(
            key=key,
            sensor_id=sensor_id,
            sensor_instance=instance,
            reading_id=reading_id,
            sensor=sensor_name,
            label=label,
            unit=unit,
            kind=READING_KINDS.get(reading_type, "other"),
            value=value if math.isfinite(value) else None,
            minimum=minimum if math.isfinite(minimum) else None,
            maximum=maximum if math.isfinite(maximum) else None,
            average=average if math.isfinite(average) else None,
        )
    return Snapshot(poll_time=poll_time, readings=readings)


def _open_error(resource: str, code: int) -> SharedMemoryError:
    if code == 5:  # ERROR_ACCESS_DENIED
        return SharedMemoryError(
            f"Access denied opening the HWiNFO {resource} (Windows error {code}); "
            "check that HWiNFO and HWiNFOterm use the same user and permissions",
            reason="access_denied", windows_error=code,
        )
    hint = (
        "Open HWiNFO Sensors and enable Shared Memory Support"
        if resource == "mutex" else "HWiNFO shared-memory mapping is unavailable"
    )
    if code not in (0, 2, 3):  # ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND
        hint = f"Could not open the HWiNFO {resource}"
    return SharedMemoryError(f"{hint} (Windows error {code})", windows_error=code)


def read_snapshot(timeout_ms: int = 300) -> Snapshot:
    """Copy one consistent SM2 snapshot while holding HWiNFO's named mutex."""
    if os.name != "nt":
        raise SharedMemoryError("HWiNFO shared memory is available only on Windows", reason="platform")

    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    kernel.OpenMutexW.restype = w.HANDLE
    kernel.OpenFileMappingW.argtypes = [w.DWORD, w.BOOL, w.LPCWSTR]
    kernel.OpenFileMappingW.restype = w.HANDLE
    kernel.MapViewOfFile.argtypes = [w.HANDLE, w.DWORD, w.DWORD, w.DWORD, ctypes.c_size_t]
    kernel.MapViewOfFile.restype = ctypes.c_void_p
    kernel.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel.UnmapViewOfFile.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.ReleaseMutex.argtypes = [w.HANDLE]
    kernel.ReleaseMutex.restype = w.BOOL

    mutex = None
    mapping = None
    view = None
    acquired = False
    abandoned = False
    try:
        mutex = kernel.OpenMutexW(0x00100001, False, MUTEX_NAME)  # SYNCHRONIZE | MUTEX_MODIFY_STATE
        if not mutex:
            raise _open_error("mutex", ctypes.get_last_error())
        wait_result = kernel.WaitForSingleObject(mutex, max(0, min(timeout_ms, 5000)))
        if wait_result == 0xFFFFFFFF:  # WAIT_FAILED
            code = ctypes.get_last_error()
            raise SharedMemoryError(f"HWiNFO mutex wait failed (Windows error {code})", reason="windows_api", windows_error=code)
        if wait_result not in (0x00000000, 0x00000080):  # WAIT_OBJECT_0 / WAIT_ABANDONED
            raise SharedMemoryError("Timed out waiting for a consistent HWiNFO snapshot", reason="busy")
        acquired = True
        abandoned = wait_result == 0x00000080

        mapping = kernel.OpenFileMappingW(0x0004, False, MAPPING_NAME)  # FILE_MAP_READ
        if not mapping:
            raise _open_error("shared-memory mapping", ctypes.get_last_error())

        header_map_size = HEADER_MAX_SIZE
        view = kernel.MapViewOfFile(mapping, 0x0004, 0, 0, header_map_size)
        if not view:
            header_map_size = HEADER_SIZE
            view = kernel.MapViewOfFile(mapping, 0x0004, 0, 0, header_map_size)
        if not view:
            code = ctypes.get_last_error()
            raise SharedMemoryError(f"Could not map the HWiNFO header (Windows error {code})", reason="windows_api", windows_error=code)
        header_copy = ctypes.string_at(view, header_map_size)
        layout = _layout(header_copy)
        required_size = layout[-1]
        if abandoned:
            raise SharedMemoryError(
                "HWiNFO mutex was abandoned during an update; waiting for a new provider poll",
                reason="abandoned_mutex", poll_time=layout[0],
            )
        kernel.UnmapViewOfFile(view)
        view = None

        view = kernel.MapViewOfFile(mapping, 0x0004, 0, 0, required_size)
        if not view:
            code = ctypes.get_last_error()
            raise SharedMemoryError(f"Could not map HWiNFO sensor readings (Windows error {code})", reason="windows_api", windows_error=code)
        copied = ctypes.string_at(view, required_size)
    except SharedMemoryError as exc:
        if abandoned and exc.reason != "abandoned_mutex":
            raise SharedMemoryError(
                f"HWiNFO mutex was abandoned; the interrupted header is unavailable: {exc}",
                reason="abandoned_mutex", windows_error=exc.windows_error,
            ) from exc
        raise
    except OSError as exc:
        reason = "abandoned_mutex" if abandoned else "windows_api"
        raise SharedMemoryError(f"Windows shared-memory call failed: {exc}", reason=reason, windows_error=getattr(exc, "winerror", None)) from exc
    finally:
        if view:
            kernel.UnmapViewOfFile(view)
        if mapping:
            kernel.CloseHandle(mapping)
        if acquired:
            kernel.ReleaseMutex(mutex)
        if mutex:
            kernel.CloseHandle(mutex)

    # The private byte copy is stable. Do not hold the provider's mutex while
    # decoding labels and building Python objects for a large sensor catalogue.
    compared_size = min(header_map_size, required_size)
    if copied[:compared_size] != header_copy[:compared_size]:
        raise SharedMemoryError(
            "HWiNFO header changed during the protected copy; waiting for a consistent snapshot",
            reason="inconsistent_snapshot",
        )
    return parse_mapping(copied)
