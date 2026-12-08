#!/usr/bin/env python3
"""Compare replay and inspection with an independent recorded-event oracle.

The oracle derives accepted values, final quality and chart segments from the
whole event prefix. It does not call TelemetryStore or SessionStatistics to
calculate expected results. Playback runs on a deterministic virtual scheduler,
so long gaps and different speeds need no real waits or native HWiNFO access.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 1_700_000_000.0
STALE_AFTER = 5.0
KEYS = tuple(f"00000001:0:{index:08x}" for index in range(4))


def expected(prefix: list[dict[str, Any]]) -> dict[str, Any]:
    """Recompute from event ordering, without an incremental cache algorithm."""
    elapsed = prefix[-1]["elapsed"] if prefix else 0.0
    fresh = [(index, event) for index, event in enumerate(prefix)
             if event["kind"] == "snapshot" and event["fresh"]]
    latest = fresh[-1][1] if fresh else None
    last_fresh_index = fresh[-1][0] if fresh else -1
    attempts = [event for event in prefix if event["kind"] != "end"]
    tail = prefix[last_fresh_index + 1:]
    age = elapsed - latest["elapsed"] if latest is not None else None
    explicitly_stale = any(event.get("state") == "stale" for event in tail)
    if attempts and attempts[-1]["kind"] == "error":
        state = "unavailable"
    elif explicitly_stale or (age is not None and age >= STALE_AFTER):
        state = "stale"
    else:
        state = "connected" if latest is not None else "empty"
    all_keys = {key for _, event in fresh for key in event["rows"]}
    values = {}
    segments = {}
    continuous = {}
    for key in sorted(all_keys):
        present = [(index, event) for index, event in fresh if key in event["rows"]]
        last_present = present[-1][1]
        values[key] = last_present["rows"][key][0] if key in latest["rows"] else None
        # A physical-unit or reading-kind change makes earlier numeric samples
        # incomparable. Select the suffix in the last consecutive domain.
        domain_start = 0
        for (_, previous), (index, event) in zip(present, present[1:]):
            if previous["rows"][key][1:] != event["rows"][key][1:]:
                domain_start = index
        points = [(index, event) for index, event in present
                  if index >= domain_start and event["rows"][key][0] is not None]
        runs = []
        previous_index = None
        previous_event = None
        for index, event in points:
            between = prefix[previous_index + 1:index] if previous_index is not None else []
            interrupted = previous_event is None or event["elapsed"] - previous_event["elapsed"] >= STALE_AFTER
            interrupted |= any(item["kind"] == "error" or item.get("state") == "stale" for item in between)
            interrupted |= any(item["kind"] == "snapshot" and item["fresh"] and
                               (key not in item["rows"] or item["rows"][key][0] is None) for item in between)
            if interrupted:
                runs.append([])
            runs[-1].append((ORIGIN + event["elapsed"], event["rows"][key][0]))
            previous_index, previous_event = index, event
        segments[key] = runs
        interrupted_tail = any(item["kind"] == "error" or item.get("state") == "stale" for item in tail)
        continuous[key] = runs[-1] if runs and values[key] is not None and state == "connected" and not interrupted_tail else []
    return {
        "elapsed": elapsed, "state": state, "age": age,
        "fresh_samples": len(fresh), "values": values,
        "segments": segments, "continuous": continuous,
        "last_rows": latest["rows"] if latest else None,
        "last_observed_at": latest["observed_at"] if latest else None,
        "last_error": attempts[-1]["message"] if state == "unavailable" else "",
        "snapshots": sum(event["kind"] == "snapshot" for event in prefix),
        "errors": sum(event["kind"] == "error" for event in prefix),
    }


def snapshot_event(elapsed: float, rows: dict[str, tuple[float | None, str, str]], *, fresh: bool = True,
                   state: str = "connected", token: int = 1, observed_at: float | None = None) -> dict[str, Any]:
    return {"kind": "snapshot", "elapsed": elapsed, "rows": rows, "fresh": fresh, "state": state,
            "token": token, "observed_at": ORIGIN + elapsed if observed_at is None else observed_at}


def error_event(elapsed: float, message: str = "Synthetic source interruption") -> dict[str, Any]:
    return {"kind": "error", "elapsed": elapsed, "message": message}


def end_event(elapsed: float) -> dict[str, Any]:
    return {"kind": "end", "elapsed": elapsed}


def directed_traces() -> list[list[dict[str, Any]]]:
    row = {KEYS[0]: (50.0, "C", "temperature")}
    changed = {KEYS[0]: (99.0, "C", "temperature")}
    return [
        [],
        [end_event(10)],
        [snapshot_event(0, row, fresh=False), end_event(10)],
        [error_event(0), snapshot_event(1, changed, fresh=False), end_event(2)],
        [snapshot_event(0, row, fresh=False, state="stale"), error_event(0),
         snapshot_event(0, changed, fresh=False), end_event(0)],
        [snapshot_event(0, row), end_event(10)],
        [snapshot_event(0, row), snapshot_event(1, changed, fresh=False), end_event(2)],
        [snapshot_event(0, row), error_event(0), snapshot_event(0, changed), end_event(0)],
        [snapshot_event(0, row), error_event(0), snapshot_event(0, changed, fresh=False), end_event(0)],
        [snapshot_event(0, row), snapshot_event(0, row, fresh=False, state="stale"),
         snapshot_event(0, row), end_event(0)],
        [snapshot_event(0, row), snapshot_event(1, {}), snapshot_event(2, row), end_event(3)],
        [snapshot_event(0, row), snapshot_event(1, {KEYS[0]: (None, "C", "temperature")}),
         snapshot_event(2, row), end_event(3)],
        [snapshot_event(0, row), snapshot_event(1, {KEYS[0]: (1.2, "V", "voltage")}),
         snapshot_event(2, row), end_event(3)],
        [snapshot_event(0, row), error_event(10, ""), end_event(20)],
    ]


def random_trace(rng: random.Random, ticks: int) -> list[dict[str, Any]]:
    events = []
    elapsed = 0.0
    token = 0
    for _ in range(ticks):
        elapsed += rng.choice((0.0, 0.0, 0.25, 1.0, 4.75, 5.0, 10.0))
        operation = rng.randrange(8)
        if operation == 0:
            events.append(error_event(elapsed, rng.choice(("", "Synthetic source interruption"))))
            continue
        fresh = operation >= 3
        state = "stale" if operation == 1 else "connected"
        # Payloads of nonfresh events intentionally disagree with prior data.
        # Their values must never substitute for accepted observations.
        rows = {}
        for key in KEYS:
            if rng.randrange(5) == 0:
                continue
            unit, kind = rng.choice((("C", "temperature"), ("C", "temperature"), ("V", "voltage")))
            rows[key] = (rng.choice((None, 0.0, -1.0, 1.2, 50.0, 99.0)), unit, kind)
        token += rng.randrange(2)
        events.append(snapshot_event(elapsed, rows, fresh=fresh, state=state, token=token,
                                     observed_at=ORIGIN + elapsed + rng.choice((-3600.0, 0.0, 3600.0))))
    if rng.randrange(5):
        events.append(end_event(elapsed + rng.choice((0.0, 0.25, 10.0))))
    return events


def qualify(cases: int = 100, ticks: int = 40, seed: int = 20261208) -> dict[str, Any]:
    from hwinfo_term.hwinfo import Reading, Snapshot
    from hwinfo_term.model import TelemetryStore
    from hwinfo_term.sessions import ReplayThread, SessionWriter, inspect_session

    rng = random.Random(seed)
    traces = directed_traces() + [random_trace(rng, ticks) for _ in range(cases)]
    started = time.perf_counter()
    failures = []
    updates = 0
    histories = 0
    source_seconds = 0.0
    completed_cases = 0
    with tempfile.TemporaryDirectory(prefix="hwinfo-semantics-") as directory:
        for case, events in enumerate(traces):
            path = Path(directory) / f"case-{case}.jsonl"
            with SessionWriter(path, "HWiNFO-SM2", 0.25, STALE_AFTER, created_at=ORIGIN) as writer:
                for event in events:
                    if event["kind"] == "snapshot":
                        readings = {key: Reading(key, 1, 0, int(key[-8:], 16), "CPU", key, unit, kind,
                                                value, None, None, None)
                                    for key, (value, unit, kind) in event["rows"].items()}
                        writer.snapshot(Snapshot(event["token"], readings), event["elapsed"], event["observed_at"], event["state"], event["fresh"])
                    elif event["kind"] == "error":
                        writer.error(event["message"], event["elapsed"], ORIGIN + event["elapsed"])
                    else:
                        writer.finish(event["elapsed"], "complete")
            current = [0.0]

            class ClockWait:
                def wait(self, delay):
                    if delay < 0 or not math.isfinite(delay):
                        raise AssertionError("invalid playback delay")
                    current[0] += delay
                    return False

            store = TelemetryStore(history_seconds=86_400)
            speed = (0.1, 1.0, 7.5, 100.0)[case % 4]
            runner = ReplayThread(store, path, speed)
            runner.stop_event = ClockWait()
            observed = []

            def compare_update():
                nonlocal updates, histories
                prefix = events[:min(len(observed) + 1, len(events))]
                reference = expected(prefix)
                rows, status = store.snapshot()
                try:
                    actual_values = {key: row.value for key, row in rows.items()}
                    assert actual_values == reference["values"], ("current values", actual_values, reference["values"])
                    assert status.sample_count == reference["fresh_samples"], "accepted sample count"
                    assert store.source_age() == reference["age"], ("source age", store.source_age(), reference["age"])
                    if status.state != "replay_complete":
                        source_state = "replay" if reference["state"] in {"connected", "empty"} else reference["state"]
                        assert status.state == source_state, ("source state", status.state, source_state)
                    for key, row in rows.items():
                        quality = "missing" if row.value is None else "historical" if reference["state"] == "connected" else reference["state"]
                        assert store.quality(row) == quality, ("quality", key, store.quality(row), quality)
                        assert store.history_segments_for(key) == reference["segments"][key], ("segments", key, store.history_segments_for(key), reference["segments"][key])
                        assert store.continuous_history_for(key) == reference["continuous"][key], ("continuous", key, store.continuous_history_for(key), reference["continuous"][key])
                        histories += 1
                except Exception as exc:
                    failures.append({"case": case, "update": len(observed), "check": repr(exc), "events": prefix})
                observed.append(reference["state"])
                updates += 1

            runner.on_update = compare_update
            with patch("hwinfo_term.sessions.time.monotonic", side_effect=lambda: current[0]), patch.object(runner.thread, "start", runner._run):
                runner.start()
            reference = expected(events)
            summary = inspect_session(path)
            try:
                assert runner.finished and not runner.thread.is_alive(), "playback did not complete"
                assert len(observed) == len(events) + 1, ("callback count", len(observed), len(events) + 1)
                assert store.status.notification_error is None, store.status.notification_error
                assert summary.last_state == reference["state"], ("summary state", summary.last_state, reference["state"])
                assert summary.source_age_seconds == reference["age"], "summary age"
                assert summary.last_observed_at == reference["last_observed_at"], "last accepted wall time"
                assert (summary.fresh_samples, summary.snapshots, summary.errors) == (reference["fresh_samples"], reference["snapshots"], reference["errors"]), "summary counts"
                actual_last = None if summary.last_snapshot is None else {key: (row.value, row.unit, row.kind) for key, row in summary.last_snapshot.readings.items()}
                assert actual_last == reference["last_rows"], ("last accepted snapshot", actual_last, reference["last_rows"])
                assert summary.last_error == reference["last_error"], "summary error"
                assert summary.complete == bool(events and events[-1]["kind"] == "end"), "recording completion"
                assert store.source_age() == reference["age"], "frozen source age"
            except Exception as exc:
                failures.append({"case": case, "check": repr(exc), "events": events})
            source_seconds += reference["elapsed"]
            completed_cases += 1
            if failures:
                break
    return {"result": "pass" if not failures else "fail", "seed": seed, "random_cases": cases,
            "directed_cases": len(directed_traces()), "completed_cases": completed_cases, "ticks_per_random_case": ticks,
            "updates_compared": updates, "histories_compared": histories,
            "recorded_seconds": source_seconds, "speeds": [0.1, 1.0, 7.5, 100.0],
            "failures": failures[:10], "elapsed_seconds": round(time.perf_counter() - started, 3)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=100)
    parser.add_argument("--ticks", type=int, default=40)
    parser.add_argument("--seed", type=int, default=20261208)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not 1 <= args.cases <= 2000 or not 1 <= args.ticks <= 250 or args.cases * args.ticks > 50_000:
        parser.error("use 1–2000 cases, 1–250 ticks and at most 50000 total random events")
    sys.path.insert(0, str(ROOT / "src"))
    report = {"schema_version": 1, "source_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip(),
              "worktree_dirty": bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()),
              "python": platform.python_version(), "platform": platform.platform(), **qualify(args.cases, args.ticks, args.seed)}
    document = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(document, encoding="utf-8")
    print(document, end="")
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
