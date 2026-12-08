#!/usr/bin/env python3
"""Bounded telemetry qualification using synthetic fixtures, never live HWiNFO.

Examples (run from the repository root):
  python scripts/qualify_telemetry.py --phase parser --mutations 20000
  python scripts/qualify_telemetry.py --phase concurrency --iterations 2000
  python scripts/qualify_telemetry.py --phase churn --churn-rounds 100
  python scripts/qualify_telemetry.py --phase benchmark --baseline-ref b6b4ffc
  python scripts/qualify_telemetry.py --phase memory --baseline-ref b6b4ffc

The script has no third-party dependencies. A baseline is loaded from local Git
objects and must name trusted source code. Benchmarks alternate implementations
against identical fresh readings; memory probes count Python allocations during
history filling, excluding the immutable shared fixture readings. This is a
repeatable regression witness, not a live-provider compatibility claim or a
cross-machine performance threshold.
"""

from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import math
import platform
import random
import statistics
import struct
import subprocess
import sys
import threading
import time
import traceback
import tracemalloc
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from hwinfo_term import hwinfo, model  # noqa: E402


def make_mapping(count: int = 32, *, aligned: bool = False, aligned_readings: bool = False, utf8: bool = True) -> bytes:
    header = hwinfo.HEADER_ALIGNED if aligned else hwinfo.HEADER_PACKED
    row = hwinfo.READING_ALIGNED if aligned_readings else hwinfo.READING_PACKED
    sensor_size = 392 if utf8 else 264
    stride = row.size + (144 if utf8 else 0)
    offset = header.size + sensor_size
    data = bytearray(offset + stride * count)
    header.pack_into(data, 0, int.from_bytes(b"HWiS", "little"), 2, 1, 123,
                     header.size, sensor_size, 1, offset, stride, count)
    struct.pack_into("<II", data, header.size, 0xF0000300, 0)
    data[header.size + 8:header.size + 11] = b"CPU"
    if utf8:
        label = "CPU 温度".encode("utf-8")
        data[header.size + 264:header.size + 264 + len(label)] = label
    for index in range(count):
        base = offset + index * stride
        row.pack_into(data, base, 1, 0, index, b"Original", f"Temperature {index}".encode(), b"C",
                      40.0 + index / max(1, count), 30.0, 90.0, 60.0)
        if utf8:
            label = f"温度 {index}".encode("utf-8")
            data[base + row.size:base + row.size + len(label)] = label
            data[base + row.size + 128:base + row.size + 131] = "°C".encode("utf-8")
    return bytes(data)


def validate_snapshot(snapshot: hwinfo.Snapshot) -> None:
    assert len(snapshot.readings) <= hwinfo.MAX_READING_COUNT
    for key, reading in snapshot.readings.items():
        assert key == reading.key == f"{reading.sensor_id:08x}:{reading.sensor_instance}:{reading.reading_id:08x}"
        assert all(value is None or math.isfinite(value) for value in (
            reading.value, reading.minimum, reading.maximum, reading.average
        ))
        assert all(isinstance(value, str) for value in (reading.sensor, reading.label, reading.unit, reading.kind))


