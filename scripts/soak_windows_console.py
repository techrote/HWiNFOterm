"""Drive an exact packaged application under a real Windows ConPTY load.

The provider is a synthetic, bounded fixture. This checks native console input,
resize, resource bounds and restoration; it does not establish live HWiNFO or
manual Windows Terminal acceptance. Use a longer --seconds for an optional
endurance run. The ordinary bundle gate uses a short load qualification.

Native counter definitions:
https://learn.microsoft.com/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex
https://learn.microsoft.com/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo
https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesshandlecount
"""

from __future__ import annotations

import argparse
import ctypes as ct
import hashlib
import importlib.util
import inspect
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MAX_APPLICATION_BYTES = 64 * 1024 * 1024


class ProcessMemoryCounters(ct.Structure):
    _fields_ = [("cb", ct.c_uint32), ("PageFaultCount", ct.c_uint32)] + [
        (name, ct.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage", "PrivateUsage",
        )
    ]


def _resource_reader(kernel, process):
    from ctypes import wintypes as w

    kernel.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ct.POINTER(ProcessMemoryCounters), w.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = w.BOOL
    kernel.GetProcessHandleCount.argtypes = [w.HANDLE, ct.POINTER(w.DWORD)]
    kernel.GetProcessHandleCount.restype = w.BOOL

    def sample():
        memory = ProcessMemoryCounters()
        memory.cb = ct.sizeof(memory)
        handles = w.DWORD()
        if not kernel.K32GetProcessMemoryInfo(process, ct.byref(memory), ct.sizeof(memory)):
            raise OSError(ct.get_last_error(), "K32GetProcessMemoryInfo failed")
        if not kernel.GetProcessHandleCount(process, ct.byref(handles)):
            raise OSError(ct.get_last_error(), "GetProcessHandleCount failed")
        return {"working_set_bytes": memory.WorkingSetSize, "private_commit_bytes": memory.PrivateUsage,
                "process_peak_working_set_bytes": memory.PeakWorkingSetSize,
                "process_peak_private_commit_bytes": memory.PeakPagefileUsage, "handles": handles.value}

    return sample


