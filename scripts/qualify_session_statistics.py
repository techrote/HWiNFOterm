"""Reproducible differential qualification of recorded-session statistics.

The reference integrates individual one-second intervals and calculates means
from retained Python lists. The production implementation instead merges means
and held intervals incrementally. Randomized cases include outages, missing and
removed readings, unchanged polls, stale expiry and changing unit/kind pairs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import random
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hwinfo_term.hwinfo import Reading, Snapshot
from hwinfo_term.session_stats import SessionStatistics
from hwinfo_term.sessions import SessionEvent


def _git(*arguments: str) -> str | None:
    try:
        process = subprocess.run(["git", "-C", str(ROOT), *arguments], check=True,
                                 capture_output=True, text=True, timeout=10)
        return process.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def qualify(*, cases: int = 1000, ticks: int = 100, seed: int = 20261208) -> dict[str, object]:
    if cases < 1 or ticks < 1 or cases * ticks > 1_000_000:
        raise ValueError("Choose positive cases/ticks with at most 1,000,000 total intervals")
    rng = random.Random(seed)
    maximum_mean_error = 0.0
    series_tested = 0
    events_tested = 0
    started = time.perf_counter()

    def require(condition: bool, case: int, identity: object, field: str, actual: object, expected: object) -> None:
        if not condition:
            raise AssertionError(f"case={case}, series={identity!r}, {field}: got {actual!r}, expected {expected!r}")

    for case in range(cases):
        analysis = SessionStatistics(stale_after=3.0)
        reference = {}
        held = {}
        previous = {}
        token = 0
        for tick in range(ticks):
            roll = rng.random()
            event = None
            if roll < 0.1:
                event = SessionEvent("error", tick, 1700000000 + tick, state="unavailable", message="synthetic outage")
                held = {}
            elif roll < 0.6:
                fresh = rng.random() < 0.8
                if fresh:
                    token += 1
                    rows = {}
                    for sensor in range(3):
                        if rng.random() < 0.15:
                            continue
                        unit = rng.choice(("A", "B"))
                        kind = rng.choice(("temperature", "usage"))
                        value = None if rng.random() < 0.15 else float(rng.randrange(-1000, 1001))
                        key = f"key{sensor}"
                        rows[key] = Reading(key, sensor, 0, 0, f"sensor{sensor}", "value", unit, kind, value, None, None, None)
                    previous = rows
                    held = {}
                    for key, reading in rows.items():
                        identity = (key, reading.unit, reading.kind)
                        item = reference.setdefault(identity, {"values": [], "missing": 0, "seconds": 0.0, "integral": 0.0})
                        if reading.value is None:
                            item["missing"] += 1
                        else:
                            item["values"].append(reading.value)
                            held[key] = (identity, reading.value, tick + 3)
                else:
                    rows = previous
                event = SessionEvent("snapshot", tick, 1700000000 + tick, Snapshot(token, rows), "connected", fresh)
            if event is not None:
                analysis.observe(event)
                events_tested += 1

            # Independent discrete-time oracle: account for [tick, tick + 1)
            # after applying the observation at tick, without merging means.
            for identity, value, expiry in held.values():
                if tick < expiry:
                    reference[identity]["seconds"] += 1
                    reference[identity]["integral"] += value

        analysis.observe(SessionEvent("end", ticks, 1700000000 + ticks, reason="complete"))
        actual = {(row["key"], row["unit"], row["kind"]): row for row in analysis.documents()}
        require(set(actual) == set(reference), case, None, "series identities", set(actual), set(reference))
        for identity, item in reference.items():
            row = actual[identity]
            values, seconds = item["values"], item["seconds"]
            exact = {
                "samples": len(values), "missing_samples": item["missing"], "covered_seconds": seconds,
                "observed_minimum": min(values) if values else None,
                "observed_maximum": max(values) if values else None,
                "coverage_fraction": seconds / ticks,
            }
            for name, expected in exact.items():
                require(row[name] == expected, case, identity, name, row[name], expected)
            means = {
                "sample_mean": sum(values) / len(values) if values else None,
                "time_weighted_mean": item["integral"] / seconds if seconds else None,
            }
            for name, expected in means.items():
                if expected is None:
                    require(row[name] is None, case, identity, name, row[name], expected)
                else:
                    error = abs(row[name] - expected)
                    maximum_mean_error = max(maximum_mean_error, error)
                    require(math.isclose(row[name], expected, abs_tol=1e-9, rel_tol=1e-12), case, identity, name, row[name], expected)
            series_tested += 1

    status = _git("status", "--porcelain", "--untracked-files=normal")
    return {
        "result": "pass", "seed": seed, "cases": cases, "intervals_per_case": ticks,
        "events": events_tested, "series_compared": series_tested,
        "reference": "Independent one-second interval integration and direct sample lists",
        "exact_checks": ["series identity", "sample count", "missing count", "observed minimum", "observed maximum", "covered seconds", "coverage fraction"],
        "mean_absolute_tolerance": 1e-9, "mean_relative_tolerance": 1e-12,
        "max_absolute_mean_error": maximum_mean_error, "elapsed_seconds": time.perf_counter() - started,
        "python": platform.python_version(), "platform": sys.platform,
        "source": {
            "commit": _git("rev-parse", "HEAD"), "tree": _git("rev-parse", "HEAD^{tree}"),
            "dirty": bool(status) if status is not None else None,
            "statistics_sha256": hashlib.sha256((ROOT / "src/hwinfo_term/session_stats.py").read_bytes()).hexdigest(),
            "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
        "scope": "Synthetic numerical qualification; no live HWiNFO or Windows Terminal acceptance is claimed",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=1000)
    parser.add_argument("--ticks", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261208)
    parser.add_argument("--output", type=Path, help="write the complete result and source hashes as JSON")
    args = parser.parse_args(argv)
    try:
        report = qualify(cases=args.cases, ticks=args.ticks, seed=args.seed)
    except (ValueError, AssertionError) as exc:
        parser.exit(1, f"Session statistics qualification failed: {exc}\n")
    encoded = json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
