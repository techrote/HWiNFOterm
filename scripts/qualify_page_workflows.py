"""Check visible keyboard action targets through a real POSIX terminal loop.

Forty synthetic slots include one absent reading and varied chart heights.
This is a short input/navigation witness, not native Windows, live HWiNFO,
performance or endurance qualification.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
KEYS = [f"page:{index:02}" for index in range(40)]


def write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def worker(root, state, report):
    sys.path.insert(0, str(root / "src"))
    from dataclasses import replace
    from hwinfo_term.config import DEFAULT_CONFIG
    from hwinfo_term.hwinfo import Snapshot
    from hwinfo_term.model import demo_snapshot
    from hwinfo_term.tui import TUIApp

    config = copy.deepcopy(DEFAULT_CONFIG)
    config.update(colour_mode="mono", stale_after=120, cards_initialized=True,
                  history_initialized=True, cards_keys=KEYS.copy(), history_keys=KEYS.copy(),
                  cards_columns=3, history_columns=3,
                  history_chart_rows={key: 8 if index % 5 in (0, 1) else 1 for index, key in enumerate(KEYS)})
    app = TUIApp(state, config, demo=True)
    reading = demo_snapshot(1).readings["demo:cpu_temp"]
    snapshot = Snapshot(1, {key: replace(reading, key=key, reading_id=index, label=f"Metric {index:02}")
                            for index, key in enumerate(KEYS) if index != 7})

    class FixtureReader:
        def start(self):
            app.store.ingest(snapshot)
            app.store.notify_update(app._source_updated.set)

        def stop(self):
            pass

    app.reader = FixtureReader()
    app.view, app.selected_sensor = "sensors", KEYS[0]
    original_render, original_event = app._render_frame, app._handle_event
    number, processed_events = 0, 0

    def handle(event):
        nonlocal processed_events
        original_event(event)
        processed_events += 1

    def capture(width, height, records, status):
        nonlocal number
        original_render(width, height, records, status)
        number += 1
        visible = {}
        for action in ("sensor_select", "cards_card", "recent_metric_select"):
            visible[action] = list(dict.fromkeys(hit.payload for hit in app.hits if hit.action == action))
        write(report, {"frame": number, "columns": width, "lines": height,
                       "processed_events": processed_events,
                       "view": app.view, "overlay": app.overlay, "sensor": app.selected_sensor,
                       "card": app.cards_selected_index, "edit_card": app.cards_edit_index,
                       "history_keys": list(app.config["history_keys"]),
                       "hidden": bool(app.config.get("chrome_hidden")), "visible": visible,
                       "pointer_bounds_valid": all(0 <= hit.x and 0 <= hit.y and hit.width > 0 and hit.height > 0
                                                    and hit.x + hit.width <= width and hit.y + hit.height <= height
                                                    for hit in app.hits),
                       "rows": ["".join(cell.char for cell in row).rstrip() for row in app.previous_frame]})

    app._render_frame, app._handle_event = capture, handle
    return app.run()


def qualify(root, output):
    import fcntl
    import pty
    import select
    import struct
    import termios

    def identity():
        return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((root / "src/hwinfo_term").glob("*.py"))}

    source = identity()
    report = {"source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
              "source_tree": subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=root, text=True).strip(),
              "source_dirty": bool(subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, text=True).strip()),
              "module_sha256": source, "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "synthetic": True, "live_hwinfo_qualified": False, "native_windows_qualified": False,
              "fixture": {"slots": KEYS, "absent_reading": KEYS[7], "variable_chart_heights": [1, 8]},
              "platform": sys.platform, "python": sys.version.split()[0], "cases": []}
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="HWiNFOterm paging ") as temporary:
        for width, height in ((40, 10), (100, 24)):
            state = Path(temporary) / str(width)
            state.mkdir()
            frame_path = state / "frame.json"
            master, slave = pty.openpty()
            before_modes = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
            process = subprocess.Popen([sys.executable, "-u", __file__, "--worker", "--root", str(root),
                                        "--state", str(state), "--output", str(frame_path)],
                                       stdin=slave, stdout=slave, stderr=slave,
                                       env=dict(os.environ, TERM="xterm-256color", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1"),
                                       start_new_session=True)
            frame, transcript, witnesses = {}, b"", []

            def drain():
                nonlocal frame, transcript
                ready, _, _ = select.select([master], [], [], .03)
                if ready:
                    transcript = (transcript + os.read(master, 65536))[-65536:]
                if frame_path.exists():
                    frame = json.loads(frame_path.read_text())

            def step(label, keys=b"", predicate=lambda f: True):
                previous = frame.get("frame", 0)
                previous_events = frame.get("processed_events", 0)
                if keys:
                    os.write(master, keys)
                deadline = time.monotonic() + 4
                while process.poll() is None and time.monotonic() < deadline:
                    drain()
                    if (frame.get("frame", 0) > previous
                            and (not keys or frame.get("processed_events", 0) > previous_events)
                            and predicate(frame)):
                        assert frame["pointer_bounds_valid"], f"{label}: out-of-bounds control"
                        assert any("DEMO" in line or "SIMULATED" in line for line in frame["rows"]), f"{label}: missing source identity"
                        witnesses.append({"step": label, **{key: value for key, value in frame.items()
                                                             if key not in {"rows", "history_keys"}}})
                        return frame
                raise AssertionError(f"{width}x{height}/{label}: {frame}; output={transcript[-2000:]!r}")

            try:
                step("initial catalog", predicate=lambda f: f["view"] == "sensors")
                ordered = [key for key in KEYS if key != KEYS[7]]
                capacity = len(frame["visible"]["sensor_select"])
                expected = ordered[min(capacity, len(ordered) - 1)]
                step("catalog page selects the visible reading", b"\x1b[6~",
                     lambda f: f["sensor"] == expected and expected in f["visible"]["sensor_select"])
                step("catalog Enter keeps its target", b"\r", lambda f: f["view"] == "history" and f["sensor"] == expected)
                for hidden in (False, True):
                    if hidden:
                        step("hide chrome", b"\x1bOQ", lambda f: f["hidden"])
                    for view, key, action in (("cards", b"8", "cards_card"), ("recent", b"7", "recent_metric_select")):
                        step(f"open {view}", key, lambda f: f["view"] == view)
                        for direction, first_key, page, boundary in (("down", b"\x1b[H", b"\x1b[6~", 39),
                                                                     ("up", b"\x1b[F", b"\x1b[5~", 0)):
                            step(f"{view} {direction} start", first_key)
                            seen, previous_index, pages = set(), None, 0
                            while True:
                                visible = frame["visible"][action]
                                selected = frame["card"] if view == "cards" else frame["sensor"]
                                index = selected if view == "cards" else KEYS.index(selected)
                                assert selected in visible, (view, direction, "off-screen action target", frame)
                                seen.update(visible if view == "cards" else [KEYS.index(item) for item in visible])
                                if previous_index is not None:
                                    assert (index > previous_index if direction == "down" else index < previous_index), (width, height, hidden, view, direction, index, frame)
                                if index == boundary:
                                    break
                                assert pages < len(KEYS), (view, direction, "paging did not reach the boundary")
                                previous_index, pages = index, pages + 1
                                step(f"{view} page {direction} {pages}", page)
                            assert seen == set(range(len(KEYS))), (view, direction, "unvisited slots", set(range(len(KEYS))) - seen)
                            target = frame["card"] if view == "cards" else frame["sensor"]
                            if view == "cards":
                                step("Enter edits the selected visible card", b"\r", lambda f: f["overlay"] == "cards_edit" and f["edit_card"] == target)
                                step("cancel card edit", b"\x1b", lambda f: f["overlay"] is None)
                            else:
                                step("Enter opens the selected visible history", b"\r", lambda f: f["view"] == "history" and f["sensor"] == target)
                                step("return to Recent", b"7", lambda f: f["view"] == "recent")
                step("select final history before physical resize", b"\x1b[F", lambda f: f["sensor"] == KEYS[-1])
                resized_width, resized_height = (100, 24) if width == 40 else (40, 10)
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", resized_height, resized_width, 0, 0))
                step("physical resize preserves a visible target", predicate=lambda f:
                     f["columns"] == resized_width and f["lines"] == resized_height
                     and f["sensor"] == KEYS[-1] and KEYS[-1] in f["visible"]["recent_metric_select"])
                step("page using the resized viewport", b"\x1b[5~", lambda f:
                     f["sensor"] != KEYS[-1] and f["sensor"] in f["visible"]["recent_metric_select"])
                os.write(master, b"q")
                deadline = time.monotonic() + 4
                while process.poll() is None and time.monotonic() < deadline:
                    drain()
                assert process.wait(1) == 0
                assert termios.tcgetattr(slave) == before_modes
                assert b"Traceback" not in transcript
                report["cases"].append({"columns": width, "rows": height, "exit_code": 0,
                                        "terminal_restored": True, "physical_resizes": 1, "witnesses": witnesses})
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                os.close(master)
                os.close(slave)
    if identity() != source:
        raise RuntimeError("Application source changed during qualification")
    report.update(result="pass", elapsed_seconds=time.monotonic() - started,
                  scope="Short synthetic POSIX PTY paging and visible-action workflows; no native Windows, live HWiNFO, performance or endurance claim.")
    output.parent.mkdir(parents=True, exist_ok=True)
    write(output, report)
    print(json.dumps({"result": "pass", "cases": len(report["cases"]),
                      "steps": sum(len(case["witnesses"]) for case in report["cases"]),
                      "elapsed_seconds": report["elapsed_seconds"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--state", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        raise SystemExit(worker(args.root, args.state, args.output))
    if os.name != "posix":
        parser.error("this qualification requires a POSIX pseudo-terminal")
    qualify(args.root, args.output)
