"""Render reproducible documentation screens from the real application cells.

Only the standard library is required for SVG output. The data comes from the
application's explicitly synthetic provider; no HWiNFO connection, terminal or
saved user configuration is accessed. Optional PNG previews use Pillow when it
is already installed and are intended for local visual review.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hwinfo_term import __version__
from hwinfo_term.config import DEFAULT_CONFIG
from hwinfo_term.model import TelemetryStore, demo_snapshot
from hwinfo_term.sessions import capture_session
from hwinfo_term.terminal import Cell, cell_width
from hwinfo_term.tui import TUIApp


ORIGIN = 1_796_731_200.0
CELL_WIDTH, CELL_HEIGHT, FONT_SIZE, PADDING = 8.5, 18, 14, 16


def _svg(cells: list[list[Cell]], theme, label: str, source_digest: str) -> str:
    width, height = len(cells[0]), len(cells)
    pixel_width, pixel_height = width * CELL_WIDTH + PADDING * 2, height * CELL_HEIGHT + PADDING * 2
    document = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{pixel_width:g}" height="{pixel_height:g}" viewBox="0 0 {pixel_width:g} {pixel_height:g}" role="img" aria-labelledby="title description">',
        f'<title id="title">HWiNFOterm {escape(label)} — simulated demo data</title>',
        '<desc id="description">A reproducible rendering of the application cell grid, using synthetic readings. This is not live hardware telemetry.</desc>',
        f'<metadata>{escape(json.dumps({"version": __version__, "source_sha256": source_digest, "simulated": True, "columns": width, "rows": height}, sort_keys=True))}</metadata>',
        f'<rect width="100%" height="100%" rx="8" fill="{theme.colour("surface.base")}"/>',
        '<g font-family="Cascadia Mono,DejaVu Sans Mono,monospace" font-size="14" xml:space="preserve">',
    ]
    for y, row in enumerate(cells):
        x = 0
        while x < width:
            background = row[x].background
            end = x + 1
            while end < width and row[end].background == background:
                end += 1
            document.append(f'<rect x="{PADDING + x * CELL_WIDTH:g}" y="{PADDING + y * CELL_HEIGHT:g}" width="{(end - x) * CELL_WIDTH:g}" height="{CELL_HEIGHT}" fill="{theme.colour(background)}"/>')
            x = end
        x = 0
        while x < width:
            cell = row[x]
            if cell.continuation:
                x += 1
                continue
            style = (cell.foreground, cell.bold)
            end = x + 1
            while end < width and (row[end].foreground, row[end].bold) == style:
                end += 1
            text = "".join(item.char for item in row[x:end] if not item.continuation)
            if text.strip():
                length = sum(cell_width(character) for character in text)
                document.append(f'<text x="{PADDING + x * CELL_WIDTH:g}" y="{PADDING + y * CELL_HEIGHT + FONT_SIZE:g}" fill="{theme.colour(cell.foreground)}" font-weight="{"700" if cell.bold else "400"}" textLength="{length * CELL_WIDTH:g}" lengthAdjust="spacingAndGlyphs">{escape(text)}</text>')
            x = end
    document.extend(("</g>", "</svg>", ""))
    return "\n".join(document)


def _png(cells: list[list[Cell]], theme, destination: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    width, height = len(cells[0]), len(cells)
    image = Image.new("RGB", (int(width * CELL_WIDTH + PADDING * 2), height * CELL_HEIGHT + PADDING * 2), theme.colour("surface.base"))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("DejaVuSansMono.ttf", FONT_SIZE)
    bold = ImageFont.truetype("DejaVuSansMono-Bold.ttf", FONT_SIZE)
    for y, row in enumerate(cells):
        for x, cell in enumerate(row):
            left, top = PADDING + x * CELL_WIDTH, PADDING + y * CELL_HEIGHT
            draw.rectangle((left, top, left + CELL_WIDTH - 1, top + CELL_HEIGHT - 1), fill=theme.colour(cell.background))
        for x, cell in enumerate(row):
            if not cell.continuation:
                draw.text((PADDING + x * CELL_WIDTH, PADDING + y * CELL_HEIGHT + 1), cell.char,
                          font=bold if cell.bold else font, fill=theme.colour(cell.foreground))
    image.save(destination)


def render(output: Path, *, png: bool = False) -> list[Path]:
    output.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    for path in sorted((ROOT / "src" / "hwinfo_term").glob("*.py")):
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    source_digest = digest.hexdigest()
    clock = [0.0]

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(ORIGIN + clock[0], tz or dt.timezone.utc)

    files = []
    with tempfile.TemporaryDirectory(prefix="hwinfo-render-") as temporary, patch("hwinfo_term.tui.dt.datetime", FrozenDateTime), patch("hwinfo_term.tui.time.time", side_effect=lambda: ORIGIN + clock[0]), patch("hwinfo_term.tui.time.monotonic", side_effect=lambda: clock[0]):
        config = copy.deepcopy(DEFAULT_CONFIG)
        keys = list(demo_snapshot(0, now=ORIGIN).readings)
        config.update(pinned=keys, history_keys=keys, history_initialized=True,
                      cards_keys=keys, cards_initialized=True, history_show_averages=True,
                      history_x_axis="time", history_chart_seconds=60,
                      colour_mode="truecolor", history_seconds=900)
        config["watches"] = [{"id": "cpu-demo", "sensor": "demo:cpu_temp", "label": "CPU package", "unit": "°C", "kind": "temperature", "above": 59.0, "below": 54.0, "duration": 5.0, "direction": "above", "enabled": True, "active": False, "since": None}]
        app = TUIApp(Path(temporary), config, demo=True)
        app._save = lambda: None
        app.store = TelemetryStore(history_seconds=900, source_mode="demo", monotonic_clock=lambda: clock[0], wall_clock=lambda: ORIGIN + clock[0])
        for elapsed in range(321):
            clock[0] = float(elapsed)
            app.store.ingest(demo_snapshot(elapsed, now=ORIGIN + elapsed), ORIGIN + elapsed, monotonic_at=elapsed)
            app._check_watches(*app.store.snapshot())
        app.selected_sensor = "demo:cpu_temp"
        app.status_message = ""
        app.status_deadline = 0.0
        for name, view, width, height in (
            ("dashboard", "dashboard", 120, 36),
            ("recent-history", "recent", 120, 32),
            ("sensor-catalog", "sensors", 100, 24),
            ("watch-events", "alerts", 100, 24),
            ("settings", "dashboard", 100, 28),
            ("cards-compact", "cards", 40, 10),
            ("recent-compact", "recent", 40, 10),
            ("history-compact", "history", 40, 10),
            ("theme-compact", "theme", 40, 10),
        ):
            app.view, app.overlay, app.previous_frame = view, None, None
            if name == "settings":
                app._dispatch("ui.settings")
            elif name == "watch-events":
                app.alerts_show_events = True
                app.event_index = max(0, len(app.config["events"]) - 1)
            elif name == "theme-compact":
                app._dispatch("theme.editor")
                anchors = app.theme_working["palette"]["anchors"]
                while len(anchors) < 32:
                    index = len(anchors)
                    anchors.append({"position": index / 31, "colour": f"#{30 + index * 6:02x}{150 - index * 3:02x}{180 + index:02x}", "locked": False})
                app.theme_anchor_index = 31
                app._new_theme_preview()
            with redirect_stdout(io.StringIO()):
                app._render_frame(width, height, *app.store.snapshot())
            destination = output / f"{name}.svg"
            destination.write_text(_svg(app.previous_frame, app.theme, name.replace("-", " "), source_digest), encoding="utf-8")
            files.append(destination)
            if png:
                _png(app.previous_frame, app.theme, output / f"{name}.png")

        # A source outage keeps cached values explicitly unavailable even when
        # chrome is hidden. This remains an explicitly synthetic illustration.
        app._dispatch("theme.cancel")
        app.status_message, app.status_deadline = "", 0.0
        app.view, app.overlay, app.previous_frame = "cards", None, None
        app.config["chrome_hidden"] = True
        app.store.source_error("SYNTHETIC EXAMPLE: source unavailable")
        with redirect_stdout(io.StringIO()):
            app._render_frame(40, 10, *app.store.snapshot())
        destination = output / "source-unavailable.svg"
        destination.write_text(_svg(app.previous_frame, app.theme, "unavailable synthetic source with hidden header", source_digest), encoding="utf-8")
        files.append(destination)
        if png:
            _png(app.previous_frame, app.theme, output / "source-unavailable.png")

        # Render provenance from an actual size-limited synthetic recording.
        # Only its clock is accelerated; capture, header validation, playback
        # and Source rendering all use their ordinary application paths.
        clock[0] = 0.0
        sequence = [0]

        def advance(seconds):
            clock[0] += seconds

        def read_demo():
            sequence[0] += 1
            return demo_snapshot(sequence[0], now=ORIGIN + clock[0])

        recording = Path(temporary) / "demo-temperature.jsonl"
        with patch("hwinfo_term.sessions.time.sleep", side_effect=advance):
            capture_session(recording, read_demo, provider="simulated-demo", interval=0.25,
                            query="kind:temperature", max_bytes=1024**2)
        replay = TUIApp(Path(temporary) / "replay-state", copy.deepcopy(DEFAULT_CONFIG),
                        replay_path=recording, colour_mode="truecolor")
        clock[0] = 0.0

        class RecordedWait:
            def wait(self, seconds):
                advance(seconds)
                return False

        replay.reader.stop_event = RecordedWait()
        with patch.object(replay.reader.thread, "start", replay.reader._run):
            replay.reader.start()
        if not replay.reader.info.complete or replay.reader.info.end_reason != "size":
            raise RuntimeError("Synthetic source illustration needs a validated size-limited recording")
        # Keep illustrative paths deterministic while the parsed source info
        # continues to describe the real temporary recording above.
        replay.replay_path = Path("captures/demo-temperature.jsonl")
        replay.state_dir = Path(r"%LOCALAPPDATA%\HWiNFOterm\replay")
        replay.view = "source"
        with redirect_stdout(io.StringIO()):
            replay._render_frame(110, 33, *replay.store.snapshot())
        destination = output / "replay-source.svg"
        destination.write_text(_svg(replay.previous_frame, replay.theme, "recorded source provenance", source_digest), encoding="utf-8")
        files.append(destination)
        if png:
            _png(replay.previous_frame, replay.theme, output / "replay-source.png")
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "screenshots")
    parser.add_argument("--png", action="store_true", help="also make local PNG previews with installed Pillow")
    args = parser.parse_args()
    for path in render(args.output, png=args.png):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
