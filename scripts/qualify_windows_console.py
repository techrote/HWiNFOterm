"""Exercise an extracted portable zipapp through a real, bounded Windows ConPTY.

Run from the source checkout with Python; the application itself is imported
only from the supplied zipapp and executes in an unrelated temporary folder.
This does not establish manual Windows Terminal or live HWiNFO acceptance.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import textwrap
from pathlib import Path

from verify_portable import _read_archive_bytes


ROOT = Path(__file__).resolve().parents[1]


def qualify(application: Path, *, python_executable: Path | None = None,
            environment: dict[str, str] | None = None) -> dict[str, object]:
    if os.name != "nt":
        raise ValueError("Native portable-console qualification requires Windows")
    application = application.resolve()
    executable = python_executable.resolve() if python_executable is not None else Path(sys.executable).resolve()
    if not application.is_file():
        raise ValueError("The extracted portable zipapp does not exist")
    contents = _read_archive_bytes(application)
    application_hash = hashlib.sha256(contents).hexdigest()
    interpreter_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    spec = importlib.util.spec_from_file_location("qualification_conpty", ROOT / "tests" / "windows_conpty.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm packaged console ") as temporary:
        root = Path(temporary)
        frozen = root / "exact application 温度.pyz"
        frozen.write_bytes(contents)
        result_path = root / "console-result.json"
        child = root / "console-child.py"
        script = harness.CONSOLE_STDIO_BOOTSTRAP + textwrap.dedent(f'''\
            import json
            from pathlib import Path
            sys.path.insert(0, {str(frozen)!r})
            import hwinfo_term
            from hwinfo_term.cli import main
            kernel.GetStdHandle.argtypes = [w.DWORD]
            kernel.GetStdHandle.restype = w.HANDLE
            kernel.GetConsoleMode.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
            kernel.GetConsoleMode.restype = w.BOOL
            def modes():
                result = []
                for standard in (0xFFFFFFF6, 0xFFFFFFF5):
                    value = w.DWORD()
                    if not kernel.GetConsoleMode(kernel.GetStdHandle(standard), ctypes.byref(value)):
                        raise OSError(ctypes.get_last_error(), "GetConsoleMode failed")
                    result.append(value.value)
                return result
            before = modes()
            result = main(["--demo", "--ascii", "--no-mouse", "--state-dir", {str(root / 'state')!r}])
            origins = {{name: str(getattr(module, "__file__", "")) for name, module in sys.modules.items() if name == "hwinfo_term" or name.startswith("hwinfo_term.")}}
            report = {{"exit_code": result, "before": before, "after": modes(), "size": list(os.get_terminal_size()), "version": hwinfo_term.__version__, "origins": origins, "python": sys.version.split()[0], "executable": sys.executable}}
            Path({str(result_path)!r}).write_text(json.dumps(report), encoding="utf-8")
            print("HWINFOTERM_PORTABLE_CONSOLE_DONE", flush=True)
            raise SystemExit(result)
        ''')
        child.write_text(script, encoding="utf-8")
        console = harness.PseudoConsole([str(executable), "-I", str(child)], str(root), environment=environment)
        try:
            console.wait_for("SIMULATED")
            console.send("8")
            console.wait_for("CARDS")
            console.resize(68, 18)
            console.send("\x10")
            console.wait_for("COMMAND PALETTE")
            console.send("\x03")
            console.wait_for("HWINFOTERM_PORTABLE_CONSOLE_DONE")
            if console.wait() != 0:
                raise ValueError("Packaged console did not exit successfully")
            report = json.loads(result_path.read_text(encoding="utf-8"))
            if hashlib.sha256(frozen.read_bytes()).hexdigest() != application_hash:
                raise ValueError("Frozen application changed during native console qualification")
            canonical = lambda path: os.path.normcase(os.path.realpath(path))
            prefix = canonical(frozen) + os.sep
            origins = report["origins"]
            if not origins or any(not canonical(path).startswith(prefix) for path in origins.values()):
                raise ValueError("Packaged console imported application code outside the qualified zipapp")
        except AssertionError as exc:
            raise ValueError(str(exc)) from exc
        finally:
            console.close()
    if report["exit_code"] != 0 or report["before"] != report["after"] or report["size"] != [68, 18]:
        raise ValueError("Packaged console resize or restoration contract failed")
    if not os.path.samefile(report["executable"], executable):
        raise ValueError("Packaged console used a different interpreter")
    if hashlib.sha256(executable.read_bytes()).hexdigest() != interpreter_hash:
        raise ValueError("Native interpreter changed during console qualification")
    if "hwinfo_term.windows_input" not in origins:
        raise ValueError("Packaged console did not exercise the Windows input backend")
    return {
        "result": "pass",
        "application_sha256": application_hash,
        "version": report["version"],
        "python": report["python"],
        "interpreter_sha256": interpreter_hash,
        "loaded_application_modules": sorted(origins),
        "terminal_restored": True,
        "resized_to": report["size"],
        "operations": ["dashboard", "cards", "resize", "command_palette", "dialog_ctrl_c_exit"],
        "manual_windows_terminal_qualified": False,
        "live_hwinfo_qualified": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path, help="path to the extracted hwinfo-term.pyz")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    try:
        report = qualify(args.application)
        rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(rendered, encoding="utf-8")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Portable console qualification failed: {exc}\n")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
