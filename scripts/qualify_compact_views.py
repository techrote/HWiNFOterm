"""Qualify minimum-size Cards/Recent/History through a real POSIX PTY.

Every source is synthetic. The live case checks live UI styling using an
injected reader; it does not establish HWiNFO hardware compatibility. Replay
uses a real session file and ReplayThread. Saved cell grids are captured after
the ordinary TUI frame renderer writes to the terminal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _worker(mode: str, state: Path, report: Path) -> int:
    import copy
    import threading

    sys.path.insert(0, str(ROOT / "src"))
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Reading, Snapshot
    from hwinfo_term.sessions import SessionWriter
    from hwinfo_term.tui import TUIApp

    keys = [f"fixture:{index:02}" for index in range(8)]

    def snapshot(sequence):
        return Snapshot(sequence, {key: Reading(key, 1, 0, index, "Synthetic qualification fixture",
                                               f"Fixture CPU {index}", "°C", "temperature", 40.0 + index + sequence % 4,
                                               None, None, None) for index, key in enumerate(keys)})

    slots = keys + ["missing:fixture"]
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(cards_keys=slots.copy(), cards_initialized=True, history_keys=slots.copy(), history_initialized=True,
                  colour_mode="mono", history_groups=[{"name": "Cooling", "metrics": slots.copy()}], active_history_group="Cooling")
    if mode == "replay":
        recording = state / "recording.jsonl"
        with SessionWriter(recording, "simulated-demo", .25, 5.0, created_at=1_700_000_000.0) as writer:
            for sequence in range(8):
                if sequence == 2:
                    writer.error("Synthetic qualification interruption", .375, 1_700_000_000.375)
                writer.snapshot(snapshot(sequence), sequence * .25, 1_700_000_000.0 + sequence * .25, "demo", True)
            writer.finish(1.75, "samples")
        app = TUIApp(state, config, replay_path=recording, replay_speed=100.0)
    else:
        app = TUIApp(state, config, demo=mode == "demo")

        class FixtureReader:
            def __init__(self):
                self.stopped = threading.Event()
                self.thread = threading.Thread(target=self.run, daemon=True)

            def run(self):
                sequence = 0
                while not self.stopped.is_set():
                    if sequence == 2:
                        app.store.source_error("Synthetic qualification interruption")
                    app.store.ingest(snapshot(sequence))
                    app.store.notify_update(app._source_updated.set)
                    sequence += 1
                    if sequence >= 3:
                        self.stopped.wait(.25)

            def start(self):
                self.thread.start()

            def stop(self):
                self.stopped.set()
                self.thread.join(2.0)

        app.reader = FixtureReader()
    app.view, app.cards_selected_index, app.selected_sensor = "cards", 0, keys[0]
    render = app._render_frame
    frames = {}

    def capture(width, height, records, status):
        render(width, height, records, status)
        if app.view in {"cards", "recent", "history"} and records and app.overlay is None:
            hidden = bool(app.config.get("chrome_hidden"))
            name = f"{app.view}:{app.selected_sensor}:{'hidden' if hidden else 'full'}"
            if app.view == "history":
                name += f":{app.config.get('history_x_axis', 'samples')}:{app.config.get('history_chart_seconds', 60)}"
            frames[name] = {
                "view": app.view, "selected": app.selected_sensor, "chrome_hidden": hidden,
                "history_axis": app.config.get("history_x_axis", "samples"), "history_chart_seconds": app.config.get("history_chart_seconds", 60),
                "source_state": status.state, "rows": ["".join(cell.char for cell in row).rstrip() for row in app.previous_frame],
                "hits_within_terminal": all(0 <= hit.x and hit.x + hit.width <= width and
                                             0 <= hit.y and hit.y + hit.height <= height for hit in app.hits),
            }
            _write_json(report, frames)

    app._render_frame = capture
    return app.run()


def qualify(output: Path) -> dict[str, object]:
    import fcntl
    import pty
    import select
    import struct
    import termios

    def identity():
        return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((ROOT / "src" / "hwinfo_term").glob("*.py"))}

    modules = identity()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True).strip())
    result = {"source_commit": commit, "source_dirty": dirty, "module_sha256": modules,
              "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "synthetic": True,
              "live_hwinfo_qualified": False, "platform": sys.platform, "python": sys.version.split()[0],
              "terminal_columns": 40, "terminal_rows": 10, "cases": [], "failures": []}
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm-compact-") as temporary:
        for mode in ("live", "demo", "replay"):
            state = Path(temporary) / mode
            state.mkdir()
            frames_path = state / "frames.json"
            master, slave = pty.openpty()
            original = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 40, 0, 0))
            environment = dict(os.environ, TERM="xterm-256color", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
            process = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), "--worker", mode,
                                        "--state", str(state), "--output", str(frames_path)],
                                       stdin=slave, stdout=slave, stderr=slave, env=environment, start_new_session=True)
            tail, output_bytes = b"", 0
            frames = {}

            def drain():
                nonlocal tail, output_bytes, frames
                ready, _, _ = select.select([master], [], [], .05)
                if ready:
                    data = os.read(master, 65536)
                    output_bytes += len(data)
                    tail = (tail + data)[-65536:]
                if frames_path.exists():
                    frames = json.loads(frames_path.read_text(encoding="utf-8"))

            actions = [(b"", "cards:fixture:00:full"), (b"\x1b[F", "cards:missing:fixture:full"),
                       (b"\x1b[H7", "recent:fixture:00:full"), (b"\x1b[F", "recent:missing:fixture:full"),
                       (b"\x1bOQ", "recent:missing:fixture:hidden"), (b"\x1b[H", "recent:fixture:00:hidden"),
                       (b"8", "cards:fixture:00:hidden"), (b"\x1b[F", "cards:missing:fixture:hidden"),
                       (b"\x1b[H3", "history:fixture:00:hidden:samples:60"),
                       (b"z{", "history:fixture:00:hidden:time:30"), (b"}", "history:fixture:00:hidden:time:60"),
                       (b"z\x1bOQ", "history:fixture:00:full:samples:60"),
                       (b"z{", "history:fixture:00:full:time:30"), (b"}", "history:fixture:00:full:time:60"),
                       (b"8\x1b[F3", "history:missing:fixture:full:time:60"),
                       (b"\x1bOQ", "history:missing:fixture:hidden:time:60")]
            try:
                for action, expected in actions:
                    if action:
                        os.write(master, action)
                    deadline = time.monotonic() + 3.0
                    while expected not in frames and process.poll() is None and time.monotonic() < deadline:
                        drain()
                    if expected not in frames:
                        result["failures"].append(f"{mode}: frame not reached: {expected}")
                        break
                os.write(master, b"q")
                deadline = time.monotonic() + 3.0
                while process.poll() is None and time.monotonic() < deadline:
                    drain()
                if process.poll() is None:
                    process.terminate()
                    process.wait(2.0)
                    result["failures"].append(f"{mode}: did not quit")
                restored = termios.tcgetattr(slave) == original
                if process.returncode != 0 or not restored:
                    result["failures"].append(f"{mode}: failed exit or terminal restoration")
                for name, frame in frames.items():
                    text = "\n".join(frame["rows"])
                    if "Resize the terminal" in text or not frame["hits_within_terminal"]:
                        result["failures"].append(f"{mode}/{name}: unreadable or out-of-bounds frame")
                    expected_value = "MISSING" if frame["selected"] == "missing:fixture" else "°C"
                    if expected_value not in text:
                        result["failures"].append(f"{mode}/{name}: value/quality missing")
                    expected_label = "missing:fixture" if frame["selected"] == "missing:fixture" else "Fixture CPU 0"
                    if expected_label not in text:
                        result["failures"].append(f"{mode}/{name}: selected reading label missing")
                    marker = {"live": "SM2", "demo": "DEMO" if frame["chrome_hidden"] else "SIMULATED DATA", "replay": "REPLAY"}[mode]
                    if marker not in frame["rows"][0]:
                        result["failures"].append(f"{mode}/{name}: source provenance missing")
                    if frame["view"] == "history" and frame["selected"] == "fixture:00":
                        if "!" not in frame["rows"][8 if frame["chrome_hidden"] else 6]:
                            result["failures"].append(f"{mode}/{name}: retained interruption marker missing")
                        if frame["history_axis"] == "time":
                            seconds = frame["history_chart_seconds"]
                            window = f"{seconds / 60:g}m" if seconds >= 60 else f"{seconds}s"
                            if f"Time {window}" not in text:
                                result["failures"].append(f"{mode}/{name}: elapsed-time window label missing")
                result["cases"].append({"source_mode": mode, "exit_code": process.returncode,
                                        "terminal_restored": restored, "output_bytes": output_bytes, "frames": frames})
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(2.0)
                os.close(master)
                os.close(slave)
    if identity() != modules:
        result["failures"].append("Source changed during qualification")
    result["result"] = "pass" if not result["failures"] else "fail"
    output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(output, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--worker", choices=("live", "demo", "replay"), help=argparse.SUPPRESS)
    parser.add_argument("--state", type=Path, help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    if arguments.worker:
        return _worker(arguments.worker, arguments.state, arguments.output)
    if os.name != "posix":
        parser.error("this qualification uses a POSIX PTY; use the Windows ConPTY qualification on Windows")
    result = qualify(arguments.output)
    print(json.dumps({"result": result["result"], "cases": len(result["cases"]), "failures": result["failures"]}))
    return int(bool(result["failures"]))


if __name__ == "__main__":
    raise SystemExit(main())
