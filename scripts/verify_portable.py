"""Independently validate and execute a built portable ZIP outside the checkout."""

from __future__ import annotations

import argparse
import configparser
import csv
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from email.parser import BytesParser
from pathlib import Path


EXPECTED_FILES = {"hwinfo-term.pyz", "hwinfo-term.py", "Start-HWiNFOterm.cmd", "README-PORTABLE.txt", "MONITORING-GUIDE.md", "manifest.json"}
MAX_PACKAGE_BYTES = 64 * 1024 * 1024


def _read_archive_bytes(path: Path, *, limit: int = MAX_PACKAGE_BYTES) -> bytes:
    """Capture bounded input once so the report hashes the bytes inspected."""
    with path.open("rb") as handle:
        contents = handle.read(limit + 1)
    if len(contents) > limit:
        raise ValueError(f"Archive input exceeds the {limit // (1024 * 1024)} MiB validation limit")
    return contents


def _archive_files(source: Path | io.BytesIO, *, expected: set[str] | None = None) -> dict[str, bytes]:
    if isinstance(source, Path):
        source = io.BytesIO(_read_archive_bytes(source))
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


def _verify_wheel(path: Path, manifest: dict[str, object]) -> dict[str, object]:
    """Establish that the alternate installation contains the same modules."""
    contents = _read_archive_bytes(path)
    files = _archive_files(io.BytesIO(contents))
    expected = {name: entry for name, entry in manifest["modules"].items() if name.startswith("hwinfo_term/")}
    packaged = {name: data for name, data in files.items() if name.startswith("hwinfo_term/")}
    _check_hashes(packaged, expected)
    metadata_paths = [name for name in files if name.endswith(".dist-info/METADATA")]
    if len(metadata_paths) != 1:
        raise ValueError("Wheel must identify exactly one distribution")
    metadata = BytesParser().parsebytes(files[metadata_paths[0]])
    if metadata.get("Name") != "hwinfo-term" or metadata.get("Version") != manifest["version"]:
        raise ValueError("Wheel application identity differs from portable manifest")
    if metadata.get("Requires-Python") != manifest.get("python_requires") or metadata.get_all("Requires-Dist"):
        raise ValueError("Wheel runtime requirements differ from the standard-library portable application")
    entrypoint_path = metadata_paths[0].removesuffix("METADATA") + "entry_points.txt"
    entrypoints = configparser.ConfigParser(interpolation=None)
    try:
        entrypoints.read_string(files[entrypoint_path].decode("utf-8"))
        command = entrypoints.get("console_scripts", "hwinfo-term", fallback="")
    except (KeyError, configparser.Error) as exc:
        raise ValueError("Wheel console command metadata is invalid") from exc
    if command != "hwinfo_term.cli:main":
        raise ValueError("Wheel console command does not launch the qualified application")
    return {
        "filename": path.name,
        "sha256": hashlib.sha256(contents).hexdigest(),
        "version": metadata["Version"],
        "matched_application_modules": len(packaged),
    }


def _run_cli(command: list[str], arguments: list[str], cwd: Path, environment: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*command, *arguments], cwd=cwd, capture_output=True, text=True,
        # JSON is ASCII-escaped. Human stderr can use a legacy Windows page,
        # especially with -I ignoring PYTHONIOENCODING; it is diagnostic only.
        encoding="utf-8", errors="replace", timeout=30, env=environment,
    )
    if result.returncode:
        raise ValueError(f"Packaged CLI {' '.join(arguments[:2])} failed: {result.stderr.strip()}")
    return result


def _json_cli(command: list[str], arguments: list[str], cwd: Path, environment: dict[str, str] | None = None) -> dict[str, object]:
    result = json.loads(_run_cli(command, arguments, cwd, environment).stdout)
    if not isinstance(result, dict):
        raise ValueError("Packaged CLI did not emit a JSON object")
    return result


