"""Chart columns that retain observation timing and explicit source gaps."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence


Sample = tuple[float, float]
Column = tuple[int, float, float, float]


class HistorySamples(list[Sample]):
    """Ordinary sample tuples with the starts of uninterrupted source runs."""

    def __init__(self, segments: Iterable[Sequence[Sample]]):
        super().__init__()
        self.breaks: set[int] = set()
        for segment in segments:
            if not segment:
                continue
            if self:
                self.breaks.add(len(self))
            self.extend(segment)


class HistoryColumns(list[Column]):
    """Visible columns and separate gap markers; no fabricated numeric value."""

    def __init__(self, columns: Iterable[Column] = (), gaps: Iterable[int] = ()):
        super().__init__(columns)
        self.gaps = frozenset(gaps)


def _breaks(samples: Sequence[Sample], max_gap: float) -> set[int]:
    result = set(getattr(samples, "breaks", ()))
    result.update(index for index in range(1, len(samples)) if samples[index][0] - samples[index - 1][0] >= max_gap)
    return result


def sample_columns(samples: Sequence[Sample], width: int, max_gap: float) -> HistoryColumns:
    """One observation per column with an empty marked column at each gap."""
    if width < 1 or not samples:
        return HistoryColumns()
    breaks = _breaks(samples, max_gap)
    timeline: list[float | None] = []
    for index, (_, value) in enumerate(samples):
        if index in breaks:
            timeline.append(None)
        timeline.append(value)
    visible = timeline[-width:]
    return HistoryColumns(
        ((index, value, value, value) for index, value in enumerate(visible) if value is not None),
        (index for index, value in enumerate(visible) if value is None),
    )


def time_columns(samples: Sequence[Sample], width: int, seconds: float, now: float, max_gap: float) -> HistoryColumns:
    """Bin actual observations by elapsed time and preserve each bin's extrema.

    The representative value is the last observation in the bin. No samples
    are interpolated into empty bins, and outage markers remain explicit even
    when a short outage and its recovery occupy the same terminal column.
    """
    if width < 1 or not samples or not math.isfinite(seconds) or seconds <= 0 or not math.isfinite(now):
        return HistoryColumns()
    start = now - seconds
    breaks = _breaks(samples, max_gap)
    buckets: dict[int, list[float]] = {}
    gaps: set[int] = set()
    for index, (timestamp, value) in enumerate(samples):
        if not start <= timestamp <= now:
            continue
        column = min(width - 1, max(0, int((timestamp - start) / seconds * width)))
        if index in breaks:
            gaps.add(column)
        if column in buckets:
            bucket = buckets[column]
            bucket[0] = min(bucket[0], value)
            bucket[1] = max(bucket[1], value)
            bucket[2] = value
        else:
            buckets[column] = [value, value, value]
    return HistoryColumns(((index, *buckets[index]) for index in sorted(buckets)), gaps)
