"""Compare bounded recording encoding on parser-accepted synthetic catalogues.

Run this same script in separate processes against two clean source roots.
Allocation tracing excludes the already constructed native Snapshot, and its
timings include tracing overhead. Separate untraced medians measure encoding
throughput. This opens no HWiNFO mapping and writes no recording file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gc
import hashlib
import json
import platform
import statistics
import struct
import subprocess
import sys
import time
import tracemalloc
from pathlib import Path


def git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *arguments], text=True).strip()


def qualify(root: Path, repeats: int) -> dict:
    def source_identity():
        return {"commit": git(root, "rev-parse", "HEAD"), "tree": git(root, "rev-parse", "HEAD^{tree}"),
                "dirty": bool(git(root, "status", "--porcelain")),
                "sessions_sha256": hashlib.sha256((root / "src/hwinfo_term/sessions.py").read_bytes()).hexdigest()}

    source = source_identity()
    runner_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    sys.path.insert(0, str(root / "src"))
    from hwinfo_term.hwinfo import HEADER_PACKED, READING_PACKED, parse_mapping
    from hwinfo_term import sessions
    if Path(sessions.__file__).resolve() != (root / "src/hwinfo_term/sessions.py").resolve():
        raise AssertionError("Recording module did not come from the requested source")

    def catalogue(count: int, expanded: bool):
        row_offset = HEADER_PACKED.size + 264
        data = bytearray(row_offset + count * READING_PACKED.size)
        HEADER_PACKED.pack_into(data, 0, int.from_bytes(b"HWiS", "little"), 2, 1, 1,
                               HEADER_PACKED.size, 264, 1, row_offset, READING_PACKED.size, count)
        struct.pack_into("<II", data, HEADER_PACKED.size, 0xf0002a00, 0)
        name = b"\xe9" * 127 if expanded else b"CPU Package"
        data[HEADER_PACKED.size + 136:HEADER_PACKED.size + 264] = name.ljust(128, b"\0")
        label = b"\xe9" * 127 if expanded else b"Core Temperature"
        unit = b"\xe9" * 15 if expanded else b"C"
        for index in range(count):
            READING_PACKED.pack_into(data, row_offset + index * READING_PACKED.size, 1, 0, index,
                                    label, b"", unit, 73.25, 31.0, 96.5, 58.75)
        return parse_mapping(bytes(data)), len(data)

    def document(frame):
        result = sessions.snapshot_document(frame, "HWiNFO-SM2", 1700000000)
        result.pop("provider")
        result.update(type="snapshot", elapsed=0, state="connected", fresh=True)
        return result

    def writer(**options):
        # _encode never enters the writer's file-creation context.
        return sessions.SessionWriter(root / "not-created-encoding-probe.jsonl", "HWiNFO-SM2", 1, 5,
                                      created_at=1700000000, **options)

    allocations = []
    for count, expanded in ((1000, False), (10000, False), (100000, False), (100000, True)):
        frame, mapping_bytes = catalogue(count, expanded)
        gc.collect()
        encoder = writer(max_bytes=1024**2)
        tracemalloc.start()
        started = time.perf_counter()
        try:
            encoded = encoder._encode(document(frame))
            outcome, retained_bytes = "fits", len(encoded)
        except sessions._RecordingLimitReached:
            outcome, retained_bytes = "size", None
        finally:
            elapsed = time.perf_counter() - started
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
        allocations.append({
            "readings": count, "labels": "127-byte Latin-1" if expanded else "ordinary ASCII",
            "mapping_bytes": mapping_bytes, "file_budget_bytes": 1024**2,
            "outcome": outcome, "returned_record_bytes": retained_bytes,
            "peak_additional_traced_bytes": peak, "seconds_with_tracing": elapsed,
        })
        if outcome != ("fits" if count == 1000 else "size"):
            raise AssertionError("Unexpected recording-budget outcome")
        del frame

    throughput = []
    for count, expanded in ((1000, False), (1000, True), (10000, False)):
        frame, _ = catalogue(count, expanded)
        record = document(frame)
        expected = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        encoder = writer()
        durations = []
        for _ in range(repeats):
            started = time.perf_counter()
            actual = encoder._encode(record)
            durations.append(time.perf_counter() - started)
            if actual != expected:
                raise AssertionError("Encoded bytes differ from canonical version-one JSON")
        throughput.append({
            "readings": count, "labels": "127-byte Latin-1" if expanded else "ordinary ASCII",
            "record_bytes": len(expected), "canonical_bytes_equal": True,
            "repetitions": repeats, "median_seconds_without_tracing": statistics.median(durations),
        })

    if source_identity() != source or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != runner_hash:
        raise AssertionError("Qualification source or runner changed during measurement")
    return {
        "result": "pass", "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": source, "source_unchanged_during_measurement": True,
        "runner_sha256": runner_hash,
        "python": sys.version, "platform": platform.platform(),
        "method": "Parser-accepted synthetic packed mappings; no native Windows or live HWiNFO access. Allocation begins before sorted row dictionaries/encoding and excludes the existing Snapshot. Traced timing is not throughput; traced allocation is not RSS. Throughput excludes input construction and validates canonical JSON bytes.",
        "allocations": allocations, "throughput": throughput,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--repeats", type=int, default=15)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not 3 <= args.repeats <= 100:
        parser.error("--repeats must be between 3 and 100")
    report = qualify(args.source_root.resolve(), args.repeats)
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