def exercise_session_commands(command: list[str], cwd: Path, environment: dict[str, str] | None = None) -> list[str]:
    """Exercise real capture/inspection/export from an isolated installation.

    The caller supplies a temporary directory. Relative paths deliberately
    include spaces, and a fresh destination is used for every invocation.
    """
    state = cwd / "diagnostic state"
    report = _json_cli(command, ["--demo", "--doctor", "--json", "--state-dir", str(state)], cwd, environment)
    if report.get("ok") is not True or report.get("source", {}).get("mode") != "demo":
        raise ValueError("Packaged diagnostics did not identify explicit synthetic mode")
    if state.exists():
        raise ValueError("Read-only diagnostics unexpectedly created the state directory")
    recording = "recorded demo session à温度🔥.jsonl"
    csv_name = "recorded demo session à温度🔥.csv"
    selection = {"query": "sensor:CPU kind:temperature", "keys": ["demo:cpu_temp", "demo:gpu_temp"]}
    _run_cli(command, ["--demo", "--record", recording, "--samples", "3", "--poll-interval", "0.25",
                      "--max-size-mib", "1", "--filter", selection["query"],
                      "--sensor", selection["keys"][0], "--sensor", selection["keys"][1],
                      "--state-dir", str(state)], cwd, environment)
    if not (cwd / recording).is_file():
        raise ValueError("Packaged recording did not honor the caller's relative path")
    summary = _json_cli(command, ["--replay", recording, "--summary", "--json"], cwd, environment)
    if (summary.get("provider") != "simulated-demo" or summary.get("snapshots") != 3
            or summary.get("fresh_samples") != 3 or summary.get("complete") is not True
            or summary.get("source_errors") != 0 or summary.get("end_reason") != "samples"):
        raise ValueError("Packaged session summary does not match the three captured demo samples")
    diagnostic = _json_cli(command, ["--replay", recording, "--doctor", "--json", "--state-dir", str(state)], cwd, environment)
    for document in (summary, diagnostic.get("source", {})):
        if document.get("capture_selection") != selection or document.get("recording_max_bytes") != 1024**2:
            raise ValueError("Packaged recording lost its original selection or file-size budget")
    if summary.get("distinct_readings") != 1 or (cwd / recording).stat().st_size > 1024**2:
        raise ValueError("Packaged capture did not apply the intersected selection or size budget")
    replay = _json_cli(command, ["--replay", recording, "--once", "--json"], cwd, environment)
    if (replay.get("historical") is not True or replay.get("recording_complete") is not True
            or replay.get("provider") != "simulated-demo"):
        raise ValueError("Packaged replay lost historical or synthetic provenance")
    if {reading["key"] for reading in replay.get("readings", [])} != {"demo:cpu_temp"}:
        raise ValueError("Packaged capture ignored the shared query or exact-key selection")
    _run_cli(command, ["--replay", recording, "--export-csv", csv_name], cwd, environment)
    with (cwd / csv_name).open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) != 3 * summary["distinct_readings"] or not rows:
        raise ValueError("Packaged CSV export lost recorded rows")
    if any(row["provider"] != "simulated-demo" for row in rows):
        raise ValueError("Packaged CSV lost synthetic source provenance")
    return ["read_only_diagnostics", "demo_capture", "capture_selection_and_budget", "session_summary", "historical_snapshot", "csv_export"]


def inspect_archive(path: Path | io.BytesIO) -> tuple[dict[str, bytes], dict[str, object]]:
    """Validate payload identity and hashes without executing the application."""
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
    return files, manifest


def verify(path: Path, *, wheel: Path | None = None) -> dict[str, object]:
    contents = _read_archive_bytes(path)
    files, manifest = inspect_archive(io.BytesIO(contents))
    version = manifest["version"]
    wheel_report = _verify_wheel(wheel, manifest) if wheel is not None else None

    executions = []
    native_console = None
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm qualification ") as temporary:
        root = Path(temporary)
        package = root / "Extracted app & spaces ! à温度🔥"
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
            console_spec = importlib.util.spec_from_file_location("qualify_windows_console", Path(__file__).with_name("qualify_windows_console.py"))
            console_qualifier = importlib.util.module_from_spec(console_spec)
            console_spec.loader.exec_module(console_qualifier)
            native_console = console_qualifier.qualify(package / "hwinfo-term.pyz")
    return {
        "result": "pass",
        "archive": path.name,
        "archive_sha256": hashlib.sha256(contents).hexdigest(),
        "version": manifest["version"],
        "source": manifest["source"],
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "verified_launchers": executions,
        "verified_operations": operations,
        "verified_wheel": wheel_report,
        "native_console": native_console,
        "live_hwinfo_qualified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--report", type=Path, help="save the execution report as JSON")
    parser.add_argument("--wheel", type=Path, help="also verify that this wheel contains exactly the same application modules")
    args = parser.parse_args(argv)
    try:
        report = verify(args.archive, wheel=args.wheel)
        rendered = json.dumps(report, sort_keys=True, ensure_ascii=True, indent=2) + "\n"
        if args.report:
            args.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Portable qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