def parser_campaign(seed: int, cases: int, baseline_ref: str | None = None) -> dict[str, Any]:
    rng = random.Random(seed)
    baseline = load_baseline(baseline_ref, "hwinfo") if baseline_ref else None
    fixtures = [make_mapping(aligned=header, aligned_readings=rows, utf8=utf8)
                for header in (False, True) for rows in (False, True) for utf8 in (False, True)]
    for fixture in fixtures:
        snapshot = hwinfo.parse_mapping(fixture)
        validate_snapshot(snapshot)
        assert len(snapshot.readings) == 32
    accepted = 0
    rejected: Counter[str] = Counter()
    failures = []
    equivalent = 0
    started = time.perf_counter()
    for case in range(cases):
        original = fixtures[rng.randrange(len(fixtures))]
        data = bytearray(original)
        layout = hwinfo._layout(original)
        _, sensor_offset, _, _, reading_offset, stride, count, _ = layout
        header_aligned = sensor_offset == hwinfo.HEADER_ALIGNED.size
        operation = case % 7
        if operation == 0:
            del data[rng.randrange(len(data) + 1):]
        elif operation == 1:
            for _ in range(rng.randrange(1, 5)):
                index = rng.randrange(len(data))
                data[index] ^= 1 << rng.randrange(8)
        elif operation == 2:
            positions = (4, 8, 24, 28, 32, 36, 40, 44) if header_aligned else (4, 8, 20, 24, 28, 32, 36, 40)
            struct.pack_into("<I", data, rng.choice(positions), rng.choice((0, 1, 2, 44, 48, 264, 316, 320, 392, 460, 464, 100_001, 0xFFFFFFFF)))
        elif operation == 3:
            position = reading_offset + rng.randrange(count) * stride + 4
            struct.pack_into("<I", data, position, rng.choice((0, 1, 0xFFFFFFFF)))
        elif operation == 4:
            row_format = hwinfo._reading_format(stride)
            position = reading_offset + rng.randrange(count) * stride + row_format.size - 32 + 8 * rng.randrange(4)
            struct.pack_into("<d", data, position, rng.choice((0., -0., float("nan"), float("inf"), -float("inf"), 5e-324, 1.7976931348623157e308)))
        elif operation == 5:
            position = reading_offset + rng.randrange(count) * stride + 140
            data[position:position + 32] = rng.randbytes(32)
        else:
            first = reading_offset + rng.randrange(count) * stride
            second = reading_offset + rng.randrange(count) * stride
            data[first + 8:first + 12] = data[second + 8:second + 12]
        payload = bytes(data)
        candidate_snapshot = None
        try:
            candidate_snapshot = snapshot = hwinfo.parse_mapping(payload)
            validate_snapshot(snapshot)
            accepted += 1
        except hwinfo.SharedMemoryError as exc:
            rejected[exc.reason] += 1
        except Exception as exc:
            failures.append({"case": case, "operation": operation, "exception": type(exc).__name__, "message": str(exc)})
            if len(failures) >= 10:
                break
        if baseline is not None:
            try:
                previous = baseline.parse_mapping(payload)
            except baseline.SharedMemoryError:
                previous = None
            names = tuple(hwinfo.Reading.__dataclass_fields__)
            def canonical(snap):
                if snap is None:
                    return None
                return snap.poll_time, {key: tuple(getattr(row, name) for name in names) for key, row in snap.readings.items()}
            if canonical(previous) != canonical(candidate_snapshot):
                failures.append({"case": case, "operation": operation, "exception": "DifferentialMismatch", "message": "baseline and candidate acceptance or decoded readings differ"})
                if len(failures) >= 10:
                    break
            else:
                equivalent += 1
    return {"result": "pass" if not failures else "fail", "seed": seed, "requested_cases": cases,
            "valid_layouts": len(fixtures), "accepted_mutations": accepted, "rejected_mutations": sum(rejected.values()),
            "rejection_reasons": dict(rejected), "baseline_ref": baseline_ref, "differential_cases_equal": equivalent,
            "failures": failures, "elapsed_seconds": round(time.perf_counter() - started, 3)}


def sample_readings(count: int) -> dict[str, hwinfo.Reading]:
    return {f"{i:08x}:0:00000001": hwinfo.Reading(f"{i:08x}:0:00000001", i, 0, 1, "CPU", f"Reading {i}", "C", "temperature", 50., 30., 90., 60.) for i in range(count)}