def _worker(application, state, progress_path, result_path, sensors):
    # This self-contained function is copied into a console-bound child driver.
    # No application code or fixture package is imported from the source tree.
    import copy
    import ctypes
    import json
    import math
    import os
    import sys
    import threading
    import time
    import traceback
    from collections import Counter
    from ctypes import wintypes as w
    from pathlib import Path

    sys.path.insert(0, application)
    import hwinfo_term
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Reading, Snapshot
    from hwinfo_term.model import DemoThread
    from hwinfo_term.tui import TUIApp

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [w.DWORD]
    kernel.GetStdHandle.restype = w.HANDLE
    kernel.GetConsoleMode.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.GetConsoleMode.restype = w.BOOL

    def modes():
        values = []
        for standard in (0xFFFFFFF6, 0xFFFFFFF5, 0xFFFFFFF4):
            value = w.DWORD()
            if not kernel.GetConsoleMode(kernel.GetStdHandle(standard), ctypes.byref(value)):
                raise OSError(ctypes.get_last_error(), "GetConsoleMode failed")
            values.append(value.value)
        return values

    def write(path, data):
        path = Path(path)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
        temporary.replace(path)

    keys = [f"load:{index:06}" for index in range(sensors)]
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(poll_interval=.25, history_seconds=900, colour_mode="16", ascii=True,
                  pinned=keys[:12], history_keys=keys[:48], cards_keys=keys[:36],
                  history_initialized=True, cards_initialized=True)
    config["watches"] = [{"id": "load-watch", "sensor": keys[0], "label": "Synthetic load",
                           "above": 75.0, "below": 60.0, "duration": 2.0, "direction": "above",
                           "enabled": True, "active": False, "since": None, "unit": "%", "kind": "usage"}]
    app = TUIApp(Path(state), config, demo=True)
    frames, inputs, overlays = Counter(), Counter(), set()
    pointer_bounds = [True]
    original_render, original_event = app._render_frame, app._handle_event

    def render(width, height, records, status):
        original_render(width, height, records, status)
        frames[app.view] += 1
        if app.overlay:
            overlays.add(app.overlay)
        pointer_bounds[0] &= all(0 <= hit.x and 0 <= hit.y and hit.width > 0 and hit.height > 0
                                 and hit.x + hit.width <= width and hit.y + hit.height <= height for hit in app.hits)

    def event(item):
        inputs[item.key if item.kind == "key" else item.kind] += 1
        original_event(item)

    app._render_frame, app._handle_event = render, event
    started = time.monotonic()
    reader_errors = []

    def state_document(polls):
        with app.store.lock:
            status = app.store.source_status()
            return {"elapsed_seconds": time.monotonic() - started, "polls": polls,
                    "samples": status.sample_count, "interruptions": status.interruption_count,
                    "records": len(app.store.records), "history_samples": app.store.history_sample_count,
                    "history_budget": app.store.max_history_samples,
                    "retired_records": app.store.retired_record_count, "retired_budget": app.store.max_retired_records,
                    "threads": len(threading.enumerate()), "source_state": status.state,
                    "notification_error": status.notification_error, "configuration_error": app.save_error,
                    "watch_events": len(app.config.get("events", []))}

    class LoadReader(DemoThread):
        polls = 0

        def _run(self):
            try:
                while not self.stop_event.is_set():
                    self._wake_event.clear()
                    if self.stop_event.is_set():
                        break
                    self.polls += 1
                    rows = {}
                    for index, original_key in enumerate(keys):
                        key = f"churn:{self.polls // 40}:{index}" if index >= max(48, sensors - 32) else original_key
                        kind, unit, scale = (("usage", "%", 50), ("temperature", "C", 35),
                                             ("fan", "RPM", 900), ("power", "W", 80))[index % 4]
                        value = scale * (1.1 + math.sin(self.polls / 15 + index / 7))
                        if self.polls % 31 == 0 and index % 9 == 0:
                            value = None
                        rows[key] = Reading(key, index // 16, 0, index, f"Synthetic device {index // 16}",
                                            f"Reading {index} 温度", unit, kind, value, None, None, None)
                    with self.store.lock:
                        if self.stop_event.is_set():
                            break
                        if self.polls % 40 == 0:
                            self.store.source_error("SYNTHETIC LOAD: source interruption")
                        else:
                            self.store.ingest(Snapshot(self.polls, rows))
                    self.store.notify_update(self.on_update)
                    if self.polls % 4 == 0:
                        write(progress_path, state_document(self.polls))
                    self._wake_event.wait(.25)
            except BaseException:
                reader_errors.append(traceback.format_exc())

    app.reader = LoadReader(app.store, .25, on_update=app._source_updated.set)
    before = modes()
    code = app.run()
    after = modes()
    origins = {name: str(getattr(module, "__file__", "")) for name, module in sys.modules.items()
               if name == "hwinfo_term" or name.startswith("hwinfo_term.")}
    result = {"exit_code": code, "before_modes": before, "after_modes": after,
              "python": sys.version.split()[0], "executable": sys.executable,
              "version": hwinfo_term.__version__, "origins": origins,
              "frames_by_view": dict(frames), "input_events": dict(inputs), "overlays": sorted(overlays),
              "pointer_bounds_valid": pointer_bounds[0], "reader_errors": reader_errors,
              "worker_stopped": not app.reader.thread.is_alive(),
              "final": state_document(app.reader.polls)}
    write(result_path, result)
    raise SystemExit(code)


def _validate_options(seconds: float, sensors: int) -> None:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 5 <= seconds <= 7200 or not math.isfinite(seconds):
        raise ValueError("Native console duration must be between 5 and 7200 finite seconds")
    if type(sensors) is not int or not 4 <= sensors <= 10_000:
        raise ValueError("Synthetic catalogue must contain between 4 and 10000 readings")


