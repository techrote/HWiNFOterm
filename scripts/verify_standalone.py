"""Validate a Windows bundle and exercise its actual private interpreter.

--inspect-only verifies structure, pinned runtime bytes and application parity on
any platform. Full qualification requires Windows and runs with system Python
removed from PATH and deliberately invalid Python environment variables.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import textwrap
import zipfile
from pathlib import Path

from build_portable import _zip_bytes
from build_standalone import LAUNCHER, runtime_lock, runtime_metadata
from qualify_windows_console import qualify as qualify_console
from qualify_windows_reader import qualify as qualify_reader
from soak_windows_console import qualify as qualify_console_load
from verify_portable import EXPECTED_FILES, _archive_files, _check_hashes, _json_cli, _read_archive_bytes, exercise_session_commands, inspect_archive as inspect_application


def inspect_archive(path: Path | io.BytesIO) -> tuple[dict[str, bytes], dict[str, object]]:
    lock = runtime_lock()
    expected = {"application/" + name for name in EXPECTED_FILES} | {"runtime/" + name for name in lock["files"]}
    expected.update({"Start-HWiNFOterm.cmd", "README-STANDALONE.txt", "manifest-standalone.json"})
    files = _archive_files(path, expected=expected)
    manifest = json.loads(files["manifest-standalone.json"])
    if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
            or manifest["schema_version"] != 1 or manifest.get("application") != "HWiNFOterm"
            or manifest.get("distribution") != "windows-standalone" or manifest.get("architecture") != "amd64"
            or manifest.get("bundled_python") is not True or manifest.get("bundled_hwinfo") is not False):
        raise ValueError("Unsupported standalone manifest")
    _check_hashes({name: data for name, data in files.items() if name != "manifest-standalone.json"}, manifest.get("files"))
    runtime = {name.removeprefix("runtime/"): data for name, data in files.items() if name.startswith("runtime/")}
    _check_hashes(runtime, lock["files"])
    if manifest.get("runtime") != runtime_metadata(lock):
        raise ValueError("Standalone runtime provenance differs from the official lock")
    if files["Start-HWiNFOterm.cmd"] != LAUNCHER:
        raise ValueError("Standalone launcher differs from the explicit bundled-interpreter launcher")
    application = {name.removeprefix("application/"): data for name, data in files.items() if name.startswith("application/")}
    original = _zip_bytes(application)
    if hashlib.sha256(original).hexdigest() != manifest.get("application_archive_sha256"):
        raise ValueError("Standalone application differs from its original portable archive")
    _, application_manifest = inspect_application(io.BytesIO(original))
    if manifest.get("source") != application_manifest["source"] or manifest.get("version") != application_manifest["version"]:
        raise ValueError("Standalone application identity differs from the portable manifest")
    recipe = manifest.get("build_recipe_sha256")
    if (not isinstance(recipe, dict) or set(recipe) != {"build_standalone.py", "build_portable.py", "verify_portable.py", "windows_runtime.json"}
            or any(not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) for digest in recipe.values())):
        raise ValueError("Invalid standalone build recipe identity")
    return files, manifest


def _environment(directory: Path) -> dict[str, str]:
    environment = {key: value for key, value in os.environ.items() if key.upper() not in {"PATH", "PYTHONHOME", "PYTHONPATH", "PYTHONINSPECT"}}
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    environment["PATH"] = str(windows / "System32")
    environment["PYTHONHOME"] = str(directory / "invalid Python home")
    environment["PYTHONPATH"] = str(directory / "poison modules")
    environment["PYTHONINSPECT"] = "1"
    poison = directory / "poison modules" / "hwinfo_term"
    poison.mkdir(parents=True)
    (poison / "__init__.py").write_text("raise RuntimeError('External Python modules must not be imported')\n", encoding="ascii")
    return environment


def _canonical(path: str | Path) -> str:
    # Windows' temporary directory may use an 8.3 alias (RUNNER~1), while
    # pathlib and the child interpreter can report its expanded long name.
    # Resolve both sides, including virtual zip-module suffixes, consistently.
    return os.path.normcase(os.path.realpath(path))


def _inside(path: str, root: Path) -> bool:
    normalized = _canonical(path)
    parent = _canonical(root)
    return normalized == parent or normalized.startswith(parent + os.sep)


def _probe(executable: Path, application: Path, cwd: Path, environment: dict[str, str]) -> dict[str, object]:
    script = textwrap.dedent(f'''\
        import ctypes, json, os, struct, sys
        sys.path.insert(0, {str(application)!r})
        import hwinfo_term.cli, hwinfo_term.session_stats, hwinfo_term.windows_input
        origins = {{name: str(module.__file__) for name, module in sys.modules.items()
                    if getattr(module, "__file__", None)
                    and getattr(getattr(module, "__spec__", None), "origin", None) != "frozen"}}
        print(json.dumps({{"executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix,
                          "version": sys.version.split()[0], "bits": struct.calcsize("P") * 8,
                          "isolated": sys.flags.isolated, "ignore_environment": sys.flags.ignore_environment,
                          "no_user_site": sys.flags.no_user_site, "paths": sys.path, "origins": origins}}))
    ''')
    report = _json_cli([str(executable), "-I", "-c", script], [], cwd, environment)
    lock = runtime_lock()
    if (report.get("version") != lock["version"] or report.get("bits") != 64
            or any(report.get(flag) != 1 for flag in ("isolated", "ignore_environment", "no_user_site"))
            or not os.path.samefile(report["executable"], executable)
            or not os.path.samefile(report["prefix"], executable.parent)
            or not os.path.samefile(report["base_prefix"], executable.parent)):
        raise ValueError("Standalone process did not use the exact isolated bundled interpreter")
    unexpected_paths = [path for path in report["paths"]
                        if not (_inside(path, executable.parent) or _canonical(path) == _canonical(application))]
    if unexpected_paths:
        raise ValueError("Bundled Python searched outside its runtime and application: " + json.dumps(unexpected_paths))
    unexpected_origins = {name: path for name, path in report["origins"].items()
                          if not (_inside(path, executable.parent) or _inside(path, application))}
    if not report["origins"] or unexpected_origins:
        raise ValueError("Bundled Python loaded a module outside the qualified runtime/application: " + json.dumps(unexpected_origins))
    application_modules = sorted(name for name in report["origins"] if name == "hwinfo_term" or name.startswith("hwinfo_term."))
    if "hwinfo_term.windows_input" not in application_modules:
        raise ValueError("Bundled interpreter did not load the Windows input backend")
    return {"version": report["version"], "bits": 64, "isolated": True, "python_environment_ignored": True,
            "executable": "runtime/python.exe", "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
            "module_origins_within_bundle": True, "verified_imported_modules": len(report["origins"]),
            "application_modules": application_modules}


def qualify(path: Path, *, inspect_only: bool = False) -> dict[str, object]:
    contents = _read_archive_bytes(path)
    files, manifest = inspect_archive(io.BytesIO(contents))
    report: dict[str, object] = {
        "result": "structure-pass", "archive": path.name, "archive_sha256": hashlib.sha256(contents).hexdigest(),
        "source": manifest["source"], "version": manifest["version"], "runtime": manifest["runtime"],
        "application_archive_sha256": manifest["application_archive_sha256"],
        "verified_runtime_files": len(runtime_lock()["files"]), "runtime_executed": False,
        "live_hwinfo_qualified": False, "manual_windows_terminal_qualified": False,
    }
    if inspect_only:
        return report
    if os.name != "nt":
        raise ValueError("Actual bundled-interpreter qualification requires Windows; use --inspect-only for structural checks")
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm standalone qualification ") as temporary:
        root = Path(temporary)
        bundle = root / "Extracted & standalone ! à温度🔥"
        bundle.mkdir()
        for name, data in files.items():
            output = bundle / name
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
        environment = _environment(root)
        executable = bundle / "runtime/python.exe"
        application = bundle / "application/hwinfo-term.pyz"
        interpreter = _probe(executable, application, root, environment)
        command = [str(executable), "-I", str(bundle / "application/hwinfo-term.py")]
        operations = exercise_session_commands(command, root, environment)
        processor = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/cmd.exe"
        launcher = bundle / "Start-HWiNFOterm.cmd"
        for arguments, expected in (("--demo --once --json", 0), ("--definitely-invalid", 2)):
            completed = subprocess.run(
                f'"{processor}" /d /s /c ""{launcher}" {arguments}"', cwd=root, env=environment,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            if completed.returncode != expected:
                raise ValueError(f"Standalone launcher did not preserve its expected result: {completed.stderr}")
            if expected == 0 and json.loads(completed.stdout).get("provider") != "simulated-demo":
                raise ValueError("Standalone launcher did not run the synthetic application")
        reader = qualify_reader(application, python_executable=executable, environment=environment)
        native = qualify_console(application, python_executable=executable, environment=environment)
        load = qualify_console_load(application, python_executable=executable, environment=environment, seconds=60.0, sensors=1000)
        expected_application = manifest["files"]["application/hwinfo-term.pyz"]["sha256"]
        for label, witness in (("reader", reader), ("console", native), ("console load", load)):
            if (witness["python"] != interpreter["version"]
                    or witness["interpreter_sha256"] != interpreter["executable_sha256"]
                    or witness["application_sha256"] != expected_application):
                raise ValueError(f"Native {label} did not use the same qualified application and bundled interpreter")
        # An incomplete bundle must fail instead of finding any Python on PATH.
        executable.rename(executable.with_suffix(".hidden"))
        missing = subprocess.run(
            f'"{processor}" /d /s /c ""{launcher}" --demo --once --json"', cwd=root,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if missing.returncode != 2 or "Extract the entire Windows bundle" not in missing.stderr:
            raise ValueError("Incomplete standalone bundle did not fail with its extraction guidance")
        report.update(result="pass", runtime_executed=True, interpreter=interpreter, native_console=native, native_reader=reader,
                      native_console_load=load,
                      system_python_removed_from_path=True, incomplete_bundle_has_no_python_fallback=True,
                      verified_launchers=["runtime/python.exe", "Start-HWiNFOterm.cmd"], verified_operations=operations)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--inspect-only", action="store_true", help="validate all bytes on any platform without claiming runtime execution")
    parser.add_argument("--report", type=Path)
    arguments = parser.parse_args()
    try:
        report = qualify(arguments.archive, inspect_only=arguments.inspect_only)
        rendered = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
        if arguments.report:
            arguments.report.parent.mkdir(parents=True, exist_ok=True)
            arguments.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Standalone qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
