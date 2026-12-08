#!/usr/bin/env python3
"""Compare real POSIX-PTY dashboard work against a deterministic sensor source.

This is a bounded performance experiment, not a hardware or Windows benchmark.
Run the same script against two clean --repo worktrees to compare revisions.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import math
import os
import platform
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


def source_identity(repo: Path) -> dict:
    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(repo), *arguments], text=True).strip()

    digest = hashlib.sha256()
    modules = {}
    for path in sorted((repo / "src").rglob("*.py")):
        name, data = path.relative_to(repo).as_posix(), path.read_bytes()
        digest.update(name.encode() + b"\0" + data + b"\0")
        modules[name] = hashlib.sha256(data).hexdigest()
    return {
        "revision": git("rev-parse", "HEAD"),
        "source_tree": git("rev-parse", "HEAD:src"),
        "source_sha256": digest.hexdigest(),
        "module_sha256": modules,
        "source_dirty": bool(git("status", "--porcelain", "--untracked-files=all", "--", "src")),
    }


def run_child(args) -> int:
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Reading, Snapshot
    from hwinfo_term.terminal import Canvas
    from hwinfo_term.tui import TUIApp

    counters = {"frames": 0, "snapshot_calls": 0, "provider_updates": 0, "notifications": 0,
                "canvas_diff_cpu_seconds": 0.0}
    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(pinned=[f"bench:{index}" for index in range(min(8, args.readings))],
                  history_keys=[f"bench:{index}" for index in range(min(6, args.readings))], history_initialized=True,
                  cards_keys=[f"bench:{index}" for index in range(min(8, args.readings))], cards_initialized=True)
    app = TUIApp(Path(args.state), config, demo=True, colour_mode="mono")
    original_snapshot = app.store.snapshot

    def counted_snapshot():
        counters["snapshot_calls"] += 1
        return original_snapshot()

    app.store.snapshot = counted_snapshot
    original_render = Canvas.render

    def counted_render(self, *values, **kwargs):
        started = time.process_time()
        result = original_render(self, *values, **kwargs)
        counters["frames"] += 1
        counters["canvas_diff_cpu_seconds"] += time.process_time() - started
        return result

    Canvas.render = counted_render
    ui_callback = app.reader.on_update
    counters["ui_notification_registered"] = ui_callback is not None

    def notify():
        counters["notifications"] += 1
        if ui_callback is not None:
            ui_callback()

    class SyntheticSource:
        def __init__(self):
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self.run, daemon=True, name="benchmark-source")

        def start(self):
            self.thread.start()

        def stop(self):
            self.stop_event.set()
            self.thread.join(2.0)

        def run(self):
            sequence = 0
            while not self.stop_event.is_set():
                sequence += 1
                readings = {
                    f"bench:{index}": Reading(f"bench:{index}", index // 20, 0, index,
                                               f"CPU Test Device {index // 20}", f"Core {index} temperature",
                                               "°C", "temperature", float(35 + (index + sequence) % 60),
                                               20.0, 95.0, 52.5)
                    for index in range(args.readings)
                }
                app.store.ingest(Snapshot(sequence, readings))
                counters["provider_updates"] += 1
                # Both revisions receive the same source notifications. The
                # old frame loop does not register a UI observer; the new one
                # consumes these notifications to invalidate its frame.
                app.store.notify_update(notify)
                self.stop_event.wait(None if args.mode == "frozen" else .75)

    app.reader = SyntheticSource()
    wall_start, cpu_start = time.monotonic(), time.process_time()
    result = app.run()
    counters.update(wall_seconds=time.monotonic() - wall_start, cpu_seconds=time.process_time() - cpu_start,
                    exit=result, mode=args.mode)
    Path(args.report).write_text(json.dumps(counters, indent=2) + "\n", encoding="utf-8")
    return result


def run_parent(args) -> int:
    import fcntl
    import pty
    import select
    import struct
    import termios

    repo = args.repo.resolve()
    identity = source_identity(repo)
    script_digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    args.output.mkdir(parents=True, exist_ok=True)
    for mode in ("frozen", "active"):
        with tempfile.TemporaryDirectory(prefix="hwinfo-redraw-") as state:
            master, slave = pty.openpty()
            original = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", args.rows, args.columns, 0, 0))
            report_path = args.output.resolve() / f"{args.label}-{mode}.json"
            child_report = Path(state) / "result.json"
            command = [sys.executable, str(Path(__file__).resolve()), "--child", "--mode", mode,
                       "--state", state, "--report", str(child_report), "--readings", str(args.readings)]
            environment = dict(os.environ, PYTHONPATH=str(repo / "src"), PYTHONDONTWRITEBYTECODE="1")
            process = subprocess.Popen(command, stdin=slave, stdout=slave, stderr=slave,
                                       env=environment, start_new_session=True)
            tail = bytearray()
            output_bytes = 0
            traceback_seen = False
            started = time.monotonic()
            actions = [(args.seconds, b"2"), (args.seconds * 2, b"8"), (args.seconds * 3, b"q")]

            def read_output():
                nonlocal output_bytes, traceback_seen
                chunk = os.read(master, 65_536)
                output_bytes += len(chunk)
                tail.extend(chunk)
                traceback_seen |= b"Traceback" in tail
                del tail[:-65_536]

            try:
                while process.poll() is None and time.monotonic() - started < args.seconds * 3 + 5:
                    elapsed = time.monotonic() - started
                    if actions and elapsed >= actions[0][0]:
                        os.write(master, actions.pop(0)[1])
                    if select.select([master], [], [], .03)[0]:
                        read_output()
                process.wait(timeout=2.0)
                while select.select([master], [], [], 0)[0]:
                    read_output()
                if process.returncode != 0 or traceback_seen:
                    raise RuntimeError(f"{mode} PTY process failed: {tail[-3000:].decode(errors='replace')}")
                if termios.tcgetattr(slave) != original:
                    raise RuntimeError(f"{mode} process did not restore its terminal state")
                report = json.loads(child_report.read_text(encoding="utf-8"))
                if report["provider_updates"] != report["notifications"]:
                    raise RuntimeError("provider update and notification counts diverged")
                if source_identity(repo) != identity:
                    raise RuntimeError("source worktree changed during the benchmark")
                report.update(source=identity, script_sha256=script_digest, python=platform.python_version(),
                              platform=platform.platform(), captured_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                              terminal_bytes=output_bytes, terminal_restored=True,
                              screen={"columns": args.columns, "rows": args.rows}, readings=args.readings,
                              poll_seconds=.75, seconds_per_view=args.seconds,
                              views=["dashboard", "sensors", "cards"], synthetic=True)
                report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                print(json.dumps({"report": str(report_path), "revision": identity["revision"],
                                  **{key: report[key] for key in ("mode", "frames", "snapshot_calls", "provider_updates",
                                                                 "notifications", "cpu_seconds", "wall_seconds", "terminal_restored")}}), flush=True)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                os.close(master)
                os.close(slave)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help="Worktree containing the source revision to measure")
    parser.add_argument("--output", type=Path, help="Directory for frozen/active JSON evidence (required)")
    parser.add_argument("--label", default="current", help="Filename prefix; use before and after for a comparison")
    parser.add_argument("--seconds", type=float, default=6.0, help="Seconds per view, from 1 to 30 (default: 6)")
    parser.add_argument("--readings", type=int, default=1000, help="Synthetic reading count, from 1 to 10000")
    parser.add_argument("--columns", type=int, default=160)
    parser.add_argument("--rows", type=int, default=50)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    for option in ("mode", "state", "report"):
        parser.add_argument(f"--{option}", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        return run_child(args)
    if os.name != "posix":
        parser.error("this qualification uses a POSIX pseudo-terminal; Windows performance needs a native measurement")
    if args.output is None:
        parser.error("--output is required")
    if not args.label or any(not (char.isascii() and (char.isalnum() or char in "-_")) for char in args.label):
        parser.error("--label must contain only ASCII letters, digits, hyphens, or underscores")
    if not math.isfinite(args.seconds) or not 1 <= args.seconds <= 30:
        parser.error("--seconds must be between 1 and 30")
    if not 1 <= args.readings <= 10_000 or not 40 <= args.columns <= 250 or not 10 <= args.rows <= 100:
        parser.error("require 1–10000 readings, 40–250 columns, and 10–100 rows")
    return run_parent(args)


if __name__ == "__main__":
    raise SystemExit(main())
