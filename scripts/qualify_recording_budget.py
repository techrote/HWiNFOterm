"""Run the actual portable CLI until its minimum 1 MiB recording limit stops it.

This bounded, real-clock check takes roughly three minutes with the six-reading
demo. It complements fast unit tests and the short packaged workflow smoke.
The supplied ZIP is fully verified before its isolated zipapp is exercised.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from verify_portable import verify


BUDGET = 1024**2


def qualify(archive: Path) -> dict[str, object]:
    qualification = verify(archive)
    payload = archive.read_bytes()
    if hashlib.sha256(payload).hexdigest() != qualification["archive_sha256"]:
        raise ValueError("Portable archive changed after verification")
    with zipfile.ZipFile(io.BytesIO(payload)) as package:
        application = package.read("hwinfo-term.pyz")

    with tempfile.TemporaryDirectory(prefix="HWiNFOterm real recording ") as temporary:
        directory = Path(temporary)
        executable = directory / "application à温度🔥.pyz"
        executable.write_bytes(application)
        recording = directory / "bounded à温度🔥.jsonl"
        command = [sys.executable, "-I", str(executable)]

        def run(*arguments: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
            completed = subprocess.run(
                [*command, *arguments], cwd=directory, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
            if completed.returncode:
                raise ValueError(f"Packaged recording workflow exited {completed.returncode}: {completed.stderr[-2000:]}")
            return completed

        started = time.monotonic()
        capture = run("--demo", "--record", str(recording), "--max-size-mib", "1",
                      "--poll-interval", "0.25", "--state-dir", str(directory / "state"), timeout=300.0)
        wall_seconds = time.monotonic() - started
        contents = recording.read_bytes()
        documents = [json.loads(line) for line in contents.splitlines()]
        if not contents.endswith(b"\n") or not 0.95 * BUDGET < len(contents) <= BUDGET:
            raise ValueError("Capture did not finish with complete lines near, but within, its byte budget")
        header, *events, end = documents
        if (header.get("type") != "header" or header.get("provider") != "simulated-demo"
                or header.get("max_bytes") != BUDGET or header.get("selection") != {"query": "", "keys": []}):
            raise ValueError("Capture did not preserve its explicit unfiltered selection and budget")
        if (end.get("type") != "end" or end.get("reason") != "complete" or end.get("limit") != "size"
                or "stopped by size" not in capture.stderr):
            raise ValueError("Capture did not stop cleanly through its byte-limit path")
        if len(events) < 3 or any(event.get("type") != "snapshot" or event.get("fresh") is not True for event in events):
            raise ValueError("The demo capture did not retain a complete sequence of fresh snapshots")
        elapsed = [event["elapsed"] for event in events]
        if elapsed != sorted(elapsed) or end["elapsed"] != elapsed[-1]:
            raise ValueError("The size-limited recording extended its timeline beyond its included observations")
        expected_rows = sum(len(event["readings"]) for event in events)
        if not expected_rows:
            raise ValueError("The unfiltered demo capture lost every reading")

        summary = json.loads(run("--replay", str(recording), "--summary", "--json").stdout)
        if (summary.get("complete") is not True or summary.get("end_reason") != "size"
                or summary.get("snapshots") != len(events) or summary.get("fresh_samples") != len(events)
                or summary.get("source_errors") != 0 or summary.get("elapsed_seconds") != end["elapsed"]
                or summary.get("recording_max_bytes") != BUDGET
                or summary.get("capture_selection") != header["selection"]):
            raise ValueError("Packaged summary differs from the independently inspected JSONL records")
        snapshot = json.loads(run("--replay", str(recording), "--once", "--json").stdout)
        if (snapshot.get("historical") is not True or snapshot.get("recording_complete") is not True
                or snapshot.get("readings") != events[-1]["readings"]):
            raise ValueError("Packaged one-shot replay lost the final included snapshot")
        export = directory / "bounded à温度🔥.csv"
        run("--replay", str(recording), "--export-csv", str(export))
        with export.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        if len(rows) != expected_rows or any(row["provider"] != "simulated-demo" for row in rows):
            raise ValueError("Packaged CSV export lost bounded-session readings or provenance")

        return {
            "result": "pass",
            "qualified_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "source": qualification["source"],
            "archive": archive.name,
            "archive_sha256": qualification["archive_sha256"],
            "application_sha256": hashlib.sha256(application).hexdigest(),
            "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "platform": sys.platform,
            "python": sys.version.split()[0],
            "synthetic": True,
            "live_hwinfo_qualified": False,
            "maximum_capture_process_seconds": 300,
            "capture_process_wall_seconds": wall_seconds,
            "recorded_elapsed_seconds": end["elapsed"],
            "budget_bytes": BUDGET,
            "recording_bytes": len(contents),
            "unused_budget_bytes": BUDGET - len(contents),
            "recording_sha256": hashlib.sha256(contents).hexdigest(),
            "snapshots": len(events),
            "csv_rows": len(rows),
            "complete": True,
            "end_reason": "size",
            "final_timeline_equals_last_observation": True,
            "capture_selection": header["selection"],
            "verified_operations": ["actual_size_stop", "whole_jsonl_records", "recorded_prefix_timing",
                                    "selection_and_budget_metadata", "session_summary", "historical_snapshot", "csv_export"],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="qualified portable ZIP to exercise")
    parser.add_argument("--report", type=Path, help="save exact-input and real-clock evidence as JSON")
    arguments = parser.parse_args()
    try:
        report = qualify(arguments.archive)
        rendered = json.dumps(report, ensure_ascii=True, indent=2) + "\n"
        if arguments.report:
            arguments.report.parent.mkdir(parents=True, exist_ok=True)
            arguments.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Recording-budget qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
