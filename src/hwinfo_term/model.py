"""Telemetry cache, bounded history, and resilient source pollers.

Wall-clock timestamps are retained for display/export. Durations also use a
monotonic clock so adjusting the system clock cannot revive an old reading.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Callable

from .hwinfo import ReadRecoveryGuard, Reading, SharedMemoryError, Snapshot, read_snapshot


MAX_HISTORY_PER_SENSOR = 1_800
DEFAULT_MAX_HISTORY_SAMPLES = 250_000
DEFAULT_MAX_RETIRED_RECORDS = 1_024
SOURCE_MODES = frozenset({"live", "demo", "replay"})


def _finite_number(value: float, name: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _interval(value: float) -> float:
    return min(5.0, max(0.25, _finite_number(value, "poll interval")))


def _elapsed(now: float, then: float, clock: float, then_clock: float | None) -> float:
    """Conservative age: neither a wall-clock rollback nor a jump grants life."""
    return max(0.0, now - then, clock - then_clock if then_clock is not None else 0.0)


@dataclass(slots=True)
class SensorRecord:
    reading: Reading
    value: float | None
    observed_at: float
    history: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=MAX_HISTORY_PER_SENSOR))
    observed_monotonic: float | None = None


@dataclass(slots=True)
class SourceStatus:
    state: str = "connecting"
    message: str = "Waiting for HWiNFO Shared Memory Support"
    since: float | None = None
    last_read: float | None = None
    last_change: float | None = None
    poll_time: int | None = None
    sample_count: int = 0
    interruption_count: int = 0
    last_read_monotonic: float | None = None
    last_change_monotonic: float | None = None
    clock_reset_count: int = 0
    notification_error: str | None = None


class TelemetryStore:
    """Current source state with optional bounded numeric history.

    ``max_history_samples=0`` disables chart buffering for headless consumers.
    Freshness, current metadata, observation clocks and interruption accounting
    still behave identically. ``max_retired_records=0`` can also discard removed
    metadata immediately when there are no pinned charts to preserve.
    """

    def __init__(
        self,
        history_seconds: int = 900,
        stale_after: float = 5.0,
        *,
        source_mode: str = "live",
        max_history_samples: int = DEFAULT_MAX_HISTORY_SAMPLES,
        max_retired_records: int = DEFAULT_MAX_RETIRED_RECORDS,
        monotonic_clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], float] | None = None,
    ):
        if (monotonic_clock is not None and not callable(monotonic_clock)) or (
            wall_clock is not None and not callable(wall_clock)
        ):
            raise ValueError("telemetry clocks must be callable")
        self.lock = threading.RLock()
        self._clock = monotonic_clock or (lambda: time.monotonic())
        self._wall_clock = wall_clock or (lambda: time.time())
        self.records: dict[str, SensorRecord] = {}
        self.history_seconds = min(86_400, max(30, int(history_seconds)))
        self.stale_after = min(120.0, max(1.0, _finite_number(stale_after, "stale interval")))
        self.max_history_samples = max(0, int(max_history_samples))
        self.max_retired_records = max(0, int(max_retired_records))
        self.status = SourceStatus()
        self._last_readings: dict[str, Reading] | None = None
        self._source_error: str | None = None
        self._source_stale_message: str | None = None
        self._history_clocks: dict[str, deque[float]] = {}
        self._history_runs: dict[str, deque[int]] = {}
        self._continuous_samples: dict[str, int] = {}
        self._history_limit = min(MAX_HISTORY_PER_SENSOR, self.max_history_samples)
        self._next_expiry_clock = math.inf
        self._next_expiry_wall = math.inf
        self._active_keys: set[str] = set()
        self._retired_at: dict[str, tuple[float, float]] = {}
        self._stale_interruption = False
        self._last_ingest_wall: float | None = None
        self._source_mode = "live"
        self._replay_clock_attached = False
        self._replay_completed_clock: float | None = None
        self._replay_completed_wall: float | None = None
        self.set_source_mode(source_mode)
        self._replay_clock_attached = source_mode == "replay" and (monotonic_clock is not None or wall_clock is not None)

    @property
    def source_mode(self) -> str:
        return self._source_mode

    @property
    def history_sample_limit(self) -> int:
        """Current fair per-record limit, within the global sample budget."""
        with self.lock:
            return self._history_limit

    @property
    def history_sample_count(self) -> int:
        with self.lock:
            return sum(len(record.history) for record in self.records.values())

    @property
    def retired_record_count(self) -> int:
        with self.lock:
            return len(self._retired_at)

    def set_source_mode(self, mode: str) -> None:
        """Select the explicitly identified provider before accepting samples.

        A populated store cannot silently change provenance. Construct a new
        store when switching live, synthetic, or recorded data sources.
        """
        if mode not in SOURCE_MODES:
            raise ValueError("source mode must be live, demo, or replay")
        with self.lock:
            if mode == self._source_mode:
                return
            if self._replay_clock_attached or self._replay_completed_clock is not None:
                raise ValueError("a replay timeline cannot change source mode; construct a new telemetry store")
            if self.status.sample_count or self._source_error is not None or self._source_stale_message is not None:
                raise ValueError("source mode must be selected before reading samples")
            self._source_mode = mode
            self._waiting_status_locked()

    def _waiting_status_locked(self) -> None:
        self.status.state = {"live": "connecting", "demo": "demo", "replay": "replay"}[self.source_mode]
        self.status.message = {
            "live": "Waiting for HWiNFO Shared Memory Support",
            "demo": "SIMULATED DATA · explicit demo mode",
            "replay": "RECORDED DATA · waiting for replay samples",
        }[self.source_mode]

    def _connected_status_locked(self) -> None:
        self.status.state = {"live": "connected", "demo": "demo", "replay": "replay"}[self.source_mode]
        self.status.message = {
            "live": "HWiNFO shared memory is updating",
            "demo": "SIMULATED DATA · explicit demo mode",
            "replay": "RECORDED DATA · historical session playback",
        }[self.source_mode]

    def set_replay_clock(self, clock: Callable[[], float], wall_clock: Callable[[], float]) -> None:
        """Select the recording's virtual timeline before playing any events.

        Both callables must be safe to read from the UI and playback threads.
        Playback speed affects scheduling, while these clocks preserve recorded
        sample spacing, age limits, and rolling-average window durations.
        """
        if not callable(clock) or not callable(wall_clock):
            raise ValueError("replay clocks must be callable")
        with self.lock:
            if self.source_mode != "replay":
                raise ValueError("a replay clock requires replay source mode")
            if self.status.sample_count or self._source_error is not None or self._source_stale_message is not None or self._replay_completed_clock is not None:
                raise ValueError("replay clocks must be selected before reading samples")
            self._clock = clock
            self._wall_clock = wall_clock
            self._replay_clock_attached = True

    def source_age(self) -> float | None:
        """Elapsed source age in the selected provider's time domain."""
        with self.lock:
            if self.status.last_change is None:
                return None
            clock = self._replay_completed_clock if self._replay_completed_clock is not None else self._clock()
            now = self._replay_completed_wall if self._replay_completed_wall is not None else self._wall_clock()
            return _elapsed(now, self.status.last_change, clock, self.status.last_change_monotonic)

    def observation_time(self) -> float:
        """Current provider wall time, frozen at the end of a replay."""
        with self.lock:
            return self._replay_completed_wall if self._replay_completed_wall is not None else self._wall_clock()

    def observation_monotonic(self) -> float:
        """Current provider monotonic time in the accepted samples' domain."""
        with self.lock:
            return self._replay_completed_clock if self._replay_completed_clock is not None else self._clock()

    def complete_replay(self, message: str | None = None) -> None:
        """Finish playback without presenting historical values as live data.

        An ending source failure stays attached to cached readings. The final
        retained chart window is frozen at completion, so reviewing the file
        does not progressively erase it while the user inspects the screen.
        """
        with self.lock:
            if self.source_mode != "replay":
                raise ValueError("only a replay store can complete replay")
            if self._replay_completed_clock is None:
                clock, now = self._clock(), self._wall_clock()
                # EOF is itself a time advance. Even if the UI did not draw
                # during a long final idle interval, old samples remain stale.
                self._refresh_stale_locked(now, clock)
                self._replay_completed_clock = clock
                self._replay_completed_wall = now
            self.status.state = "replay_complete"
            self.status.message = message or (
                f"RECORDED DATA · replay ended unavailable: {self._source_error}"
                if self._source_error is not None
                else "RECORDED DATA · replay ended with stale readings"
                if self._stale_interruption
                else "RECORDED DATA · replay complete; values are historical"
            )

    @staticmethod
    def _safe_reading(reading: Reading) -> Reading:
        if (
            (reading.value is None or math.isfinite(reading.value))
            and (reading.minimum is None or math.isfinite(reading.minimum))
            and (reading.maximum is None or math.isfinite(reading.maximum))
            and (reading.average is None or math.isfinite(reading.average))
        ):
            return reading
        values = (reading.value, reading.minimum, reading.maximum, reading.average)
        return replace(reading, **{
            name: value if value is None or math.isfinite(value) else None
            for name, value in zip(("value", "minimum", "maximum", "average"), values)
        })

    def ingest(
        self,
        snapshot: Snapshot,
        observed_at: float | None = None,
        *,
        monotonic_at: float | None = None,
        recorded_fresh: bool | None = None,
    ) -> bool:
        if recorded_fresh is not None and (self.source_mode != "replay" or not isinstance(recorded_fresh, bool)):
            raise ValueError("recorded_fresh must be a boolean on a replay source")
        now = _finite_number(observed_at if observed_at is not None else self._wall_clock(), "observation time")
        clock = _finite_number(monotonic_at if monotonic_at is not None else self._clock(), "monotonic time")
        with self.lock:
            if self._replay_completed_clock is not None:
                raise ValueError("cannot append to a completed replay")
            # Register a missed stale interval before a new sample erases it.
            self._refresh_stale_locked(now, clock)
            if self._last_ingest_wall is not None and now < self._last_ingest_wall:
                # Tuple histories are ordered by wall timestamp. Start a fresh
                # segment after a clock correction rather than graphing time
                # backwards or deriving averages across an unknowable gap.
                self.status.clock_reset_count += 1
                self.status.interruption_count += 1
                for key, record in self.records.items():
                    record.history.clear()
                    self._history_clocks[key].clear()
                    self._history_runs[key].clear()
                    self._continuous_samples[key] = 0
                self._next_expiry_clock = -math.inf
                self._next_expiry_wall = -math.inf
            self._last_ingest_wall = now
            changed = (
                self.status.poll_time != snapshot.poll_time or snapshot.readings != self._last_readings
            ) if recorded_fresh is None else recorded_fresh
            self.status.last_read = now
            self.status.last_read_monotonic = clock
            self._source_error = None
            if changed:
                self.status.last_change = now
                self.status.last_change_monotonic = clock
                self.status.poll_time = snapshot.poll_time
                self.status.sample_count += 1
                # Copy the mapping because Snapshot's frozen dataclass does not
                # make its dict immutable to the caller. Apply that same frame
                # so a producer reusing its map cannot make current records
                # disagree with the accepted freshness comparison.
                readings = dict(snapshot.readings)
                self._last_readings = readings
                self._stale_interruption = False
                self._source_stale_message = None
                self._maintain_locked(now, clock)
                self._prepare_catalogue_locked(readings, now, clock)
                for key, raw_reading in readings.items():
                    record = self.records[key]
                    reading = raw_reading if raw_reading is record.reading else self._safe_reading(raw_reading)
                    if record.reading.unit != reading.unit or record.reading.kind != reading.kind:
                        record.history.clear()
                        self._history_clocks[key].clear()
                        self._history_runs[key].clear()
                        self._continuous_samples[key] = 0
                    record.reading = reading
                    record.value = reading.value
                    record.observed_at = now
                    record.observed_monotonic = clock
                    if record.value is not None and self._history_limit:
                        if not record.history:
                            self._schedule_expiry_locked(now, clock)
                        count = self._continuous_samples[key]
                        runs = self._history_runs[key]
                        run = runs[-1] if count else self.status.sample_count
                        record.history.append((now, record.value))
                        self._history_clocks[key].append(clock)
                        runs.append(run)
                        self._continuous_samples[key] = min(len(record.history), count + 1)
                    else:
                        self._continuous_samples[key] = 0
                self._connected_status_locked()
                if self.status.since is None:
                    self.status.since = now
            else:
                self._maintain_locked(now, clock)
            self._refresh_stale_locked(now, clock)
        return changed

    def _prepare_catalogue_locked(self, readings: dict[str, Reading], now: float, clock: float) -> None:
        keys = readings.keys()
        if self._active_keys == keys:
            return
        for key in self._active_keys - keys:
            record = self.records[key]
            record.value = None
            record.reading = replace(record.reading, value=None, minimum=None, maximum=None, average=None)
            self._retired_at[key] = (now, clock)
            self._continuous_samples[key] = 0
            self._schedule_expiry_locked(now, clock)
        for key in keys - self._active_keys:
            self._retired_at.pop(key, None)
            if key in self.records:
                continue
            reading = self._safe_reading(readings[key])
            self.records[key] = SensorRecord(
                reading=reading, value=None, observed_at=now,
                observed_monotonic=clock, history=deque(maxlen=self._history_limit),
            )
            self._history_clocks[key] = deque(maxlen=self._history_limit)
            self._history_runs[key] = deque(maxlen=self._history_limit)
            self._continuous_samples[key] = 0
        self._active_keys = set(keys)
        overflow = len(self._retired_at) - self.max_retired_records
        if overflow > 0:
            for key in list(self._retired_at)[:overflow]:
                self._drop_retired_locked(key)
        # Resize before adding values so a large arriving catalogue never
        # momentarily retains N × 1,800 samples.
        self._rebalance_history_locked()

    def _schedule_expiry_locked(self, now: float, clock: float) -> None:
        self._next_expiry_clock = min(self._next_expiry_clock, clock + self.history_seconds)
        self._next_expiry_wall = min(self._next_expiry_wall, now + self.history_seconds)

    def source_error(self, message: str, now: float | None = None) -> None:
        at = now if now is not None else self._wall_clock()
        clock = self._clock()
        with self.lock:
            self.status.interruption_count += 1
            self._source_error = message
            self.status.state = "unavailable"
            self.status.message = message
            for key in self._continuous_samples:
                self._continuous_samples[key] = 0
            self._maintain_locked(at, clock)

    def source_stale(self, message: str) -> None:
        """Record an available source whose values are explicitly stale.

        This is distinct from losing access to the provider. A later unchanged
        read, or replay completion, cannot silently make those values fresh.
        """
        with self.lock:
            self._source_error = None
            self._source_stale_message = message
            if not self._stale_interruption:
                self.status.interruption_count += 1
            self._stale_interruption = True
            self.status.state = "stale"
            self.status.message = message
            for key in self._continuous_samples:
                self._continuous_samples[key] = 0
            self._maintain_locked(None, self._clock())

    def notify_update(self, callback: Callable[[], None] | None) -> None:
        """Notify an observer without confusing its failure with source loss.

        Observers run outside the store lock, and a failed observer never kills
        polling. Its diagnostic remains visible until a later successful call.
        """
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            with self.lock:
                self.status.notification_error = f"Update callback failed: {type(exc).__name__}"
        else:
            with self.lock:
                self.status.notification_error = None

    def _refresh_stale_locked(self, now: float, clock: float) -> None:
        if self._replay_completed_clock is not None:
            return
        if self._source_error is not None:
            self.status.state = "unavailable"
            self.status.message = self._source_error
            return
        if self.status.last_change is None:
            # A replay can recover access before it contains any accepted
            # fresh observation. Do not retain an already-cleared error
            # banner, or silently discard a recorded stale-state latch.
            if self._source_stale_message is not None:
                self.status.state = "stale"
                self.status.message = self._source_stale_message
            elif self.status.state == "unavailable":
                self._waiting_status_locked()
            return
        age = _elapsed(now, self.status.last_change, clock, self.status.last_change_monotonic)
        if age >= self.stale_after or self._stale_interruption:
            if not self._stale_interruption:
                self.status.interruption_count += 1
                self._stale_interruption = True
                for key in self._continuous_samples:
                    self._continuous_samples[key] = 0
            self.status.state = "stale"
            self.status.message = self._source_stale_message or (
                "Recorded session has no fresh sample" if self.source_mode == "replay"
                else "Synthetic demo readings have stopped updating" if self.source_mode == "demo"
                else "HWiNFO readings have stopped updating"
            )
        elif self.status.state in {"stale", "unavailable"}:
            self._connected_status_locked()

    def sample_age(self, record: SensorRecord, now: float | None = None) -> float:
        # UI callers may pass their real wall clock. A replay must always use
        # its recorded time domain rather than a playback-speed-dependent age.
        if self.source_mode == "replay":
            current = self._replay_completed_wall if self._replay_completed_wall is not None else self._wall_clock()
            clock = self._replay_completed_clock if self._replay_completed_clock is not None else self._clock()
        else:
            current = now if now is not None else self._wall_clock()
            clock = self._clock()
        return _elapsed(current, record.observed_at, clock, record.observed_monotonic)

    def quality(self, record: SensorRecord, now: float | None = None) -> str:
        with self.lock:
            if record.value is None:
                return "missing"
            if self._source_error is not None:
                return "unavailable"
            if self._stale_interruption or (
                self._replay_completed_clock is None and self.sample_age(record, now) >= self.stale_after
            ):
                return "stale"
            return "historical" if self.source_mode == "replay" else "good"

    def snapshot(self) -> tuple[dict[str, SensorRecord], SourceStatus]:
        with self.lock:
            now, clock = self._wall_clock(), self._clock()
            self._refresh_for_read_locked(now, clock)
            rows = {
                key: SensorRecord(record.reading, record.value, record.observed_at, deque(), record.observed_monotonic)
                for key, record in self.records.items()
            }
            return rows, replace(self.status)

    def source_status(self) -> SourceStatus:
        """Copy current source status without materializing a reading catalogue.

        Freshness and retention maintenance are identical to ``snapshot()``.
        The returned mutable dataclass is independent of the store, so a
        headless consumer can inspect it without sharing internal state.
        """
        with self.lock:
            now, clock = self._wall_clock(), self._clock()
            self._refresh_for_read_locked(now, clock)
            return replace(self.status)

    def _refresh_for_read_locked(self, now: float, clock: float) -> None:
        self._refresh_stale_locked(now, clock)
        # Monotonic ages keep the age ceiling effective when no source
        # updates arrive, without interpreting injected historical epochs
        # as wall-clock time at the caller's current instant.
        self._maintain_locked(None, clock)

    def history_for(self, key: str) -> list[tuple[float, float]]:
        with self.lock:
            record = self.records.get(key)
            if record is None:
                return []
            self._prune_history_locked(key, record, None, self._clock())
            return list(record.history)

    def continuous_history_for(self, key: str) -> list[tuple[float, float]]:
        """Return the current uninterrupted run for rolling summaries.

        Ordinary chart history intentionally survives brief provider outages.
        A rolling average must not connect values across a failure, a missing
        observation, or a stale interval; its window must be collected anew.
        """
        with self.lock:
            self._refresh_stale_locked(self._wall_clock(), self._clock())
            samples = self.history_for(key)
            count = self._continuous_samples.get(key, 0)
            return samples[-count:] if count else []

    def history_segments_for(self, key: str) -> list[list[tuple[float, float]]]:
        """Return retained chart runs without stitching explicit outages."""
        with self.lock:
            samples = self.history_for(key)
            segments: list[list[tuple[float, float]]] = []
            previous_run = None
            for sample, run in zip(samples, self._history_runs.get(key, ())):
                if run != previous_run:
                    segments.append([])
                    previous_run = run
                segments[-1].append(sample)
            return segments

    def _prune_history_locked(self, key: str, record: SensorRecord, now: float | None, clock: float) -> None:
        if self._replay_completed_clock is not None:
            clock = min(clock, self._replay_completed_clock)
            now = None
        clocks = self._history_clocks[key]
        wall_cutoff = now - self.history_seconds if now is not None else None
        clock_cutoff = clock - self.history_seconds
        while record.history and clocks and (
            clocks[0] < clock_cutoff
            or (wall_cutoff is not None and record.history[0][0] < wall_cutoff)
        ):
            record.history.popleft()
            clocks.popleft()
            self._history_runs[key].popleft()
        self._continuous_samples[key] = min(self._continuous_samples.get(key, 0), len(record.history))

    def _maintain_locked(self, now: float | None, clock: float) -> None:
        effective_clock = min(clock, self._replay_completed_clock) if self._replay_completed_clock is not None else clock
        if (
            effective_clock < self._next_expiry_clock
            and (now is None or self._replay_completed_clock is not None or now < self._next_expiry_wall)
            and len(self._retired_at) <= self.max_retired_records
        ):
            return
        for key, record in self.records.items():
            self._prune_history_locked(key, record, now, clock)
        expired = [
            key for key, (at, retired_clock) in self._retired_at.items()
            if not self.records[key].history and (
                effective_clock - retired_clock >= self.history_seconds
                or (now is not None and self._replay_completed_clock is None and now - at >= self.history_seconds)
            )
        ]
        for key in expired:
            self._drop_retired_locked(key)
        overflow = len(self._retired_at) - self.max_retired_records
        if overflow > 0:
            # Dict insertion order is removal order, avoiding a sort on every
            # provider update and favouring recently disconnected readings.
            for key in list(self._retired_at)[:overflow]:
                self._drop_retired_locked(key)
        if expired or overflow > 0:
            self._rebalance_history_locked()
        self._next_expiry_clock = math.inf
        self._next_expiry_wall = math.inf
        for key, record in self.records.items():
            if record.history:
                self._schedule_expiry_locked(record.history[0][0], self._history_clocks[key][0])
        for at, retired_clock in self._retired_at.values():
            self._schedule_expiry_locked(at, retired_clock)

    def _drop_retired_locked(self, key: str) -> None:
        self._retired_at.pop(key, None)
        self.records.pop(key, None)
        self._history_clocks.pop(key, None)
        self._history_runs.pop(key, None)
        self._continuous_samples.pop(key, None)

    def _rebalance_history_locked(self) -> None:
        limit = min(MAX_HISTORY_PER_SENSOR, self.max_history_samples // max(1, len(self.records)))
        if limit == self._history_limit:
            return
        self._history_limit = limit
        for key, record in self.records.items():
            record.history = deque(record.history, maxlen=limit)
            self._history_clocks[key] = deque(self._history_clocks[key], maxlen=limit)
            self._history_runs[key] = deque(self._history_runs[key], maxlen=limit)
            self._continuous_samples[key] = min(self._continuous_samples.get(key, 0), len(record.history))

    def set_limits(self, history_seconds: int, stale_after: float) -> None:
        seconds = min(86_400, max(30, int(history_seconds)))
        stale = min(120.0, max(1.0, _finite_number(stale_after, "stale interval")))
        with self.lock:
            self.history_seconds = seconds
            self.stale_after = stale
            self._next_expiry_clock = -math.inf
            self._next_expiry_wall = -math.inf
            self._maintain_locked(None, self._clock())


class ReaderThread:
    def __init__(self, store: TelemetryStore, interval: float, on_update: Callable[[], None] | None = None):
        self.store = store
        self.interval = _interval(interval)
        self.store.set_source_mode("live")
        self.on_update = on_update
        self.stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._read_guard = ReadRecoveryGuard()
        self.thread = threading.Thread(target=self._run, daemon=True, name="hwinfo-reader")

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self._wake_event.set()
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=2.0)

    def set_interval(self, interval: float) -> None:
        self.interval = _interval(interval)
        self.retry_now()

    def retry_now(self) -> None:
        """Wake polling/backoff without clearing an existing source error."""
        self._wake_event.set()

    def _run(self) -> None:
        failures = 0
        while not self.stop_event.is_set():
            self._wake_event.clear()
            # stop() can run after the loop condition but before clear(). Its
            # wake must not be lost, followed by another read or backoff wait.
            if self.stop_event.is_set():
                return
            started = time.monotonic()
            error = None
            try:
                snapshot = self._read_guard.read(read_snapshot)
                # Receipt precedes any delay waiting for the publication lock.
                # Use the store's clocks so injected time domains stay coherent.
                observed_at, observed_clock = self.store._wall_clock(), self.store._clock()
                with self.store.lock:
                    # A native call or another store consumer may outlast the
                    # bounded stop join. Discard work still queued at shutdown.
                    if self.stop_event.is_set():
                        return
                    self.store.ingest(snapshot, observed_at=observed_at, monotonic_at=observed_clock)
                failures = 0
            except SharedMemoryError as exc:
                error_at = self.store._wall_clock()
                error = str(exc)
            except (OSError, ValueError, OverflowError) as exc:
                error_at = self.store._wall_clock()
                error = f"Shared-memory read failed: {type(exc).__name__}"
            if error is not None:
                with self.store.lock:
                    if self.stop_event.is_set():
                        return
                    self.store.source_error(error, now=error_at)
                failures += 1
            if self.stop_event.is_set():
                return
            self.store.notify_update(self.on_update)
            if self.stop_event.is_set():
                return
            delay = min(15.0, self.interval * (2 ** min(failures, 4)))
            self._wake_event.wait(max(0.05, delay - (time.monotonic() - started)))


