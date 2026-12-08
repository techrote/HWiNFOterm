"""Exercise the packaged reader with real isolated Windows mappings and mutexes.

The fixtures publish synthetic bytes to uniquely named Local objects. They
never open HWiNFO's real mapping and do not establish live vendor acceptance.
The selected interpreter imports every application module from the given pyz.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from build_portable import _normalized_text
from verify_portable import _json_cli, _read_archive_bytes


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ("test_reader_windows.py", "test_reader_reliability.py")
REQUIRED_TESTS = tuple("test_reader_windows.WindowsSharedMemoryIntegrationTests." + name for name in (
    "test_real_mapping_can_be_read_and_all_mutex_ownership_is_released",
    "test_missing_mapping_releases_mutex",
    "test_invalid_mapping_bounds_are_rejected_and_mutex_released",
    "test_parse_failure_releases_mutex_and_allows_recovery",
    "test_contended_mutex_returns_timeout_without_stealing_ownership",
))


def qualify(application: Path, *, python_executable: Path | None = None,
            environment: dict[str, str] | None = None) -> dict[str, object]:
    if os.name != "nt":
        raise ValueError("Native packaged-reader qualification requires Windows")
    application = application.resolve()
    executable = python_executable.resolve() if python_executable is not None else Path(sys.executable).resolve()
    if not application.is_file():
        raise ValueError("The extracted portable zipapp does not exist")
    application_bytes = _read_archive_bytes(application)
    application_hash = hashlib.sha256(application_bytes).hexdigest()
    interpreter_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    fixture_sources = {name: _normalized_text((ROOT / "tests" / name).read_bytes()) for name in FIXTURES}
    harness_hash = hashlib.sha256(_normalized_text(Path(__file__).read_bytes())).hexdigest()
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm packaged reader ") as temporary:
        root = Path(temporary)
        frozen = root / "exact application 温度.pyz"
        frozen.write_bytes(application_bytes)
        fixtures = root / "fixtures"
        fixtures.mkdir()
        for name, contents in fixture_sources.items():
            (fixtures / name).write_bytes(contents)
        child = root / "reader-child.py"
        child.write_text(textwrap.dedent(f'''\
            import io, json, sys, unittest
            sys.path.insert(0, {str(frozen)!r})
            import hwinfo_term
            sys.path.append({str(fixtures)!r})
            import test_reader_windows
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_reader_windows.WindowsSharedMemoryIntegrationTests)
            names = [test.id() for test in suite]
            diagnostics = io.StringIO()
            result = unittest.TextTestRunner(stream=diagnostics, verbosity=2).run(suite)
            report = {{"successful": result.wasSuccessful(), "tests_run": result.testsRun,
                      "skipped": len(result.skipped), "test_names": names,
                      "python": sys.version.split()[0], "executable": sys.executable,
                      "version": hwinfo_term.__version__,
                      "fixture_origins": {{name: sys.modules[name].__file__ for name in {tuple(name.removesuffix('.py') for name in FIXTURES)!r}}},
                      "origins": {{name: str(getattr(module, "__file__", "")) for name, module in sys.modules.items()
                                  if name == "hwinfo_term" or name.startswith("hwinfo_term.")}}}}
            print(json.dumps(report))
            if not result.wasSuccessful() or result.skipped:
                print(diagnostics.getvalue(), file=sys.stderr)
                raise SystemExit(1)
        '''), encoding="utf-8")
        report = _json_cli([str(executable), "-I", str(child)], [], root, environment)
        if any(not os.path.samefile(report["fixture_origins"][name.removesuffix(".py")], fixtures / name) for name in FIXTURES):
            raise ValueError("Packaged reader loaded fixtures outside the captured source snapshot")
        if hashlib.sha256(frozen.read_bytes()).hexdigest() != application_hash:
            raise ValueError("Frozen application changed during native reader qualification")
        canonical = lambda path: os.path.normcase(os.path.realpath(path))
        prefix = canonical(frozen) + os.sep
        origins = report["origins"]
        if ("hwinfo_term.hwinfo" not in origins
                or any(not canonical(path).startswith(prefix) for path in origins.values())):
            raise ValueError("Packaged reader imported application code outside the qualified zipapp")
    if (report.get("successful") is not True or report.get("tests_run") != len(REQUIRED_TESTS)
            or sorted(report.get("test_names", ())) != sorted(REQUIRED_TESTS) or report.get("skipped") != 0):
        raise ValueError("Packaged reader did not complete every required native fixture")
    if not os.path.samefile(report["executable"], executable):
        raise ValueError("Packaged reader used a different interpreter")
    if hashlib.sha256(executable.read_bytes()).hexdigest() != interpreter_hash:
        raise ValueError("Native interpreter changed during reader qualification")
    return {
        "result": "pass", "application_sha256": application_hash,
        "version": report["version"], "python": report["python"],
        "interpreter_sha256": interpreter_hash,
        "loaded_application_modules": sorted(origins), "tests_run": report["tests_run"],
        "verified_tests": report["test_names"], "fixture_source_normalization": "UTF-8 with LF line endings",
        "fixture_source_sha256": {name: hashlib.sha256(contents).hexdigest() for name, contents in fixture_sources.items()},
        "fixture_imports_from_captured_copy": True, "harness_sha256": harness_hash,
        "objects": "uniquely named Local test mappings and mutexes", "live_hwinfo_qualified": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path, help="path to the extracted hwinfo-term.pyz")
    parser.add_argument("--python", type=Path, help="exact interpreter to exercise; defaults to this process's Python")
    parser.add_argument("--report", type=Path)
    arguments = parser.parse_args()
    try:
        report = qualify(arguments.application, python_executable=arguments.python)
        rendered = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
        if arguments.report:
            arguments.report.parent.mkdir(parents=True, exist_ok=True)
            arguments.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Packaged reader qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