def qualify(application: Path, *, python_executable: Path | None = None,
            environment: dict[str, str] | None = None, seconds: float = 60.0,
            sensors: int = 1000) -> dict[str, object]:
    _validate_options(seconds, sensors)
    if os.name != "nt":
        raise ValueError("Native console load qualification requires Windows")
    application = application.resolve()
    executable = (python_executable or Path(sys.executable)).resolve()
    with application.open("rb") as stream:
        contents = stream.read(MAX_APPLICATION_BYTES + 1)
    if len(contents) > MAX_APPLICATION_BYTES:
        raise ValueError("Application exceeds the 64 MiB load-qualification bound")
    digest = hashlib.sha256(contents).hexdigest()
    spec = importlib.util.spec_from_file_location("load_conpty", ROOT / "tests/windows_conpty.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    report = {"result": "running", "synthetic": True, "requested_seconds": seconds, "sensors": sensors,
              "application_sha256": digest, "interpreter_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
              "harness_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
              "conpty_harness_sha256": hashlib.sha256((ROOT / "tests/windows_conpty.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
              "live_hwinfo_qualified": False, "manual_windows_terminal_qualified": False,
              "resource_limits": {"process_peak_private_commit_bytes": 512 * 1024**2, "sampled_handles": 256},
              "actions": 0, "resizes": 0, "resource_samples": [], "failures": []}
    actions = [("sensors", "2"), ("page", "\x1b[6~"), ("recent", "7"), ("cards", "8"),
               ("last", "\x1b[F"), ("first", "\x1b[H"), ("history", "3"), ("axis", "z"),
               ("zoom", "}"), ("alerts", "4"), ("theme", "5"), ("source", "6"), ("help", "?"),
               ("commands", "\x10"), ("cancel", "\x1b"), ("settings", "\x1bOR"), ("cancel", "\x1b"),
               ("hide", "\x1bOQ"), ("show", "\x1bOQ"), ("dashboard", "1")]
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm native load ") as temporary:
        root = Path(temporary)
        frozen = root / "exact application 温度.pyz"
        frozen.write_bytes(contents)
        progress, result = root / "progress.json", root / "result.json"
        child = root / "driver.py"
        child.write_text(harness.CONSOLE_STDIO_BOOTSTRAP + "\n" + inspect.getsource(_worker) +
                         f"\n_worker({str(frozen)!r}, {str(root / 'state')!r}, {str(progress)!r}, {str(result)!r}, {sensors!r})\n", encoding="utf-8")
        console = harness.PseudoConsole([str(executable), "-I", str(child)], str(root), environment=environment)
        try:
            read_resources = _resource_reader(console.kernel, console.process)
            console.wait_for("SIMULATED")
            started = time.monotonic()
            next_action = next_sample = started
            while time.monotonic() - started < seconds:
                now = time.monotonic()
                if console.kernel.WaitForSingleObject(console.process, 0) == 0:
                    raise ValueError("Native load child exited before the requested duration; output tail: "
                                     + bytes(console.output[-3000:]).decode("utf-8", errors="replace"))
                if now >= next_action:
                    index = report["actions"]
                    console.send(actions[index % len(actions)][1])
                    report["actions"] += 1
                    if index % 8 == 7:
                        console.resize(*((40, 10), (68, 18), (120, 40), (160, 50))[report["resizes"] % 4])
                        report["resizes"] += 1
                    next_action = now + .8
                if now >= next_sample:
                    sample = {"elapsed_seconds": now - started, **read_resources()}
                    if progress.exists():
                        sample["worker"] = json.loads(progress.read_text(encoding="utf-8"))
                    report["resource_samples"].append(sample)
                    if sample["process_peak_private_commit_bytes"] > 512 * 1024**2 or sample["handles"] > 256:
                        raise ValueError("Native load exceeded its 512 MiB lifetime private-commit or 256 sampled-handle ceiling")
                    next_sample = now + 5.0
                time.sleep(.05)
            report["elapsed_seconds"] = time.monotonic() - started
            last = {"elapsed_seconds": report["elapsed_seconds"], **read_resources()}
            if progress.exists():
                last["worker"] = json.loads(progress.read_text(encoding="utf-8"))
            report["resource_samples"].append(last)
            if last["process_peak_private_commit_bytes"] > 512 * 1024**2 or last["handles"] > 256:
                raise ValueError("Final native resource sample exceeded the declared bounds")
            # Completion uses process/file state; the host's bounded output
            # buffer may have filled during a deliberately long session.
            console.send("\x03")
            if console.wait(timeout=15.0) != 0:
                raise ValueError("Native load child did not exit successfully")
            child_report = json.loads(result.read_text(encoding="utf-8"))
            if hashlib.sha256(frozen.read_bytes()).hexdigest() != digest:
                raise ValueError("Frozen application changed during native qualification")
        except (AssertionError, OSError, ValueError) as exc:
            report["failures"].append(str(exc))
            raise ValueError(json.dumps(report, ensure_ascii=True)) from exc
        finally:
            console.close()
    final = child_report["final"]
    observations = [sample["worker"] for sample in report["resource_samples"] if "worker" in sample] + [final]
    if child_report["exit_code"] != 0 or child_report["before_modes"] != child_report["after_modes"]:
        raise ValueError("Native load did not restore every console mode")
    if child_report["reader_errors"] or not child_report["worker_stopped"] or not child_report["pointer_bounds_valid"]:
        raise ValueError("Native fixture reader cleanup or rendered pointer bounds failed")
    for sample in observations:
        if (sample["history_samples"] > sample["history_budget"] or sample["retired_records"] > sample["retired_budget"]
                or sample["records"] > sensors + sample["retired_budget"] or sample["threads"] > 8
                or sample["notification_error"] or sample["configuration_error"] or sample["watch_events"] > 256):
            raise ValueError("Native load violated an application resource/notification/persistence bound")
    if final["samples"] < max(2, int(seconds)) or (seconds >= 20 and final["interruptions"] < 1):
        raise ValueError("Native load did not sustain fresh observations and source interruptions")
    if seconds >= 20 and not {"dashboard", "sensors", "recent", "cards", "history", "alerts", "theme", "source", "help"}.issubset(child_report["frames_by_view"]):
        raise ValueError("Native keyboard input did not reach every requested view")
    if seconds >= 20 and (not {"palette", "settings"}.issubset(child_report["overlays"])
                           or child_report["input_events"].get("f2", 0) < 2 or child_report["input_events"].get("f3", 0) < 1):
        raise ValueError("Native input did not complete the command, settings and header-control workflow")
    canonical = lambda path: os.path.normcase(os.path.realpath(path))
    prefix = canonical(frozen) + os.sep
    if not os.path.samefile(child_report["executable"], executable):
        raise ValueError("Native load used a different interpreter")
    if hashlib.sha256(executable.read_bytes()).hexdigest() != report["interpreter_sha256"]:
        raise ValueError("Native interpreter changed during qualification")
    if "hwinfo_term.windows_input" not in child_report["origins"] or any(not canonical(path).startswith(prefix) for path in child_report["origins"].values()):
        raise ValueError("Native load imported application modules outside the frozen exact zipapp")
    report.update(result="pass", python=child_report["python"], version=child_report["version"],
                  terminal_restored=True, worker_stopped=True, loaded_application_modules=sorted(child_report["origins"]),
                  frames_by_view=child_report["frames_by_view"], input_events=child_report["input_events"],
                  overlays=child_report["overlays"], pointer_bounds_valid=True, final=final,
                  peak_working_set_bytes=max(sample["process_peak_working_set_bytes"] for sample in report["resource_samples"]),
                  peak_private_commit_bytes=max(sample["process_peak_private_commit_bytes"] for sample in report["resource_samples"]),
                  maximum_sampled_handles=max(sample["handles"] for sample in report["resource_samples"]))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path)
    parser.add_argument("--python", type=Path, dest="python_executable")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--sensors", type=int, default=1000)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        report = qualify(args.application, python_executable=args.python_executable, seconds=args.seconds, sensors=args.sensors)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Native console load qualification failed: {exc}\n")
    rendered = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