def check_store_invariants(store: model.TelemetryStore) -> None:
    with store.lock:
        assert store.history_sample_count <= store.max_history_samples
        assert store.retired_record_count <= store.max_retired_records
        for key in list(store.records)[::max(1, len(store.records) // 16)]:
            history = store.history_for(key)
            segments = store.history_segments_for(key)
            assert [sample for segment in segments for sample in segment] == history
            assert len(history) <= store.history_sample_limit
            assert all(math.isfinite(at) and math.isfinite(value) for at, value in history)
            assert all(history[index][0] <= history[index + 1][0] for index in range(len(history) - 1))
            continuous = store.continuous_history_for(key)
            assert not continuous or history[-len(continuous):] == continuous


def concurrent_campaign(seed: int, iterations: int) -> dict[str, Any]:
    store = model.TelemetryStore(max_history_samples=512, max_retired_records=24)
    catalogue = sample_readings(192)
    keys = list(catalogue)
    barrier = threading.Barrier(4)
    failures = []
    operations: Counter[str] = Counter()
    started = time.perf_counter()

    def worker(name, action):
        try:
            barrier.wait(timeout=10)
            action()
        except Exception:
            failures.append({"thread": name, "traceback": traceback.format_exc()})

    def ingest():
        rng = random.Random(seed)
        for sequence in range(iterations):
            selected = rng.sample(keys, 64)
            readings = {key: replace(catalogue[key], value=None if sequence % 17 == 0 else float(sequence % 100)) for key in selected}
            store.ingest(hwinfo.Snapshot(sequence, readings))
            if sequence % 20 == 0:
                check_store_invariants(store)
            operations["ingest"] += 1

    def display():
        rng = random.Random(seed + 1)
        for _ in range(iterations * 2):
            rows, status = store.snapshot()
            for key in rng.sample(list(rows), min(len(rows), 8)):
                store.quality(rows[key])
                store.history_for(key)
                store.history_segments_for(key)
            assert status.state in {"connecting", "connected", "stale", "unavailable"}
            operations["display"] += 1

    def configure():
        for sequence in range(iterations):
            store.set_limits(30 + sequence % 100, 1 + sequence % 10)
            operations["limits"] += 1

    def interrupt():
        for sequence in range(iterations // 4):
            store.source_error(f"Synthetic disconnect {sequence}")
            check_store_invariants(store)
            operations["interrupt"] += 1

    threads = [threading.Thread(target=worker, args=(name, action), daemon=True, name=f"qualify-{name}")
               for name, action in (("ingest", ingest), ("display", display), ("configure", configure), ("interrupt", interrupt))]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 60
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    alive = [thread.name for thread in threads if thread.is_alive()]
    if not alive:
        check_store_invariants(store)
    return {"result": "pass" if not failures and not alive else "fail", "seed": seed,
            "operations": dict(operations), "failures": failures, "threads_still_alive": alive,
            "retained_samples": store.history_sample_count if not alive else None,
            "retired_records": store.retired_record_count if not alive else None,
            "elapsed_seconds": round(time.perf_counter() - started, 3)}


def churn_campaign(counts: list[int], rounds: int, history_budget: int = model.DEFAULT_MAX_HISTORY_SAMPLES,
                   retired_limit: int = model.DEFAULT_MAX_RETIRED_RECORDS) -> dict[str, Any]:
    """Fill bounded history, churn full catalogues, expire them, then recover."""
    results = []
    started = time.perf_counter()
    for count in counts:
        fixture = sample_readings(count * 3)
        keys = list(fixture)
        clock = [0.0]
        wall = [1_700_000_000.0]
        gc.collect()
        tracemalloc.start()
        store = model.TelemetryStore(history_seconds=900, max_history_samples=history_budget,
                                     max_retired_records=retired_limit,
                                     monotonic_clock=lambda: clock[0], wall_clock=lambda: wall[0])
        sequence = 0
        max_records = max_retired = max_samples = 0

        def ingest(readings, elapsed=0.25):
            nonlocal sequence, max_records, max_retired, max_samples
            sequence += 1
            clock[0] += elapsed
            wall[0] += elapsed
            assert store.ingest(hwinfo.Snapshot(sequence, readings))
            assert store.status.sample_count == sequence
            assert store.status.state == "connected"
            assert len(store.records) <= len(readings) + retired_limit
            assert store.retired_record_count <= retired_limit
            assert store.history_sample_count <= history_budget
            assert all(store.records[key].reading == reading and store.records[key].value == reading.value
                       for key, reading in readings.items())
            assert all(record.value is None for key, record in store.records.items() if key not in readings)
            assert all(len(record.history) <= store.history_sample_limit for record in store.records.values())
            max_records = max(max_records, len(store.records))
            max_retired = max(max_retired, store.retired_record_count)
            max_samples = max(max_samples, store.history_sample_count)

        current = {key: fixture[key] for key in keys[:count]}
        fill = max(1, min(model.MAX_HISTORY_PER_SENSOR, history_budget // count))
        for _ in range(fill):
            ingest(current)
        filled_samples = store.history_sample_count
        assert filled_samples == count * min(model.MAX_HISTORY_PER_SENSOR, history_budget // count)
        filled_current, filled_peak = tracemalloc.get_traced_memory()
        for step in range(rounds):
            # Move half a catalogue each round; old identities must retire and
            # eventually be evicted even when finite numeric history remains.
            offset = (step * max(1, count // 2)) % len(keys)
            selected = [keys[(offset + index) % len(keys)] for index in range(count)]
            current = {key: replace(fixture[key], value=None if (index + step) % 17 == 0 else float(step % 100))
                       for index, key in enumerate(selected)}
            if step % 13 == 0:
                store.source_error("Synthetic catalogue replacement")
                assert store.source_status().state == "unavailable"
            if step == rounds // 2:
                wall[0] -= 3600
            if step % 11 == 0:
                store.set_limits(30 if step % 22 == 0 else 900, 5)
            ingest(current, 6.0 if step % 19 == 0 else 0.25)
            if step % 10 == 0:
                check_store_invariants(store)
                rows, status = store.snapshot()
                assert status.sample_count == sequence
                assert all(rows[key].value == current[key].value for key in current)
                del rows
        # Stalling the last catalogue must expire chart data and old metadata
        # without replacing current values with invented observations.
        store.set_limits(30, 5)
        clock[0] += 31
        wall[0] += 31
        assert store.source_status().state == "stale"
        assert store.history_sample_count == 0
        assert store.retired_record_count == 0
        assert set(store.records) == set(current)
        ingest(current)
        check_store_invariants(store)
        assert store.status.clock_reset_count == 1
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        results.append({
            "readings": count, "identity_pool": len(fixture), "fill_observations": fill,
            "churn_observations": rounds, "accepted_observations": sequence,
            "filled_samples": filled_samples, "maximum_retained_samples": max_samples,
            "maximum_records": max_records, "maximum_retired_records": max_retired,
            "final_retained_samples": store.history_sample_count, "final_retired_records": store.retired_record_count,
            "filled_traced_bytes": filled_current, "filled_peak_traced_bytes": filled_peak,
            "final_traced_bytes": retained, "peak_traced_bytes": peak,
            "clock_resets": store.status.clock_reset_count, "interruptions": store.status.interruption_count,
        })
        del store, current, fixture
    return {"result": "pass", "history_budget": history_budget, "retired_limit": retired_limit, "rows": results,
            "measurement": "bounded synthetic catalogue replacement; tracemalloc includes store and generated update objects, but excludes prebuilt fixture readings; not RSS or an unbounded leak proof",
            "elapsed_seconds": round(time.perf_counter() - started, 3)}


def load_baseline(ref: str, module: str):
    source = subprocess.run(["git", "show", f"{ref}:src/hwinfo_term/{module}.py"], cwd=ROOT,
                            check=True, capture_output=True, text=True).stdout
    name = f"hwinfo_term._qualification_baseline_{module}"
    spec = importlib.util.spec_from_loader(name, loader=None)
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[name] = loaded
    exec(compile(source, f"<git:{ref}:{module}.py>", "exec"), loaded.__dict__)
    return loaded


def distribution(values):
    ordered = sorted(values)
    return {"median_ms": round(statistics.median(values), 6),
            "p95_ms": round(ordered[max(0, math.ceil(len(ordered) * 0.95) - 1)], 6), "observations": len(values)}


def benchmark(counts: list[int], samples: int, repeats: int, baseline_ref: str | None, history_budget: int = model.DEFAULT_MAX_HISTORY_SAMPLES) -> dict[str, Any]:
    implementations = {"candidate": (model.TelemetryStore, hwinfo.parse_mapping)}
    if baseline_ref:
        implementations["baseline"] = (load_baseline(baseline_ref, "model").TelemetryStore, load_baseline(baseline_ref, "hwinfo").parse_mapping)
    rows = []
    for count in counts:
        timings = {name: {"parse": [], "ingest": [], "frame_snapshot": []} for name in implementations}
        fixture = make_mapping(count)
        origin = time.time()
        initial = sample_readings(count)
        for repeat in range(repeats):
            stores = {
                name: cls(history_seconds=900, **({"max_history_samples": history_budget} if name == "candidate" else {}))
                for name, (cls, _) in implementations.items()
            }
            for sequence in range(samples + 5):
                # One fresh set of Reading objects is shared by both compared
                # implementations; setup work is outside the timed interval.
                fresh = {key: replace(value, value=50. + sequence / 100) for key, value in initial.items()}
                snap = hwinfo.Snapshot(sequence, fresh)
                order = list(implementations)
                if (sequence + repeat) % 2:
                    order.reverse()
                for name in order:
                    store = stores[name]
                    start = time.perf_counter_ns()
                    store.ingest(snap, observed_at=origin + sequence * 0.75)
                    end = time.perf_counter_ns()
                    if sequence >= 5:
                        timings[name]["ingest"].append((end - start) / 1e6)
                    for _ in range(3):
                        start = time.perf_counter_ns()
                        store.snapshot()
                        end = time.perf_counter_ns()
                        if sequence >= 5:
                            timings[name]["frame_snapshot"].append((end - start) / 1e6)
                    start = time.perf_counter_ns()
                    implementations[name][1](fixture)
                    end = time.perf_counter_ns()
                    if sequence >= 5:
                        timings[name]["parse"].append((end - start) / 1e6)
            del stores
            gc.collect()
        for name, metrics in timings.items():
            record = {"readings": count, "implementation": name, **{key: distribution(values) for key, values in metrics.items()}}
            record["one_poll_five_frames_median_ms"] = round(record["parse"]["median_ms"] + record["ingest"]["median_ms"] + 5 * record["frame_snapshot"]["median_ms"], 6)
            rows.append(record)
    return {"result": "pass", "baseline_ref": baseline_ref, "candidate_history_budget": history_budget, "fresh_reading_objects": True,
            "samples_per_repeat": samples, "repeats": repeats, "rows": rows,
            "limitations": "Synthetic fixtures on this host; timing includes Python allocation/GC and host contention. No universal speed threshold is asserted."}


def memory_campaign(count: int, samples: int, baseline_ref: str | None, history_budget: int = model.DEFAULT_MAX_HISTORY_SAMPLES) -> dict[str, Any]:
    implementations = {"candidate": model.TelemetryStore}
    if baseline_ref:
        implementations["baseline"] = load_baseline(baseline_ref, "model").TelemetryStore
    fixture = sample_readings(count)
    rows = []
    for name, cls in implementations.items():
        gc.collect()
        tracemalloc.start()
        store = cls(history_seconds=86_400, **({"max_history_samples": history_budget} if name == "candidate" else {}))
        start = time.perf_counter()
        origin = time.time()
        for sequence in range(samples):
            store.ingest(hwinfo.Snapshot(sequence, fixture), observed_at=origin + sequence * 0.75)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        retained = sum(len(record.history) for record in store.records.values())
        bounded = name == "baseline" or retained <= store.max_history_samples
        rows.append({"implementation": name, "retained_samples": retained, "current_bytes": current,
                     "peak_bytes": peak, "elapsed_seconds": round(time.perf_counter() - start, 3), "within_declared_budget": bounded})
        del store
    return {"result": "pass" if all(row["within_declared_budget"] for row in rows) else "fail",
            "readings": count, "input_samples_per_reading": samples, "baseline_ref": baseline_ref,
            "candidate_history_budget": history_budget, "rows": rows,
            "measurement": "tracemalloc Python allocations while filling history; shared immutable fixture Reading objects excluded"}


def positive(value: str) -> int:
    result = int(value)
    if not 1 <= result <= 1_000_000:
        raise argparse.ArgumentTypeError("must be between 1 and 1000000")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--phase", choices=("all", "parser", "concurrency", "churn", "benchmark", "memory"), default="all")
    parser.add_argument("--seed", type=int, default=20261208)
    parser.add_argument("--mutations", type=positive, default=20_000)
    parser.add_argument("--iterations", type=positive, default=2000)
    parser.add_argument("--counts", type=positive, nargs="+", default=[1000, 5000, 10000])
    parser.add_argument("--samples", type=positive, default=30)
    parser.add_argument("--repeats", type=positive, default=3)
    parser.add_argument("--memory-readings", type=positive, default=1000)
    parser.add_argument("--memory-samples", type=positive, default=1900)
    parser.add_argument("--churn-rounds", type=positive, default=100)
    parser.add_argument("--history-budget", type=int, default=model.DEFAULT_MAX_HISTORY_SAMPLES,
                        help="candidate history sample budget for resource experiments; 0 disables charts (default: 250000)")
    parser.add_argument("--baseline-ref", help="trusted local Git revision to compare; e.g. b6b4ffc")
    parser.add_argument("--output", type=Path, help="also write the JSON report to this path")
    args = parser.parse_args()
    if not 0 <= args.history_budget <= 2_000_000:
        parser.error("history experiments are limited to 0–2000000 retained samples")
    if max(args.counts + [args.memory_readings]) > 100_000:
        parser.error("catalogues are limited to 100000 readings")
    if args.memory_readings * args.memory_samples > 5_000_000:
        parser.error("a memory campaign is limited to 5000000 input readings")
    if sum(args.counts) * (args.samples + 5) * args.repeats > 20_000_000:
        parser.error("a benchmark is limited to 20000000 input readings")
    if sum(count * (max(1, min(model.MAX_HISTORY_PER_SENSOR, args.history_budget // count)) + args.churn_rounds + 1)
           for count in args.counts) > 5_000_000:
        parser.error("a churn campaign is limited to 5000000 input readings")
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
    report = {"schema_version": 1, "source_commit": commit, "worktree_dirty": dirty, "python": platform.python_version(), "platform": platform.platform(), "phases": {}}
    actions = {
        "parser": lambda: parser_campaign(args.seed, args.mutations, args.baseline_ref),
        "concurrency": lambda: concurrent_campaign(args.seed, args.iterations),
        "churn": lambda: churn_campaign(args.counts, args.churn_rounds, args.history_budget),
        "benchmark": lambda: benchmark(args.counts, args.samples, args.repeats, args.baseline_ref, args.history_budget),
        "memory": lambda: memory_campaign(args.memory_readings, args.memory_samples, args.baseline_ref, args.history_budget),
    }
    for name, action in actions.items():
        if args.phase in ("all", name):
            try:
                report["phases"][name] = action()
            except Exception:
                report["phases"][name] = {"result": "fail", "traceback": traceback.format_exc()}
    report["result"] = "pass" if all(result["result"] == "pass" for result in report["phases"].values()) else "fail"
    document = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(document, encoding="utf-8")
    print(document, end="")
    return 0 if report["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
