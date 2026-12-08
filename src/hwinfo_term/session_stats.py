"""Bounded streaming summaries of recorded observations and valid coverage.

Provider minima/maxima and observed session extrema are deliberately separate.
Time means hold a fresh valid observation only while the recorded source stays
available and before its stale timeout. Outages and missing values are gaps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .hwinfo import MAX_READING_COUNT, Reading

if TYPE_CHECKING:
    from .sessions import SessionEvent


def _merge_mean(previous: float | None, weight: float, value: float, added: float) -> float:
    if previous is None or weight == 0:
        return value
    scale = max(abs(previous), abs(value))
    if scale == 0:
        return 0.0
    total = weight + added
    normalized = math.fsum(((previous / scale) * (weight / total), (value / scale) * (added / total)))
    return min(1.0, max(-1.0, normalized)) * scale


@dataclass(slots=True)
class ReadingStatistics:
    reading: Reading
    samples: int = 0
    missing_samples: int = 0
    observed_minimum: float | None = None
    observed_maximum: float | None = None
    sample_mean: float | None = None
    time_weighted_mean: float | None = None
    covered_seconds: float = 0.0
    first_observed_at: float | None = None
    last_observed_at: float | None = None
    last_observed_value: float | None = None

    def observe(self, reading: Reading, at: float) -> None:
        self.reading = reading
        self.last_observed_at = at
        self.last_observed_value = reading.value
        if self.first_observed_at is None:
            self.first_observed_at = at
        if reading.value is None:
            self.missing_samples += 1
            return
        self.sample_mean = _merge_mean(self.sample_mean, self.samples, reading.value, 1.0)
        self.samples += 1
        self.observed_minimum = reading.value if self.observed_minimum is None else min(self.observed_minimum, reading.value)
        self.observed_maximum = reading.value if self.observed_maximum is None else max(self.observed_maximum, reading.value)

    def cover(self, value: float, seconds: float) -> None:
        if seconds <= 0:
            return
        self.time_weighted_mean = _merge_mean(self.time_weighted_mean, self.covered_seconds, value, seconds)
        self.covered_seconds += seconds

    def document(self, duration: float) -> dict[str, Any]:
        return {
            "key": self.reading.key, "sensor": self.reading.sensor, "label": self.reading.label,
            "unit": self.reading.unit, "kind": self.reading.kind,
            "samples": self.samples, "missing_samples": self.missing_samples,
            "observed_minimum": self.observed_minimum, "observed_maximum": self.observed_maximum,
            "sample_mean": self.sample_mean, "time_weighted_mean": self.time_weighted_mean,
            "covered_seconds": self.covered_seconds,
            "coverage_fraction": min(1.0, self.covered_seconds / duration) if duration > 0 else None,
            "first_observed_at": self.first_observed_at, "last_observed_at": self.last_observed_at,
            "last_observed_value": self.last_observed_value,
        }


@dataclass(slots=True)
class _HeldValue:
    series: tuple[str, str, str]
    value: float
    since: float
    expires: float


class SessionStatistics:
    """One accumulator per key/unit/kind, never one object per observation."""

    def __init__(self, stale_after: float):
        self.stale_after = stale_after
        self.series: dict[tuple[str, str, str], ReadingStatistics] = {}
        self.held: dict[str, _HeldValue] = {}
        self.elapsed = 0.0

    def _advance(self, elapsed: float) -> None:
        for key, value in list(self.held.items()):
            until = min(elapsed, value.expires)
            self.series[value.series].cover(value.value, until - value.since)
            value.since = until
            if elapsed >= value.expires:
                self.held.pop(key, None)
        self.elapsed = elapsed

    def observe(self, event: "SessionEvent") -> None:
        self._advance(event.elapsed)
        if event.kind == "error":
            self.held.clear()
        elif event.snapshot is not None:
            if event.state == "stale":
                self.held.clear()
            if not event.fresh:
                return
            self.held.clear()
            for key, reading in event.snapshot.readings.items():
                identity = (key, reading.unit, reading.kind)
                if identity not in self.series:
                    if len(self.series) >= MAX_READING_COUNT:
                        raise ValueError(f"session contains more than {MAX_READING_COUNT} distinct key/unit/kind series")
                    self.series[identity] = ReadingStatistics(reading)
                self.series[identity].observe(reading, event.observed_at)
                if reading.value is not None and event.state != "stale":
                    self.held[key] = _HeldValue(identity, reading.value, event.elapsed, event.elapsed + self.stale_after)

    def documents(self) -> list[dict[str, Any]]:
        ordered = sorted(self.series.values(), key=lambda item: (item.reading.sensor.casefold(), item.reading.label.casefold(), item.reading.key, item.reading.unit, item.reading.kind))
        return [item.document(self.elapsed) for item in ordered]
