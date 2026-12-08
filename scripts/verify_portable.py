"""Independently validate and execute a built portable ZIP outside the checkout."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


EXPECTED_FILES = {"hwinfo-term.pyz", "hwinfo-term.py", "Start-HWiNFOterm.cmd", "README-PORTABLE.txt", "MONITORING-GUIDE.md", "manifest.json"}
MAX_PACKAGE_BYTES = 64 * 1024 * 1024


def _archive_files(source: Path | io.BytesIO, *, expected: set[str] | None = None) -> dict[str, bytes]:
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or (expected is not None and set(names) != expected):
            raise ValueError("Portable ZIP has an unexpected or duplicate payload")
        if sum(item.file_size for item in archive.infolist()) > MAX_PACKAGE_BYTES:
            raise ValueError("Portable ZIP exceeds the 64 MiB validation limit")
        return {name: archive.read(name) for name in names}


def _check_hashes(files: dict[str, bytes], hashes: object) -> None:
    if not isinstance(hashes, dict) or set(hashes) != set(files):
        raise ValueError("Manifest file list differs from archive")
    for name, expected in hashes.items():
        if not isinstance(expected, dict):
            raise ValueError(f"Invalid manifest hash entry: {name}")
        data = files[name]
        digest = expected.get("sha256")
        if (type(expected.get("bytes")) is not int or expected["bytes"] < 0
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError(f"Invalid manifest hash entry: {name}")
        if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Portable file does not match manifest: {name}")


def _run_cli(command: list[str], arguments: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*command, *arguments], cwd=cwd, capture_output=True, text=True,
        encoding="utf-8", timeout=30,
    )
    if result.returncode:
        raise ValueError(f"Packaged CLI {' '.join(arguments[:2])} failed: {result.stderr.strip()}")
    return result


def _json_cli(command: list[str], arguments: list[str], cwd: Path) -> dict[str, object]:
    result = json.loads(_run_cli(command, arguments, cwd).stdout)
    if not isinstance(result, dict):
        raise ValueError("Packaged CLI did not emit a JSON object")
    return result


def exercise_session_commands(command: list[str], cwd: Path) -> list[str]:
    """Exercise real capture/inspection/export from an isolated installation.

    The caller supplies a temporary directory. Relative paths deliberately
    include spaces, and a fresh destination is used for every invocation.
    """
    state = cwd / "diagnostic state"
    report = _json_cli(command, ["--demo", "--doctor", "--json", "--state-dir", str(state)], cwd)
    if report.get("ok") is not True or report.get("source", {}).get("mode") != "demo":
        raise ValueError("Packaged diagnostics did not identify explicit synthetic mode")
    if state.exists():
        raise ValueError("Read-only diagnostics unexpectedly created the state directory")
    recording = "recorded demo session.jsonl"
    csv_name = "recorded demo session.csv"
    _run_cli(command, ["--demo", "--record", recording, "--samples", "3", "--poll-interval", "0.25", "--state-dir", str(state)], cwd)
    if not (cwd / recording).is_file():
        raise ValueError("Packaged recording did not honor the caller's relative path")
    summary = _json_cli(command, ["--replay", recording, "--summary", "--json"], cwd)
    if (summary.get("provider") != "simulated-demo" or summary.get("snapshots") != 3
            or summary.get("fresh_samples") != 3 or summary.get("complete") is not True
            or summary.get("source_errors") != 0 or summary.get("end_reason") != "samples"):
        raise ValueError("Packaged session summary does not match the three captured demo samples")
    replay = _json_cli(command, ["--replay", recording, "--once", "--json"], cwd)
    if (replay.get("historical") is not True or replay.get("recording_complete") is not True
            or replay.get("provider") != "simulated-demo"):
        raise ValueError("Packaged replay lost historical or synthetic provenance")
    _run_cli(command, ["--replay", recording, "--export-csv", csv_name], cwd)
    with (cwd / csv_name).open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != 3 * summary["distinct_readings"] or not rows:
        raise ValueError("Packaged CSV export lost recorded rows")
    if any(row["provider"] != "simulated-demo" for row in rows):
        raise ValueError("Packaged CSV lost synthetic source provenance")
    return ["read_only_diagnostics", "demo_capture", "session_summary", "historical_snapshot", "csv_export"]


def verify(path: Path) -> dict[str, object]:
    files = _archive_files(path, expected=EXPECTED_FILES)
    manifest = json.loads(files["manifest.json"])
    if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1 or manifest.get("application") != "HWiNFOterm"):
        raise ValueError("Unsupported portable manifest")
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9.+-]*", version):
        raise ValueError("Invalid portable version")
    source = manifest.get("source")
    if not isinstance(source, dict) or set(source) != {"commit", "tree", "dirty"}:
        raise ValueError("Invalid source provenance")
    if (any(source[field] is not None and (
            not isinstance(source[field], str) or not re.fullmatch(r"[0-9a-f]{40,64}", source[field])
        ) for field in ("commit", "tree")) or source["dirty"] not in (True, False, None)):
        raise ValueError("Invalid source provenance")
    if source["dirty"] is not None and type(source["dirty"]) is not bool:
        raise ValueError("Invalid source modification flag")
    _check_hashes({name: data for name, data in files.items() if name != "manifest.json"}, manifest.get("files"))
    modules = _archive_files(io.BytesIO(files["hwinfo-term.pyz"]))
    if "__main__.py" not in modules or "hwinfo_term/cli.py" not in modules:
        raise ValueError("The application entry point is missing")
    _check_hashes(modules, manifest.get("modules"))

    executions = []
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm qualification ") as temporary:
        root = Path(temporary)
        package = root / "Extracted app & spaces !"
        package.mkdir()
        for name, data in files.items():
            (package / name).write_bytes(data)
        for launcher in ("hwinfo-term.pyz", "hwinfo-term.py"):
            installed_version = subprocess.run(
                [sys.executable, "-I", str(package / launcher), "--version"],
                cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            if installed_version.returncode or installed_version.stdout.strip() != f"HWiNFOterm {version}":
                raise ValueError(f"Portable launcher {launcher} version differs from manifest")
            completed = subprocess.run(
                [sys.executable, "-I", str(package / launcher), "--demo", "--once", "--json"],
                cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=30,
            )
            if completed.returncode:
                raise ValueError(f"Portable launcher {launcher} failed: {completed.stderr.strip()}")
            document = json.loads(completed.stdout)
            if document.get("provider") != "simulated-demo" or not document.get("readings"):
                raise ValueError(f"Portable launcher {launcher} returned invalid demo provenance")
            executions.append(launcher)
        operations = exercise_session_commands([sys.executable, "-I", str(package / "hwinfo-term.pyz")], root)
        if os.name == "nt":
            command_processor = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
            launcher = package / "Start-HWiNFOterm.cmd"
            completed = subprocess.run(
                f'"{command_processor}" /d /s /c ""{launcher}" --demo --once --json"',
                cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            if completed.returncode or json.loads(completed.stdout).get("provider") != "simulated-demo":
                raise ValueError(f"Windows portable launcher failed: {completed.stderr.strip()}")
            executions.append("Start-HWiNFOterm.cmd")
    return {
        "result": "pass",
        "archive": path.name,
        "archive_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "version": manifest["version"],
        "source": manifest["source"],
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "verified_launchers": executions,
        "verified_operations": operations,
        "live_hwinfo_qualified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--report", type=Path, help="save the execution report as JSON")
    args = parser.parse_args(argv)
    try:
        report = verify(args.archive)
        rendered = json.dumps(report, sort_keys=True, ensure_ascii=True, indent=2) + "\n"
        if args.report:
            args.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Portable qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
