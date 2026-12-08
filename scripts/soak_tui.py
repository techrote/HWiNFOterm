"""Exercise the real POSIX terminal loop with a bounded synthetic sensor load.

This is a qualification harness, not a live HWiNFO compatibility test. It freezes
the application source in a temporary directory, drives keyboard/mouse/resize
events through a real PTY, monitors Linux resource bounds, and verifies terminal
restoration. Use --seconds for either a quick smoke or an endurance session.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def _worker(source: Path, state: Path, stats_path: Path, sensors: int, colour: str,
            outage_every: int, missing_every: int) -> int:
    import copy
    import threading

    sys.path.insert(0, str(source / "src"))
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Reading, Snapshot
    from hwinfo_term.model import DemoThread
    from hwinfo_term.tui import TUIApp

    config = copy.deepcopy(DEFAULT_CONFIG)
    keys = [f"load:{index:06d}" for index in range(sensors)]
    config.update(poll_interval=0.25, history_seconds=900, colour_mode=colour,
                  pinned=keys[:12], history_keys=keys[:48], history_initialized=True,
                  cards_keys=keys[:36], cards_initialized=True, history_show_averages=True)
    config["watches"] = [
        {"id": "soak-usage", "sensor": keys[0], "label": "Synthetic usage", "unit": "%", "kind": "usage",
         "above": 75.0, "below": 60.0, "duration": 2.0, "direction": "above", "enabled": True, "active": False, "since": None},
        {"id": "soak-fan", "sensor": keys[2], "label": "Synthetic fan", "unit": "RPM", "kind": "fan",
         "above": 500.0, "below": 250.0, "duration": 1.0, "direction": "below", "enabled": True, "active": False, "since": None},
    ]
    app = TUIApp(state, config, demo=True)
    started = time.monotonic()

    class LoadReader(DemoThread):
        def _run(self):
            sequence = 0
            while not self.stop_event.is_set():
                self._wake_event.clear()
                sequence += 1
                if sequence % outage_every == 0:
                    self.store.source_error("SYNTHETIC SOAK: injected source interruption")
                else:
                    readings = {}
                    for index, original_key in enumerate(keys):
                        # A small tail changes identity to exercise retired
                        # metadata bounds without moving the displayed cards.
                        key = f"churn:{sequence // 40}:{index}" if index >= max(48, sensors - 32) else original_key
                        kind, unit, scale = (("usage", "%", 50), ("temperature", "°C", 35),
                                             ("fan", "RPM", 900), ("power", "W", 80))[index % 4]
                        value = scale * (1.1 + math.sin(sequence / 15 + index / 7))
                        if sequence % missing_every == 0 and index % 9 == 0:
                            value = None
                        readings[key] = Reading(key, index // 16, 0, index,
                                                f"Synthetic device {index // 16}", f"Reading {index} 温度",
                                                unit, kind, value, None, None, None)
                    self.store.ingest(Snapshot(sequence, readings))
                self.store.notify_update(self.on_update)
                if sequence % 20 == 0:
                    rows, status = self.store.snapshot()
                    document = {
                        "elapsed_seconds": time.monotonic() - started, "polls": sequence,
                        "samples": status.sample_count, "interruptions": status.interruption_count,
                        "records": len(rows), "history_samples": self.store.history_sample_count,
                        "history_budget": self.store.max_history_samples,
                        "retired_records": self.store.retired_record_count,
                        "retired_budget": self.store.max_retired_records,
                        "threads": len(threading.enumerate()),
                        "source_state": status.state, "notification_error": status.notification_error,
                        "watch_events": len(app.config.get("events", [])), "configuration_error": app.save_error,
                    }
                    temporary = stats_path.with_suffix(".tmp")
                    temporary.write_text(json.dumps(document), encoding="utf-8")
                    temporary.replace(stats_path)
                self._wake_event.wait(self.interval)

    app.reader = LoadReader(app.store, 0.25, on_update=app._source_updated.set)
    return app.run()


def _source_snapshot(root: Path, destination: Path) -> dict[str, str]:
    hashes = {}
    for path in sorted((root / "src").rglob("*.py")):
        relative = path.relative_to(root)
        data = path.read_bytes()
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        hashes[relative.as_posix()] = hashlib.sha256(data).hexdigest()
    return hashes


def _resources(pid: int) -> dict[str, float | int]:
    base = Path("/proc") / str(pid)
    if not base.is_dir():
        return {}
    try:
        fields = dict(line.split(":", 1) for line in (base / "status").read_text().splitlines() if ":" in line)
        stat = (base / "stat").read_text().rsplit(")", 1)[1].split()
        return {
            "rss_kib": int(fields["VmRSS"].split()[0]),
            "fds": len(list((base / "fd").iterdir())),
            "cpu_seconds": (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK"),
        }
    except (OSError, KeyError, IndexError, ValueError):
        return {}


def run(seconds: float, sensors: int, colour: str, report: Path,
        outage_every: int = 120, missing_every: int = 113) -> dict[str, object]:
    if os.name != "posix":
        raise RuntimeError("This harness uses a POSIX PTY; native Windows has separate ConPTY qualification")
    import fcntl
    import pty
    import select
    import struct
    import termios

    root = Path(__file__).resolve().parents[1]
    def git(*arguments: str) -> str:
        response = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=False)
        return response.stdout.strip() if response.returncode == 0 else "unknown"

    commit = git("rev-parse", "HEAD")
    report.parent.mkdir(parents=True, exist_ok=True)
    result: dict[str, object] = {
        "result": "running", "source_commit": commit,
        "source_tree": git("rev-parse", "HEAD^{tree}"),
        "source_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "synthetic": True,
        "live_hwinfo_qualified": False, "platform": sys.platform,
        "python": sys.version.split()[0], "requested_seconds": seconds,
        "sensors": sensors, "colour": colour, "actions": 0, "resizes": 0,
        "outage_every_polls": outage_every, "missing_every_polls": missing_every,
        "output_bytes": 0, "peak_rss_kib": 0, "peak_fds": 0,
        "resource_samples": [], "failures": [],
    }

    def save():
        temporary = report.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        temporary.replace(report)

    with tempfile.TemporaryDirectory(prefix="HWiNFOterm soak ") as temporary:
        work = Path(temporary)
        source = work / "frozen-source"
        result["module_sha256"] = _source_snapshot(root, source)
        frozen_harness = work / "soak_tui.py"
        shutil.copy2(__file__, frozen_harness)
        stats_path = work / "worker.json"
        master, slave = pty.openpty()
        before = termios.tcgetattr(slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        environment = dict(os.environ, TERM="xterm-256color", PYTHONUTF8="1")
        process = subprocess.Popen([sys.executable, "-u", str(frozen_harness), "--worker", str(source),
                                    "--state", str(work / "state"), "--stats", str(stats_path),
                                    "--sensors", str(sensors), "--colour", colour,
                                    "--outage-every", str(outage_every), "--missing-every", str(missing_every)],
                                   stdin=slave, stdout=slave, stderr=slave, cwd=work, env=environment, start_new_session=True)
        started = time.monotonic()
        last_report = started
        next_action = started + 1.0
        next_resize = started + 7.0
        tail = b""
        entered = exited = False
        actions = [b"2", b"\x1b[B" * 8, b"\x1b[6~", b"s", b"k", b"o", b"l", b"\x0c",
                   b"8", b"\x1b[F", b"\x1b[H", b"\x1b[1;5B", b"7", b";", b".", b",",
                   b"\x1bOR", b"\x1b", b"6", b"\x12", b"1", b"\x1bOQ", b"\x1bOQ",
                   b"\x10", b"source", b"\r", b"?", b"\x1b[<0;3;2M\x1b[<0;3;2m",
                   b"4", b"\t", b"\x1b[F", b"\r", b"\x1b", b"\t", b"\x1b[H"]
        sizes = [(24, 80), (10, 40), (9, 39), (50, 160), (60, 200), (40, 120)]
        try:
            while process.poll() is None and time.monotonic() - started < seconds:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    data = os.read(master, 65536)
                    result["output_bytes"] += len(data)
                    tail = (tail + data)[-65536:]
                    entered = entered or b"\x1b[?1049h" in tail
                    exited = exited or b"\x1b[?1049l" in tail
                    if b"Traceback (most recent call last)" in tail:
                        result["failures"].append("Application traceback during PTY execution")
                        break
                now = time.monotonic()
                if now >= next_action:
                    os.write(master, actions[result["actions"] % len(actions)])
                    result["actions"] += 1
                    next_action = now + 2.0
                if now >= next_resize:
                    height, width = sizes[result["resizes"] % len(sizes)]
                    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
                    result["resizes"] += 1
                    next_resize = now + 17.0
                if now - last_report >= min(30.0, max(1.0, seconds / 3)):
                    result["elapsed_seconds"] = now - started
                    resources = _resources(process.pid)
                    result["peak_rss_kib"] = max(result["peak_rss_kib"], resources.get("rss_kib", 0))
                    result["peak_fds"] = max(result["peak_fds"], resources.get("fds", 0))
                    result["resource_samples"].append({"elapsed_seconds": now - started, **resources})
                    if stats_path.exists():
                        result["telemetry"] = json.loads(stats_path.read_text())
                        stats = result["telemetry"]
                        if stats["history_samples"] > stats["history_budget"] or stats["retired_records"] > stats["retired_budget"]:
                            result["failures"].append("Telemetry exceeded its declared retention budget")
                        if stats["threads"] > 4:
                            result["failures"].append("Telemetry worker exceeded the bounded thread count")
                        if stats["notification_error"] or stats["configuration_error"]:
                            result["failures"].append("Observer notification or configuration persistence failed")
                        if now - started - stats["elapsed_seconds"] > 30.0:
                            result["failures"].append("Telemetry worker stopped making progress")
                    elif now - started > 30.0:
                        result["failures"].append("Telemetry worker never reported successful progress")
                    if resources.get("rss_kib", 0) > 512 * 1024 or resources.get("fds", 0) > 64:
                        result["failures"].append("Resource growth exceeded the 512 MiB / 64 descriptor ceiling")
                    save()
                    print(json.dumps({key: result[key] for key in ("result", "elapsed_seconds", "actions", "resizes", "peak_rss_kib", "peak_fds")}), flush=True)
                    last_report = now
                    if result["failures"]:
                        break
            if process.poll() is not None and time.monotonic() - started < seconds:
                result["failures"].append(f"Application exited early with status {process.returncode}")
            if process.poll() is None:
                os.write(master, b"\x03")
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                ready, _, _ = select.select([master], [], [], 0.1)
                if ready:
                    data = os.read(master, 65536)
                    result["output_bytes"] += len(data)
                    tail = (tail + data)[-65536:]
                    entered = entered or b"\x1b[?1049h" in tail
                    exited = exited or b"\x1b[?1049l" in tail
                elif process.poll() is not None:
                    break
            if process.poll() is None:
                process.kill()
                result["failures"].append("Application failed to stop after Ctrl+C")
            process.wait(timeout=5)
            after = termios.tcgetattr(slave)
            if stats_path.exists():
                result["telemetry"] = json.loads(stats_path.read_text())
            result.update(exit_code=process.returncode, elapsed_seconds=time.monotonic() - started,
                          terminal_restored=before == after, alternate_screen_entered=entered, alternate_screen_exited=exited)
            if process.returncode != 0 or before != after or not entered or not exited:
                result["failures"].append("Exit status or terminal restoration contract failed")
            result["result"] = "fail" if result["failures"] else "pass"
            if result["failures"]:
                result["output_tail"] = tail[-8000:].decode("utf-8", errors="replace")
            save()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            os.close(master)
            os.close(slave)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--sensors", type=int, default=1000)
    parser.add_argument("--colour", choices=("truecolor", "256", "16", "mono"), default="256")
    parser.add_argument("--report", type=Path, default=Path("dist/pty-soak.json"))
    parser.add_argument("--outage-every", type=int, default=120, metavar="POLLS", help="inject one source failure after this many polls (default 120)")
    parser.add_argument("--missing-every", type=int, default=113, metavar="POLLS", help="inject missing values after this many polls (default 113)")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--state", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--stats", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0 or not 48 <= args.sensors <= 10_000:
        parser.error("seconds must be positive/finite and sensors must be between 48 and 10,000")
    if not 2 <= args.outage_every <= 100_000 or not 2 <= args.missing_every <= 100_000:
        parser.error("outage/missing periods must be between 2 and 100,000 polls")
    if args.worker is not None:
        return _worker(args.worker, args.state, args.stats, args.sensors, args.colour, args.outage_every, args.missing_every)
    result = run(args.seconds, args.sensors, args.colour, args.report, args.outage_every, args.missing_every)
    print(json.dumps({key: value for key, value in result.items() if key not in {"resource_samples", "module_sha256", "output_tail"}}, indent=2))
    return 0 if result["result"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