def demo_snapshot(sequence: int, now: float | None = None) -> Snapshot:
    """Clearly labelled synthetic data, available only through --demo."""
    at = now if now is not None else time.time()
    cpu = 44 + 16 * math.sin(at / 5.3)
    gpu = 31 + 24 * math.sin(at / 7.1 + 1.2)
    values = [
        ("demo:cpu_load", "CPU", "Total CPU Utility", "%", "usage", cpu),
        ("demo:cpu_temp", "CPU", "CPU Package", "°C", "temperature", 54 + 7 * math.sin(at / 9)),
        ("demo:gpu_load", "GPU", "GPU Core Load", "%", "usage", gpu),
        ("demo:gpu_temp", "GPU", "GPU Temperature", "°C", "temperature", 48 + 8 * math.sin(at / 8)),
        ("demo:memory", "Memory", "Physical Memory Load", "%", "usage", 57 + 2 * math.sin(at / 13)),
        ("demo:fan", "Cooling", "CPU Fan", "RPM", "fan", 920 + 80 * math.sin(at / 4)),
    ]
    readings: dict[str, Reading] = {}
    for index, (key, sensor, label, unit, kind, value) in enumerate(values):
        readings[key] = Reading(
            key=key,
            sensor_id=0,
            sensor_instance=0,
            reading_id=index,
            sensor=sensor,
            label=label,
            unit=unit,
            kind=kind,
            value=round(value, 2),
            minimum=None,
            maximum=None,
            average=None,
        )
    return Snapshot(poll_time=sequence, readings=readings)


class DemoThread:
    def __init__(self, store: TelemetryStore, interval: float, on_update: Callable[[], None] | None = None):
        self.store = store
        self.interval = _interval(interval)
        self.store.set_source_mode("demo")
        self.on_update = on_update
        self.stop_event = threading.Event()
        self._wake_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="hwinfo-demo")

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self._wake_event.set()
        if self.thread.is_alive() and threading.current_thread() is not self.thread:
            self.thread.join(timeout=2.0)

    def set_interval(self, interval: float) -> None:
        self.interval = _interval(interval)
        self.retry_now()

    def retry_now(self) -> None:
        self._wake_event.set()

    def _run(self) -> None:
        sequence = 0
        while not self.stop_event.is_set():
            self._wake_event.clear()
            if self.stop_event.is_set():
                return
            sequence += 1
            snapshot = demo_snapshot(sequence)
            observed_at, observed_clock = self.store._wall_clock(), self.store._clock()
            with self.store.lock:
                if self.stop_event.is_set():
                    return
                self.store.ingest(snapshot, observed_at=observed_at, monotonic_at=observed_clock)
            if self.stop_event.is_set():
                return
            self.store.notify_update(self.on_update)
            if self.stop_event.is_set():
                return
            self._wake_event.wait(self.interval)
