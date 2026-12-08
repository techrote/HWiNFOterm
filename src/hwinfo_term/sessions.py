"""Streaming, versioned recordings of HWiNFO observations.

Recordings contain observations and source failures, not executable settings.
They can be inspected and exported on any supported Python platform.  Playback
is explicitly historical and never opens HWiNFO or uses the live state folder.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator, TextIO

from . import __version__
from .hwinfo import (
    MAX_READING_COUNT, MAX_READING_KEY_LENGTH, MAX_READING_KIND_LENGTH, MAX_READING_UNIT_LENGTH,
    ReadRecoveryGuard, Reading, SharedMemoryError, Snapshot,
)
from .model import TelemetryStore
from .queries import MAX_QUERY_LENGTH, QueryTerm, compile_query, matches_reading
from .terminal import _safe_text


SESSION_FORMAT = "hwinfo-term-session"
SESSION_VERSION = 1
MAX_LINE_BYTES = 64 * 1024 * 1024
MAX_RECORDING_BYTES = 1024**4
END_RECORD_RESERVE_BYTES = 256
PROVIDERS = ("HWiNFO-SM2", "simulated-demo")


class SessionError(ValueError):
    """A recording is malformed, unsupported, or cannot be used as requested."""


class _RecordingLimitReached(SessionError):
    """The next whole record would exceed the selected recording budget."""


def reading_document(reading: Reading) -> dict[str, Any]:
    return {
        "key": reading.key,
        "sensor_id": reading.sensor_id,
        "sensor_instance": reading.sensor_instance,
        "reading_id": reading.reading_id,
        "sensor": reading.sensor,
        "label": reading.label,
        "unit": reading.unit,
        "kind": reading.kind,
        "value": reading.value,
        "minimum": reading.minimum,
        "maximum": reading.maximum,
        "average": reading.average,
    }


def snapshot_document(snapshot: Snapshot, provider: str, observed_at: float) -> dict[str, Any]:
    readings = sorted(snapshot.readings.values(), key=lambda item: (item.sensor.casefold(), item.label.casefold(), item.key))
    return {
        "provider": provider,
        "poll_time": snapshot.poll_time,
        "observed_at": observed_at,
        "readings": [reading_document(reading) for reading in readings],
    }


def select_snapshot(snapshot: Snapshot, query: str = "", keys: tuple[str, ...] = ()) -> Snapshot:
    """Intersect stable keys with the same sensor query used by the dashboard."""
    return _select_snapshot(snapshot, compile_query(query), set(keys))


def _select_snapshot(snapshot: Snapshot, terms: tuple[QueryTerm, ...], selected: set[str]) -> Snapshot:
    """Apply one precompiled selection throughout a streaming operation."""
    readings = {}
    for key, reading in snapshot.readings.items():
        if selected and key not in selected:
            continue
        if matches_reading(reading, terms):
            readings[key] = reading
    return Snapshot(snapshot.poll_time, readings)


def _number(value: Any, name: str, *, nullable: bool = False, minimum: float | None = None) -> float | None:
    if nullable and value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SessionError(f"{name} must be a finite number" + (" or null" if nullable else ""))
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise SessionError(f"{name} must be a finite number") from exc
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise SessionError(f"{name} must be finite" + (f" and at least {minimum:g}" if minimum is not None else ""))
    return number


def _timestamp(value: Any, name: str) -> float:
    number = _number(value, name)
    try:
        dt.datetime.fromtimestamp(number, dt.timezone.utc)
    except (ValueError, OverflowError, OSError) as exc:
        raise SessionError(f"{name} is outside the supported UTC date range") from exc
    return number


def _integer(value: Any, name: str, minimum: int = 0, maximum: int = 0xFFFFFFFF) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise SessionError(f"{name} is outside the supported integer range")
    return value


def _string(value: Any, name: str, maximum: int = 4096, *, empty: bool = True) -> str:
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value):
        raise SessionError(f"{name} must be {'a nonempty' if not empty else 'a'} string of at most {maximum} characters")
    # Lone surrogates are legal JSON escapes, but cannot be exported as UTF-8.
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise SessionError(f"{name} contains an invalid Unicode surrogate")
    return value


def _reading(raw: Any) -> Reading:
    if not isinstance(raw, dict):
        raise SessionError("each reading must be an object")
    required = ("key", "sensor_id", "sensor_instance", "reading_id", "sensor", "label", "unit", "kind", "value", "minimum", "maximum", "average")
    if any(key not in raw for key in required):
        raise SessionError("reading is missing a required field")
    return Reading(
        key=_string(raw["key"], "reading key", MAX_READING_KEY_LENGTH, empty=False),
        sensor_id=_integer(raw["sensor_id"], "sensor_id"),
        sensor_instance=_integer(raw["sensor_instance"], "sensor_instance"),
        reading_id=_integer(raw["reading_id"], "reading_id"),
        sensor=_string(raw["sensor"], "sensor"),
        label=_string(raw["label"], "label"),
        unit=_string(raw["unit"], "unit", MAX_READING_UNIT_LENGTH),
        kind=_string(raw["kind"], "kind", MAX_READING_KIND_LENGTH),
        value=_number(raw["value"], "value", nullable=True),
        minimum=_number(raw["minimum"], "minimum", nullable=True),
        maximum=_number(raw["maximum"], "maximum", nullable=True),
        average=_number(raw["average"], "average", nullable=True),
    )


def _selection(raw: Any) -> tuple[str, tuple[str, ...]]:
    if not isinstance(raw, dict):
        raise SessionError("recording selection must be an object")
    query = _string(raw.get("query", ""), "selection query", MAX_QUERY_LENGTH)
    keys = raw.get("keys", [])
    if not isinstance(keys, list) or len(keys) > MAX_READING_COUNT:
        raise SessionError(f"selection keys must be a list of at most {MAX_READING_COUNT} items")
    selected = tuple(dict.fromkeys(_string(key, "selection key", MAX_READING_KEY_LENGTH, empty=False) for key in keys))
    return query, selected


def _recording_budget(value: Any) -> int | None:
    return None if value is None else _integer(value, "recording byte limit", 1024, MAX_RECORDING_BYTES)


def _recording_timing(interval: Any, stale_after: Any) -> tuple[float, float]:
    interval = _number(interval, "poll_interval", minimum=0.25)
    stale_after = _number(stale_after, "stale_after", minimum=1.0)
    if interval > 5.0 or stale_after > 120.0:
        raise SessionError("session polling/stale intervals exceed supported recording settings")
    return interval, stale_after


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise SessionError(f"duplicate JSON member: {key[:80]}")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise SessionError(f"non-finite JSON number: {value}")


@dataclass(frozen=True, slots=True)
class SessionHeader:
    provider: str
    created_at: float
    poll_interval: float
    stale_after: float
    application_version: str
    selection_query: str = ""
    selection_keys: tuple[str, ...] = ()
    max_bytes: int | None = None
    selection_known: bool = False

    @property
    def capture_selection(self) -> dict[str, Any] | None:
        """None means an older capture did not record its selection policy."""
        if not self.selection_known:
            return None
        return {"query": self.selection_query, "keys": list(self.selection_keys)}


@dataclass(frozen=True, slots=True)
class SessionEvent:
    kind: str
    elapsed: float
    observed_at: float
    snapshot: Snapshot | None = None
    state: str = "connected"
    fresh: bool = False
    message: str = ""
    reason: str = ""
    limit: str = ""


class SessionReader:
    """Read one event at a time with bounded lines and strict field validation.

    A valid prefix without an end marker is readable but ``complete`` stays
    false, so interrupted captures cannot be mistaken for completed sessions.
    A malformed/truncated JSON line is an error, never silently discarded.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.file: Any = None
        self.line = 0
        self.complete = False
        self.header: SessionHeader | None = None
        self._elapsed = 0.0

    def __enter__(self) -> "SessionReader":
        self.file = self.path.open("rb")
        try:
            raw = self._read_object()
            if raw is None or raw.get("type") != "header" or raw.get("format") != SESSION_FORMAT:
                raise SessionError("not an HWiNFOterm session recording")
            if type(raw.get("version")) is not int or raw["version"] != SESSION_VERSION:
                raise SessionError(f"unsupported session version {raw.get('version')!r}; expected {SESSION_VERSION}")
            provider = raw.get("provider")
            if provider not in PROVIDERS:
                raise SessionError("unsupported session provider")
            interval, stale_after = _recording_timing(raw.get("poll_interval"), raw.get("stale_after"))
            query, keys = _selection(raw.get("selection", {}))
            self.header = SessionHeader(
                provider=provider,
                created_at=_timestamp(raw.get("created_at"), "created_at"),
                poll_interval=interval,
                stale_after=stale_after,
                application_version=_string(raw.get("application_version", "unknown"), "application_version", 64),
                selection_query=query, selection_keys=keys, max_bytes=_recording_budget(raw.get("max_bytes")),
                selection_known="selection" in raw,
            )
        except BaseException:
            self.file.close()
            self.file = None
            raise
        return self

    def __exit__(self, *_: Any) -> None:
        if self.file is not None:
            self.file.close()
            self.file = None

    def _read_object(self) -> dict[str, Any] | None:
        data = self.file.readline(MAX_LINE_BYTES + 1)
        if not data:
            return None
        self.line += 1
        if len(data) > MAX_LINE_BYTES:
            raise SessionError(f"line {self.line} exceeds the {MAX_LINE_BYTES // (1024 * 1024)} MiB record limit")
        try:
            raw = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise SessionError(f"line {self.line}: invalid session JSON ({str(exc)[:200]})") from exc
        if not isinstance(raw, dict):
            raise SessionError(f"line {self.line}: session record must be an object")
        return raw

    def __iter__(self) -> Iterator[SessionEvent]:
        if self.file is None:
            raise RuntimeError("use SessionReader as a context manager")
        while (raw := self._read_object()) is not None:
            if self.complete:
                raise SessionError(f"line {self.line}: content follows the end of the session")
            try:
                kind = raw.get("type")
                elapsed = _number(raw.get("elapsed"), "elapsed", minimum=0.0)
                observed_at = _timestamp(raw.get("observed_at"), "observed_at")
                _timestamp(self.header.created_at + elapsed, "recorded timeline")
                if elapsed < self._elapsed:
                    raise SessionError("elapsed time moved backwards")
                self._elapsed = elapsed
                if kind == "snapshot":
                    poll = _integer(raw.get("poll_time"), "poll_time", -(2**63), 2**63 - 1)
                    rows = raw.get("readings")
                    if not isinstance(rows, list) or len(rows) > MAX_READING_COUNT:
                        raise SessionError(f"readings must be a list of at most {MAX_READING_COUNT} items")
                    readings = {}
                    for row in rows:
                        reading = _reading(row)
                        if reading.key in readings:
                            raise SessionError("duplicate reading identity")
                        readings[reading.key] = reading
                    state = raw.get("state")
                    if not isinstance(state, str) or state not in {"connected", "stale", "demo"}:
                        raise SessionError("invalid recorded source state")
                    fresh = raw.get("fresh")
                    if not isinstance(fresh, bool):
                        raise SessionError("fresh must be a boolean")
                    if state == "stale" and fresh:
                        raise SessionError("a stale observation cannot also be fresh")
                    yield SessionEvent(kind, elapsed, observed_at, Snapshot(poll, readings), state, fresh)
                elif kind == "error":
                    message = _string(raw.get("message"), "source error", 8192)
                    yield SessionEvent(kind, elapsed, observed_at, state="unavailable", message=message)
                elif kind == "end":
                    reason = raw.get("reason")
                    if not isinstance(reason, str) or reason not in {"duration", "samples", "interrupted", "complete"}:
                        raise SessionError("invalid session end reason")
                    limit = raw.get("limit", "")
                    if not isinstance(limit, str) or limit not in {"", "size"} or (limit and reason != "complete"):
                        raise SessionError("invalid session end limit")
                    self.complete = True
                    yield SessionEvent(kind, elapsed, observed_at, reason=reason, limit=limit)
                else:
                    raise SessionError("unknown session record type")
            except SessionError as exc:
                raise SessionError(f"line {self.line}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class _RecordingProgress:
    bytes_written: int = 0
    recorded_elapsed: float = 0.0
    snapshots: int = 0
    fresh_samples: int = 0
    errors: int = 0
    complete: bool = False
    end_reason: str = ""


class SessionWriter:
    """Exclusive-create writer; each complete observation is flushed to disk."""

    def __init__(self, path: Path, provider: str, poll_interval: float, stale_after: float, *, created_at: float | None = None,
                 max_bytes: int | None = None, query: str = "", keys: tuple[str, ...] = ()):
        if provider not in PROVIDERS:
            raise SessionError("unsupported recording provider")
        self.path = Path(path)
        self.provider = provider
        self.poll_interval, self.stale_after = _recording_timing(poll_interval, stale_after)
        self.created_at = _timestamp(created_at, "created_at") if created_at is not None else None
        self.max_bytes = _recording_budget(max_bytes)
        self.selection_query, self.selection_keys = _selection({"query": query, "keys": list(keys)})
        self._progress = _RecordingProgress()
        self._pending_write = False
        self.file: BinaryIO | None = None

    @property
    def progress(self) -> _RecordingProgress:
        """The complete on-disk prefix, independent of caller bookkeeping."""
        return self._progress

    @property
    def bytes_written(self) -> int:
        return self._progress.bytes_written

    def __enter__(self) -> "SessionWriter":
        header = {
            "type": "header", "format": SESSION_FORMAT, "version": SESSION_VERSION,
            "provider": self.provider, "application_version": __version__,
            "created_at": self.created_at if self.created_at is not None else _timestamp(time.time(), "created_at"), "poll_interval": self.poll_interval,
            "stale_after": self.stale_after,
        }
        # An explicit empty selection establishes that this capture requested
        # all readings. Older files without this field have unknown provenance.
        header["selection"] = {"query": self.selection_query, "keys": self.selection_keys}
        if self.max_bytes is not None:
            header["max_bytes"] = self.max_bytes
        # Validate metadata and its end-marker allowance before creating a file.
        encoded = self._encode(header)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Raw binary writes leave no hidden text-buffer tail to flush after an
        # interrupted write has been rolled back to its previous byte offset.
        self.file = self.path.open("xb", buffering=0)
        try:
            self._write_encoded(encoded, header)
        except BaseException:
            self.file.close()
            self.file = None
            raise
        return self

    def __exit__(self, *_: Any) -> None:
        if self.file is not None:
            self.file.close()
            self.file = None

    def _encode(self, document: dict[str, Any], *, reserve_end: bool = True) -> str:
        allowance = END_RECORD_RESERVE_BYTES if reserve_end else 0
        remaining = None if self.max_bytes is None else self.max_bytes - self.bytes_written - allowance
        rows = document.get("readings")
        selection = document.get("selection")
        # Keep ordinary catalogues on the C encoder. Large catalogues and
        # expanded labels must not construct their whole escaped JSON output
        # merely to discover that the next observation cannot fit.
        incremental = isinstance(rows, (list, tuple)) and len(rows) > 10_000
        if not incremental and isinstance(rows, (list, tuple)):
            text_size = 0
            for row in rows:
                if isinstance(row, dict):
                    text_size += sum(len(value) for value in row.values() if isinstance(value, str))
                    if text_size > 1024 * 1024:
                        incremental = True
                        break
        if isinstance(selection, dict) and isinstance(selection.get("keys"), (list, tuple)):
            incremental = incremental or len(selection["keys"]) > 1024
        if incremental:
            with io.StringIO() as output:
                size = 1  # Include the final newline in both limits.
                encoder = json.JSONEncoder(ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                for piece in encoder.iterencode(document):
                    size += len(piece)
                    if remaining is not None and size > remaining:
                        raise _RecordingLimitReached("recording size limit reached before the next complete record would fit")
                    if size <= MAX_LINE_BYTES:
                        output.write(piece)
                    elif remaining is None:
                        raise SessionError("observation exceeds the recording record size limit")
                    elif output.tell():
                        # A larger file budget still takes precedence if the
                        # entire record exceeds it. Count without retaining
                        # output once the independent line bound is crossed.
                        output.seek(0)
                        output.truncate()
                if size > MAX_LINE_BYTES:
                    raise SessionError("observation exceeds the recording record size limit")
                output.write("\n")
                encoded = output.getvalue()
        else:
            encoded = json.dumps(document, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        if self.max_bytes is not None and self.bytes_written + len(encoded) + allowance > self.max_bytes:
            raise _RecordingLimitReached("recording size limit reached before the next complete record would fit")
        if len(encoded) > MAX_LINE_BYTES:
            raise SessionError("observation exceeds the recording record size limit")
        return encoded

    def _write_encoded(self, encoded: str, document: dict[str, Any]) -> None:
        previous = self._progress
        kind = document.get("type")
        committed = _RecordingProgress(
            bytes_written=previous.bytes_written + len(encoded),
            recorded_elapsed=document.get("elapsed", previous.recorded_elapsed),
            snapshots=previous.snapshots + int(kind == "snapshot"),
            fresh_samples=previous.fresh_samples + int(kind == "snapshot" and document.get("fresh") is True),
            errors=previous.errors + int(kind == "error"),
            complete=kind == "end",
            end_reason=(document.get("limit") or document.get("reason", "")) if kind == "end" else "",
        )
        try:
            self._pending_write = True
            remaining = memoryview(encoded.encode("ascii"))
            while remaining:
                written = self.file.write(remaining)
                if written is None or written <= 0:
                    raise OSError("Could not write a complete recording record")
                remaining = remaining[written:]
            self.file.flush()
            # One immutable assignment also covers interruption after a whole
            # record is written but before capture updates its own counters.
            self._progress = committed
            self._pending_write = False
        except BaseException:
            self._pending_write = True
            self._progress = previous
            try:
                self.file.seek(previous.bytes_written)
                self.file.truncate(previous.bytes_written)
            except BaseException as rollback_error:
                raise OSError("Could not restore the recording's last complete record; capture is incomplete") from rollback_error
            self._pending_write = False
            raise

    def write(self, document: dict[str, Any], *, reserve_end: bool = True) -> None:
        if self.file is None:
            raise RuntimeError("recording is not open")
        if self._pending_write:
            # A second interrupt may abort rollback itself. Never append an
            # apparently valid EOF onto a prefix whose boundary is uncertain.
            raise OSError("A recording write is incomplete; cannot append another record")
        if self.progress.complete:
            raise SessionError("recording already has a completed end marker")
        self._write_encoded(self._encode(document, reserve_end=reserve_end), document)

    def snapshot(self, snapshot: Snapshot, elapsed: float, observed_at: float, state: str, fresh: bool) -> None:
        document = snapshot_document(snapshot, self.provider, observed_at)
        document.pop("provider")
        document.update(type="snapshot", elapsed=elapsed, state=state, fresh=fresh)
        self.write(document)

    def error(self, message: str, elapsed: float, observed_at: float) -> None:
        self.write({"type": "error", "elapsed": elapsed, "observed_at": observed_at, "message": message[:8192]})

    def finish(self, elapsed: float, reason: str) -> None:
        document = {"type": "end", "elapsed": elapsed, "observed_at": time.time(), "reason": "complete" if reason == "size" else reason}
        if reason == "size":
            # Older version1 readers still see a valid completed recording.
            document["limit"] = "size"
        self.write(document, reserve_end=False)


@dataclass(slots=True)
class CaptureResult:
    attempts: int = 0
    snapshots: int = 0
    fresh_samples: int = 0
    errors: int = 0
    elapsed: float = 0.0
    reason: str = "complete"
    bytes_written: int = 0
    recorded_elapsed: float = 0.0


def capture_session(
    path: Path,
    read: Callable[[], Snapshot],
    *,
    provider: str = "HWiNFO-SM2",
    interval: float = 0.75,
    stale_after: float = 5.0,
    duration: float | None = None,
    samples: int | None = None,
    query: str = "",
    keys: tuple[str, ...] = (),
    max_bytes: int | None = None,
) -> CaptureResult:
    """Capture at a fixed cadence until a bound or Ctrl+C, including outages.

    ``samples`` bounds polling attempts, including failed ones.  Scheduling is
    monotonic; slow provider reads skip missed deadlines instead of busy looping.
    The caller handles filesystem errors without overwriting existing sessions.
    A size stop or interruption ends the timeline at its last included event;
    elapsed capture time can be longer because an observation was omitted.
    """
    interval, stale_after = _recording_timing(interval, stale_after)
    if duration is not None:
        duration = _number(duration, "recording duration", minimum=0.0)
        if duration <= 0:
            raise SessionError("recording duration must be positive and finite")
    if samples is not None and (type(samples) is not int or samples < 1):
        raise SessionError("sample count must be a positive integer")
    # Recording streams observations to disk and only needs current source
    # freshness. Retaining an unused chart window would grow memory with the
    # full catalog during an otherwise streaming headless capture.
    store = TelemetryStore(stale_after=stale_after, max_history_samples=0, max_retired_records=0)
    result = CaptureResult()
    recovery = ReadRecoveryGuard()
    started = time.monotonic()
    started_wall = time.time()
    next_poll = started
    with SessionWriter(path, provider, interval, stale_after, created_at=started_wall,
                       max_bytes=max_bytes, query=query, keys=keys) as writer:
        terms, selected = compile_query(writer.selection_query), set(writer.selection_keys)
        try:
            while True:
                result.attempts += 1
                try:
                    snapshot = recovery.read(read)
                    # Receipt time belongs to the provider outcome, before
                    # taking ownership of a potentially large reading map.
                    observed_clock, observed_at = time.monotonic(), time.time()
                    # A custom provider may reuse its mutable map after return.
                    # Persist the same captured frame that freshness accepted.
                    snapshot = Snapshot(snapshot.poll_time, dict(snapshot.readings))
                except (SharedMemoryError, OSError, ValueError, OverflowError) as exc:
                    observed_clock, observed_at = time.monotonic(), time.time()
                    event_elapsed = observed_clock - started
                    message = str(exc) if isinstance(exc, SharedMemoryError) else f"Shared-memory read failed: {type(exc).__name__}: {exc}"
                    store.source_error(message, now=observed_at)
                    writer.error(message, event_elapsed, observed_at)
                    result.recorded_elapsed = event_elapsed
                    result.errors += 1
                else:
                    event_elapsed = observed_clock - started
                    with store.lock:
                        fresh = store.ingest(snapshot, observed_at=observed_at, monotonic_at=observed_clock)
                        # Record the state at this observation. Refreshing it
                        # later can turn fresh=True into state='stale' after a
                        # slow ingest or process suspension, producing a file
                        # its own reader rejects and shifting source coverage.
                        state = store.status.state
                    if provider == "simulated-demo" and state == "connected":
                        state = "demo"
                    writer.snapshot(_select_snapshot(snapshot, terms, selected), event_elapsed, observed_at, state, fresh)
                    result.recorded_elapsed = event_elapsed
                    result.snapshots += 1
                    result.fresh_samples += int(fresh)
                result.elapsed = time.monotonic() - started
                if samples is not None and result.attempts >= samples:
                    result.reason = "samples"
                    break
                if duration is not None and result.elapsed >= duration:
                    result.reason = "duration"
                    break
                next_poll += interval
                clock = time.monotonic()
                if next_poll < clock:
                    next_poll = clock + interval
                wait = next_poll - clock
                if duration is not None:
                    wait = min(wait, max(0.0, duration - (clock - started)))
                if wait > 0:
                    time.sleep(wait)
                if duration is not None and time.monotonic() - started >= duration:
                    result.reason = "duration"
                    break
        except KeyboardInterrupt:
            result.reason = "interrupted"
        except _RecordingLimitReached:
            result.reason = "size"
        result.elapsed = time.monotonic() - started
        result.recorded_elapsed = (writer.progress.recorded_elapsed if result.reason in {"size", "interrupted"}
                                   else result.elapsed)
        try:
            writer.finish(result.recorded_elapsed, result.reason)
        except KeyboardInterrupt:
            # A first interrupt during EOF gets one clean finalization attempt.
            # A second interrupt may abort it, leaving an explicit valid prefix.
            # If EOF already committed, never append a second end record.
            if not writer.progress.complete:
                if result.reason == "interrupted":
                    raise
                result.reason = "interrupted"
                result.elapsed = time.monotonic() - started
                writer.finish(writer.progress.recorded_elapsed, result.reason)
        progress = writer.progress
        result.snapshots, result.fresh_samples, result.errors = progress.snapshots, progress.fresh_samples, progress.errors
        result.recorded_elapsed, result.reason = progress.recorded_elapsed, progress.end_reason
        result.bytes_written = progress.bytes_written
    return result


@dataclass(slots=True)
class SessionSummary:
    header: SessionHeader
    snapshots: int = 0
    fresh_samples: int = 0
    errors: int = 0
    elapsed: float = 0.0
    complete: bool = False
    reason: str = "incomplete"
    last_snapshot: Snapshot | None = None
    last_observed_at: float | None = None
    last_observed_elapsed: float | None = None
    last_state: str = "empty"
    last_error: str = ""
    sensor_keys: set[str] | None = field(default_factory=set)
    statistics: list[dict[str, Any]] = field(default_factory=list)

    @property
    def source_age_seconds(self) -> float | None:
        return None if self.last_observed_elapsed is None else self.elapsed - self.last_observed_elapsed


def inspect_session(path: Path, *, include_statistics: bool = False, query: str = "", keys: tuple[str, ...] = (),
                    collect_sensor_keys: bool = True) -> SessionSummary:
    """Validate the full stream without retaining every snapshot in memory.

    Cumulative sensor identities are collected by default, within the summary's
    analysis budget. Consumers needing only final state or the last snapshot
    can opt out; ``sensor_keys`` is then None, not an empty/zero inventory. The
    independent statistics-series budget still applies when requested.
    """
    from .session_stats import SessionStatistics

    with SessionReader(path) as reader:
        summary = SessionSummary(reader.header, sensor_keys=set() if collect_sensor_keys else None)
        analysis = SessionStatistics(reader.header.stale_after) if include_statistics else None
        terms, selected = compile_query(query), set(keys)
        stale_latched = False
        for event in reader:
            if analysis is not None:
                try:
                    # Select by the metadata at each observation, not the last
                    # label seen for an entire series. Keep empty fresh frames
                    # and all error/time boundaries so excluded intervals do
                    # not acquire held-value coverage.
                    analysis_event = (replace(event, snapshot=_select_snapshot(event.snapshot, terms, selected))
                                      if event.snapshot is not None and (terms or selected) else event)
                    analysis.observe(analysis_event)
                except ValueError as exc:
                    raise SessionError(str(exc)) from exc
            summary.elapsed = event.elapsed
            if summary.source_age_seconds is not None and summary.source_age_seconds >= reader.header.stale_after:
                stale_latched = True
            if event.snapshot is not None:
                summary.snapshots += 1
                summary.fresh_samples += int(event.fresh)
                if event.fresh:
                    # A successful read is not necessarily a new observation.
                    # Keep the same accepted values and timestamps as playback
                    # and statistics when a file explicitly says fresh=false.
                    summary.last_snapshot = event.snapshot
                    summary.last_observed_at = event.observed_at
                    summary.last_observed_elapsed = event.elapsed
                    summary.last_state = event.state
                    summary.last_error = ""
                    stale_latched = False
                    if summary.sensor_keys is not None:
                        summary.sensor_keys.update(event.snapshot.readings)
                        if len(summary.sensor_keys) > MAX_READING_COUNT:
                            raise SessionError(f"summary analysis exceeds its budget of {MAX_READING_COUNT} distinct readings")
                else:
                    if event.state == "stale":
                        stale_latched = True
                    summary.last_state = ("stale" if stale_latched else event.state
                                          if summary.last_snapshot is not None else "empty")
                    summary.last_error = ""
            elif event.kind == "error":
                summary.errors += 1
                summary.last_state = "unavailable"
                summary.last_error = event.message
            elif event.kind == "end":
                summary.reason = event.limit or event.reason
            if stale_latched and summary.last_state != "unavailable":
                summary.last_state = "stale"
        summary.complete = reader.complete
        if analysis is not None:
            summary.statistics = analysis.documents()
        return summary


def _csv_text(value: str) -> str:
    """Spreadsheet-safe text without interpreting provider-supplied formulas."""
    text = _safe_text(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        text = "'" + text
    return text


def _iso_timestamp(timestamp: float) -> str:
    try:
        return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat(timespec="milliseconds")
    except (ValueError, OverflowError, OSError) as exc:
        raise SessionError("observation timestamp cannot be represented as a UTC date") from exc


@contextmanager
def _new_csv_file(destination: Path) -> Iterator[TextIO]:
    """Publish a complete CSV without replacing any existing destination.

    A same-directory temporary file keeps failed reads, interrupted exports and
    full disks from leaving an apparently finished CSV. Publication uses the
    platform's exclusive operation, including when another process creates the
    requested destination while the export is being written.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"CSV destination already exists: {destination}")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", dir=destination.parent,
                                         prefix=".hwinfo-export-", suffix=".csv.tmp", delete=False) as output:
            temporary = Path(output.name)
            yield output
            output.flush()
            os.fsync(output.fileno())
        if os.name == "nt":
            # Windows rename always rejects an existing destination. POSIX
            # rename would replace it, so use an exclusive hard link there.
            # https://docs.python.org/3/library/os.html#os.rename
            os.rename(temporary, destination)
        else:
            os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _validate_session_stream(path: Path) -> None:
    """Check every record without accumulating a global catalogue inventory."""
    with SessionReader(path) as reader:
        for _ in reader:
            pass


def export_csv(source: Path, destination: Path, *, query: str = "", keys: tuple[str, ...] = ()) -> int:
    """Convert observations and explicit outage rows to long-form UTF-8 CSV.

    Validate before publication and never replace an existing file. Failed or
    interrupted conversions leave no partial CSV at the requested destination.
    Header and rows use stable columns across different sensor catalogs.
    """
    # Validation needs the bounded wire-format reader, not a cumulative summary
    # inventory: a valid long recording can contain many changing stable keys.
    _validate_session_stream(source)
    rows_written = 0
    terms, selected = compile_query(query), set(keys)
    with SessionReader(source) as reader, _new_csv_file(destination) as output:
        writer = csv.writer(output)
        writer.writerow(("elapsed_seconds", "observed_at_utc", "provider", "source_state", "fresh", "key", "sensor", "label", "unit", "kind", "value", "minimum", "maximum", "average", "error"))
        for event in reader:
            if event.snapshot is not None:
                snapshot = _select_snapshot(event.snapshot, terms, selected)
                for reading in sorted(snapshot.readings.values(), key=lambda row: row.key):
                    writer.writerow((
                        event.elapsed, _iso_timestamp(event.observed_at), reader.header.provider,
                        event.state, event.fresh, _csv_text(reading.key), _csv_text(reading.sensor),
                        _csv_text(reading.label), _csv_text(reading.unit), _csv_text(reading.kind),
                        reading.value, reading.minimum, reading.maximum, reading.average, "",
                    ))
                    rows_written += 1
            elif event.kind == "error":
                writer.writerow((event.elapsed, _iso_timestamp(event.observed_at), reader.header.provider,
                                 "unavailable", False, "", "", "", "", "", "", "", "", "", _csv_text(event.message)))
                rows_written += 1
    return rows_written


@dataclass(frozen=True, slots=True)
class ReplayInfo:
    """Immutable file provenance exposed by the worker without rereading it.

    Completion remains unknown until the entire stream has been validated.
    Merely encountering an end record cannot establish a complete file because
    unexpected trailing content must still be rejected.
    """

    header: SessionHeader | None = None
    complete: bool | None = None
    end_reason: str = ""


class ReplayThread:
    """Play recorded observations on a pausable historical timeline.

    Playback controls change the relationship between real and recorded time;
    they never rewrite sample timestamps. The timing lock is released before
    every store update or observer callback, because the store itself calls
    these clocks while holding its own lock.
    """

    def __init__(self, store: TelemetryStore, path: Path, speed: float = 1.0, on_update: Callable[[], None] | None = None):
        self._validate_speed(speed)
        self.store = store
        self.path = Path(path)
        self._timing_lock = threading.Lock()
        self._speed = float(speed)
        self._paused = False
        self._stopped = False
        self.on_update = on_update
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="hwinfo-replay")
        self.elapsed = 0.0
        self.finished = False
        self._started: float | None = None
        self._anchor_elapsed = 0.0
        self._anchor_monotonic = 0.0
        self._wall_origin = 0.0
        self._next_elapsed = 0.0
        self._info = ReplayInfo()

    @staticmethod
    def _validate_speed(speed: float) -> None:
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not 0.1 <= speed <= 100:
            raise SessionError("replay speed must be between 0.1 and 100")

    def _clock_locked(self, now: float) -> float:
        if self._started is None or self.finished:
            return self.elapsed
        # Never let parsing/scheduling delays advance the store past the next
        # observation before that observation can be ingested. The sample's
        # original elapsed time remains exact even at accelerated playback.
        position = self._anchor_elapsed
        if not self._paused and not self._stopped:
            position += max(0.0, now - self._anchor_monotonic) * self._speed
        return min(self._next_elapsed, max(self.elapsed, position))

    def _clock(self) -> float:
        with self._timing_lock:
            return self._clock_locked(time.monotonic())

    def _rebase_locked(self, now: float) -> None:
        self._anchor_elapsed = self._clock_locked(now)
        self._anchor_monotonic = now

    @property
    def position(self) -> float:
        """Current recorded seconds, including the gap before the next event."""
        return self._clock()

    @property
    def info(self) -> ReplayInfo:
        with self._timing_lock:
            return self._info

    @property
    def speed(self) -> float:
        with self._timing_lock:
            return self._speed

    @property
    def paused(self) -> bool:
        with self._timing_lock:
            return self._paused

    def set_speed(self, speed: float) -> None:
        """Change playback rate without jumping the recorded-time cursor."""
        self._validate_speed(speed)
        with self._timing_lock:
            if self._speed == speed:
                return
            self._rebase_locked(time.monotonic())
            self._speed = float(speed)
        self.store.notify_update(self.on_update)

    def _change_paused(self, paused: bool | None) -> bool:
        with self._timing_lock:
            if self.finished or self._stopped:
                return False
            value = not self._paused if paused is None else paused
            if self._paused == value:
                return value
            self._rebase_locked(time.monotonic())
            self._paused = value
        self.store.notify_update(self.on_update)
        return value

    def set_paused(self, paused: bool) -> bool:
        """Freeze or resume source age and history at the current cursor."""
        if not isinstance(paused, bool):
            raise ValueError("paused must be a boolean")
        return self._change_paused(paused)

    def toggle_pause(self) -> bool:
        """Return the new pause state; an ended replay cannot be resumed."""
        return self._change_paused(None)

    def _wall_clock(self) -> float:
        return self._wall_origin + self._clock()

    def start(self) -> None:
        self.store.set_source_mode("replay")
        self.store.set_replay_clock(self._clock, self._wall_clock)
        self.thread.start()

    def stop(self) -> None:
        with self._timing_lock:
            self._rebase_locked(time.monotonic())
            self._stopped = True
        self.stop_event.set()
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=2.0)

    def _stop_requested(self) -> bool:
        with self._timing_lock:
            return self._stopped

    def _run(self) -> None:
        if self._stop_requested():
            return
        try:
            with SessionReader(self.path) as reader:
                with self._timing_lock:
                    if self._stopped:
                        return
                    self._info = ReplayInfo(header=reader.header)
                    self._wall_origin = reader.header.created_at
                    self._started = self._anchor_monotonic = time.monotonic()
                # Preserve a concurrent display/retention edit while installing
                # authoritative timing from the recording's header.
                with self.store.lock:
                    if self._stop_requested():
                        return
                    self.store.set_limits(self.store.history_seconds, reader.header.stale_after)
                end_reason = "incomplete"
                for event in reader:
                    if self._stop_requested():
                        return
                    with self._timing_lock:
                        self._next_elapsed = event.elapsed
                    while True:
                        with self._timing_lock:
                            delay = 0.25 if self._paused else (event.elapsed - self._clock_locked(time.monotonic())) / self._speed
                        # Short, interruptible waits avoid platform timeout
                        # overflow for a file with a very long idle period.
                        if self.stop_event.wait(min(0.25, max(0.0, delay))):
                            return
                        with self._timing_lock:
                            if not self._paused and self._clock_locked(time.monotonic()) >= event.elapsed:
                                self.elapsed = event.elapsed
                                break
                    # Check after acquiring the store lock as well: another
                    # consumer may have held it longer than stop()'s bounded
                    # join, leaving this observation queued for application.
                    with self.store.lock:
                        if self._stop_requested():
                            return
                        if event.snapshot is not None:
                            self.store.ingest(event.snapshot, self._wall_origin + event.elapsed, monotonic_at=event.elapsed,
                                              recorded_fresh=event.fresh)
                            if event.state == "stale":
                                self.store.source_stale("REPLAY: recorded provider was stale")
                        elif event.kind == "error":
                            self.store.source_error(f"REPLAY: {event.message}")
                        elif event.kind == "end":
                            end_reason = event.limit or event.reason
                    if self._stop_requested():
                        return
                    self.store.notify_update(self.on_update)
                    # A reentrant observer may stop its own worker. Do not
                    # request the next record (or publish EOF) after it returns.
                    if self._stop_requested():
                        return
                with self.store.lock:
                    with self._timing_lock:
                        if self._stopped:
                            return
                        self.finished = True
                        self._paused = False
                        self._info = ReplayInfo(reader.header, reader.complete, end_reason)
                    suffix = "complete" if reader.complete else "incomplete recording"
                    self.store.complete_replay(f"REPLAY ENDED · historical data · {suffix}")
                if not self._stop_requested():
                    self.store.notify_update(self.on_update)
        except (OSError, SessionError) as exc:
            with self.store.lock:
                with self._timing_lock:
                    if self._stopped:
                        return
                    self.finished = True
                    self._paused = False
                    self._info = ReplayInfo(self._info.header, False, "invalid")
                self.store.source_error(f"Replay failed: {_safe_text(str(exc))}")
            if not self._stop_requested():
                self.store.notify_update(self.on_update)
