"""Finite telemetry math without overflowing intermediate sums or ranges."""

from __future__ import annotations

import math
from collections.abc import Sequence


def chart_fraction(value: float, low: float, high: float) -> float:
    """Normalize a finite value even when ``high - low`` would overflow."""
    if not all(math.isfinite(number) for number in (value, low, high)) or high <= low:
        return 0.5
    if value <= low:
        return 0.0
    if value >= high:
        return 1.0
    scale = max(abs(low), abs(high))
    scaled_low, scaled_high = low / scale, high / scale
    span = scaled_high - scaled_low
    return min(1.0, max(0.0, (value / scale - scaled_low) / span)) if span > 0.0 else 0.5


def finite_mean(values: Sequence[float]) -> float | None:
    """A sample mean whose sum cannot overflow for valid finite inputs."""
    if not values or any(not math.isfinite(value) for value in values):
        return None
    scale = max(abs(value) for value in values)
    if scale == 0.0:
        return 0.0
    normalized = math.fsum(value / scale for value in values) / len(values)
    return min(1.0, max(-1.0, normalized)) * scale


def time_weighted_average(
    samples: Sequence[tuple[float, float]], start: float, end: float, max_gap: float,
) -> float | None:
    """Average the last observed value over a fully covered time window.

    Each observation is held until the next observation. The caller supplies
    only one uninterrupted source segment; this function additionally rejects
    timestamp gaps reaching the stale timeout and incomplete window coverage.
    It never fills a missing prefix with the first measurement or carries a
    stale final reading forward indefinitely.
    """
    if (not samples or not all(math.isfinite(value) for value in (start, end, max_gap))
            or end <= start or max_gap <= 0.0):
        return None
    if samples[0][0] > start or samples[-1][0] > end or end - samples[-1][0] >= max_gap:
        return None
    contributions: list[tuple[float, float]] = []
    previous_time, previous_value = samples[0]
    if not math.isfinite(previous_time) or not math.isfinite(previous_value):
        return None
    for timestamp, value in samples[1:]:
        if not math.isfinite(timestamp) or not math.isfinite(value) or timestamp < previous_time:
            return None
        if timestamp > start and timestamp - previous_time >= max_gap:
            return None
        left = max(start, previous_time)
        right = min(end, timestamp)
        if right > left:
            contributions.append((previous_value, right - left))
        previous_time, previous_value = timestamp, value
    if end > max(start, previous_time):
        contributions.append((previous_value, end - max(start, previous_time)))
    if not contributions:
        return None
    scale = max(abs(value) for value, _ in contributions)
    if scale == 0.0:
        return 0.0
    duration = end - start
    normalized = math.fsum((value / scale) * (span / duration) for value, span in contributions)
    return min(1.0, max(-1.0, normalized)) * scale
