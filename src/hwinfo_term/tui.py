"""Windows Terminal dashboard, tile workspace, command router, and watch UI."""

from __future__ import annotations

import copy
import datetime as dt
import math
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .analytics import chart_fraction, finite_mean, time_weighted_average
from .config import HISTORY_CHART_STYLES, MAX_HISTORY_CHART_ROWS, MAX_WATCH_EVENTS, SENSOR_QUALITIES, SENSOR_SORTS, TILES, save_config
from .hwinfo import Reading
from .history import HistoryColumns, HistorySamples, sample_columns, time_columns
from .model import DemoThread, ReaderThread, SensorRecord, SourceStatus, TelemetryStore
from .queries import MAX_QUERY_LENGTH, compile_query, matches_reading
from .sessions import ReplayThread
from .terminal import Canvas, Event, TerminalSession, _safe_text, cell_width
from .theme import Theme, detect_colour_mode, make_theme, shift_anchor_hue, theme_document, theme_names


@dataclass(frozen=True, slots=True)
class CommandSpec:
    id: str
    label: str
    category: str
    keys: tuple[str, ...]
    description: str
    pointer_routes: tuple[str, ...] = ("command-palette",)


@dataclass(frozen=True, slots=True)
class HitRegion:
    x: int
    y: int
    width: int
    height: int
    action: str
    payload: Any = None

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


class ShiftedCanvas:
    """Canvas view that moves page content while leaving chrome and footer fixed."""

    def __init__(self, canvas: Canvas, y_offset: int):
        self.canvas = canvas
        self.y_offset = y_offset
        self.ascii_only = canvas.ascii_only
        self.height = canvas.height - y_offset
        self.width = canvas.width

    def put(self, x: int, y: int, *args: Any, **kwargs: Any) -> int:
        return self.canvas.put(x, y + self.y_offset, *args, **kwargs)

    def fill(self, x: int, y: int, width: int, *args: Any, **kwargs: Any) -> None:
        self.canvas.fill(x, y + self.y_offset, width, *args, **kwargs)

    def rect(self, x: int, y: int, width: int, height: int, *args: Any, **kwargs: Any) -> None:
        self.canvas.rect(x, y + self.y_offset, width, height, *args, **kwargs)


COMMANDS = [
    CommandSpec("view.dashboard", "Dashboard", "View", ("1",), "Show the tile workspace."),
    CommandSpec("view.sensors", "All sensors", "View", ("2",), "Browse and pin live HWiNFO readings."),
    CommandSpec("view.history", "History", "View", ("3",), "Inspect a selected reading over time."),
    CommandSpec("view.recent", "Recent History grid", "View", ("7",), "Show only recent-history metrics in a selectable grid."),
    CommandSpec("view.cards", "Cards", "View", ("8",), "Show an independently arranged grid of sensor cards."),
    CommandSpec("view.alerts", "Alerts and events", "View", ("4",), "Review threshold watches and event history."),
    CommandSpec("view.theme", "Theme and palette", "View", ("5",), "Choose a semantic theme and inspect its LUT."),
    CommandSpec("view.source", "HWiNFO source", "View", ("6",), "Show provider connection and sample health."),
    CommandSpec("view.help", "Help", "View", ("?",), "Show keyboard, mouse, and feature help."),
    CommandSpec("cards.add", "Add a sensor card", "Cards", ("n",), "Add a card by searching the sensor catalog."),
    CommandSpec("cards.edit", "Assign selected card", "Cards", ("enter",), "Choose the reading displayed by the selected card."),
    CommandSpec("cards.remove", "Remove selected card", "Cards", ("delete",), "Remove the selected card without changing other cards."),
    CommandSpec("cards.move_previous", "Move selected card earlier", "Cards", ("ctrl+up",), "Move the selected card one position earlier."),
    CommandSpec("cards.move_next", "Move selected card later", "Cards", ("ctrl+down",), "Move the selected card one position later."),
    CommandSpec("command_palette.open", "Command palette", "Navigate", ("ctrl+p",), "Search and invoke every application command."),
    CommandSpec("ui.toggle_chrome", "Hide or show header", "Interface", ("f2",), "Collapse or restore the title, tab, and source rows."),
    CommandSpec("ui.settings", "Monitoring and display settings", "Interface", ("f3",), "Change polling, stale timeout, history window, colour mode, ASCII, and mouse input."),
    CommandSpec("source.retry", "Retry source connection now", "Source", ("ctrl+r",), "Wake the reader's retry delay without discarding retained readings or changing source quality."),
    CommandSpec("replay.toggle_pause", "Pause or resume session replay", "Replay", ("f4",), "Freeze recorded time for inspection, or continue playback."),
    CommandSpec("replay.slower", "Slow down session replay", "Replay", ("-",), "On Source, reduce playback speed without changing the recorded observation times."),
    CommandSpec("replay.faster", "Speed up session replay", "Replay", ("+", "="), "On Source, increase playback speed without changing the recorded observation times."),
    CommandSpec("replay.restart", "Restart session replay", "Replay", (), "Play the recording from the beginning at the current speed, retaining the dashboard layout."),
    CommandSpec("app.quit", "Quit HWiNFOterm", "Application", ("q", "ctrl+c"), "Close the TUI and restore the terminal."),
    CommandSpec("tile.focus_next", "Focus next tile", "Tiles", ("tab",), "Move focus through visible tiles."),
    CommandSpec("tile.maximize", "Maximize or restore tile", "Tiles", ("m",), "Give the focused tile the full workspace."),
    CommandSpec("tile.hide", "Hide focused tile", "Tiles", ("h",), "Collapse the focused tile while keeping its state."),
    CommandSpec("tile.restore_all", "Restore hidden tiles", "Tiles", ("r",), "Show all dashboard tiles again."),
    CommandSpec("tile.swap_next", "Move focused tile", "Tiles", ("v",), "Move the focused tile one position in the workspace."),
    CommandSpec("layout.reset", "Reset workspace layout", "Layout", ("0",), "Restore the default 2×2 tile arrangement."),
    CommandSpec("layout.column_less", "Narrow left column", "Layout", ("[",), "Adjust the dashboard's vertical split."),
    CommandSpec("layout.column_more", "Widen left column", "Layout", ("]",), "Adjust the dashboard's vertical split."),
    CommandSpec("layout.row_less", "Shorten top row", "Layout", ("-",), "Adjust the dashboard's horizontal split."),
    CommandSpec("layout.row_more", "Heighten top row", "Layout", ("=",), "Adjust the dashboard's horizontal split."),
    CommandSpec("sensor.filter", "Filter sensors", "Sensors", ("/",), "Search words, quoted phrases, or kind:/unit:/sensor:/label:/key: fields; prefix - to exclude."),
    CommandSpec("sensor.sort_next", "Change sensor sort order", "Sensors", ("s",), "Cycle category, device, reading name, and descending value within each unit."),
    CommandSpec("sensor.kind_next", "Change sensor type filter", "Sensors", ("k",), "Cycle the reading types available in the sensor catalog."),
    CommandSpec("sensor.pinned_only", "Show only pinned sensors", "Sensors", ("o",), "Toggle the sensor catalog between all readings and pinned readings."),
    CommandSpec("sensor.quality_next", "Change sensor quality filter", "Sensors", ("l",), "Show all readings, available values, or unavailable/stale/missing readings."),
    CommandSpec("sensor.filter_clear", "Clear all sensor filters", "Sensors", ("ctrl+l",), "Clear the text, type, quality, and pinned-only sensor filters."),
    CommandSpec("sensor.pin_toggle", "Pin or unpin selected sensor", "Sensors", ("p",), "Add or remove a reading from dashboard metrics."),
    CommandSpec("metrics.remove_selected", "Remove selected live metric", "Metrics", ("delete",), "Remove the selected reading from Live Metrics."),
    CommandSpec("history.track_selected", "Track selected sensor history", "History", ("insert",), "Add the selected reading to Recent History without evicting existing metrics."),
    CommandSpec("history.untrack_selected", "Remove selected history metric", "History", ("delete",), "Remove the selected reading from Recent History and its groups."),
    CommandSpec("metrics.toggle_bar_labels", "Toggle metric labels inside bars", "Metrics", ("b",), "Show each live metric title and value inside its bar."),
    CommandSpec("history.group_manage", "Manage recent-history groups", "History", ("g",), "Create groups and choose which recent metrics they contain."),
    CommandSpec("history.group_prev", "Previous recent-history group", "History", ("left",), "Show the previous recent-history group."),
    CommandSpec("history.group_next", "Next recent-history group", "History", ("right",), "Show the next recent-history group."),
    CommandSpec("history.columns_less", "Fewer recent-history columns", "History", ("[",), "Reduce the recent-history grid to fewer columns."),
    CommandSpec("history.columns_more", "More recent-history columns", "History", ("]",), "Increase the recent-history grid to more columns."),
    CommandSpec("history.chart_rows_less", "Shorter selected history chart", "History", (",",), "Show fewer vertical rows for the selected metric's history chart."),
    CommandSpec("history.chart_rows_more", "Taller selected history chart", "History", (".",), "Show more vertical rows for the selected metric's history chart."),
    CommandSpec("history.chart_style_next", "Next selected history chart style", "History", (";",), "Cycle the selected metric through block, stem, and point charts."),
    CommandSpec("history.stats_averages_toggle", "Toggle rolling history averages", "History", ("a",), "Show or hide 1-minute and 5-minute rolling averages in chart readouts."),
    CommandSpec("history.axis_toggle", "Switch history samples or time axis", "History", ("z",), "Toggle one sample per column and elapsed-time bins; source gaps stay marked."),
    CommandSpec("history.zoom_in", "Shorten history time window", "History", ("{",), "Show a shorter elapsed-time chart window."),
    CommandSpec("history.zoom_out", "Lengthen history time window", "History", ("}",), "Show a longer elapsed-time chart window."),
    CommandSpec("watch.add", "Add threshold watch", "Alerts", ("w",), "Create a hysteresis watch for the selected sensor."),
    CommandSpec("watch.edit", "Edit selected watch", "Alerts", ("enter",), "Change the trigger, rearm, duration, and direction of a watch."),
    CommandSpec("watch.toggle_enabled", "Pause or resume selected watch", "Alerts", ("space",), "Pause evaluation without treating an active watch as cleared."),
    CommandSpec("watch.delete", "Remove selected watch", "Alerts", ("x",), "Remove the selected threshold watch."),
    CommandSpec("alerts.toggle_events", "Switch watches and event history", "Alerts", ("tab",), "Browse the full retained event history independently of the watch list."),
    CommandSpec("theme.previous", "Previous theme", "Theme", (), "Return to the previous included semantic theme."),
    CommandSpec("theme.next", "Next theme", "Theme", ("t",), "Cycle through the included semantic themes."),
    CommandSpec("theme.editor", "Edit palette", "Theme", ("e",), "Open the LUTEXskin-inspired palette composer."),
    CommandSpec("theme.cycle", "Toggle cyclic palette", "Theme", ("c",), "Wrap the palette's endpoint interpolation."),
    CommandSpec("theme.interpolation", "Toggle interpolation", "Theme", ("i",), "Switch between sRGB and linear-light interpolation."),
    CommandSpec("theme.anchor_prev", "Select previous palette anchor", "Theme", ("left",), "Move selection to the previous palette stop."),
    CommandSpec("theme.anchor_next", "Select next palette anchor", "Theme", ("right",), "Move selection to the next palette stop."),
    CommandSpec("theme.hue_down", "Shift anchor hue left", "Theme", ("down",), "Adjust the selected anchor hue."),
    CommandSpec("theme.hue_up", "Shift anchor hue right", "Theme", ("up",), "Adjust the selected anchor hue."),
    CommandSpec("theme.variation_down", "Reduce palette variation", "Theme", ("-",), "Reduce seeded variation while preserving source anchors."),
    CommandSpec("theme.variation_up", "Increase palette variation", "Theme", ("+",), "Increase seeded, reproducible palette variation."),
    CommandSpec("theme.anchor_add", "Add palette anchor", "Theme", ("a",), "Add a colour stop at an available palette position."),
    CommandSpec("theme.anchor_remove", "Remove palette anchor", "Theme", ("x",), "Remove the selected unlocked colour stop."),
    CommandSpec("theme.anchor_lock", "Lock or unlock palette anchor", "Theme", ("l",), "Protect the selected anchor from editing."),
    CommandSpec("theme.anchor_position_left", "Move anchor left", "Theme", (",",), "Move the selected unlocked anchor toward position zero."),
    CommandSpec("theme.anchor_position_right", "Move anchor right", "Theme", (".",), "Move the selected unlocked anchor toward position one."),
    CommandSpec("theme.anchor_edit", "Edit anchor hex colour", "Theme", ("h",), "Enter an exact six-digit hex colour for the selected stop."),
    CommandSpec("theme.seed_next", "Change variation seed", "Theme", ("s",), "Advance the reproducible palette variation seed."),
    CommandSpec("theme.commit", "Commit palette preview", "Theme", ("enter",), "Save the current palette edits."),
    CommandSpec("theme.cancel", "Cancel palette preview", "Theme", ("escape",), "Discard uncommitted palette edits."),
]


def _registry() -> dict[str, CommandSpec]:
    result = {item.id: item for item in COMMANDS}
    if len(result) != len(COMMANDS):
        raise RuntimeError("Command IDs must be unique")
    if any(not item.pointer_routes for item in COMMANDS):
        raise RuntimeError("Every command must remain available from the pointer-operated palette")
    return result


COMMAND_REGISTRY = _registry()
SETTINGS_FIELDS = (
    ("poll_interval", "Poll interval", "0.25–5 seconds; provider read cadence"),
    ("stale_after", "Stale timeout", "1–120 seconds without a source update"),
    ("history_seconds", "History window", "30–86400 seconds; sample limits also apply"),
    ("colour_mode", "Colour mode", "Auto, truecolour, 256, 16, or monochrome"),
    ("ascii", "ASCII display", "Use simple text borders and chart markers"),
    ("mouse", "Mouse input", "Report clicks, drags, and wheel scrolling"),
    ("history_x_axis", "Chart X axis", "Samples or elapsed-time bins; ! marks source gaps"),
    ("history_chart_seconds", "Chart time span", "10–86400 seconds shown by elapsed-time charts"),
)
NUMERIC_SETTINGS = {
    "poll_interval": (0.25, 5.0, 0.25),
    "stale_after": (1.0, 120.0, 1.0),
    "history_seconds": (30, 86_400, 60),
    "history_chart_seconds": (10, 86_400, 10),
}
COLOUR_CHOICES = ("auto", "truecolor", "256", "16", "mono")
HISTORY_TIME_WINDOWS = (10, 30, 60, 120, 300, 900, 1800, 3600, 21600, 86400)
MAX_NUMERIC_DRAFT_LENGTH = 128
MAX_GROUP_NAME_LENGTH = 32


class TUIApp:
    def __init__(
        self,
        state_dir: Path,
        config: dict[str, Any],
        config_error: str | None = None,
        demo: bool = False,
        colour_mode: str | None = None,
        ascii_only: bool | None = None,
        mouse: bool | None = None,
        replay_path: Path | None = None,
        replay_speed: float = 1.0,
    ):
        if demo and replay_path is not None:
            raise ValueError("demo and replay are separate sources")
        self.state_dir = state_dir
        self.config = config
        self.config_error = config_error
        self.demo = demo
        self.replay_path = Path(replay_path) if replay_path is not None else None
        self.replay_speed = replay_speed
        self.colour_preference = colour_mode or config.get("colour_mode", "auto")
        self.colour_mode = detect_colour_mode(self.colour_preference)
        self.ascii_only = config.get("ascii", False) if ascii_only is None else ascii_only
        self.mouse_enabled = config.get("mouse", True) if mouse is None else mouse
        if not self.mouse_enabled:
            self.config["mouse"] = False
        self.store = TelemetryStore(
            config.get("history_seconds", 900), config.get("stale_after", 5.0),
            source_mode="replay" if self.replay_path is not None else "demo" if demo else "live",
        )
        self.store.set_limits(config.get("history_seconds", 900), config.get("stale_after", 5.0))
        self._source_updated = threading.Event()
        if self.replay_path is not None:
            self.reader = ReplayThread(self.store, self.replay_path, speed=replay_speed, on_update=self._source_updated.set)
        else:
            source = DemoThread if demo else ReaderThread
            self.reader = source(self.store, config.get("poll_interval", 0.75), on_update=self._source_updated.set)
        self.view = "dashboard"
        self.overlay: str | None = None
        self.overlay_query = ""
        self.overlay_index = 0
        self.watch_form: dict[str, Any] | None = None
        self.watch_form_field = 0
        self.watch_delete_index = 0
        self.settings_draft: dict[str, Any] | None = None
        self.settings_index = 0
        self.settings_editing = False
        self._terminal_session: TerminalSession | None = None
        self.save_error: str | None = None
        self.focused_tile = config.get("focused_tile", "metrics")
        self.tile_scroll = {tile: 0 for tile in TILES}
        self.tile_scroll["cards"] = 0
        self._selection_scroll_pending: set[str] = set()
        self._collection_layouts: dict[str, tuple[int, tuple[int, ...], int]] = {}
        self._stack_layouts: dict[str, tuple[tuple[int, ...], int]] = {}
        self.tile_order = [tile for tile in config.get("tile_order", TILES) if tile in TILES]
        for tile in TILES:
            if tile not in self.tile_order:
                self.tile_order.append(tile)
        self.hidden_tiles = set(config.get("hidden_tiles", []))
        self.maximized_tile = config.get("maximized_tile")
        self.column_ratio = float(config.get("column_ratio", 0.5))
        self.row_ratio = float(config.get("row_ratio", 0.54))
        self.selected_sensor = config.get("selected_sensor")
        self.selected_sensor_index = 0
        self.filter_text = config.get("filter_text", "")
        self.last_click: tuple[float, str, Any] | None = None
        self.last_right_click: tuple[float, str, str] | None = None
        self.group_metric_index = 0
        self.group_name_mode: str | None = None
        self.group_delete_name: str | None = None
        self.watch_index = int(config.get("watch_index", 0))
        self.alerts_show_events = False
        self.event_index = 0
        self.event_detail: dict[str, Any] | None = None
        self.event_detail_scroll = 0
        self.theme_name = config.get("theme", "LUTEX Night")
        if self.theme_name not in theme_names():
            self.theme_name = "LUTEX Night"
            self.status_message = "Unknown saved theme; using LUTEX Night"
            self.status_deadline = time.monotonic() + 6
        self.theme_custom = copy.deepcopy(config.get("theme_document", {}))
        self.theme = make_theme(self.theme_name, self.theme_custom, self.colour_mode)
        self.theme_editing = False
        self.theme_before_edit: dict[str, Any] | None = None
        self.theme_working: dict[str, Any] | None = None
        self.theme_anchor_index = 0
        self.theme_colour_draft = "#"
        self.quit_requested = False
        self.hits: list[HitRegion] = []
        self._page_sizes: dict[str, int] = {}
        self.previous_frame = None
        self.previous_size: tuple[int, int] | None = None
        self._rendered_size: tuple[int, int] | None = None
        self.drag: dict[str, Any] | None = None
        self.cards_selected_index: int | None = None
        self.cards_edit_index: int | None = None
        self.cards_edit_append = False
        self.cards_candidate_index = 0
        self.draw_y_offset = 0
        warning = "Unknown saved theme; using LUTEX Night" if config.get("theme", "LUTEX Night") not in theme_names() else ""
        self.status_message = config_error or warning
        self.status_deadline = time.monotonic() + (8.0 if self.status_message else 0.0)
        self._sample_count = 0
        self._source_interruption_count = 0
        # Pending durations are process-local and measured on a monotonic clock.
        # A saved timestamp cannot establish uninterrupted observations at startup.
        self._watch_pending: dict[int, tuple[float, float]] = {}
        # Creating, editing or resuming a watch starts a new evidence window.
        # A provider sample may await acceptance or its next UI frame. Keep
        # accepted-count and receipt-clock floors without hiding other watches'
        # evidence: (sample count, monotonic receipt time, wall-time fallback).
        self._watch_after_sample: dict[int, tuple[int, float, float]] = {}
        for watch in self.config.get("watches", []):
            if not watch.get("active"):
                watch["since"] = None
        self._source_mode = self.store.source_mode

    def _save(self) -> bool:
        self.config["tile_order"] = self.tile_order.copy()
        self.config["hidden_tiles"] = [tile for tile in self.tile_order if tile in self.hidden_tiles]
        self.config["focused_tile"] = self.focused_tile
        self.config["maximized_tile"] = self.maximized_tile
        self.config["column_ratio"] = self.column_ratio
        self.config["row_ratio"] = self.row_ratio
        self.config["selected_sensor"] = self.selected_sensor
        self.config["filter_text"] = self.filter_text
        self.config["watch_index"] = self.watch_index
        self.config["theme"] = self.theme_name
        self.config["theme_document"] = copy.deepcopy(self.theme_custom)
        self.config["ascii"] = self.ascii_only
        self.config["mouse"] = self.mouse_enabled
        self.config["colour_mode"] = self.colour_preference
        saved_config = self.config
        if self.drag:
            # A watch event may save while a pointer resize is only a preview.
            # Keep the new event, but persist geometry only after release.
            saved_config = copy.deepcopy(self.config)
            self._restore_drag_geometry(saved_config, self.drag)
        try:
            save_config(self.state_dir, saved_config)
        except (OSError, TypeError, ValueError) as exc:
            self.save_error = f"Could not save settings: {exc}"
            self._message(self.save_error, 8)
            return False
        self.save_error = None
        self.config_error = None
        return True

    def _message(self, value: str, seconds: float = 3.5) -> None:
        self.status_message = value
        self.status_deadline = time.monotonic() + seconds

    def _new_theme(self) -> None:
        document = self.theme_working if self.theme_editing and self.theme_working is not None else self.theme_custom
        self.theme = make_theme(self.theme_name, document, self.colour_mode)
        self.previous_frame = None

    def _recorded_setting(self, key: str) -> bool:
        return self.store.source_mode == "replay" and key in {"poll_interval", "stale_after"}

    def _open_settings(self) -> None:
        if self.overlay == "settings":
            return
        self.settings_draft = {
            "poll_interval": self._numeric_draft(self.config.get("poll_interval", 0.75)),
            "stale_after": self._numeric_draft(self.store.stale_after if self.store.source_mode == "replay" else self.config.get("stale_after", 5.0)),
            "history_seconds": str(self.config.get("history_seconds", 900)),
            "colour_mode": self.colour_preference,
            "ascii": self.ascii_only,
            "mouse": self.mouse_enabled,
            "history_x_axis": self.config.get("history_x_axis", "samples"),
            "history_chart_seconds": str(self.config.get("history_chart_seconds", 60)),
        }
        self.settings_index = 0
        self.settings_editing = False
        self.overlay = "settings"

    def _adjust_setting(self, direction: int) -> None:
        if self.settings_draft is None:
            return
        key = SETTINGS_FIELDS[self.settings_index][0]
        if self._recorded_setting(key):
            return
        value = self.settings_draft[key]
        if key in NUMERIC_SETTINGS:
            low, high, step = NUMERIC_SETTINGS[key]
            try:
                current = float(value)
                if not math.isfinite(current):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                current = float(self.config.get(key, low))
            self.settings_draft[key] = self._numeric_draft(min(high, max(low, current + direction * step)))
        elif key == "colour_mode":
            index = COLOUR_CHOICES.index(value) if value in COLOUR_CHOICES else 0
            self.settings_draft[key] = COLOUR_CHOICES[(index + direction) % len(COLOUR_CHOICES)]
        elif key == "history_x_axis":
            self.settings_draft[key] = "time" if value == "samples" else "samples"
        else:
            self.settings_draft[key] = not value
        self.settings_editing = False

    def _save_settings(self) -> None:
        if self.settings_draft is None:
            return
        values: dict[str, Any] = dict(self.settings_draft)
        for index, (key, label, _) in enumerate(SETTINGS_FIELDS):
            if self._recorded_setting(key):
                values.pop(key, None)
                continue
            if key not in NUMERIC_SETTINGS:
                continue
            low, high, _ = NUMERIC_SETTINGS[key]
            try:
                value = float(values[key])
                if not math.isfinite(value) or not low <= value <= high:
                    raise ValueError
                if key in {"history_seconds", "history_chart_seconds"} and not value.is_integer():
                    raise ValueError
                values[key] = int(value) if key in {"history_seconds", "history_chart_seconds"} else value
            except (ValueError, TypeError, OverflowError):
                self.settings_index = index
                self.settings_editing = False
                integral = key in {"history_seconds", "history_chart_seconds"}
                self._message(f"{label} must be {'a whole number ' if integral else ''}from {low:g} to {high:g}", 6)
                return
        try:
            if self._terminal_session is not None:
                self._terminal_session.set_mouse_enabled(values["mouse"])
        except (OSError, ValueError) as exc:
            self._message(f"Could not update terminal mouse input: {exc}", 6)
            return
        self.config.update(values)
        if self.store.source_mode == "replay":
            # The header may arrive while this dialog is open. Read and retain
            # the active timeout under the same lock as the limits update.
            with self.store.lock:
                self.store.set_limits(values["history_seconds"], self.store.stale_after)
        else:
            self.store.set_limits(values["history_seconds"], values["stale_after"])
            set_interval = getattr(self.reader, "set_interval", None)
            if set_interval is not None:
                set_interval(values["poll_interval"])
        self.colour_preference = values["colour_mode"]
        self.colour_mode = detect_colour_mode(self.colour_preference)
        self.ascii_only = values["ascii"]
        self.mouse_enabled = values["mouse"]
        self._new_theme()
        self._cancel_drag()
        self.overlay = None
        self.settings_draft = None
        if self._save():
            self._message("Monitoring and display settings applied")

    def _style(self, zone: str, part: str, state: str = "default", foreground: str = "text.primary", background: str = "surface.base") -> tuple[str, str, bool, str]:
        resolved = self.theme.resolve(zone, part, state)
        return (
            resolved.get("foreground", foreground),
            resolved.get("background", background),
            bool(resolved.get("bold", False)),
            resolved.get("border", "border.normal"),
        )

    def _tile_focus(self, tile: str) -> None:
        if tile not in TILES:
            return
        self.hidden_tiles.discard(tile)
        self.focused_tile = tile

    def _visible_tiles(self) -> list[str]:
        return [tile for tile in self.tile_order if tile not in self.hidden_tiles]

    def _dispatch(self, command_id: str) -> None:
        if command_id not in COMMAND_REGISTRY:
            return
        self._cancel_drag()
        if self.overlay == "palette":
            self.overlay = None
            self.overlay_query = ""
        if command_id in {"sensor.pin_toggle", "metrics.remove_selected", "history.track_selected", "watch.add"}:
            if not self._catalog_action_allowed():
                return
        if command_id.startswith("view."):
            self.view = command_id.split(".", 1)[1]
            if self.view in TILES:
                self._tile_focus(self.view)
            if self.view == "cards":
                records, _ = self.store.snapshot()
                self._initialize_cards(records)
            if self.view == "theme":
                self._new_theme()
            return
        if command_id.startswith(("tile.", "layout.")):
            self.view = "dashboard"
        if command_id == "command_palette.open":
            self.overlay = "palette"
            self.overlay_query = ""
            self.overlay_index = 0
        elif command_id == "ui.toggle_chrome":
            self.config["chrome_hidden"] = not bool(self.config.get("chrome_hidden", False))
            self.previous_frame = None
            self._save()
            self._message("Header hidden · F2 shows it" if self.config["chrome_hidden"] else "Header shown · F2 hides it")
        elif command_id == "ui.settings":
            self._open_settings()
        elif command_id == "source.retry":
            retry = getattr(self.reader, "retry_now", None)
            if retry is not None:
                retry()
                self._message("Source retry requested")
            else:
                self._message("This source uses recorded session timing")
        elif command_id.startswith("replay."):
            self._control_replay(command_id)
        elif command_id == "cards.add":
            self.view = "cards"
            self._open_cards_editor(None)
        elif command_id == "cards.edit":
            self.view = "cards"
            records, _ = self.store.snapshot()
            self._initialize_cards(records)
            index = self.cards_selected_index
            if index is None and self.config.get("cards_keys"):
                index = 0
            self._open_cards_editor(index)
        elif command_id == "cards.remove":
            if self.cards_selected_index is not None:
                self._remove_card(self.cards_selected_index)
        elif command_id in {"cards.move_previous", "cards.move_next"}:
            if self.cards_selected_index is not None:
                delta = -1 if command_id == "cards.move_previous" else 1
                self._reorder_card(self.cards_selected_index, self.cards_selected_index + delta)
        elif command_id == "app.quit":
            self.quit_requested = True
        elif command_id == "tile.focus_next":
            visible = self._visible_tiles()
            if visible:
                index = visible.index(self.focused_tile) if self.focused_tile in visible else -1
                self.focused_tile = visible[(index + 1) % len(visible)]
        elif command_id == "tile.maximize":
            self._maximize_tile(self.focused_tile)
        elif command_id == "tile.hide":
            self._hide_tile(self.focused_tile)
        elif command_id == "tile.restore_all":
            self.hidden_tiles.clear()
            self._save()
            self._message("All dashboard tiles restored")
        elif command_id == "tile.swap_next":
            if self.focused_tile in self.tile_order:
                index = self.tile_order.index(self.focused_tile)
                other = (index + 1) % len(self.tile_order)
                self.tile_order[index], self.tile_order[other] = self.tile_order[other], self.tile_order[index]
                self._save()
        elif command_id == "layout.reset":
            self.tile_order = TILES.copy()
            self.hidden_tiles.clear()
            self.focused_tile = "metrics"
            self.maximized_tile = None
            self.column_ratio = 0.5
            self.row_ratio = 0.54
            self._save()
            self._message("Workspace reset to Live 2×2")
        elif command_id == "layout.column_less":
            self.column_ratio = max(0.22, self.column_ratio - 0.04)
            self._save()
        elif command_id == "layout.column_more":
            self.column_ratio = min(0.78, self.column_ratio + 0.04)
            self._save()
        elif command_id == "layout.row_less":
            self.row_ratio = max(0.22, self.row_ratio - 0.04)
            self._save()
        elif command_id == "layout.row_more":
            self.row_ratio = min(0.78, self.row_ratio + 0.04)
            self._save()
        elif command_id == "sensor.filter":
            self.overlay = "filter"
            self.overlay_query = self.filter_text
        elif command_id == "sensor.sort_next":
            value = self.config.get("sensor_sort", "category")
            index = SENSOR_SORTS.index(value) if value in SENSOR_SORTS else 0
            self.config["sensor_sort"] = SENSOR_SORTS[(index + 1) % len(SENSOR_SORTS)]
            self._catalog_changed()
        elif command_id == "sensor.kind_next":
            records, _ = self.store.snapshot()
            kinds = ["all"] + sorted({row.reading.kind for row in records.values()} - {"all"})
            value = self.config.get("sensor_kind", "all")
            index = kinds.index(value) if value in kinds else 0
            self.config["sensor_kind"] = kinds[(index + 1) % len(kinds)]
            self._catalog_changed()
        elif command_id == "sensor.pinned_only":
            self.config["sensor_pinned_only"] = not self.config.get("sensor_pinned_only", False)
            self._catalog_changed()
        elif command_id == "sensor.quality_next":
            value = self.config.get("sensor_quality", "all")
            index = SENSOR_QUALITIES.index(value) if value in SENSOR_QUALITIES else 0
            self.config["sensor_quality"] = SENSOR_QUALITIES[(index + 1) % len(SENSOR_QUALITIES)]
            self._catalog_changed()
        elif command_id == "sensor.filter_clear":
            self.filter_text = ""
            self.config.update(sensor_kind="all", sensor_quality="all", sensor_pinned_only=False)
            self._catalog_changed()
        elif command_id == "sensor.pin_toggle":
            self._toggle_pin()
        elif command_id == "metrics.remove_selected":
            if self.selected_sensor:
                self._remove_metric(self.selected_sensor)
        elif command_id == "history.track_selected":
            if self.selected_sensor:
                self._add_history_metric(self.selected_sensor)
            else:
                self._message("Select a sensor to track its history")
        elif command_id == "history.untrack_selected":
            key = self._selected_history_metric_key()
            if key:
                self._remove_history_metric(key)
        elif command_id == "metrics.toggle_bar_labels":
            self.config["metric_bar_labels"] = not bool(self.config.get("metric_bar_labels", False))
            self._save()
            state = "on" if self.config["metric_bar_labels"] else "off"
            self._message(f"Metric title and value inside bars: {state}")
        elif command_id == "history.group_manage":
            self._open_history_group_manager()
        elif command_id == "history.group_prev":
            self._cycle_history_group(-1)
        elif command_id == "history.group_next":
            self._cycle_history_group(1)
        elif command_id == "history.columns_less":
            self._set_history_columns(-1)
        elif command_id == "history.columns_more":
            self._set_history_columns(1)
        elif command_id == "history.chart_rows_less":
            self._set_history_chart_rows(-1)
        elif command_id == "history.chart_rows_more":
            self._set_history_chart_rows(1)
        elif command_id == "history.chart_style_next":
            self._cycle_history_chart_style()
        elif command_id == "history.stats_averages_toggle":
            self._toggle_history_averages()
        elif command_id == "history.axis_toggle":
            self.config["history_x_axis"] = "time" if self.config.get("history_x_axis") != "time" else "samples"
            self._save()
            self._message(f"History X axis: {self._history_axis_label()} · ! marks source gaps")
        elif command_id in {"history.zoom_in", "history.zoom_out"}:
            self._zoom_history_time(-1 if command_id == "history.zoom_in" else 1)
        elif command_id == "watch.add":
            self.alerts_show_events = False
            self._open_watch_form()
        elif command_id == "watch.edit":
            self.alerts_show_events = False
            self._open_watch_form(edit=True)
        elif command_id == "watch.toggle_enabled":
            self.alerts_show_events = False
            self._toggle_watch_enabled()
        elif command_id == "watch.delete":
            self.alerts_show_events = False
            if not self.config.get("watches"):
                self._message("There are no threshold watches to remove")
            else:
                self.overlay = "watch_delete"
                self.watch_delete_index = min(self.watch_index, len(self.config["watches"]) - 1)
        elif command_id == "alerts.toggle_events":
            self.view = "alerts"
            self.alerts_show_events = not self.alerts_show_events
            self._selection_scroll_pending.add("events" if self.alerts_show_events else "alerts")
        elif command_id in {"theme.previous", "theme.next"}:
            self._cycle_theme(-1 if command_id.endswith("previous") else 1)
        elif command_id == "theme.editor":
            self._open_theme_editor()
        elif command_id.startswith("theme.") and self.theme_editing:
            self._edit_theme(command_id)

    def _toggle_pin(self) -> None:
        if not self.selected_sensor:
            self._message("Select a sensor first")
            return
        pinned = self.config.setdefault("pinned", [])
        if self.selected_sensor in pinned:
            pinned.remove(self.selected_sensor)
            self._message("Sensor unpinned")
        else:
            if len(pinned) >= 32:
                self._message("Dashboard supports up to 32 pinned sensors")
                return
            pinned.append(self.selected_sensor)
            excluded = self.config.setdefault("excluded_metrics", [])
            if self.selected_sensor in excluded:
                excluded.remove(self.selected_sensor)
            self._message("Sensor pinned to dashboard metrics")
        self._save()

    def _maximize_tile(self, tile: str) -> None:
        if tile not in TILES:
            return
        self._tile_focus(tile)
        self.maximized_tile = None if self.maximized_tile == tile else tile
        self._save()

    def _hide_tile(self, tile: str) -> None:
        if tile not in TILES:
            return
        self._tile_focus(tile)
        visible = self._visible_tiles()
        if len(visible) <= 1:
            self._message("Keep at least one tile visible; use the tile manager to restore others.")
            return
        self.hidden_tiles.add(tile)
        self.maximized_tile = None
        self.focused_tile = next((item for item in self.tile_order if item not in self.hidden_tiles), "metrics")
        self._save()

    def _add_metric(self, key: str) -> None:
        pinned = self.config.setdefault("pinned", [])
        excluded = self.config.setdefault("excluded_metrics", [])
        if key in pinned:
            if key in excluded:
                excluded.remove(key)
            self._message("Metric is already on the dashboard")
        elif len(pinned) >= 32:
            self._message("Dashboard supports up to 32 pinned sensors")
            return
        else:
            if key in excluded:
                excluded.remove(key)
            pinned.append(key)
            self._message("Metric added to Live Metrics")
        self._save()

    def _remove_metric(self, key: str) -> None:
        pinned = self.config.setdefault("pinned", [])
        if key in pinned:
            pinned.remove(key)
        excluded = self.config.setdefault("excluded_metrics", [])
        if key not in excluded:
            excluded.append(key)
        self._save()
        self._message("Metric removed from Live Metrics")

    def _add_history_metric(self, key: str) -> None:
        keys = self.config.setdefault("history_keys", [])
        if key not in keys and len(keys) >= 256:
            self._message("Recent History supports up to 256 metrics; remove one before adding another")
            return
        if key in keys:
            keys.remove(key)
        keys.insert(0, key)
        self.config["history_initialized"] = True
        self.selected_sensor = key
        self.tile_scroll["history"] = 0
        self._selection_scroll_pending.update({"history", "recent"})
        self._tile_focus("history")
        self._save()
        self._message("Metric added to Recent History")

    def _remove_history_metric(self, key: str) -> None:
        keys = self.config.setdefault("history_keys", [])
        if key in keys:
            keys.remove(key)
        for group in self.config.setdefault("history_groups", []):
            if isinstance(group, dict) and isinstance(group.get("metrics"), list) and key in group["metrics"]:
                group["metrics"].remove(key)
        if self.selected_sensor == key:
            self.selected_sensor = keys[0] if keys else None
        self._save()
        self._message("Metric removed from Recent History")

    def _history_groups(self) -> list[dict[str, Any]]:
        return self.config.setdefault("history_groups", [])

    def _active_history_group(self) -> str:
        name = self.config.get("active_history_group", "All")
        if name == "All" or any(group.get("name") == name for group in self._history_groups()):
            return name
        self.config["active_history_group"] = "All"
        return "All"

    def _active_history_keys(self) -> list[str]:
        keys = self.config.get("history_keys", [])
        name = self._active_history_group()
        if name == "All":
            return list(keys)
        group = next((item for item in self._history_groups() if item.get("name") == name), None)
        members = set(group.get("metrics", [])) if group else set()
        return [key for key in keys if key in members]

    def _cycle_history_group(self, delta: int) -> None:
        names = ["All"] + [group["name"] for group in self._history_groups()]
        current = self._active_history_group()
        index = names.index(current) if current in names else 0
        self.config["active_history_group"] = names[(index + delta) % len(names)]
        self.tile_scroll["recent"] = 0
        self._save()

    def _set_history_columns(self, delta: int) -> None:
        if self.view == "cards":
            self._set_cards_columns(delta)
            return
        columns = min(6, max(1, int(self.config.get("history_columns", 3)) + delta))
        self.config["history_columns"] = columns
        self.tile_scroll["recent"] = 0
        self._save()
        self._message(f"Recent History: {columns} column{'s' if columns != 1 else ''}")

    def _set_cards_columns(self, delta: int) -> None:
        columns = min(6, max(1, int(self.config.get("cards_columns", 3)) + delta))
        self.config["cards_columns"] = columns
        self.tile_scroll["cards"] = 0
        self._save()
        self._message(f"Cards: {columns} column{'s' if columns != 1 else ''}")

    def _history_chart_rows(self, key: str) -> int:
        values = self.config.setdefault("history_chart_rows", {})
        try:
            return min(MAX_HISTORY_CHART_ROWS, max(1, int(values.get(key, 1))))
        except (AttributeError, TypeError, ValueError, OverflowError):
            return 1

    def _selected_history_metric_key(self) -> str | None:
        if self.view == "dashboard":
            if self.focused_tile != "history":
                return None
            keys = self.config.get("history_keys", [])
        elif self.view == "recent":
            keys = self._active_history_keys()
        elif self.view == "cards":
            keys = self.config.get("cards_keys", [])
            if self.cards_selected_index is not None and 0 <= self.cards_selected_index < len(keys):
                return keys[self.cards_selected_index]
        elif self.view == "history":
            return self.selected_sensor
        else:
            return None
        return self.selected_sensor if self.selected_sensor in keys else (keys[0] if keys else None)

    def _history_chart_style(self, key: str) -> str:
        styles = self.config.setdefault("history_chart_styles", {})
        try:
            style = styles.get(key, "block")
        except AttributeError:
            return "block"
        return style if style in HISTORY_CHART_STYLES else "block"

    def _set_history_chart_rows(self, delta: int) -> None:
        key = self._selected_history_metric_key()
        if not key:
            self._message("Select a metric in Recent History first")
            return
        rows = min(MAX_HISTORY_CHART_ROWS, max(1, self._history_chart_rows(key) + delta))
        self.config.setdefault("history_chart_rows", {})[key] = rows
        self.selected_sensor = key
        self._selection_scroll_pending.update({"history", "recent", "cards"})
        self._save()
        records, _ = self.store.snapshot()
        label = records[key].reading.label if key in records else key
        self._message(f"{label}: chart height {rows} line{'s' if rows != 1 else ''}")

    def _cycle_history_chart_style(self) -> None:
        key = self._selected_history_metric_key()
        if not key:
            self._message("Select a metric in Recent History first")
            return
        current = self._history_chart_style(key)
        next_index = (HISTORY_CHART_STYLES.index(current) + 1) % len(HISTORY_CHART_STYLES)
        style = HISTORY_CHART_STYLES[next_index]
        self.config.setdefault("history_chart_styles", {})[key] = style
        self.selected_sensor = key
        self._save()
        records, _ = self.store.snapshot()
        label = records[key].reading.label if key in records else key
        self._message(f"{label}: {style.title()} chart style")

    def _toggle_history_averages(self) -> None:
        enabled = not bool(self.config.get("history_show_averages", False))
        self.config["history_show_averages"] = enabled
        self._save()
        self._message(f"Rolling history averages {'on' if enabled else 'off'}")

    def _open_history_group_manager(self) -> None:
        self.view = "recent"
        self.overlay = "history_groups"
        keys = self.config.get("history_keys", [])
        self.group_metric_index = keys.index(self.selected_sensor) if self.selected_sensor in keys else 0

    def _open_history_group_name(self, mode: str) -> None:
        active = self._active_history_group()
        if mode == "rename" and active == "All":
            self._message("Choose a named group before renaming it")
            return
        self.group_name_mode = mode
        self.overlay_query = active if mode == "rename" else ""
        self.overlay = "history_group_name"

    def _save_history_group_name(self) -> None:
        name = self.overlay_query.strip()
        if len(name) > MAX_GROUP_NAME_LENGTH:
            self._message(f"Name limit: {MAX_GROUP_NAME_LENGTH} characters", 6)
            return
        groups = self._history_groups()
        mode = self.group_name_mode
        if not name or name.casefold() == "all":
            self._message("Choose a group name other than All")
            return
        if any(group.get("name", "").casefold() == name.casefold() and (mode != "rename" or group.get("name") != self._active_history_group()) for group in groups):
            self._message("A group with that name already exists")
            return
        if mode == "new":
            if len(groups) >= 32:
                self._message("History supports up to 32 groups")
                return
            groups.append({"name": name, "metrics": []})
            self.config["active_history_group"] = name
        elif mode == "rename":
            old_name = self._active_history_group()
            group = next((item for item in groups if item.get("name") == old_name), None)
            if group is None:
                self._message("The selected group no longer exists")
                return
            group["name"] = name
            self.config["active_history_group"] = name
        self.group_name_mode = None
        self.overlay = "history_groups"
        self.tile_scroll["recent"] = 0
        self._save()
        self._message(f"History group saved: {name}")

    def _request_history_group_delete(self) -> None:
        active = self._active_history_group()
        if active == "All":
            self._message("The All Metrics view cannot be deleted")
            return
        self.group_delete_name = active
        self.overlay = "history_group_delete"

    def _finish_history_group_delete(self) -> None:
        name = self.group_delete_name
        if name:
            self.config["history_groups"] = [group for group in self._history_groups() if group.get("name") != name]
            if self.config.get("active_history_group") == name:
                self.config["active_history_group"] = "All"
            self._save()
            self._message(f"History group deleted: {name}")
        self.group_delete_name = None
        self.overlay = "history_groups"

    def _toggle_history_group_metric(self, key: str | None = None) -> None:
        active = self._active_history_group()
        if active == "All":
            self._message("Create or select a group before changing its metrics")
            return
        keys = self.config.get("history_keys", [])
        if key is None:
            if not keys:
                self._message("Add a metric to Recent History first")
                return
            self.group_metric_index = min(max(0, self.group_metric_index), len(keys) - 1)
            key = keys[self.group_metric_index]
        group = next((item for item in self._history_groups() if item.get("name") == active), None)
        if group is None:
            self._message("The selected group no longer exists")
            return
        members = group.setdefault("metrics", [])
        if key in members:
            members.remove(key)
            message = "Metric removed from group"
        else:
            members.append(key)
            message = "Metric added to group"
        self.selected_sensor = key
        self._save()
        self._message(message)

    def _open_watch_form(self, edit: bool = False) -> None:
        records, _ = self.store.snapshot()
        watches = self.config.get("watches", [])
        watch = watches[self.watch_index] if edit and 0 <= self.watch_index < len(watches) else None
        if edit and watch is None:
            self._message("There are no threshold watches to edit")
            return
        key = watch["sensor"] if watch else self.selected_sensor
        record = records.get(key) if key else None
        if record is None and watch is None:
            self._message("Choose a live sensor before adding a watch")
            return
        current = record.value if record is not None and record.value is not None else 0.0
        direction = "above"
        if watch:
            direction = watch.get("direction", "above")
            above, below = float(watch["above"]), float(watch["below"])
        elif record.reading.kind == "fan":
            direction = "below"
            below = max(0.0, current * 0.5)
            above = max(below + 100.0, current * 0.75)
        elif record.reading.kind == "temperature" or "°c" in record.reading.unit.lower() or record.reading.unit.lower() == "c":
            above = 85.0
        elif record.reading.unit == "%":
            above = min(100.0, current + max(5.0, (100.0 - current) * 0.2))
        else:
            above = current + max(1.0, abs(current) * 0.15)
            if not math.isfinite(above):
                above = current
        if watch is None and direction == "above":
            below = above - max(2.0, abs(above) * 0.05)
        trigger, rearm = (below, above) if direction == "below" else (above, below)
        self.watch_form = {
            "sensor": key,
            "label": record.reading.label if record else watch.get("label", key),
            "unit": record.reading.unit if record else watch.get("unit", ""),
            "bind_unit": record is not None or "unit" in (watch or {}),
            "kind": record.reading.kind if record else watch.get("kind"),
            "direction": direction,
            "edit_index": self.watch_index if watch else None,
            "fields": [self._numeric_draft(trigger), self._numeric_draft(rearm), self._numeric_draft(watch.get("duration", 0)) if watch else "0"],
        }
        self.watch_form_field = 0
        self.overlay = "watch_form"

    def _save_watch_form(self) -> None:
        if not self.watch_form:
            return
        values = []
        for index, label in enumerate(("Trigger", "Rearm", "Duration")):
            try:
                value = float(self.watch_form["fields"][index])
                if not math.isfinite(value):
                    raise ValueError
            except (ValueError, TypeError, OverflowError):
                self.watch_form_field = index
                self._message(f"{label} must be a finite number", 6)
                return
            values.append(value)
        trigger, rearm, duration = values
        direction = self.watch_form.get("direction", "above")
        above, below = (rearm, trigger) if direction == "below" else (trigger, rearm)
        if not 0 <= duration <= 3600:
            self.watch_form_field = 2
            self._message("Duration must be 0–3600 seconds", 6)
            return
        if below > above:
            self.watch_form_field = 0
            self._message(f"{direction.title()} watch: trigger {self._threshold_symbol(direction == 'below')} rearm", 6)
            return
        watches = self.config.setdefault("watches", [])
        index = self.watch_form.get("edit_index")
        if index is not None and not 0 <= index < len(watches):
            self._message("The watch being edited no longer exists")
            return
        if index is None and len(watches) >= 256:
            self._message("Watch limit reached")
            return
        previous = watches[index] if index is not None else None
        item = {
            "id": previous["id"] if previous else f"watch-{uuid.uuid4().hex[:16]}",
            "sensor": self.watch_form["sensor"],
            "label": self.watch_form["label"],
            "above": above,
            "below": below,
            "direction": direction,
            "enabled": previous.get("enabled", True) if previous else True,
            "duration": duration,
            "active": False,
            "since": None,
        }
        if self.watch_form.get("bind_unit", "unit" in self.watch_form):
            item["unit"] = self.watch_form.get("unit", "")
        if self.watch_form.get("kind") is not None:
            item["kind"] = self.watch_form["kind"]
        if previous is None:
            watches.append(item)
            self.watch_index = len(watches) - 1
        else:
            self._watch_pending.pop(id(previous), None)
            self._watch_after_sample.pop(id(previous), None)
            watches[index] = item
            self.watch_index = index
        if item["enabled"]:
            self._watch_after_sample[id(item)] = self._watch_observation_boundary()
        self._selection_scroll_pending.add("alerts")
        self.overlay = None
        self.watch_form = None
        self._save()
        self._message("Threshold watch updated; waiting for a fresh sample" if previous else "Threshold watch added")

    def _toggle_watch_direction(self) -> None:
        if self.watch_form:
            self.watch_form["direction"] = "above" if self.watch_form.get("direction") == "below" else "below"
            fields = self.watch_form["fields"]
            fields[0], fields[1] = fields[1], fields[0]

    def _watch_observation_boundary(self) -> tuple[int, float, float]:
        with self.store.lock:
            return (self.store.source_status().sample_count,
                    self.store.observation_monotonic(), self.store.observation_time())

    def _toggle_watch_enabled(self) -> None:
        watches = self.config.get("watches", [])
        if not 0 <= self.watch_index < len(watches):
            self._message("There are no threshold watches to pause")
            return
        watch = watches[self.watch_index]
        watch["enabled"] = not watch.get("enabled", True)
        self._watch_pending.pop(id(watch), None)
        if watch["enabled"]:
            self._watch_after_sample[id(watch)] = self._watch_observation_boundary()
        else:
            self._watch_after_sample.pop(id(watch), None)
        if not watch.get("active"):
            watch["since"] = None
        self._save()
        self._message("Watch resumed; waiting for a fresh sample" if watch["enabled"] else "Watch paused; active state is retained")

    @staticmethod
    def _watch_compatible(watch: dict[str, Any], record: SensorRecord) -> bool:
        return all(field not in watch or watch[field] == getattr(record.reading, field) for field in ("unit", "kind"))

    def _threshold_symbol(self, below: bool) -> str:
        if self.ascii_only:
            return "<=" if below else ">="
        return "≤" if below else "≥"

    def _remove_watch(self) -> None:
        watches = self.config.get("watches", [])
        if 0 <= self.watch_delete_index < len(watches):
            removed = watches.pop(self.watch_delete_index)
            self._watch_pending.pop(id(removed), None)
            self._watch_after_sample.pop(id(removed), None)
            self.watch_index = max(0, min(self.watch_delete_index, len(watches) - 1))
            self._save()
            self._message(f"Removed watch: {removed.get('label', removed.get('id', 'watch'))}")
        self.overlay = None

    def _control_replay(self, command_id: str) -> None:
        if self.replay_path is None or self.store.source_mode != "replay":
            self._message("Replay controls apply to a recorded session")
            return
        if command_id == "replay.restart":
            speed = self.reader.speed
            self.reader.stop()
            self.store = TelemetryStore(self.config.get("history_seconds", 900), self.config.get("stale_after", 5.0), source_mode="replay")
            self.reader = ReplayThread(self.store, self.replay_path, speed=speed, on_update=self._source_updated.set)
            self.replay_speed = speed
            self._sample_count = 0
            self._source_interruption_count = 0
            self._watch_pending.clear()
            self.previous_frame = None
            self.reader.start()
            self._message(f"Replay restarted at {speed:g}×")
        elif command_id == "replay.toggle_pause":
            if self.reader.finished:
                self._message("Replay ended · choose Restart to play it again")
                return
            paused = self.reader.toggle_pause()
            self._message(f"Replay {'paused' if paused else 'resumed'} at {self.reader.position:g} s")
        elif command_id in {"replay.slower", "replay.faster"}:
            current = self.reader.speed
            steps = (0.1, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 100.0)
            if command_id == "replay.faster":
                speed = next((step for step in steps if step > current), steps[-1])
            else:
                speed = next((step for step in reversed(steps) if step < current), steps[0])
            self.reader.set_speed(speed)
            self.replay_speed = speed
            self._message(f"Replay speed: {speed:g}× recorded timing")
        self._source_updated.set()

    def _open_theme_editor(self) -> None:
        self.view = "theme"
        if self.theme_editing and self.theme_working is not None:
            self._new_theme_preview()
            self._message("Palette preview resumed · Enter commits, Esc cancels")
            return
        self.theme_before_edit = copy.deepcopy(self.theme_custom)
        if isinstance(self.theme_custom, dict) and self.theme_custom.get("theme") == self.theme_name:
            self.theme_working = copy.deepcopy(self.theme_custom)
        else:
            self.theme_working = theme_document(self.theme)
        self.theme_anchor_index = min(self.theme_anchor_index, max(0, len(self.theme_working.get("palette", {}).get("anchors", [])) - 1))
        self.theme_editing = True
        self._new_theme_preview()
        self._message("Palette preview: arrows choose/adjust; Enter commits, Esc cancels", 6)

    def _select_theme(self, name: str) -> None:
        if self.theme_editing:
            self._message("Commit or cancel the palette preview before changing themes")
            return
        if name not in theme_names() or name == self.theme_name:
            return
        self.theme_name = name
        self.theme_custom = {}
        self._new_theme()
        self._save()
        self._message(f"Theme: {self.theme_name}")

    def _cycle_theme(self, delta: int) -> None:
        names = theme_names()
        current = names.index(self.theme_name) if self.theme_name in names else 0
        self._select_theme(names[(current + delta) % len(names)])

    def _new_theme_preview(self) -> None:
        if not self.theme_working:
            return
        self.theme = make_theme(self.theme_name, self.theme_working, self.colour_mode)
        self.previous_frame = None

    def _edit_theme(self, command_id: str) -> None:
        if not self.theme_working:
            return
        palette = self.theme_working.setdefault("palette", {})
        anchors = palette.get("anchors", [])
        if not anchors and command_id != "theme.anchor_add":
            return
        self.theme_anchor_index = min(max(0, self.theme_anchor_index), max(0, len(anchors) - 1))
        if command_id == "theme.anchor_add":
            if len(anchors) >= 32:
                self._message("Palette anchor limit reached")
                return
            sorted_anchors = sorted(anchors, key=lambda item: float(item.get("position", 0)))
            gaps = []
            for left, right in zip(sorted_anchors, sorted_anchors[1:]):
                gap = float(right["position"]) - float(left["position"])
                if gap >= 0.02:
                    gaps.append((gap, (float(left["position"]) + float(right["position"])) / 2))
            if not gaps:
                self._message("No room for another palette stop")
                return
            _, position = max(gaps)
            colour = self.theme.lut[round(position * (len(self.theme.lut) - 1))]
            anchors.append({"position": position, "colour": colour, "locked": False, "label": "new stop"})
            anchors.sort(key=lambda item: float(item["position"]))
            self.theme_anchor_index = next(i for i, item in enumerate(anchors) if item["position"] == position)
        elif command_id == "theme.anchor_remove":
            anchor = anchors[self.theme_anchor_index]
            if anchor.get("locked"):
                self._message("Unlock this palette stop before removing it")
                return
            if len(anchors) <= 2:
                self._message("A LUT needs at least two anchors")
                return
            anchors.pop(self.theme_anchor_index)
            self.theme_anchor_index = min(self.theme_anchor_index, len(anchors) - 1)
        elif command_id == "theme.anchor_lock":
            anchor = anchors[self.theme_anchor_index]
            anchor["locked"] = not bool(anchor.get("locked"))
        elif command_id in {"theme.anchor_position_left", "theme.anchor_position_right"}:
            anchor = anchors[self.theme_anchor_index]
            if anchor.get("locked"):
                self._message("Unlock this palette stop before moving it")
                return
            ordered = sorted(anchors, key=lambda item: float(item.get("position", 0)))
            index = ordered.index(anchor)
            lower = float(ordered[index - 1]["position"]) + 0.01 if index else 0.0
            upper = float(ordered[index + 1]["position"]) - 0.01 if index + 1 < len(ordered) else 1.0
            delta = -0.01 if command_id.endswith("left") else 0.01
            anchor["position"] = round(min(upper, max(lower, float(anchor["position"]) + delta)), 3)
            anchors.sort(key=lambda item: float(item["position"]))
            self.theme_anchor_index = anchors.index(anchor)
        elif command_id == "theme.anchor_edit":
            if anchors[self.theme_anchor_index].get("locked"):
                self._message("Unlock this palette stop before editing its colour")
                return
            self.theme_colour_draft = anchors[self.theme_anchor_index].get("colour", "#")
            self.overlay = "theme_hex"
            return
        elif command_id == "theme.seed_next":
            palette["seed"] = int(palette.get("seed", 0)) + 1
        elif command_id == "theme.anchor_prev":
            self.theme_anchor_index = (self.theme_anchor_index - 1) % len(anchors)
        elif command_id == "theme.anchor_next":
            self.theme_anchor_index = (self.theme_anchor_index + 1) % len(anchors)
        elif command_id == "theme.hue_down":
            self.theme_working["palette"] = shift_anchor_hue(palette, self.theme_anchor_index, -0.015)
        elif command_id == "theme.hue_up":
            self.theme_working["palette"] = shift_anchor_hue(palette, self.theme_anchor_index, 0.015)
        elif command_id == "theme.cycle":
            palette["cyclic"] = not bool(palette.get("cyclic", False))
        elif command_id == "theme.interpolation":
            palette["interpolation"] = "linear" if palette.get("interpolation", "srgb") == "srgb" else "srgb"
        elif command_id == "theme.variation_down":
            palette["variation"] = max(0, int(palette.get("variation", 0)) - 5)
        elif command_id == "theme.variation_up":
            palette["variation"] = min(100, int(palette.get("variation", 0)) + 5)
        elif command_id == "theme.commit":
            self.theme_custom = copy.deepcopy(self.theme_working)
            self.theme_editing = False
            self.theme_before_edit = None
            self.theme_working = None
            self._new_theme()
            self._save()
            self._message("Palette committed")
            return
        elif command_id == "theme.cancel":
            self.theme_custom = copy.deepcopy(self.theme_before_edit or {})
            self.theme_editing = False
            self.theme_before_edit = None
            self.theme_working = None
            self._new_theme()
            self._message("Palette preview discarded")
            return
        self._new_theme_preview()

    def _commit_theme_hex(self) -> None:
        if not self.theme_working:
            self.overlay = None
            return
        import re
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", self.theme_colour_draft):
            self._message("Colour must use #RRGGBB")
            return
        anchors = self.theme_working.get("palette", {}).get("anchors", [])
        if not anchors:
            self.overlay = None
            return
        if anchors[self.theme_anchor_index].get("locked"):
            self._message("Unlock this palette stop before editing its colour")
            return
        anchors[self.theme_anchor_index]["colour"] = self.theme_colour_draft.lower()
        self.overlay = None
        self._new_theme_preview()

    def _check_watches(self, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        if self.store.source_mode == "replay":
            # Historical sessions must never issue live threshold events.
            self._watch_pending.clear()
            return
        sample_count = status.sample_count
        new_sample = sample_count != self._sample_count
        interrupted = status.interruption_count != self._source_interruption_count
        skipped_samples = sample_count > self._sample_count + 1
        self._sample_count = sample_count
        self._source_interruption_count = status.interruption_count
        now = time.time()
        changed = False
        for watch in self.config.get("watches", []):
            watch_id = id(watch)
            record = records.get(watch.get("sensor"))
            if not watch.get("enabled", True):
                self._watch_pending.pop(watch_id, None)
                continue
            if interrupted or skipped_samples:
                # A recovered failure or an unobserved provider sample may have
                # broken continuity even if this frame contains a good value.
                self._watch_pending.pop(watch_id, None)
                if not watch.get("active") and watch.get("since") is not None:
                    watch["since"] = None
                    changed = True
            if (status.state not in {"connected", "demo"} or record is None
                    or self.store.quality(record, now) != "good" or record.value is None
                    or not self._watch_compatible(watch, record)):
                self._watch_pending.pop(watch_id, None)
                if watch.get("since") is not None and not watch.get("active"):
                    watch["since"] = None
                    changed = True
                continue
            if not new_sample:
                continue
            observation_clock = record.observed_monotonic if record.observed_monotonic is not None else record.observed_at
            boundary = self._watch_after_sample.get(watch_id)
            if boundary is not None:
                sample_floor, monotonic_floor, wall_floor = boundary
                receipt_floor = monotonic_floor if record.observed_monotonic is not None else wall_floor
                if sample_count <= sample_floor or observation_clock <= receipt_floor:
                    continue
                self._watch_after_sample.pop(watch_id, None)
            value = record.value
            low_direction = watch.get("direction") == "below"
            above, below = float(watch["above"]), float(watch["below"])
            triggers = value <= below if low_direction else value >= above
            clears = value >= above and value > below if low_direction else value <= below and value < above
            if watch.get("active"):
                if clears:
                    self._add_event(watch, "cleared", value, record)
                    watch["active"] = False
                    watch["since"] = None
                    changed = True
                self._watch_pending.pop(watch_id, None)
            elif triggers:
                pending = self._watch_pending.get(watch_id)
                if pending is None or not 0 <= observation_clock - pending[1] < self.store.stale_after:
                    watch["since"] = record.observed_at
                    pending = (observation_clock, observation_clock)
                    changed = True
                self._watch_pending[watch_id] = (pending[0], observation_clock)
                duration = max(0.0, float(watch.get("duration", 0)))
                # Delayed rendering cannot supply additional trigger evidence.
                # Only accepted observation times advance the required dwell.
                if observation_clock - pending[0] >= duration:
                    watch["active"] = True
                    self._watch_pending.pop(watch_id, None)
                    changed = True
                    self._add_event(watch, "triggered", value, record)
            else:
                # Hysteresis applies to an active watch. A pending trigger needs
                # every observed value to continue satisfying the trigger bound.
                self._watch_pending.pop(watch_id, None)
                if watch.get("since") is not None:
                    watch["since"] = None
                    changed = True
        if changed:
            self._save()

    def _add_event(self, watch: dict[str, Any], state: str, value: float, record: SensorRecord | None = None) -> None:
        events = self.config.setdefault("events", [])
        selected = events[min(self.event_index, len(events) - 1)] if self.alerts_show_events and events else None
        low_direction = watch.get("direction") == "below"
        events.insert(0, {
            "time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "watch": watch.get("id", ""),
            "sensor": watch.get("sensor", ""),
            "label": watch.get("label", watch.get("sensor", "")),
            "state": state,
            "value": value,
            "unit": record.reading.unit if record is not None else watch.get("unit", ""),
            "direction": "below" if low_direction else "above",
            "trigger": watch.get("below" if low_direction else "above"),
            "rearm": watch.get("above" if low_direction else "below"),
            "duration": watch.get("duration", 0.0),
            "source_mode": self.store.source_mode,
        })
        del events[MAX_WATCH_EVENTS:]
        if selected is not None:
            self.event_index = next((index for index, event in enumerate(events) if event is selected), len(events) - 1)
            self._selection_scroll_pending.add("events")
        self._message(f"{watch.get('label', 'Sensor')} watch {state}: {value:g}", 6)

    def _open_event_detail(self, index: int | None = None) -> None:
        events = self.config.get("events", [])
        if not events:
            self._message("There are no recorded watch events")
            return
        self.event_index = min(len(events) - 1, max(0, self.event_index if index is None else index))
        # Detail remains stable if a fresh event arrives at the head of the list.
        self.event_detail = copy.deepcopy(events[self.event_index])
        self.event_detail_scroll = 0
        self.overlay = "event_detail"

    def _open_event_history(self) -> None:
        if not self.event_detail or not self.event_detail.get("sensor"):
            self._message("This event has no sensor key")
            return
        self.selected_sensor = self.event_detail["sensor"]
        self.view = "history"
        self.overlay = None
        self.event_detail = None

    @staticmethod
    def _restore_drag_geometry(config: dict[str, Any], drag: dict[str, Any]) -> None:
        """Project the committed geometry into live state or a save snapshot."""
        if drag["axis"] == "recent_column":
            config["history_column_widths"] = copy.deepcopy(drag["before_widths_setting"])
        elif drag["axis"] == "cards_column":
            config["cards_column_widths"] = copy.deepcopy(drag["before_widths_setting"])
        elif drag["axis"] == "recent_chart_split":
            key = drag["key"]
            widths = config.setdefault("history_stats_widths", {})
            if drag["before_stats_width"] is None:
                widths.pop(key, None)
            else:
                widths[key] = drag["before_stats_width"]
        elif drag["axis"] == "recent_card":
            key = drag["key"]
            rows = config.setdefault("history_chart_rows", {})
            if drag["before_chart_rows"] is None:
                rows.pop(key, None)
            else:
                rows[key] = drag["before_chart_rows"]
        elif drag["axis"] in {"column", "row"}:
            config["column_ratio"] = drag["before_column"]
            config["row_ratio"] = drag["before_row"]

    def _cancel_drag(self) -> None:
        if not self.drag:
            return
        self._restore_drag_geometry(self.config, self.drag)
        if self.drag["axis"] in {"column", "row"}:
            self.column_ratio = self.drag["before_column"]
            self.row_ratio = self.drag["before_row"]
        self.drag = None

    def _handle_event(self, event: Event) -> None:
        if self.drag and event.kind in {"key", "text", "paste", "eof"}:
            self._cancel_drag()
            if event.kind == "key" and event.key == "escape":
                return
        if event.kind == "eof":
            self.quit_requested = True
            return
        if event.kind == "focus" and event.action == "out":
            self.last_click = None
            self.last_right_click = None
            if self.drag:
                self._cancel_drag()
            return
        if event.kind == "mouse":
            if self.mouse_enabled:
                self._handle_mouse(event)
            return
        if event.kind == "paste":
            self._handle_paste(event.text, event.truncated)
            return
        if event.kind == "text":
            self._handle_text(event.text)
            return
        if event.kind == "key":
            self._handle_key(event.key, event)

    def _handle_text(self, value: str) -> None:
        if self.overlay == "settings":
            if self.settings_draft is None:
                return
            key = SETTINGS_FIELDS[self.settings_index][0]
            if self._recorded_setting(key):
                return
            if key in NUMERIC_SETTINGS and all(char in "0123456789.+-eE" for char in value):
                current = str(self.settings_draft[key]) if self.settings_editing else ""
                updated = self._extend_numeric_draft(current, value)
                if updated is not None:
                    self.settings_draft[key] = updated
                    self.settings_editing = True
            elif value == " " and key not in NUMERIC_SETTINGS:
                self._adjust_setting(1)
        elif self.overlay in {"palette", "cards_edit", "filter"}:
            self._append_search_text(value)
        elif self.overlay == "history_group_name":
            if value.isprintable():
                self._append_group_name(value)
        elif self.overlay == "event_detail":
            if value.lower() == "h":
                self._open_event_history()
        elif self.overlay == "history_groups":
            if value.lower() == "n":
                self._open_history_group_name("new")
            elif value.lower() == "r":
                self._open_history_group_name("rename")
            elif value.lower() == "d":
                self._request_history_group_delete()
            elif value.lower() == "g":
                self.overlay = None
            elif value == " ":
                self._toggle_history_group_metric()
            return
        elif self.overlay == "history_group_delete":
            if value.lower() == "y":
                self._finish_history_group_delete()
            elif value.lower() == "n":
                self.group_delete_name = None
                self.overlay = "history_groups"
            return
        elif self.overlay == "watch_form" and self.watch_form:
            if value.lower() == "d":
                self._toggle_watch_direction()
                return
            fields = self.watch_form["fields"]
            current = fields[self.watch_form_field]
            if all(char in "0123456789.+-eE" for char in value):
                updated = self._extend_numeric_draft(current, value)
                if updated is not None:
                    fields[self.watch_form_field] = updated
        elif self.overlay == "theme_hex":
            if value in "0123456789abcdefABCDEF" and len(self.theme_colour_draft) < 7:
                self.theme_colour_draft += value
        elif self.overlay == "watch_delete":
            return
        elif self.theme_editing and self.view == "theme":
            if value.lower() == "c":
                self._dispatch("theme.cycle")
            elif value.lower() == "i":
                self._dispatch("theme.interpolation")
            elif value == "+":
                self._dispatch("theme.variation_up")
            elif value == "-":
                self._dispatch("theme.variation_down")
            elif value.lower() == "a":
                self._dispatch("theme.anchor_add")
            elif value.lower() == "x":
                self._dispatch("theme.anchor_remove")
            elif value.lower() == "l":
                self._dispatch("theme.anchor_lock")
            elif value.lower() == "h":
                self._dispatch("theme.anchor_edit")
            elif value.lower() == "s":
                self._dispatch("theme.seed_next")
            elif value == ",":
                self._dispatch("theme.anchor_position_left")
            elif value == ".":
                self._dispatch("theme.anchor_position_right")
        elif value == "/":
            self._dispatch("sensor.filter")
        elif value == "?":
            self._dispatch("view.help")
        elif self.view == "alerts" and self.alerts_show_events and value.lower() in {"x", " "}:
            return
        elif self.view == "recent" and value in {"[", "]"}:
            self._dispatch("history.columns_less" if value == "[" else "history.columns_more")
        elif value == " " and (self.view == "alerts" or (self.view == "dashboard" and self.focused_tile == "alerts")):
            self._dispatch("watch.toggle_enabled")
        else:
            self._dispatch_by_key(value.lower())

    def _append_search_text(self, value: str, *, pasted: bool = False) -> None:
        limit = 128 if self.overlay == "palette" else MAX_QUERY_LENGTH
        if len(self.overlay_query) + len(value) > limit:
            # A partial key or quoted phrase can select a different reading.
            # Reject the whole insertion so no shortened query is applied.
            message = f"Paste not inserted: limit {limit} chars" if pasted else f"Search limit: {limit} characters"
            self._message(message, 6)
            return
        self.overlay_query += value
        self.overlay_index = 0
        self.cards_candidate_index = 0

    def _extend_numeric_draft(self, current: str, value: str) -> str | None:
        if len(current) + len(value) > MAX_NUMERIC_DRAFT_LENGTH:
            self._message(f"Numeric limit: {MAX_NUMERIC_DRAFT_LENGTH} characters", 6)
            return None
        return current + value

    def _append_group_name(self, value: str, *, pasted: bool = False) -> None:
        if len(self.overlay_query) + len(value) > MAX_GROUP_NAME_LENGTH:
            message = (f"Paste not inserted: limit {MAX_GROUP_NAME_LENGTH} chars" if pasted
                       else f"Name limit: {MAX_GROUP_NAME_LENGTH} characters")
            self._message(message, 6)
            return
        self.overlay_query += value

    def _handle_paste(self, text: str, truncated: bool = False) -> None:
        """Insert plain text only into a deliberately opened editing field."""
        if truncated:
            self._message("Paste exceeds 16,384 characters; no text was inserted", 5)
            return
        if self.overlay == "settings" and self._recorded_setting(SETTINGS_FIELDS[self.settings_index][0]):
            self._message("Replay source timing comes from the recording")
            return
        value = _safe_text(text)
        if self.overlay in {"palette", "filter", "cards_edit"}:
            self._append_search_text(value, pasted=True)
        elif self.overlay == "history_group_name":
            self._append_group_name(value, pasted=True)
        elif self.overlay == "theme_hex":
            colour = value.strip().removeprefix("#")
            if len(colour) == 6 and all(char in "0123456789abcdefABCDEF" for char in colour):
                self.theme_colour_draft = "#" + colour
            else:
                self._message("Paste a six-digit hex colour, with or without #")
        elif self.overlay == "watch_form" or (self.overlay == "settings" and SETTINGS_FIELDS[self.settings_index][0] in NUMERIC_SETTINGS):
            number_text = value.strip()
            if len(number_text) > MAX_NUMERIC_DRAFT_LENGTH:
                self._message(f"Paste not inserted: limit {MAX_NUMERIC_DRAFT_LENGTH} chars", 6)
                return
            try:
                number = float(number_text)
                if not math.isfinite(number):
                    raise ValueError
            except (ValueError, OverflowError):
                self._message("Paste a finite numeric value into this field")
                return
            number_text = self._numeric_draft(number)
            if self.overlay == "watch_form" and self.watch_form is not None:
                self.watch_form["fields"][self.watch_form_field] = number_text
            elif self.settings_draft is not None:
                self.settings_draft[SETTINGS_FIELDS[self.settings_index][0]] = number_text
                self.settings_editing = True
        else:
            self._message("Pasted text is accepted only in an editing field")

    def _handle_key(self, key: str, event: Event) -> None:
        if key in {"ctrl+c", "ctrl+d"}:
            self.quit_requested = True
            return
        if key == "f2":
            self._dispatch("ui.toggle_chrome")
            return
        if key == "f3":
            self._dispatch("ui.settings")
            return
        if key == "f4":
            self._dispatch("replay.toggle_pause")
            return
        if self.overlay == "settings":
            if key == "escape":
                self.overlay = None
                self.settings_draft = None
            elif key in {"enter", "ctrl+s"}:
                self._save_settings()
            elif key in {"up", "down", "tab"}:
                delta = -1 if key == "up" or (key == "tab" and event.shift) else 1
                self.settings_index = (self.settings_index + delta) % len(SETTINGS_FIELDS)
                self.settings_editing = False
            elif key in {"left", "right"}:
                self._adjust_setting(-1 if key == "left" else 1)
            elif key in {"backspace", "ctrl+a"} and self.settings_draft is not None:
                field = SETTINGS_FIELDS[self.settings_index][0]
                if field in NUMERIC_SETTINGS and not self._recorded_setting(field):
                    self.settings_draft[field] = "" if key == "ctrl+a" else str(self.settings_draft[field])[:-1]
                    self.settings_editing = True
            return
        if self.overlay == "event_detail":
            if key == "escape":
                self.overlay = None
                self.event_detail = None
            elif key == "enter":
                self._open_event_history()
            elif key in {"up", "down", "pageup", "pagedown"}:
                amount = 5 if key in {"pageup", "pagedown"} else 1
                self.event_detail_scroll = max(0, self.event_detail_scroll + (-amount if key in {"up", "pageup"} else amount))
            elif key in {"home", "end"}:
                self.event_detail_scroll = 1_000_000 if key == "end" else 0
            return
        if self.overlay == "palette":
            if key == "escape" or key == "ctrl+p":
                self.overlay = None
                self.overlay_query = ""
            elif key in {"up", "down", "home", "end", "pageup", "pagedown"}:
                self.overlay_index = self._dialog_selection(key, self.overlay_index, len(self._filtered_commands()))
            elif key == "enter":
                rows = self._filtered_commands()
                if rows:
                    self._dispatch(rows[self.overlay_index % len(rows)].id)
            elif key == "backspace":
                self.overlay_query = self.overlay_query[:-1]
                self.overlay_index = 0
            elif key == "ctrl+a":
                self.overlay_query = ""
                self.overlay_index = 0
            return
        if self.overlay == "cards_edit":
            if key == "escape":
                self.overlay = None
                self.overlay_query = ""
            elif key in {"up", "down", "home", "end", "pageup", "pagedown"}:
                records, _ = self.store.snapshot()
                self.cards_candidate_index = self._dialog_selection(key, self.cards_candidate_index, len(self._card_candidates(records)))
            elif key == "enter":
                records, _ = self.store.snapshot()
                candidates = self._card_candidates(records)
                if candidates:
                    index = min(self.cards_candidate_index, len(candidates) - 1)
                    self._assign_card(candidates[index].reading.key)
                else:
                    self._message("No matching readings")
            elif key == "backspace":
                self.overlay_query = self.overlay_query[:-1]
                self.cards_candidate_index = 0
            elif key == "ctrl+a":
                self.overlay_query = ""
                self.cards_candidate_index = 0
            return
        if self.overlay == "filter":
            if key == "escape":
                self.overlay = None
                self.overlay_query = ""
            elif key == "enter":
                self.filter_text = self.overlay_query.strip()
                self.overlay = None
                self._catalog_changed()
            elif key == "backspace":
                self.overlay_query = self.overlay_query[:-1]
            elif key == "ctrl+a":
                self.overlay_query = ""
            return
        if self.overlay == "watch_form":
            if key == "escape":
                self.overlay = None
                self.watch_form = None
            elif key == "tab" and event.shift:
                self.watch_form_field = max(0, self.watch_form_field - 1)
            elif key == "tab" or key == "enter":
                if self.watch_form_field < 2:
                    self.watch_form_field += 1
                else:
                    self._save_watch_form()
            elif key == "backspace" and self.watch_form:
                fields = self.watch_form["fields"]
                fields[self.watch_form_field] = fields[self.watch_form_field][:-1]
            elif key == "ctrl+a" and self.watch_form:
                self.watch_form["fields"][self.watch_form_field] = ""
            elif key in {"left", "up"} and self.watch_form:
                self.watch_form_field = max(0, self.watch_form_field - 1)
            elif key in {"right", "down"} and self.watch_form:
                self.watch_form_field = min(2, self.watch_form_field + 1)
            elif key == "ctrl+s":
                self._save_watch_form()
            return
        if self.overlay == "theme_hex":
            if key == "escape":
                self.overlay = None
            elif key == "enter":
                self._commit_theme_hex()
            elif key == "backspace":
                if len(self.theme_colour_draft) > 1:
                    self.theme_colour_draft = self.theme_colour_draft[:-1]
            elif key == "ctrl+a":
                self.theme_colour_draft = "#"
            return
        if self.overlay == "history_group_name":
            if key == "escape":
                self.overlay = "history_groups"
                self.group_name_mode = None
            elif key == "enter":
                self._save_history_group_name()
            elif key == "backspace":
                self.overlay_query = self.overlay_query[:-1]
            elif key == "ctrl+a":
                self.overlay_query = ""
            return
        if self.overlay == "history_group_delete":
            if key in {"escape", "n"}:
                self.group_delete_name = None
                self.overlay = "history_groups"
            elif key in {"enter", "y"}:
                self._finish_history_group_delete()
            return
        if self.overlay == "history_groups":
            keys = self.config.get("history_keys", [])
            if key == "escape":
                self.overlay = None
            elif key == "up" and keys:
                self.group_metric_index = max(0, self.group_metric_index - 1)
            elif key == "down" and keys:
                self.group_metric_index = min(len(keys) - 1, self.group_metric_index + 1)
            elif key in {"pageup", "pagedown"} and keys:
                delta = -6 if key == "pageup" else 6
                self.group_metric_index = min(len(keys) - 1, max(0, self.group_metric_index + delta))
            elif key in {"home", "end"} and keys:
                self.group_metric_index = len(keys) - 1 if key == "end" else 0
            elif key == "left":
                self._cycle_history_group(-1)
            elif key == "right":
                self._cycle_history_group(1)
            elif key == "enter":
                self._toggle_history_group_metric()
            return
        if self.overlay == "watch_delete":
            if key in {"escape", "n"}:
                self.overlay = None
            elif key in {"enter", "y"}:
                self._remove_watch()
            elif key in {"left", "right"}:
                self.watch_delete_index = min(max(0, self.watch_delete_index), max(0, len(self.config.get("watches", [])) - 1))
            return
        if self.theme_editing and self.view == "theme":
            if key == "escape":
                self._dispatch("theme.cancel")
            elif key == "enter":
                self._dispatch("theme.commit")
            elif key == "left":
                self._dispatch("theme.anchor_prev")
            elif key == "right":
                self._dispatch("theme.anchor_next")
            elif key == "up":
                self._dispatch("theme.hue_up")
            elif key == "down":
                self._dispatch("theme.hue_down")
            elif key in {"home", "end"}:
                anchors = (self.theme_working or {}).get("palette", {}).get("anchors", [])
                self.theme_anchor_index = max(0, len(anchors) - 1) if key == "end" else 0
            elif key == "ctrl+p":
                self._dispatch("command_palette.open")
            elif key == "backspace":
                return
            return

        if self.view == "theme" and key in {"up", "down", "left", "right"}:
            self._cycle_theme(-1 if key in {"up", "left"} else 1)
            return
        if self.view == "alerts" and key == "tab":
            self._dispatch("alerts.toggle_events")
            return
        if self.view == "alerts" and self.alerts_show_events and key == "enter":
            self._open_event_detail()
            return
        if self.view == "alerts" and self.alerts_show_events and key in {"space", "x"}:
            return

        if self.view == "recent" and key in {"left", "right"}:
            self._cycle_history_group(-1 if key == "left" else 1)
            return
        if self.view == "recent" and key in {"up", "down"}:
            self._move_recent_selection(-1 if key == "up" else 1)
            return
        if self.view == "cards" and key in {"up", "down"} and event.control:
            self._dispatch("cards.move_previous" if key == "up" else "cards.move_next")
            return
        if self.view == "cards" and key in {"up", "down", "left", "right"}:
            self._move_cards_selection(-1 if key in {"up", "left"} else 1)
            return
        if self.view == "cards" and key in {"enter", "delete"}:
            self._dispatch("cards.edit" if key == "enter" else "cards.remove")
            return
        if key in {"home", "end"}:
            self._move_to_boundary(key == "end")
            return
        if key == "enter" and (self.view == "alerts" or (self.view == "dashboard" and self.focused_tile == "alerts")):
            self._dispatch("watch.edit")
            return

        if key == "escape":
            if self.drag:
                self._cancel_drag()
                return
            if self.maximized_tile:
                self.maximized_tile = None
                self._save()
            return
        if key == "up" or key == "down":
            self._move_selection(-1 if key == "up" else 1)
            return
        if key == "pageup" or key == "pagedown":
            self._page_selection(-1 if key == "pageup" else 1)
            return
        if key == "enter" and not self._catalog_action_allowed():
            return
        if key == "enter" and self.selected_sensor:
            self._dispatch("view.history")
            return
        self._dispatch_by_key(key)

    def _dialog_selection(self, key: str, index: int, count: int) -> int:
        last = max(0, count - 1)
        if key == "home":
            return 0
        if key == "end":
            return last
        amount = self._page_sizes.get(self.overlay or "", 1) if key in {"pageup", "pagedown"} else 1
        direction = -1 if key in {"up", "pageup"} else 1
        return min(last, max(0, index + direction * max(1, amount)))

    def _dispatch_by_key(self, key: str) -> None:
        for command in COMMANDS:
            if key in command.keys:
                if command.id in {"replay.slower", "replay.faster"} and (self.view != "source" or self.store.source_mode != "replay"):
                    continue
                if command.id == "alerts.toggle_events" and self.view != "alerts":
                    continue
                if command.id.startswith("cards.") and self.view != "cards":
                    continue
                if command.id == "metrics.remove_selected" and not (self.view == "dashboard" and self.focused_tile == "metrics"):
                    continue
                if command.id == "history.untrack_selected" and not (self.view == "recent" or (self.view == "dashboard" and self.focused_tile == "history")):
                    continue
                if command.id in {"watch.edit", "watch.toggle_enabled"} and self.view != "alerts" and not (self.view == "dashboard" and self.focused_tile == "alerts"):
                    continue
                if command.id in {"sensor.sort_next", "sensor.kind_next", "sensor.pinned_only", "sensor.quality_next", "sensor.filter_clear"}:
                    if self.view != "sensors" and not (self.view == "dashboard" and self.focused_tile == "sensors"):
                        continue
                if command.id in {"history.axis_toggle", "history.zoom_in", "history.zoom_out"}:
                    if self.view not in {"history", "recent", "cards"} and not (self.view == "dashboard" and self.focused_tile == "history"):
                        continue
                elif command.id.startswith(("history.chart_rows_", "history.chart_style_")):
                    if not (
                        self.view in {"recent", "cards", "history"}
                        or (self.view == "dashboard" and self.focused_tile == "history")
                    ):
                        continue
                elif command.id.startswith("history.stats_averages_"):
                    if not (
                        self.view in {"recent", "cards", "history"}
                        or (self.view == "dashboard" and self.focused_tile == "history")
                    ):
                        continue
                elif command.id.startswith("history.group_") and self.view != "recent":
                    continue
                elif command.id.startswith("history.") and command.id not in {"history.track_selected", "history.untrack_selected"} and self.view not in {"recent", "cards"}:
                    continue
                if self.view in {"recent", "cards"} and command.id.startswith(("layout.", "tile.")):
                    continue
                if (command.id.startswith("theme.") and command.id not in {"theme.previous", "theme.next", "theme.editor"}
                        and not (self.theme_editing and self.view == "theme")):
                    continue
                self._dispatch(command.id)
                return

    def _move_selection(self, delta: int) -> None:
        if self.view in {"source", "help"}:
            self.tile_scroll[self.view] = max(0, self.tile_scroll.get(self.view, 0) + delta)
            return
        if self.view == "alerts" and self.alerts_show_events:
            self.event_index = min(max(0, self.event_index + delta), max(0, len(self.config.get("events", [])) - 1))
            self._selection_scroll_pending.add("events")
            return
        records, _ = self.store.snapshot()
        if self.view == "alerts" or (self.view == "dashboard" and self.focused_tile == "alerts"):
            self.watch_index = min(max(0, self.watch_index + delta), max(0, len(self.config.get("watches", [])) - 1))
            self._selection_scroll_pending.add("alerts")
            return
        ordered, target = self._navigation_records(records)
        if ordered:
            keys = [record.reading.key for record in ordered]
            index = keys.index(self.selected_sensor) if self.selected_sensor in keys else (-1 if delta > 0 else len(keys))
            self.selected_sensor_index = min(max(0, index + delta), len(ordered) - 1)
            self.selected_sensor = ordered[self.selected_sensor_index].reading.key
            self._selection_scroll_pending.add(target)

    def _navigation_records(self, records: dict[str, SensorRecord]) -> tuple[list[SensorRecord], str]:
        if self.view == "dashboard" and self.focused_tile == "metrics":
            return self._featured_records(records), "metrics"
        if self.view == "dashboard" and self.focused_tile == "history":
            return [self._card_record(records, key) for key in self.config.get("history_keys", [])], "history"
        return self._ordered_records(records), "sensors"

    def _page_selection(self, direction: int) -> None:
        """Keyboard pages move the action target with its visible viewport."""
        if self.view in {"source", "help", "theme"}:
            self._scroll(direction, page=True)
            return
        if self.view == "history":
            # The dedicated inspector displays one reading at a time.
            self._move_selection(direction)
            return
        if self.view == "alerts" and self.alerts_show_events:
            self.event_index = self._page_position("events", len(self.config.get("events", [])), self.event_index, direction)
            return
        if self.view == "alerts" or (self.view == "dashboard" and self.focused_tile == "alerts"):
            self.watch_index = self._page_position("alerts", len(self.config.get("watches", [])), self.watch_index, direction)
            return
        if self.view == "cards":
            keys = self.config.get("cards_keys", [])
            if keys:
                self.cards_selected_index = self._page_position("cards", len(keys), self.cards_selected_index or 0, direction, keys)
                self.selected_sensor = keys[self.cards_selected_index]
            return
        if self.view == "recent":
            keys, target = self._active_history_keys(), "recent"
        else:
            records, _ = self.store.snapshot()
            ordered, target = self._navigation_records(records)
            keys = [record.reading.key for record in ordered]
        if keys:
            index = keys.index(self.selected_sensor) if self.selected_sensor in keys else 0
            index = self._page_position(target, len(keys), index, direction, keys)
            self.selected_sensor_index = index
            self.selected_sensor = keys[index]

    @staticmethod
    def _page_span(heights: list[int] | tuple[int, ...], start: int, available: int, direction: int = 1,
                   *, partial: bool = False, minimum: int = 1) -> int:
        count = 0
        for index in range(start, len(heights) if direction > 0 else -1, direction):
            if not 0 <= index < len(heights) or available < minimum:
                break
            size = heights[index]
            if count and size > available and not (partial and direction > 0):
                break
            count += 1
            available -= size
        return count

    def _page_position(self, target: str, total: int, index: int, direction: int, keys: list[str] | None = None) -> int:
        if total <= 0:
            return 0
        index = min(total - 1, max(0, index))
        layout = self._collection_layouts.get(target)
        if keys and layout and layout[0] > 0:
            columns, widths, available = layout
            offset = self._grid_offset(target, keys, columns, list(widths), available, index)
            heights = [[self._card_height(key, widths[column]) for key in keys[column::columns]]
                       for column in range(columns)]

            def span(start: int, step: int = 1) -> int:
                counts = [self._page_span(column, start, available, step, partial=True, minimum=6) for column in heights]
                return min((count for count in counts if count), default=1)

            rows = math.ceil(total / columns)
            following = min(rows - 1, offset + span(offset)) if direction > 0 else max(0, offset - span(offset - 1, -1))
            relative = min(span(following) - 1, max(0, index // columns - offset))
            position = min(total - 1, (following + relative) * columns + index % columns)
        elif target in self._stack_layouts and len(self._stack_layouts[target][0]) == total:
            heights, available = self._stack_layouts[target]
            offset = self._stack_offset(target, list(heights), available, index)
            following = (min(total - 1, offset + max(1, self._page_span(heights, offset, available))) if direction > 0
                         else max(0, offset - max(1, self._page_span(heights, offset - 1, available, -1))))
            count = max(1, self._page_span(heights, following, available))
            position = following + min(count - 1, max(0, index - offset))
        elif target in self._page_sizes:
            capacity = self._page_sizes[target]
            offset = self._list_offset(target, total, capacity, index)
            following = min(max(0, total - capacity), max(0, offset + direction * capacity))
            position = min(total - 1, following + min(capacity - 1, max(0, index - offset)))
        else:
            # Before the first render there is no measured viewport yet.
            self._selection_scroll_pending.add(target)
            return min(total - 1, max(0, index + direction * 6))
        self.tile_scroll[target] = following
        self._selection_scroll_pending.discard(target)
        if following == offset:
            return total - 1 if direction > 0 else 0
        return position

    def _move_recent_selection(self, delta: int) -> None:
        keys = self._active_history_keys()
        if not keys:
            return
        index = keys.index(self.selected_sensor) if self.selected_sensor in keys else 0
        index = min(max(0, index + delta), len(keys) - 1)
        self.selected_sensor = keys[index]
        self._selection_scroll_pending.add("recent")

    def _move_cards_selection(self, delta: int) -> None:
        keys = self.config.get("cards_keys", [])
        if not keys:
            return
        index = self.cards_selected_index if self.cards_selected_index is not None else 0
        self.cards_selected_index = min(max(0, index + delta), len(keys) - 1)
        self.selected_sensor = keys[self.cards_selected_index]
        self._selection_scroll_pending.add("cards")

    def _move_to_boundary(self, last: bool) -> None:
        """Home/End operate on the visible view, preserving stable selection IDs."""
        if self.view in {"source", "help"}:
            self.tile_scroll[self.view] = 1_000_000 if last else 0
        elif self.view == "theme":
            self._select_theme(theme_names()[-1 if last else 0])
        elif self.view == "alerts" and self.alerts_show_events:
            self.event_index = max(0, len(self.config.get("events", [])) - 1) if last else 0
            self._selection_scroll_pending.add("events")
        elif self.view == "cards":
            keys = self.config.get("cards_keys", [])
            if keys:
                self.cards_selected_index = len(keys) - 1 if last else 0
                self.selected_sensor = keys[self.cards_selected_index]
                self._selection_scroll_pending.add("cards")
        elif self.view == "recent":
            keys = self._active_history_keys()
            if keys:
                self.selected_sensor = keys[-1 if last else 0]
                self._selection_scroll_pending.add("recent")
        elif self.view == "alerts" or (self.view == "dashboard" and self.focused_tile == "alerts"):
            watches = self.config.get("watches", [])
            self.watch_index = max(0, len(watches) - 1) if last else 0
            self._selection_scroll_pending.add("alerts")
        else:
            records, _ = self.store.snapshot()
            rows, target = self._navigation_records(records)
            if rows:
                self.selected_sensor_index = len(rows) - 1 if last else 0
                self.selected_sensor = rows[self.selected_sensor_index].reading.key
                self._selection_scroll_pending.add(target)

    def _scroll(self, delta: int, page: bool = False, tile: str | None = None) -> None:
        if self.view == "alerts" and self.alerts_show_events:
            self._move_selection(delta * (6 if page else 3))
            return
        if self.view == "theme":
            if self.theme_editing:
                self._edit_theme("theme.anchor_prev" if delta < 0 else "theme.anchor_next")
            else:
                self._cycle_theme(-1 if delta < 0 else 1)
            return
        target = tile or (self.focused_tile if self.view == "dashboard" else self.view)
        amount = 6 if page else 3
        if page and target in {"help", "source"}:
            amount = self._page_sizes.get(target, 1)
        self.tile_scroll[target] = max(0, self.tile_scroll.get(target, 0) + delta * amount)
        self._selection_scroll_pending.discard(target)

    def _list_offset(self, target: str, total: int, capacity: int, selected: int | None = None) -> int:
        capacity = max(1, capacity)
        self._page_sizes[target] = capacity
        offset = min(max(0, total - capacity), max(0, self.tile_scroll.get(target, 0)))
        if target in self._selection_scroll_pending:
            self._selection_scroll_pending.discard(target)
            if selected is not None:
                if selected < offset:
                    offset = max(0, selected)
                elif selected >= offset + capacity:
                    offset = min(max(0, total - capacity), selected - capacity + 1)
        self.tile_scroll[target] = offset
        return offset

    def _stack_offset(self, target: str, heights: list[int], capacity: int, selected: int | None) -> int:
        self._stack_layouts[target] = (tuple(heights), capacity)
        offset = min(max(0, len(heights) - 1), max(0, self.tile_scroll.get(target, 0)))
        if target in self._selection_scroll_pending:
            self._selection_scroll_pending.discard(target)
            if selected is not None and 0 <= selected < len(heights):
                offset = min(offset, selected)
                used = sum(heights[offset:selected]) + min(capacity, heights[selected])
                while offset < selected and used > capacity:
                    used -= heights[offset]
                    offset += 1
        self.tile_scroll[target] = offset
        return offset

    def _handle_mouse(self, event: Event) -> None:
        if self.drag and event.action in {"press", "wheel"}:
            self._cancel_drag()
        if event.action == "move" and self.drag:
            width, height = shutil.get_terminal_size((120, 40))
            if self.drag["axis"] == "cards_reorder":
                if event.x != self.drag["start_x"] or event.y != self.drag["start_y"]:
                    if not self.drag.get("moved"):
                        self._message("Release over another card to move it · Esc cancels")
                    self.drag["moved"] = True
                target = self._hit(event.x, event.y)
                if target and target.action == "cards_card":
                    self.drag["target_index"] = int(target.payload)
            elif self.drag["axis"] == "column":
                available = max(1, width - 3)
                self.column_ratio = min(0.78, max(0.22, (event.x - 1) / available))
            elif self.drag["axis"] == "row":
                top = 1 if self.config.get("chrome_hidden") else 3
                body_height = max(1, height - top - 3)
                self.row_ratio = min(0.78, max(0.22, (event.y - top) / body_height))
            elif self.drag["axis"] == "recent_column":
                widths = self.drag["before_widths"].copy()
                column = self.drag["column"]
                pair_width = widths[column] + widths[column + 1]
                left_width = widths[column] + event.x - self.drag["start_x"]
                left_width = min(pair_width - 24, max(24, left_width))
                widths[column] = left_width
                widths[column + 1] = pair_width - left_width
                self._set_recent_column_widths(widths)
            elif self.drag["axis"] == "cards_column":
                widths = self.drag["before_widths"].copy()
                column = self.drag["column"]
                pair_width = widths[column] + widths[column + 1]
                left_width = widths[column] + event.x - self.drag["start_x"]
                left_width = min(pair_width - 24, max(24, left_width))
                widths[column] = left_width
                widths[column + 1] = pair_width - left_width
                self._set_cards_column_widths(widths)
            elif self.drag["axis"] == "recent_card":
                key = self.drag["key"]
                rows = min(
                    MAX_HISTORY_CHART_ROWS,
                    max(1, self.drag["start_rows"] + event.y - self.drag["start_y"]),
                )
                self.config.setdefault("history_chart_rows", {})[key] = rows
            elif self.drag["axis"] == "recent_chart_split":
                key = self.drag["key"]
                stats_width = min(
                    self.drag["max_stats_width"],
                    max(7, self.drag["start_stats_width"] - event.x + self.drag["start_x"]),
                )
                self.config.setdefault("history_stats_widths", {})[key] = stats_width
            return
        if event.action == "release" and self.drag:
            drag = self.drag
            self.drag = None
            if drag["axis"] == "cards_reorder":
                source = int(drag["source_index"])
                target = drag.get("target_index")
                keys = self.config.setdefault("cards_keys", [])
                if not drag.get("moved"):
                    self.cards_selected_index = source
                    self._open_cards_editor(source)
                elif target is not None and 0 <= source < len(keys) and 0 <= int(target) < len(keys):
                    self._reorder_card(source, int(target))
                return
            self._save()
            if drag["axis"] == "recent_column":
                self._message("Recent History column widths updated")
            elif drag["axis"] == "cards_column":
                self._message("Cards column widths updated")
            elif drag["axis"] == "recent_card":
                self._message(f"History chart height: {self._history_chart_rows(drag['key'])} rows")
            elif drag["axis"] == "recent_chart_split":
                widths = self.config.setdefault("history_stats_widths", {})
                self._message(f"Chart/readout split: {widths.get(drag['key'], drag['start_stats_width'])} cells")
            return
        if event.action == "wheel":
            if self.overlay:
                if self.overlay == "palette":
                    command_count = len(self._filtered_commands())
                    self.overlay_index = min(
                        max(0, command_count - 1),
                        max(0, self.overlay_index - event.wheel),
                    )
                elif self.overlay == "settings":
                    self.settings_index = min(len(SETTINGS_FIELDS) - 1, max(0, self.settings_index - event.wheel))
                    self.settings_editing = False
                elif self.overlay == "cards_edit":
                    records, _ = self.store.snapshot()
                    count = len(self._card_candidates(records))
                    self.cards_candidate_index = min(max(0, count - 1), max(0, self.cards_candidate_index - event.wheel))
                elif self.overlay == "history_groups":
                    count = len(self.config.get("history_keys", []))
                    self.group_metric_index = min(max(0, count - 1), max(0, self.group_metric_index - event.wheel))
                elif self.overlay == "event_detail":
                    self.event_detail_scroll = max(0, self.event_detail_scroll - event.wheel * 3)
                return
            tile_hit = next((region for region in reversed(self.hits) if region.action == "tile_focus" and region.contains(event.x, event.y)), None)
            tile = tile_hit.payload if tile_hit else None
            self._scroll(-event.wheel, tile=tile)
            return
        if event.action == "press" and event.button == 2:
            self.last_click = None
            if self.overlay:
                self.last_right_click = None
                return
            hit = self._hit(event.x, event.y)
            if hit and hit.action in {"metric_select", "history_select", "recent_metric_select", "cards_card"}:
                now = time.monotonic()
                target = (hit.action, str(hit.payload))
                is_double = bool(self.last_right_click and now - self.last_right_click[0] <= 0.5 and self.last_right_click[1:] == target)
                self.last_right_click = None if is_double else (now, *target)
                if is_double:
                    if hit.action == "metric_select":
                        self._remove_metric(str(hit.payload))
                    elif hit.action == "cards_card":
                        self._remove_card(int(hit.payload))
                    else:
                        self._remove_history_metric(str(hit.payload))
                else:
                    self._message("Right-click the same metric again to remove it")
            else:
                self.last_right_click = None
            return
        if event.action != "press" or event.button != 0:
            return
        self.last_right_click = None
        hit = self._hit(event.x, event.y)
        if self.overlay:
            self.last_click = None
            overlay_actions = {
                "overlay_surface", "palette_close", "palette_command", "filter_apply", "watch_field",
                "watch_save", "watch_cancel", "watch_direction", "watch_delete_confirm", "watch_delete_cancel",
                "theme_hex_save", "theme_hex_cancel", "history_group_cycle", "history_group_action",
                "history_group_metric", "history_group_name_save", "history_group_name_cancel",
                "history_group_delete_confirm", "history_group_delete_cancel", "cards_candidate",
                "cards_remove",
                "settings_field", "settings_adjust", "settings_save", "settings_cancel",
                "event_history", "event_close",
            }
            if hit and hit.action in overlay_actions:
                self._activate_hit(hit)
            else:
                # Consume an outside click while dismissing the top overlay.
                self.overlay = None
                self.watch_form = None
            return
        if hit and hit.action == "recent_column_resize":
            payload = hit.payload if isinstance(hit.payload, dict) else {}
            self.last_click = None
            self.drag = {
                "axis": "recent_column",
                "column": int(payload.get("column", 0)),
                "before_widths": list(payload.get("widths", [])),
                "before_widths_setting": copy.deepcopy(self.config.get("history_column_widths", [])),
                "start_x": event.x,
            }
            return
        if hit and hit.action == "cards_column_resize":
            payload = hit.payload if isinstance(hit.payload, dict) else {}
            self.last_click = None
            self.drag = {
                "axis": "cards_column",
                "column": int(payload.get("column", 0)),
                "before_widths": list(payload.get("widths", [])),
                "before_widths_setting": copy.deepcopy(self.config.get("cards_column_widths", [])),
                "start_x": event.x,
            }
            return
        if hit and hit.action == "recent_card_resize":
            key = str(hit.payload)
            chart_rows = self.config.setdefault("history_chart_rows", {})
            self.last_click = None
            self.drag = {
                "axis": "recent_card",
                "key": key,
                "start_y": event.y,
                "start_rows": self._history_chart_rows(key),
                "before_chart_rows": chart_rows.get(key),
            }
            return
        if hit and hit.action == "recent_chart_split":
            payload = hit.payload if isinstance(hit.payload, dict) else {}
            key = str(payload.get("key", ""))
            stats_widths = self.config.setdefault("history_stats_widths", {})
            self.last_click = None
            self.drag = {
                "axis": "recent_chart_split",
                "key": key,
                "start_x": event.x,
                "start_stats_width": int(payload.get("stats_width", 7)),
                "max_stats_width": int(payload.get("max_stats_width", 7)),
                "before_stats_width": stats_widths.get(key),
            }
            return
        if hit and hit.action in {"column_divider", "row_divider"}:
            self.last_click = None
            self.drag = {
                "axis": "column" if hit.action == "column_divider" else "row",
                "before_column": self.column_ratio,
                "before_row": self.row_ratio,
            }
            return
        if hit and hit.action == "cards_card":
            self.last_click = None
            self.cards_selected_index = int(hit.payload)
            keys = self.config.get("cards_keys", [])
            if 0 <= self.cards_selected_index < len(keys):
                self.selected_sensor = keys[self.cards_selected_index]
            self.drag = {
                "axis": "cards_reorder",
                "source_index": int(hit.payload),
                "target_index": int(hit.payload),
                "start_x": event.x,
                "start_y": event.y,
                "moved": False,
            }
            return
        if hit and hit.action in {"sensor_select", "metric_select"}:
            now = time.monotonic()
            is_double = bool(
                self.last_click
                and now - self.last_click[0] <= 0.5
                and self.last_click[1:] == (hit.action, hit.payload)
            )
            self.last_click = None if is_double else (now, hit.action, hit.payload)
            self._activate_hit(hit)
            if hit.action == "sensor_select" and not self._catalog_action_allowed():
                self.last_click = None
                return
            if is_double:
                if hit.action == "sensor_select":
                    self._add_metric(str(hit.payload))
                else:
                    self._add_history_metric(str(hit.payload))
            return
        self.last_click = None
        if hit:
            self._activate_hit(hit)

    def _hit(self, x: int, y: int) -> HitRegion | None:
        for region in reversed(self.hits):
            if region.contains(x, y):
                return region
        return None

    def _activate_hit(self, hit: HitRegion) -> None:
        if hit.action == "command":
            self._dispatch(str(hit.payload))
        elif hit.action == "tile_hide":
            self._hide_tile(str(hit.payload))
        elif hit.action == "tile_maximize":
            self._maximize_tile(str(hit.payload))
        elif hit.action == "tile_focus":
            self._tile_focus(str(hit.payload))
        elif hit.action == "sensor_select":
            self.selected_sensor = str(hit.payload)
            records, _ = self.store.snapshot()
            ordered_keys = [record.reading.key for record in self._ordered_records(records)]
            if self.selected_sensor in ordered_keys:
                self.selected_sensor_index = ordered_keys.index(self.selected_sensor)
            self._tile_focus("sensors" if self.view in {"dashboard", "sensors"} else "history")
        elif hit.action == "metric_select":
            self.selected_sensor = str(hit.payload)
            self._tile_focus("metrics")
        elif hit.action == "history_select":
            self.selected_sensor = str(hit.payload)
            self._tile_focus("history")
        elif hit.action == "recent_metric_select":
            self.selected_sensor = str(hit.payload)
        elif hit.action == "cards_candidate":
            self._assign_card(str(hit.payload))
        elif hit.action == "cards_remove":
            if self.cards_edit_index is not None:
                self._remove_card(self.cards_edit_index)
        elif hit.action == "history_group_cycle":
            self._cycle_history_group(int(hit.payload))
        elif hit.action == "history_group_action":
            action = str(hit.payload)
            if action == "new":
                self._open_history_group_name("new")
            elif action == "rename":
                self._open_history_group_name("rename")
            elif action == "delete":
                self._request_history_group_delete()
            elif action == "done":
                self.overlay = None
        elif hit.action == "history_group_metric":
            self._toggle_history_group_metric(str(hit.payload))
            keys = self.config.get("history_keys", [])
            self.group_metric_index = keys.index(hit.payload) if hit.payload in keys else 0
        elif hit.action == "history_group_name_save":
            self._save_history_group_name()
        elif hit.action == "history_group_name_cancel":
            self.group_name_mode = None
            self.overlay = "history_groups"
        elif hit.action == "history_group_delete_confirm":
            self._finish_history_group_delete()
        elif hit.action == "history_group_delete_cancel":
            self.group_delete_name = None
            self.overlay = "history_groups"
        elif hit.action == "watch_select":
            self.watch_index = int(hit.payload)
            self.view = "alerts"
        elif hit.action == "palette_command":
            self._dispatch(str(hit.payload))
        elif hit.action == "palette_close":
            self.overlay = None
            self.overlay_query = ""
        elif hit.action == "filter_apply":
            self.filter_text = self.overlay_query.strip()
            self.overlay = None
            self._catalog_changed()
        elif hit.action == "settings_field":
            self.settings_index = int(hit.payload)
            self.settings_editing = False
        elif hit.action == "settings_adjust":
            self.settings_index, direction = hit.payload
            self._adjust_setting(direction)
        elif hit.action == "settings_save":
            self._save_settings()
        elif hit.action == "settings_cancel":
            self.overlay = None
            self.settings_draft = None
        elif hit.action == "watch_field":
            self.watch_form_field = int(hit.payload)
        elif hit.action == "watch_save":
            self._save_watch_form()
        elif hit.action == "watch_direction":
            self._toggle_watch_direction()
        elif hit.action == "watch_cancel":
            self.overlay = None
            self.watch_form = None
        elif hit.action == "watch_delete_confirm":
            self._remove_watch()
        elif hit.action == "watch_delete_cancel":
            self.overlay = None
        elif hit.action == "theme_hex_save":
            self._commit_theme_hex()
        elif hit.action == "theme_hex_cancel":
            self.overlay = None
        elif hit.action == "theme_anchor":
            self.theme_anchor_index = int(hit.payload)
        elif hit.action == "theme_select":
            self._select_theme(str(hit.payload))
        elif hit.action == "event_open":
            self._open_event_detail(int(hit.payload))
        elif hit.action == "event_history":
            self._open_event_history()
        elif hit.action == "event_close":
            self.overlay = None
            self.event_detail = None
        elif hit.action == "theme_commit":
            self._dispatch("theme.commit")
        elif hit.action == "theme_cancel":
            self._dispatch("theme.cancel")

    def run(self) -> int:
        self.reader.start()
        try:
            with TerminalSession(mouse=self.mouse_enabled) as terminal:
                self._terminal_session = terminal
                dirty = True
                refresh_at = 0.0
                while not self.quit_requested:
                    width, height = shutil.get_terminal_size((120, 40))
                    width = max(1, width)
                    height = max(1, height)
                    if self.previous_size != (width, height):
                        sys.stdout.write("\x1b[2J")
                        self.previous_frame = None
                        self.previous_size = (width, height)
                        dirty = True
                    if dirty or self._source_updated.is_set() or time.monotonic() >= refresh_at:
                        # Clear before reading. An update arriving during the
                        # snapshot/draw stays set for the next frame.
                        self._source_updated.clear()
                        frame_started = time.monotonic()
                        records, status = self.store.snapshot()
                        self._check_watches(records, status)
                        self._render_frame(width, height, records, status)
                        dirty = False
                        now = time.monotonic()
                        refresh_at = now + self._refresh_delay(status)
                        if self.status_message and self.status_deadline > frame_started:
                            refresh_at = min(refresh_at, max(now + 0.001, self.status_deadline))
                    event = terminal.next_event(min(0.08, max(0.0, refresh_at - time.monotonic())))
                    if event:
                        self._handle_event(event)
                        dirty = True
        except KeyboardInterrupt:
            self.quit_requested = True
        finally:
            self._terminal_session = None
            self._cancel_drag()
            self.reader.stop()
            if self.theme_editing:
                self._dispatch("theme.cancel")
            if not self.config_error:
                self._save()
        if self.save_error:
            # A first failure can occur during the final save, after the last
            # canvas has disappeared. Report it only after terminal restoration
            # and worker cleanup, including under legacy Windows code pages.
            message = f"HWiNFOterm: {_safe_text(self.save_error)}\n"
            encoding = getattr(sys.stderr, "encoding", None)
            if encoding:
                message = message.encode(encoding, errors="backslashreplace").decode(encoding)
            sys.stderr.write(message)
            return 2
        return 0

    def _refresh_delay(self, status: SourceStatus) -> float:
        """Refresh clocks without rebuilding static canvases on every key poll."""
        delay = 1.0
        moving_replay = (self.store.source_mode == "replay" and not getattr(self.reader, "finished", False)
                         and not getattr(self.reader, "paused", False))
        moving_history = (self.config.get("history_x_axis") == "time"
                          and self.view in {"dashboard", "history", "recent", "cards"}
                          and (self.store.source_mode != "replay" or moving_replay))
        if moving_history or (moving_replay and self.view == "source"):
            delay = 0.25
        if status.state in {"connected", "demo", "replay"} and (self.store.source_mode != "replay" or moving_replay):
            age = self.store.source_age()
            if age is not None:
                until_stale = self.store.stale_after - age
                if moving_replay:
                    until_stale /= self.reader.speed
                delay = min(delay, max(0.001, until_stale))
        return max(0.001, delay)

    def _render_frame(self, width: int, height: int, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        if self._rendered_size is not None and self._rendered_size != (width, height):
            # Pointer coordinates belong to the old layout. A terminal resize
            # cannot turn an unfinished preview into a committed adjustment.
            self._cancel_drag()
        self._rendered_size = (width, height)
        canvas = Canvas(width, height, self.ascii_only)
        self.hits = []
        if width < 40 or height < 10:
            self._draw_resize_prompt(canvas, width, height)
        else:
            if self.config.get("chrome_hidden"):
                self.draw_y_offset = 0
                self._draw_compact_chrome(canvas, width, status)
                page_canvas = ShiftedCanvas(canvas, -2)
                self.draw_y_offset = -2
                page_height = height + 4
            else:
                self._draw_chrome(canvas, width, height, records, status)
                page_canvas = canvas
                self.draw_y_offset = 0
                page_height = height
            if self.view == "dashboard":
                self._draw_dashboard(page_canvas, width, page_height, records, status)
            elif self.view == "sensors":
                self._draw_sensors_page(page_canvas, width, page_height, records)
            elif self.view == "history":
                self._draw_history_page(page_canvas, width, page_height, records)
            elif self.view == "recent":
                self._draw_recent_page(page_canvas, width, page_height, records)
            elif self.view == "cards":
                self._draw_cards_page(page_canvas, width, page_height, records)
            elif self.view == "alerts":
                self._draw_alerts_page(page_canvas, width, page_height, records)
            elif self.view == "theme":
                self._draw_theme_page(page_canvas, width, page_height)
            elif self.view == "source":
                self._draw_source_page(page_canvas, width, page_height, records, status)
            else:
                self._draw_help_page(page_canvas, width, page_height)
            self.draw_y_offset = 0
            if not self.config.get("chrome_hidden"):
                self._draw_footer(canvas, width, height, records, status)
            if self.overlay:
                self._draw_overlay(canvas, width, height, records)
                self._draw_overlay_notice(canvas, width, height)
        output, self.previous_frame = canvas.render(self.theme, self.previous_frame)
        if output:
            sys.stdout.write(output)
            sys.stdout.flush()

    def _register(self, x: int, y: int, width: int, height: int, action: str, payload: Any = None) -> None:
        if width > 0 and height > 0:
            self.hits.append(HitRegion(x, y + self.draw_y_offset, width, height, action, payload))

    def _draw_resize_prompt(self, canvas: Canvas, width: int, height: int) -> None:
        message = "Resize Windows Terminal to at least 40 × 10 cells"
        canvas.put(max(0, (width - len(message)) // 2), max(0, height // 2), message, "status.warning", "surface.base", True)

    def _draw_chrome(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        canvas.fill(0, 0, width, " ", "text.primary", "surface.base")
        hide_label = "HIDE"
        canvas.put(1, 0, hide_label, "text.inverse", "accent.primary", True)
        self._register(1, 0, len(hide_label), 1, "command", "ui.toggle_chrome")
        title = "HWiNFOterm"
        marker = f"  REPLAY · {self._replay_phase().upper()}" if self.store.source_mode == "replay" else "  SIMULATED DATA" if self.demo else "  HWiNFO SM2"
        if width >= 60 and self.store.source_mode == "live":
            marker = "  WINDOWS TERMINAL · HWiNFO SM2"
        if self.theme_editing:
            source = f"REPLAY {self._replay_phase().upper()}" if self.store.source_mode == "replay" else "DEMO" if self.demo else "SM2"
            marker = f" {source} {'PALETTE PREVIEW' if width >= 76 else 'PREVIEW'}"
        title_x = 7
        canvas.put(title_x, 0, title, "accent.primary", "surface.base", True)
        canvas.put(title_x + len(title), 0, marker, "text.secondary", "surface.base")
        clock = dt.datetime.now().strftime("%H:%M:%S")
        if width >= 76:
            canvas.put(max(0, width - len(clock) - 2), 0, clock, "text.secondary", "surface.base")

        tabs = [
            ("Dashboard", "view.dashboard", "dashboard"),
            ("Sensors", "view.sensors", "sensors"),
            ("History", "view.history", "history"),
            ("Recent", "view.recent", "recent"),
            ("Cards", "view.cards", "cards"),
            ("Alerts", "view.alerts", "alerts"),
            ("Theme", "view.theme", "theme"),
            ("Source", "view.source", "source"),
            ("Help", "view.help", "help"),
        ]
        if width < 112:
            tabs = [(short, command, view) for short, (_, command, view) in zip(("D", "S", "H", "N", "C", "A", "T", "R", "?"), tabs)]
        x = 1
        for label, command, view in tabs:
            text = f" {label} "
            active = self.view == view
            canvas.put(x, 1, text, "text.inverse" if active else "text.secondary", "accent.primary" if active else "surface.raised", active)
            self._register(x, 1, len(text), 1, "command", command)
            x += len(text) + 1
        cmd_label = "[C]" if width < 112 else "[ Commands · Ctrl+P ]"
        cmd_x = max(1, width - len(cmd_label) - 1)
        canvas.put(cmd_x, 1, cmd_label, "accent.secondary", "surface.base", True)
        self._register(cmd_x, 1, len(cmd_label), 1, "command", "command_palette.open")

        state_colour = "accent.secondary" if status.state in {"replay", "replay_complete"} else "status.success" if status.state in {"connected", "demo"} else "status.warning" if status.state in {"stale", "connecting"} else "status.error"
        sensor_count = len(records)
        age = "—"
        source_age = self.store.source_age()
        if source_age is not None:
            age = f"{source_age:.1f}s ago"
        source_text = f"{status.state.upper()}  ·  {sensor_count} readings  ·  last change {age}  ·  {status.message}"
        canvas.fill(0, 2, width, " ", "text.secondary", "surface.raised")
        canvas.put(1, 2, source_text, state_colour, "surface.raised", status.state in {"stale", "unavailable"})

    def _replay_phase(self) -> str:
        if getattr(self.reader, "finished", False):
            return "Ended"
        return "Paused" if getattr(self.reader, "paused", False) else "Playing"

    def _draw_compact_chrome(self, canvas: Canvas, width: int, status: SourceStatus | None = None) -> None:
        if status is None:
            _, status = self.store.snapshot()
        label = "SHOW"
        canvas.fill(0, 0, width, " ", "text.secondary", "surface.raised")
        canvas.put(1, 0, label, "text.inverse", "accent.primary", True)
        self._register(1, 0, len(label), 1, "command", "ui.toggle_chrome")
        marker = "REPLAY" if self.store.source_mode == "replay" else "DEMO" if self.store.source_mode == "demo" else "SM2"
        if self.store.source_mode == "replay" and self._replay_phase() != "Playing":
            marker += " " + self._replay_phase().upper()
        if status.state in {"connecting", "stale", "unavailable"}:
            marker += " " + {"connecting": "WAIT", "stale": "STALE", "unavailable": "OFFLINE"}[status.state]
        elif self.store.source_mode == "live":
            marker += " LIVE"
        if self.theme_editing:
            marker += " PREVIEW"
        message_x = 7
        role = "status.error" if status.state == "unavailable" else "status.warning" if status.state in {"connecting", "stale"} else "accent.secondary"
        canvas.put(message_x, 0, marker, role, "surface.raised", True)
        message_x += len(marker) + 2
        message = self.save_error or (self.status_message if time.monotonic() < self.status_deadline else "")
        if message:
            canvas.put(message_x, 0, message, "status.warning" if self.save_error else "text.secondary", "surface.raised", max_width=width - message_x - 1)

    def _draw_footer(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        if height < 2:
            return
        status_y = height - 2
        hint_y = height - 1
        canvas.fill(0, status_y, width, " ", "text.secondary", "surface.raised")
        if self.save_error:
            footer, role = self.save_error, "status.warning"
        elif time.monotonic() < self.status_deadline and self.status_message:
            footer = self.status_message
            role = "status.warning" if "could not" in footer.lower() or "error" in footer.lower() else "accent.primary"
        elif self.config_error:
            footer, role = self.config_error, "status.warning"
        elif self.theme_editing:
            prefix = "REPLAY · " if self.store.source_mode == "replay" else "DEMO · " if self.demo else ""
            footer, role = prefix + "PALETTE PREVIEW · 5 Theme: Enter commits, Esc cancels", "accent.secondary"
        else:
            footer = f"REPLAY {self._replay_phase().upper()} · recorded values · watches disabled" if self.store.source_mode == "replay" else "Read-only HWiNFO reader" if not self.demo else "Synthetic demo values · never presented as hardware readings"
            role = "text.secondary"
        canvas.put(1, status_y, footer, role, "surface.raised", role != "text.secondary")

        if self.view == "dashboard":
            hints = "Tab focus   M maximize   H hide   R restore   [ ] / - = resize   Ctrl+P commands   Q quit"
        elif self.view == "sensors":
            hints = "↑↓ select   / filter   P pin   Enter history   W watch   Ctrl+P commands   Q quit"
        elif self.view == "history":
            hints = "↑↓ change sensor   2 all sensors   1 dashboard   Ctrl+P commands   Q quit"
        elif self.view == "recent":
            hints = "←→ group   ↑↓ select metric   [ ] columns   G manage groups   wheel scroll   Q quit"
        elif self.view == "cards":
            hints = "N add   Enter assign   Del remove   Ctrl+↑/↓ move   [ ] columns   ,/. height   ; style   A averages"
        elif self.view == "alerts":
            hints = ("↑↓ select event   Enter details   Home/End   Tab watches   Q quit" if self.alerts_show_events
                     else "↑↓ select watch   W add   Enter edit   Space pause   X remove   Tab events   Q quit")
        elif self.view == "theme":
            hints = "← → select   ↑ ↓ hue   A/X add/remove   H hex   Enter commit   Esc cancel   Ctrl+P commands" if self.theme_editing else "T next theme   E palette composer   Ctrl+P commands   Q quit"
        elif self.view == "source":
            if self.store.source_mode == "replay":
                action = "Restart button" if self._replay_phase() == "Ended" else "F4 resume" if self._replay_phase() == "Paused" else "F4 pause"
                hints = f"{action}  -/+ speed  ↑↓ scroll"
            else:
                hints = "Ctrl+R retry  ↑↓ scroll"
            hints += "   PgUp/PgDn   Home/End   Ctrl+P commands   Q quit"
        else:
            hints = "1–8 navigate   ? help   Ctrl+P commands   Q quit"
        hints += "   F2 header   F3 settings"
        canvas.fill(0, hint_y, width, " ", "text.secondary", "surface.base")
        canvas.put(1, hint_y, hints, "text.secondary", "surface.base", max_width=width - 2)

    def _draw_dashboard(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        top = 3
        footer = height - 2
        available_height = max(1, footer - top)
        visible = self._visible_tiles()
        if not visible:
            visible = ["metrics"]
            self.hidden_tiles.discard("metrics")
        compact = width < 68 or available_height < 12
        if compact:
            current = self.maximized_tile or self.focused_tile
            if current not in visible:
                current = visible[0]
                self.focused_tile = current
            canvas.put(1, top, f"COMPACT · focused tile: {current} · {len(self.hidden_tiles)} hidden · Tab changes focus", "status.warning", "surface.base", True)
            if available_height > 2:
                self._draw_tile(canvas, current, 0, top + 1, width, available_height - 1, records, compact=True)
        elif self.maximized_tile in visible:
            self._draw_tile(canvas, self.maximized_tile, 0, top, width, available_height, records)
        elif len(visible) == 1:
            self._draw_tile(canvas, visible[0], 0, top, width, available_height, records)
        else:
            inner_width = max(1, width - 1)
            left = min(inner_width - 28, max(28, round(inner_width * self.column_ratio)))
            right = max(1, inner_width - left - 1)
            split_x = left
            inner_height = max(1, available_height)
            upper = min(inner_height - 6, max(6, round(inner_height * self.row_ratio)))
            lower = max(1, inner_height - upper - 1)
            split_y = top + upper
            slots = [
                (0, top, left, upper),
                (split_x + 1, top, right, upper),
                (0, split_y + 1, left, lower),
                (split_x + 1, split_y + 1, right, lower),
            ]
            for index, (x, y, w, h) in enumerate(slots):
                if index < len(visible):
                    self._draw_tile(canvas, visible[index], x, y, w, h, records)
                else:
                    self._draw_empty_tile(canvas, x, y, w, h)
            divider_x = split_x
            divider_y = split_y
            canvas.fill(divider_x, top, 1, "│" if not self.ascii_only else "|", "border.strong", "surface.base")
            canvas.fill(0, divider_y, width, "─" if not self.ascii_only else "-", "border.strong", "surface.base")
            canvas.put(divider_x, divider_y, "┼" if not self.ascii_only else "+", "accent.secondary", "surface.base", True)
            self._register(divider_x, top, 1, available_height, "column_divider")
            self._register(0, divider_y, width, 1, "row_divider")
        if self.hidden_tiles:
            restore = f"  {len(self.hidden_tiles)} tile(s) hidden · [restore all]"
            x = max(1, width - len(restore) - 1)
            canvas.put(x, top, restore, "status.warning", "surface.base")
            self._register(x, top, len(restore), 1, "command", "tile.restore_all")

    def _draw_empty_tile(self, canvas: Canvas, x: int, y: int, width: int, height: int) -> None:
        if width < 5 or height < 3:
            return
        canvas.rect(x, y, width, height, "border.normal", "surface.tile")
        label = "+ restore tile"
        canvas.put(x + 2, y + height // 2, label, "text.secondary", "surface.tile")
        self._register(x, y, width, height, "command", "tile.restore_all")

    def _draw_tile(self, canvas: Canvas, tile: str, x: int, y: int, width: int, height: int, records: dict[str, SensorRecord], compact: bool = False) -> None:
        if width < 3 or height < 2:
            return
        focused = self.focused_tile == tile
        _, background, _, border = self._style("workspace", "tile", "focused" if focused else "default", "text.primary", "surface.tile")
        if focused:
            border = "accent.primary"
        canvas.rect(x, y, width, height, border, background)
        title = {
            "metrics": "LIVE METRICS",
            "sensors": "SENSOR CATALOG",
            "history": "RECENT HISTORY",
            "alerts": "WATCHES & EVENTS",
        }.get(tile, tile.upper())
        title_fg, title_bg, title_bold, _ = self._style("workspace", "tile-title", "focused" if focused else "default", "accent.primary" if focused else "text.secondary", background)
        canvas.put(x + 2, y, f" {title} ", title_fg, title_bg, title_bold or True)
        if not compact and width >= 17:
            hide_x = x + width - 8
            max_x = x + width - 5
            canvas.put(max_x, y, "[□]", "text.secondary", background)
            canvas.put(hide_x, y, "[x]", "status.warning", background)
        self._register(x, y, width, height, "tile_focus", tile)
        if not compact and width >= 17:
            self._register(max_x, y, 3, 1, "tile_maximize", tile)
            self._register(hide_x, y, 3, 1, "tile_hide", tile)
        content_x, content_y = x + 2, y + 1
        content_width = max(0, width - 4)
        content_height = max(0, height - 2)
        if tile == "metrics":
            self._draw_metrics_tile(canvas, content_x, content_y, content_width, content_height, records)
        elif tile == "sensors":
            self._draw_sensor_table(canvas, content_x, content_y, content_width, content_height, records, mini=True)
        elif tile == "history":
            self._draw_history_graph(canvas, content_x, content_y, content_width, content_height, records, mini=True)
        elif tile == "alerts":
            self._draw_watch_list(canvas, content_x, content_y, content_width, content_height, records, mini=True)

    @staticmethod
    def _category(record: SensorRecord) -> str:
        text = f"{record.reading.sensor} {record.reading.label}".lower()
        # Device names outrank generic terms such as "Core" and "Memory".
        if any(word in text for word in ("gpu", "graphics", "video card", "radeon", "geforce")):
            return "GPU"
        if record.reading.kind == "fan" or any(word in text for word in ("fan", "pump", "cooler")):
            return "Cooling"
        if any(word in text for word in ("cpu", "processor", "core", "package")):
            return "CPU"
        if any(word in text for word in ("memory", "ram", "dimm")):
            return "Memory"
        if any(word in text for word in ("drive", "disk", "ssd", "nvme", "storage")):
            return "Storage"
        if any(word in text for word in ("network", "ethernet", "wifi", "wi-fi")):
            return "Network"
        return "Other"

    def _ordered_records(self, records: dict[str, SensorRecord]) -> list[SensorRecord]:
        pinned = set(self.config.get("pinned", []))
        priority = {name: index for index, name in enumerate(("CPU", "GPU", "Memory", "Storage", "Cooling", "Network", "Other"))}
        terms = compile_query(self.filter_text)
        rows = [row for row in records.values() if matches_reading(row.reading, terms)]
        kind = self.config.get("sensor_kind", "all")
        if kind != "all":
            rows = [row for row in rows if row.reading.kind == kind]
        if self.config.get("sensor_pinned_only"):
            rows = [row for row in rows if row.reading.key in pinned]
        quality = self.config.get("sensor_quality", "all")
        if quality != "all":
            rows = [row for row in rows if (self.store.quality(row) in {"good", "historical"}) == (quality == "available")]

        def order(row: SensorRecord) -> tuple[Any, ...]:
            reading = row.reading
            tail = (reading.sensor.casefold(), reading.label.casefold(), reading.key)
            mode = self.config.get("sensor_sort", "category")
            if mode == "sensor":
                return tail
            if mode == "label":
                return (reading.label.casefold(), reading.sensor.casefold(), reading.key)
            if mode == "value":
                valid = row.value is not None and math.isfinite(row.value) and self.store.quality(row) in {"good", "historical"}
                # Different physical units are never compared numerically.
                return (reading.unit.casefold(), not valid, -row.value if valid else 0.0, *tail)
            return (reading.key not in pinned, priority[self._category(row)], *tail)

        return sorted(rows, key=order)

    def _catalog_focused(self) -> bool:
        return self.view == "sensors" or (self.view == "dashboard" and self.focused_tile == "sensors")

    def _catalog_action_allowed(self) -> bool:
        if not self._catalog_focused():
            return True
        records, _ = self.store.snapshot()
        # Wheel browsing moves the viewport independently of deliberate selection.
        if self.selected_sensor is not None and any(row.reading.key == self.selected_sensor for row in self._ordered_records(records)):
            return True
        # A source update can invalidate a filter match between drawing and
        # handling input. Do not silently retarget this action to another row.
        self.selected_sensor = None
        self._message("No selection; choose a matching sensor")
        return False

    def _catalog_changed(self) -> None:
        records, _ = self.store.snapshot()
        rows = self._ordered_records(records)
        if self.selected_sensor not in {row.reading.key for row in rows}:
            self.selected_sensor = rows[0].reading.key if rows else None
        self.tile_scroll["sensors"] = 0
        self._selection_scroll_pending.add("sensors")
        self._save()
        self._message(f"Catalog: {len(rows)} readings · {self._catalog_filter_summary()}")

    def _catalog_filter_summary(self) -> str:
        parts = [self.filter_text] if self.filter_text else []
        if self.config.get("sensor_kind", "all") != "all":
            parts.append(f"type {self.config['sensor_kind']}")
        if self.config.get("sensor_quality", "all") != "all":
            parts.append(self.config["sensor_quality"])
        if self.config.get("sensor_pinned_only"):
            parts.append("pinned only")
        return " · ".join(parts) if parts else "all readings"

    def _featured_records(self, records: dict[str, SensorRecord]) -> list[SensorRecord]:
        pinned = [self._card_record(records, key) for key in self.config.get("pinned", [])]
        if pinned:
            return pinned
        excluded = set(self.config.get("excluded_metrics", []))
        rows = [record for key, record in records.items() if key not in excluded]
        selected: list[SensorRecord] = []
        searches = [
            (lambda r: r.reading.kind == "usage" and self._category(r) == "CPU", ("total", "utility", "load")),
            (lambda r: r.reading.kind == "temperature" and self._category(r) == "CPU", ("package", "average", "cpu")),
            (lambda r: r.reading.kind == "usage" and self._category(r) == "GPU", ("core", "gpu", "load")),
            (lambda r: r.reading.kind == "temperature" and self._category(r) == "GPU", ("gpu", "hot spot", "temperature")),
        ]
        for predicate, hints in searches:
            candidates = [row for row in rows if predicate(row) and row not in selected]
            candidates.sort(key=lambda row: (min((0 if hint in row.reading.label.lower() else 1 for hint in hints), default=1), row.reading.label.lower()))
            if candidates:
                selected.append(candidates[0])
        for row in sorted(rows, key=lambda item: (item.reading.kind not in {"usage", "temperature"}, item.reading.sensor.casefold(), item.reading.label.casefold())):
            if row not in selected:
                selected.append(row)
            if len(selected) >= 4:
                break
        return selected[:4]

    @staticmethod
    def _numeric_draft(value: float) -> str:
        """Use the shortest editable spelling that preserves the exact float."""
        return repr(float(value)).removesuffix(".0")

    def _format_value(self, value: float | None, unit: str = "") -> str:
        if value is None or not math.isfinite(value):
            return "—"
        if abs(value) >= 1_000_000_000 or 0 < abs(value) < 0.01:
            body = f"{value:.3g}"
        elif abs(value) >= 10_000 and unit not in {"RPM", "MHz", "kHz"}:
            body = f"{value / 1000:.1f}k"
        elif abs(value) >= 1000:
            body = f"{value:,.0f}"
        elif abs(value) >= 100:
            body = f"{value:.0f}"
        else:
            body = f"{value:.1f}"
        return f"{body} {unit}".rstrip()

    def _current_value(self, record: SensorRecord) -> str:
        quality = self.store.quality(record)
        if quality in {"good", "historical"}:
            return self._format_value(record.value, record.reading.unit)
        # This remains visible when the source/status header is hidden or when
        # monochrome rendering cannot distinguish a warning colour.
        return {"stale": "STALE", "unavailable": "OFFLINE", "missing": "MISSING"}.get(quality, "—")

    def _value_role(self, record: SensorRecord, now: float | None = None) -> str:
        quality = self.store.quality(record, now)
        if quality == "historical":
            return "accent.secondary"
        if quality != "good":
            return "status.warning"
        value = record.value
        if value is not None and record.reading.kind == "temperature" and value >= 85:
            return "status.error"
        if value is not None and record.reading.kind == "usage" and value >= 95:
            return "status.warning"
        return "accent.primary"

    def _draw_metrics_tile(self, canvas: Canvas, x: int, y: int, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        if width < 5 or height < 2:
            return
        featured = self._featured_records(records)
        if not featured:
            if records:
                canvas.put(x, y, "No live metrics selected", "text.secondary", "surface.tile", max_width=width)
                canvas.put(x, y + 1, "Double-click a sensor row to add one", "text.disabled", "surface.tile", max_width=width)
            else:
                canvas.put(x, y, "Waiting for HWiNFO readings…", "text.secondary", "surface.tile", max_width=width)
                canvas.put(x, y + 1, "Start Sensors and enable Shared Memory Support", "text.disabled", "surface.tile", max_width=width)
            return
        now = time.time()
        labels_in_bar = bool(self.config.get("metric_bar_labels", False))
        row_height = 1 if labels_in_bar else (2 if height >= 6 else 1)
        count = min(len(featured), max(1, height // row_height))
        selected_index = next((index for index, record in enumerate(featured) if record.reading.key == self.selected_sensor), None)
        offset = self._list_offset("metrics", len(featured), count, selected_index)
        for index, record in enumerate(featured[offset:offset + count]):
            row_y = y + index * row_height
            selected = record.reading.key == self.selected_sensor
            selection_marker = ("> " if self.ascii_only else "› ") if selected else ""
            value = self._current_value(record)
            role = self._value_role(record, now)
            self._register(x, row_y, width, row_height, "metric_select", record.reading.key)
            if labels_in_bar:
                bar_width = width
                fraction = max(0.0, min(1.0, (record.value or 0.0) / 100.0)) if self.store.quality(record, now) in {"good", "historical"} else 0.0
                completed = min(bar_width, round(fraction * bar_width))
                self._draw_metric_bar(canvas, x, row_y, bar_width, completed)
                value_cells = min(bar_width, sum(cell_width(char) for char in value))
                gap = 1 if value_cells < bar_width else 0
                label_cells = max(0, bar_width - value_cells - gap)
                if label_cells:
                    self._put_bar_text(canvas, x, row_y, selection_marker + record.reading.label, label_cells, x, bar_width, completed)
                value_x = x + max(0, bar_width - value_cells)
                self._put_bar_text(canvas, value_x, row_y, value, value_cells, x, bar_width, completed)
                continue
            pinned = "◆ " if record.reading.key in self.config.get("pinned", []) else ""
            name = f"{selection_marker}{pinned}{record.reading.label}"
            value_width = min(width // 2, len(value))
            label_width = max(1, width - value_width - 2)
            canvas.put(x, row_y, name, "text.primary", "surface.tile", max_width=label_width)
            canvas.put(x + label_width + 1, row_y, value, role, "surface.tile", True, max_width=value_width)
            if row_height == 2:
                fraction = max(0.0, min(1.0, (record.value or 0.0) / 100.0)) if self.store.quality(record, now) in {"good", "historical"} else 0.0
                bar_width = max(1, width - 2)
                completed = min(bar_width, round(fraction * bar_width))
                self._draw_metric_bar(canvas, x, row_y + 1, bar_width, completed)

    def _lut_colour_at(self, position: int, width: int) -> str:
        if not self.theme.lut:
            return "accent.primary"
        index = round(max(0, position) * (len(self.theme.lut) - 1) / max(1, width - 1))
        return self.theme.lut[min(len(self.theme.lut) - 1, max(0, index))]

    def _draw_metric_bar(self, canvas: Canvas, x: int, y: int, width: int, completed: int) -> None:
        if width <= 0:
            return
        fill_char, rest_char = ("█", "░") if not self.ascii_only else ("#", ".")
        for offset in range(width):
            if offset < completed:
                canvas.put(x + offset, y, fill_char, self._lut_colour_at(offset, width), "surface.raised")
            else:
                canvas.put(x + offset, y, rest_char, "text.disabled", "surface.raised")

    def _put_bar_text(self, canvas: Canvas, x: int, y: int, text: str, max_width: int, bar_x: int, bar_width: int, completed: int) -> None:
        cursor = x
        end = x + max(0, max_width)
        rest_text = self._contrast_text_role("surface.raised")
        for char in text:
            if cursor >= end:
                break
            offset = cursor - bar_x
            on_fill = 0 <= offset < completed
            background = self._lut_colour_at(offset, bar_width) if on_fill else "surface.raised"
            foreground = self._contrast_text_role(background) if on_fill else rest_text
            next_cursor = canvas.put(cursor, y, char, foreground, background, True, max_width=end - cursor)
            if next_cursor > cursor:
                cursor = next_cursor
            elif cell_width(char) > 0:
                break

    def _contrast_text_role(self, background_role: str) -> str:
        def luminance(role: str) -> float:
            colour = self.theme.colour(role)
            channels = [int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5)]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        background = luminance(background_role)
        choices = ("text.primary", "text.inverse")
        return max(choices, key=lambda role: (max(luminance(role), background) + 0.05) / (min(luminance(role), background) + 0.05))

    def _draw_sensor_table(self, canvas: Canvas, x: int, y: int, width: int, height: int, records: dict[str, SensorRecord], mini: bool = False) -> None:
        if width < 8 or height < 1:
            return
        ordered = self._ordered_records(records)
        if self._catalog_focused() and self.selected_sensor not in {row.reading.key for row in ordered}:
            self.selected_sensor = ordered[0].reading.key if ordered else None
            self.selected_sensor_index = 0
            self._selection_scroll_pending.add("sensors")
        pinned = set(self.config.get("pinned", []))
        label_w = max(12, int(width * 0.43)) if width > 40 else max(6, int(width * 0.45))
        sensor_w = max(6, int(width * 0.22)) if width > 40 else max(3, int(width * 0.15))
        show_details = not mini and width > 48
        sensor_x = x + label_w
        value_x = sensor_x + (sensor_w if show_details else 0)
        value_w = max(1, width - (value_x - x) - (8 if not mini else 0))
        state_x = x + width - 7
        if mini:
            summary = f"{len(ordered)} readings · {len(pinned)} pinned"
            canvas.put(x, y, summary, "text.secondary", "surface.tile", max_width=width)
            start = y + 1
            count = max(0, height - 1)
        else:
            header = f"{len(ordered)}/{len(records)} readings · {self._catalog_filter_summary()} · / search · Ctrl+L clear"
            canvas.put(x, y, header, "text.secondary", "surface.base", max_width=width)
            start = y + 2
            canvas.put(x, y + 1, "PIN  READING", "accent.secondary", "surface.base", True, max_width=label_w)
            canvas.put(value_x, y + 1, "VALUE / UNIT", "accent.secondary", "surface.base", True, max_width=value_w)
            if show_details:
                canvas.put(sensor_x, y + 1, "SENSOR", "accent.secondary", "surface.base", True, max_width=sensor_w)
                canvas.put(state_x, y + 1, "STATE", "accent.secondary", "surface.base", True, max_width=7)
            count = max(0, height - 2)
        count = min(count, max(0, canvas.height - 2 - start))
        selected_index = next((index for index, record in enumerate(ordered) if record.reading.key == self.selected_sensor), None)
        offset = self._list_offset("sensors", len(ordered), count, selected_index)
        available = ordered[offset : offset + count]
        for row_index, record in enumerate(available):
            row_y = start + row_index
            if row_y >= canvas.height - 2:
                break
            selected = record.reading.key == self.selected_sensor
            background = "state.selected" if selected else "surface.tile" if mini else "surface.base"
            role = self._value_role(record)
            marker = "◆" if record.reading.key in pinned else "·"
            if self.ascii_only:
                marker = "*" if record.reading.key in pinned else "."
            value_text = self._current_value(record)
            state = self.store.quality(record)
            prefix = f"{marker} "
            row_fg, row_bg, row_bold, _ = self._style("content", "sensor-row", "default", "text.primary", "surface.tile" if mini else "surface.base")
            if selected:
                row_fg, row_bg, selected_bold, _ = self._style("overlay", "selection", "selected", row_fg, "state.selected")
                row_bold = row_bold or selected_bold or True
            else:
                row_bg = background if mini else row_bg
            canvas.put(x, row_y, prefix, "accent.primary" if record.reading.key in pinned else "text.disabled", row_bg, selected)
            canvas.put(x + 2, row_y, record.reading.label, row_fg, row_bg, selected or row_bold, max_width=label_w - 2)
            if show_details:
                canvas.put(sensor_x, row_y, record.reading.sensor, "text.secondary", row_bg, max_width=sensor_w)
            canvas.put(value_x, row_y, value_text, role, row_bg, True, max_width=value_w)
            if show_details:
                state_label = "REPLAY" if state == "historical" else state.upper()
                canvas.put(state_x, row_y, state_label, "accent.secondary" if state == "historical" else "status.success" if state == "good" else "status.warning", row_bg, max_width=7)
            self._register(x, row_y, width, 1, "sensor_select", record.reading.key)
        if not ordered:
            text = "No matching sensors · Ctrl+L clears filters" if records else "Waiting for HWiNFO shared memory…"
            canvas.put(x, start, text, "text.disabled", "surface.tile" if mini else "surface.base", max_width=width)

    def _history_axis_label(self) -> str:
        if self.config.get("history_x_axis") != "time":
            return "Samples"
        seconds = self.config.get("history_chart_seconds", 60)
        duration = f"{seconds / 3600:g}h" if seconds >= 3600 else f"{seconds / 60:g}m" if seconds >= 60 else f"{seconds:g}s"
        return f"Time {duration}"

    def _zoom_history_time(self, direction: int) -> None:
        seconds = self.config.get("history_chart_seconds", 60)
        choices = [value for value in HISTORY_TIME_WINDOWS if value < seconds] if direction < 0 else [value for value in HISTORY_TIME_WINDOWS if value > seconds]
        if choices:
            self.config["history_chart_seconds"] = choices[-1] if direction < 0 else choices[0]
        self.config["history_x_axis"] = "time"
        self._save()
        self._message(f"History X axis: {self._history_axis_label()} · {{ / }} zoom · Z samples")

    def _history_columns(self, samples: list[tuple[float, float]], width: int) -> HistoryColumns:
        if self.config.get("history_x_axis") == "time":
            return time_columns(samples, width, self.config.get("history_chart_seconds", 60), self.store.observation_time(), self.store.stale_after)
        return sample_columns(samples, width, self.store.stale_after)

    def _draw_sparkline(self, canvas: Canvas, x: int, y: int, width: int, samples: list[tuple[float, float]], height: int = 1, background: str = "surface.tile", style: str = "block", unit: str = "") -> None:
        if height > 1:
            self._draw_history_chart(canvas, x, y, width, height, samples, background, style, unit)
            return
        columns = self._history_columns(samples, width)
        if not columns:
            return
        low, high = self._history_axis_range(columns, unit)
        blocks = "._:-=+*#" if self.ascii_only else "▁▂▃▄▅▆▇█"
        for index, minimum, maximum, value in columns:
            if minimum != maximum:
                value = maximum if abs(maximum) >= abs(minimum) else minimum
            fraction = chart_fraction(value, low, high)
            level = min(len(blocks) - 1, max(0, round(fraction * (len(blocks) - 1))))
            glyph = blocks[level] if style == "block" else ("|" if self.ascii_only else "│") if style == "stem" else ("*" if self.ascii_only else "●")
            canvas.put(x + index, y, glyph, self._history_colour(value, low, high), background)
        for index in columns.gaps:
            canvas.put(x + index, y, "!", "status.warning", background, True)

    def _history_axis_range(self, columns: list[tuple[int, float, float, float]], unit: str) -> tuple[float, float]:
        low = min(column[1] for column in columns)
        high = max(column[2] for column in columns)
        if unit.strip().casefold() in {"%", "percent", "pct"} and low >= 0:
            return 0.0, high if high > 0 else 1.0
        return low, high

    def _history_colour(self, value: float, low: float, high: float) -> str:
        fraction = chart_fraction(value, low, high)
        if not self.theme.lut:
            return "accent.primary"
        index = round(fraction * (len(self.theme.lut) - 1))
        return self.theme.lut[min(len(self.theme.lut) - 1, max(0, index))]

    def _history_stats_width(self, width: int) -> int:
        if width < 24:
            return 0
        max_width = max(7, min(20, width - 12))
        return min(max_width, max(16, width // 3))

    def _metric_history_stats_width(self, key: str, width: int) -> int:
        default = self._history_stats_width(width)
        if not default:
            return 0
        max_width = max(7, min(20, width - 12))
        configured = self.config.get("history_stats_widths", {})
        try:
            value = int(configured.get(key, default)) if isinstance(configured, dict) else default
        except (TypeError, ValueError, OverflowError):
            value = default
        return min(max_width, max(7, value))

    def _recent_column_widths(self, width: int, columns: int) -> list[int]:
        available = max(columns, width - 2 - (columns - 1))
        extra = max(0, available - columns * 24)
        configured = self.config.get("history_column_widths", [])
        if not isinstance(configured, list) or len(configured) != columns:
            weights = [1.0] * columns
        else:
            weights = []
            for value in configured:
                try:
                    weight = float(value)
                except (TypeError, ValueError, OverflowError):
                    weight = 0.0
                weights.append(weight if math.isfinite(weight) and weight > 0 else 0.0)
            if not any(weights):
                weights = [1.0] * columns
        total = sum(weights)
        widths = [24 + int(extra * weight / total) for weight in weights]
        widths[-1] += available - sum(widths)
        return widths

    def _cards_column_widths(self, width: int, columns: int) -> list[int]:
        available = max(columns, width - 2 - (columns - 1))
        extra = max(0, available - columns * 24)
        configured = self.config.get("cards_column_widths", [])
        if not isinstance(configured, list) or len(configured) != columns:
            weights = [1.0] * columns
        else:
            weights = []
            for value in configured:
                try:
                    weight = float(value)
                except (TypeError, ValueError, OverflowError):
                    weight = 0.0
                weights.append(weight if math.isfinite(weight) and weight > 0 else 0.0)
            if not any(weights):
                weights = [1.0] * columns
        total = sum(weights)
        widths = [24 + int(extra * weight / total) for weight in weights]
        widths[-1] += available - sum(widths)
        return widths

    def _set_recent_column_widths(self, widths: list[int]) -> None:
        self.config["history_column_widths"] = [float(max(0, width - 24)) for width in widths]

    def _set_cards_column_widths(self, widths: list[int]) -> None:
        self.config["cards_column_widths"] = [float(max(0, width - 24)) for width in widths]

    def _rolling_average(self, samples: list[tuple[float, float]], seconds: float) -> float | None:
        now = self.store.observation_time()
        return time_weighted_average(samples, now - seconds, now, self.store.stale_after)

    def _history_stats_values(self, record: SensorRecord, samples: list[tuple[float, float]], chart_width: int) -> list[tuple[str, str]]:
        columns = self._history_columns(samples, max(1, chart_width))
        axis_peak = self._history_axis_range(columns, record.reading.unit)[1] if columns else None
        recorded_max = record.reading.maximum
        if recorded_max is None or not math.isfinite(recorded_max):
            recorded_max = max(value for _, value in samples) if samples else None
        result = [
            ("Y peak", self._format_value(axis_peak, record.reading.unit)),
            ("Rec max", self._format_value(recorded_max, record.reading.unit)),
        ]
        if self.config.get("history_show_averages"):
            continuous = self.store.continuous_history_for(record.reading.key)
            for label, seconds in (("Avg 1m", 60.0), ("Avg 5m", 300.0)):
                average = self._rolling_average(continuous, seconds)
                result.append((label, self._format_value(average, record.reading.unit) if average is not None else "—"))
        return result

    def _draw_history_stats_panel(
        self,
        canvas: Canvas,
        x: int,
        y: int,
        width: int,
        height: int,
        record: SensorRecord,
        samples: list[tuple[float, float]],
        chart_width: int,
        header: str | None = None,
    ) -> None:
        if width < 1 or height < 1:
            return
        vertical = "|" if self.ascii_only else "│"
        for row in range(height):
            canvas.put(x, y + row, vertical, "border.normal", "surface.tile")
        row_y = y
        if header:
            canvas.put(x + 2, row_y, header, "accent.primary", "surface.tile", True, max_width=max(0, width - 3))
            row_y += 1
        available_rows = max(0, height - (row_y - y))
        values = self._history_stats_values(record, samples, chart_width)
        if available_rows == 1 and values:
            max_width = max(0, width - 3)
            unit = record.reading.unit.replace(" ", "")
            pairs = [("Y", values[0][1]), ("M", values[1][1])]
            compact = " ".join(f"{label}{value.replace(' ', '')}" for label, value in pairs)
            if len(compact) > max_width:
                compact_values = []
                for label, value in pairs:
                    number = value.replace(" ", "")
                    if unit and number.endswith(unit):
                        number = number[: -len(unit)]
                    if number.endswith(".0"):
                        number = number[:-2]
                    compact_values.append((label, number))
                compact = " ".join(f"{label}{number}" for label, number in compact_values)
            canvas.put(x + 2, row_y, compact, "text.secondary", "surface.tile", max_width=max_width)
            return
        tiny = width < 10
        compact = width < 22
        compact_labels = {"Y peak": "Y", "Rec max": "M" if width < 17 else "Max", "Avg 1m": "1m", "Avg 5m": "5m"}
        content_width = max(0, width - (1 if tiny else 3))
        text_x = x + (1 if tiny else 2)
        for index, (label, value) in enumerate(values[:available_rows]):
            role = "accent.primary" if label == "Y peak" else "text.secondary"
            shown_label = compact_labels.get(label, label) if compact else label
            shown_value = value.replace(" ", "") if compact else value
            separator = "" if tiny else " "
            value_width = max(0, content_width - len(shown_label) - len(separator))
            if compact and len(shown_value) > value_width:
                unit = record.reading.unit.replace(" ", "")
                if unit and shown_value.endswith(unit):
                    number_only = shown_value[: -len(unit)]
                    if len(number_only) <= value_width:
                        shown_value = number_only
                if shown_value.endswith(".0") and len(shown_value) > value_width:
                    shown_value = shown_value[:-2]
                if len(shown_value) > value_width:
                    shown_value = shown_value[:value_width]
            text = f"{shown_label}{separator}{shown_value}" if compact else f"{shown_label:<7} {shown_value}"
            canvas.put(
                text_x,
                row_y + index,
                text,
                role,
                "surface.tile",
                max_width=content_width,
            )

    def _draw_history_chart(self, canvas: Canvas, x: int, y: int, width: int, height: int, samples: list[tuple[float, float]], background: str = "surface.tile", style: str = "block", unit: str = "") -> None:
        columns = self._history_columns(samples, width)
        if height < 1 or not columns:
            return
        low, high = self._history_axis_range(columns, unit)
        stem = "|" if self.ascii_only else "│"
        point = "*" if self.ascii_only else "●"
        bottom = y + height - 1

        def row_for(value: float) -> int:
            fraction = chart_fraction(value, low, high)
            return bottom - round(fraction * (height - 1))

        for index, minimum, maximum, value in columns:
            colour = self._history_colour(value, low, high)
            point_y = row_for(value)
            if minimum != maximum:
                for row_y in range(row_for(maximum), row_for(minimum) + 1):
                    canvas.put(x + index, row_y, stem, "text.secondary", background)
            if style == "block":
                fraction = chart_fraction(value, low, high)
                eighths = min(height * 8, max(1, round(fraction * height * 8)))
                full_cells, partial_eighths = divmod(eighths, 8)
                full_glyph = "#" if self.ascii_only else "█"
                partial_glyphs = "._:-=+*" if self.ascii_only else "▁▂▃▄▅▆▇"
                for offset in range(full_cells):
                    canvas.put(x + index, bottom - offset, full_glyph, colour, background)
                if partial_eighths and full_cells < height:
                    cap_y = bottom - full_cells
                    canvas.put(x + index, cap_y, partial_glyphs[partial_eighths - 1], colour, background)
            elif style == "stem":
                for row_y in range(point_y + 1, bottom + 1):
                    canvas.put(x + index, row_y, stem, colour, background)
                canvas.put(x + index, point_y, point, colour, background, True)
            else:
                canvas.put(x + index, point_y, point, colour, background, True)
        for index in columns.gaps:
            canvas.put(x + index, bottom, "!", "status.warning", background, True)

    def _history_values(self, key: str) -> list[tuple[float, float]]:
        return HistorySamples(self.store.history_segments_for(key))

    def _initialize_recent_history(self, records: dict[str, SensorRecord]) -> None:
        keys = self.config.setdefault("history_keys", [])
        if self.config.get("history_initialized") or not records:
            return
        initial = records.get(self.selected_sensor) if self.selected_sensor else None
        if initial is None:
            featured = self._featured_records(records)
            initial = featured[0] if featured else next(iter(records.values()))
            self.selected_sensor = initial.reading.key
        if initial.reading.key not in keys:
            keys.insert(0, initial.reading.key)
        self.config["history_initialized"] = True
        self._save()

    def _initialize_cards(self, records: dict[str, SensorRecord]) -> None:
        if self.config.get("cards_initialized"):
            return
        self._initialize_recent_history(records)
        keys = list(self._active_history_keys())
        if not keys and not records and not self.config.get("history_initialized"):
            return
        self.config["cards_keys"] = list(dict.fromkeys(keys))
        self.config["cards_initialized"] = True
        self.cards_selected_index = 0 if self.config["cards_keys"] else None
        self._save()

    def _open_cards_editor(self, index: int | None) -> None:
        keys = self.config.setdefault("cards_keys", [])
        self.cards_edit_append = index is None
        self.cards_edit_index = None if index is None else min(max(0, index), max(0, len(keys) - 1))
        self.cards_candidate_index = 0
        self.overlay_query = ""
        self.overlay = "cards_edit"

    def _card_candidates(self, records: dict[str, SensorRecord]) -> list[SensorRecord]:
        query = self.overlay_query.casefold().strip()
        terms = compile_query(query)
        matches: list[tuple[int, str, SensorRecord]] = []
        for record in records.values():
            reading = record.reading
            if not matches_reading(reading, terms):
                continue
            label = str(getattr(reading, "label", ""))
            priority = 0 if query and label.casefold().startswith(query) else 1
            matches.append((priority, label.casefold(), record))
        matches.sort(key=lambda item: (item[0], item[1], item[2].reading.key))
        return [record for _, _, record in matches]

    def _assign_card(self, key: str) -> None:
        keys = self.config.setdefault("cards_keys", [])
        if self.cards_edit_append:
            if len(keys) >= 256:
                self._message("Cards supports up to 256 cards")
                return
            keys.append(key)
            self.cards_selected_index = len(keys) - 1
        elif self.cards_edit_index is not None and keys:
            index = min(self.cards_edit_index, len(keys) - 1)
            keys[index] = key
            self.cards_selected_index = index
        self.config["cards_initialized"] = True
        self.selected_sensor = key
        self._selection_scroll_pending.add("cards")
        self.overlay = None
        self.overlay_query = ""
        self._save()
        records, _ = self.store.snapshot()
        label = records[key].reading.label if key in records else key
        self._message(f"Card set to {label}")

    def _remove_card(self, index: int) -> None:
        keys = self.config.setdefault("cards_keys", [])
        if 0 <= index < len(keys):
            removed = keys.pop(index)
            self.cards_selected_index = min(index, len(keys) - 1) if keys else None
            if self.cards_selected_index is not None:
                self.selected_sensor = keys[self.cards_selected_index]
            self._selection_scroll_pending.add("cards")
            self.overlay = None
            self._save()
            records, _ = self.store.snapshot()
            label = records[removed].reading.label if removed in records else removed
            self._message(f"Removed {label} from Cards")

    def _reorder_card(self, source: int, target: int) -> None:
        keys = self.config.setdefault("cards_keys", [])
        if not (0 <= source < len(keys) and 0 <= target < len(keys)) or source == target:
            return
        key = keys.pop(source)
        keys.insert(target, key)
        self.cards_selected_index = target
        self.selected_sensor = key
        self._selection_scroll_pending.add("cards")
        self._save()
        self._message("Card order updated")

    @staticmethod
    def _card_record(records: dict[str, SensorRecord], key: str) -> SensorRecord:
        """Keep saved slots operable while their provider reading is absent."""
        if key in records:
            return records[key]
        reading = Reading(
            key=key, sensor_id=0, sensor_instance=0, reading_id=0,
            sensor="Unavailable sensor", label=key, unit="", kind="unknown",
            value=None, minimum=None, maximum=None, average=None,
        )
        return SensorRecord(reading=reading, value=None, observed_at=0.0)

    def _card_height(self, key: str, width: int) -> int:
        stats_rows = (4 if self.config.get("history_show_averages") else 2) if self._metric_history_stats_width(key, width) else 0
        return max(6, max(self._history_chart_rows(key), stats_rows) + 4)

    def _collection_viewport(self, target: str, columns: int, widths: list[int], height: int) -> None:
        layout = (columns, tuple(widths), height)
        previous = self._collection_layouts.get(target)
        if previous is not None and previous != layout:
            self._selection_scroll_pending.add(target)
        self._collection_layouts[target] = layout

    def _grid_offset(self, target: str, keys: list[str], columns: int, widths: list[int], height: int, selected: int | None) -> int:
        """Reveal keyboard selections in variable-height column stacks."""
        self._collection_viewport(target, columns, widths, height)
        rows = math.ceil(len(keys) / columns)
        offset = min(max(0, rows - 1), max(0, self.tile_scroll.get(target, 0)))
        if target in self._selection_scroll_pending:
            self._selection_scroll_pending.discard(target)
            if selected is not None and 0 <= selected < len(keys):
                row, column = divmod(selected, columns)
                offset = min(offset, row)
                selected_height = min(height, self._card_height(keys[selected], widths[column]))
                preceding_height = sum(
                    self._card_height(keys[index], widths[column])
                    for index in range(offset * columns + column, selected, columns)
                )
                while offset < row and preceding_height + selected_height > height:
                    preceding_height -= self._card_height(keys[offset * columns + column], widths[column])
                    offset += 1
        self.tile_scroll[target] = offset
        return offset

    def _draw_compact_collection(self, canvas: Canvas, x: int, y: int, width: int, height: int,
                                 records: dict[str, SensorRecord], keys: list[str], selected: int | None,
                                 target: str) -> None:
        """Keep assigned readings usable when full chart cards cannot fit."""
        self._collection_viewport(target, 0, [width], height)
        item_height = min(2, max(1, height))
        capacity = max(1, height // item_height)
        offset = self._list_offset(target, len(keys), capacity, selected)
        for row, key in enumerate(keys[offset:offset + capacity]):
            index, row_y = offset + row, y + row * item_height
            record = self._card_record(records, key)
            active = index == selected
            background = "state.selected" if active else "surface.tile"
            canvas.fill(x, row_y, width, " ", "text.primary", background)
            value = self._current_value(record)
            value_width = min(max(8, width // 2), sum(cell_width(char) for char in value))
            canvas.put(x, row_y, (">" if self.ascii_only else "›") if active else " ", "accent.primary", background, active)
            canvas.put(x + 2, row_y, record.reading.label, "text.primary", background, active, max_width=max(1, width - value_width - 3))
            canvas.put(x + width - value_width, row_y, value, self._value_role(record), background, True, max_width=value_width)
            action = "cards_card" if target == "cards" else "recent_metric_select"
            self._register(x, row_y, width, item_height, action, index if target == "cards" else key)
            if item_height > 1:
                canvas.fill(x, row_y + 1, width, " ", "text.secondary", background)
                prefix = f"{index + 1}/{len(keys)} {self._history_axis_label()}"
                if self.store.source_mode == "replay":
                    prefix = "REPLAY " + prefix
                prefix_width = min(len(prefix), max(1, width - 9))
                canvas.put(x, row_y + 1, prefix, "text.disabled", background, max_width=prefix_width)
                plot_x, plot_width = x + prefix_width + 1, width - prefix_width - 1
                samples = self._history_values(key)
                if self._history_columns(samples, plot_width):
                    self._draw_sparkline(canvas, plot_x, row_y + 1, plot_width, samples, background=background,
                                         style=self._history_chart_style(key), unit=record.reading.unit)
                else:
                    canvas.put(plot_x, row_y + 1, "Empty window" if samples else "No history", "text.disabled", background, max_width=plot_width)
        if height % item_height:
            canvas.put(x, y + height - 1, "↑↓ select · wheel scrolls", "text.disabled", "surface.base", max_width=width)

    def _draw_history_graph(self, canvas: Canvas, x: int, y: int, width: int, height: int, records: dict[str, SensorRecord], mini: bool = False) -> None:
        if mini:
            self._initialize_recent_history(records)
            keys = self.config.setdefault("history_keys", [])
            history_records = [self._card_record(records, key) for key in keys]
            if not history_records:
                if not records:
                    self._draw_empty_history(canvas, x, y, width, height, "surface.tile")
                    return
                canvas.put(x, y, "Double-click a metric to add it here", "text.secondary", "surface.tile", max_width=width)
                if height > 1:
                    canvas.put(x, y + 1, "Double-right-click a row to remove it", "text.disabled", "surface.tile", max_width=width)
                return
            selected_record = next((record for record in history_records if record.reading.key == self.selected_sensor), history_records[0])
            panel_width = self._history_stats_width(width)
            chart_width = max(1, width - panel_width - (1 if panel_width else 0))
            item_heights = [1 + min(self._history_chart_rows(record.reading.key), max(0, height - 1)) for record in history_records]
            selected_index = keys.index(self.selected_sensor) if self.selected_sensor in keys else None
            offset = self._stack_offset("history", item_heights, height, selected_index)
            row_y = y
            for record in history_records[offset:]:
                chart_rows = min(self._history_chart_rows(record.reading.key), max(0, height - 1))
                item_height = 1 + chart_rows
                remaining = y + height - row_y
                if remaining < 1:
                    break
                if item_height > remaining:
                    if row_y != y:
                        break
                    item_height = remaining
                    chart_rows = max(0, item_height - 1)
                current = self._current_value(record)
                current_width = min(chart_width, sum(cell_width(char) for char in current))
                label_width = max(0, chart_width - current_width - (1 if current_width < chart_width else 0))
                label = ("> " if self.ascii_only else "› ") + record.reading.label if record.reading.key == self.selected_sensor else record.reading.label
                canvas.put(x, row_y, label, "text.primary", "surface.tile", max_width=label_width)
                current_x = x + max(0, chart_width - current_width)
                canvas.put(current_x, row_y, current, self._value_role(record), "surface.tile", True, max_width=current_width)
                self._register(x, row_y, chart_width, item_height, "history_select", record.reading.key)
                if chart_rows > 0:
                    samples = self._history_values(record.reading.key)
                    self._draw_sparkline(
                        canvas,
                        x,
                        row_y + 1,
                        chart_width,
                        samples,
                        chart_rows,
                        style=self._history_chart_style(record.reading.key),
                        unit=record.reading.unit,
                    )
                row_y += item_height
            if panel_width:
                selected_samples = self._history_values(selected_record.reading.key)
                self._draw_history_stats_panel(
                    canvas,
                    x + chart_width,
                    y,
                    panel_width,
                    height,
                    selected_record,
                    selected_samples,
                    chart_width,
                    header=selected_record.reading.label,
                )
            return
        record = self._card_record(records, self.selected_sensor) if self.selected_sensor else None
        if record is None and records:
            featured = self._featured_records(records)
            record = featured[0] if featured else next(iter(records.values()))
            self.selected_sensor = record.reading.key
        if not record:
            self._draw_empty_history(canvas, x, y, width, height, "surface.tile")
            return
        values = self._history_values(record.reading.key)
        nums = [value for _, value in values]
        heading = (f"{record.reading.label} · {record.reading.sensor}" if width < 64
                   else f"{record.reading.sensor}  /  {record.reading.label}")
        canvas.put(x, y, heading, "accent.primary", "surface.base", True, max_width=width)
        canvas.put(x, y + 1, f"Current  {self._current_value(record)}   ·   State  {self.store.quality(record).upper()}", self._value_role(record), "surface.base", True, max_width=width)
        if not nums:
            canvas.put(x, y + 3, "Waiting for samples…", "text.secondary", "surface.base", max_width=width)
            return
        low, high = min(nums), max(nums)
        mean = finite_mean(nums)
        summary = f"Min {self._format_value(low, record.reading.unit)}   Sample avg {self._format_value(mean, record.reading.unit)}   Max {self._format_value(high, record.reading.unit)}   Samples {len(nums)}"
        canvas.put(x, y + 2, summary, "text.secondary", "surface.base", max_width=width)
        graph_y = y + 4
        if height > 5:
            canvas.rect(x, graph_y, width, height - 5, "border.normal", "surface.tile")
            inner_width = max(1, width - 4)
            panel_width = self._history_stats_width(inner_width)
            graph_width = max(1, inner_width - panel_width - (1 if panel_width else 0))
            chart_columns = self._history_columns(values, graph_width)
            axis_range = self._history_axis_range(chart_columns, record.reading.unit) if chart_columns else None
            graph_height = max(1, height - 7)
            self._draw_history_chart(
                canvas,
                x + 2,
                graph_y + 1,
                graph_width,
                graph_height,
                values,
                style=self._history_chart_style(record.reading.key),
                unit=record.reading.unit,
            )
            if panel_width:
                self._draw_history_stats_panel(
                    canvas,
                    x + 2 + graph_width,
                    graph_y + 1,
                    panel_width,
                    graph_height,
                    record,
                    values,
                    graph_width,
                )
            if axis_range is not None:
                axis_low, axis_high = axis_range
                canvas.put(x + 2, graph_y + height - 6, self._format_value(axis_low), "text.secondary", "surface.tile")
                axis_high_label = self._format_value(axis_high)
                canvas.put(x + 2 + max(0, graph_width - len(axis_high_label)), graph_y + height - 6, axis_high_label, "text.secondary", "surface.tile")
            else:
                canvas.put(x + 2, graph_y + 1, "No observations in this time window", "text.disabled", "surface.tile", max_width=graph_width)

    def _sparkline_for_height(self, values: list[float], width: int, height: int) -> list[str]:
        if not values or width < 1 or height < 1:
            return []
        low, high = min(values), max(values)
        if len(values) > width:
            values = [values[round(i * (len(values) - 1) / max(1, width - 1))] for i in range(width)]
        if high == low:
            return ["─" * len(values)] if not self.ascii_only else ["-" * len(values)]
        rows = [" " * len(values) for _ in range(height)]
        mutable = [list(row) for row in rows]
        for index, value in enumerate(values):
            level = min(height - 1, int(chart_fraction(value, low, high) * (height - 1)))
            row = height - level - 1
            mutable[row][index] = "*" if self.ascii_only else "•"
            for below in range(row + 1, height):
                mutable[below][index] = "|" if self.ascii_only else "│"
        return ["".join(row) for row in mutable]

    def _draw_watch_list(self, canvas: Canvas, x: int, y: int, width: int, height: int, records: dict[str, SensorRecord], mini: bool = False) -> None:
        if width < 1 or height < 1:
            return
        watches = self.config.get("watches", [])
        if not watches:
            canvas.put(x, y, "No threshold watches", "text.secondary", "surface.tile", max_width=width)
            if height > 1:
                canvas.put(x, y + 1, "Select a sensor and press W to add one", "text.disabled", "surface.tile", max_width=width)
        reserve_events = 3 if not mini and height >= 7 and self.config.get("events") else 0
        rows_for_watches = min(len(watches), max(0, height - reserve_events))
        rows_for_watches = min(rows_for_watches, max(0, canvas.height - 2 - y))
        offset = self._list_offset("alerts", len(watches), rows_for_watches, self.watch_index)
        for row_index, watch in enumerate(watches[offset : offset + rows_for_watches]):
            index = offset + row_index
            row_y = y + row_index
            if row_y >= canvas.height - 2:
                break
            record = records.get(watch.get("sensor"))
            active = bool(watch.get("active"))
            current = record.value if record else None
            state = "ACTIVE" if active else "ARMED"
            if not active and watch.get("since") is not None:
                state = "PENDING"
            available = record is not None and self.store.quality(record) == "good"
            if not available:
                state = "ACTIVE?" if active else "NO DATA"
            if record is not None and not self._watch_compatible(watch, record):
                state = "CHANGED"
            if not watch.get("enabled", True):
                state = "PAUSED"
            if self.store.source_mode == "replay":
                state = "REPLAY"
            if watch.get("direction") == "below":
                threshold = f"{self._threshold_symbol(True)} {watch.get('below', '?')} / reset {self._threshold_symbol(False)} {watch.get('above', '?')}"
            else:
                threshold = f"{self._threshold_symbol(False)} {watch.get('above', '?')} / reset {self._threshold_symbol(True)} {watch.get('below', '?')}"
            text = f"{state:7} {watch.get('label', 'sensor')} {threshold} {watch.get('unit', '')}".rstrip()
            if current is not None:
                text += f"  {self._current_value(record)}"
            role = "text.disabled" if state in {"PAUSED", "REPLAY"} else "status.error" if active else "status.warning" if state in {"PENDING", "NO DATA", "CHANGED"} else "status.success"
            background = "state.selected" if index == self.watch_index and self.view == "alerts" else "surface.tile" if mini else "surface.base"
            canvas.put(x, row_y, text, role, background, active, max_width=width)
            self._register(x, row_y, width, 1, "watch_select", index)
        if not mini:
            events_y = y + max(3, rows_for_watches + 1)
            if events_y + 1 >= y + height:
                return
            canvas.put(x, events_y, "RECENT EVENTS · Tab opens full history", "accent.secondary", "surface.base", True, max_width=width)
            for index, event in enumerate(self.config.get("events", [])[: max(0, height - (events_y - y) - 1)]):
                at = str(event.get("time", ""))
                if "T" in at:
                    at = at.split("T", 1)[1][:8]
                state = str(event.get("state", "")).upper()
                value = self._format_value(event.get("value"), event.get("unit", ""))
                line = f"{at:8} {state:8} {event.get('label', '')}  {value}"
                canvas.put(x, events_y + index + 1, line, "status.warning" if state == "TRIGGERED" else "text.secondary", "surface.base", state == "TRIGGERED", max_width=width)
                self._register(x, events_y + index + 1, width, 1, "event_open", index)

    def _draw_event_list(self, canvas: Canvas, x: int, y: int, width: int, height: int) -> None:
        events = self.config.get("events", [])
        if not events:
            canvas.put(x, y, "No recorded watch events", "text.secondary", "surface.base", max_width=width)
            if height > 1:
                canvas.put(x, y + 1, "Trigger and clear events appear here.", "text.disabled", "surface.base", max_width=width)
            return
        self.event_index = min(max(0, self.event_index), len(events) - 1)
        capacity = max(1, height)
        offset = self._list_offset("events", len(events), capacity, self.event_index)
        value_width = max(6, min(18, width // 4))
        label_width = max(1, width - value_width - 15)
        for row, event in enumerate(events[offset:offset + capacity]):
            index = offset + row
            selected = index == self.event_index
            background = "state.selected" if selected else "surface.base"
            state = str(event.get("state", "")).upper()
            short_state = "TRIG" if state == "TRIGGERED" else "CLR" if state == "CLEARED" else state[:4]
            at = str(event.get("time", ""))
            at = at.split("T", 1)[1][:8] if "T" in at else at[:8]
            role = "status.warning" if state == "TRIGGERED" else "text.secondary"
            canvas.fill(x, y + row, width, " ", "text.primary", background)
            canvas.put(x, y + row, at, "text.secondary", background, max_width=8)
            canvas.put(x + 9, y + row, short_state, role, background, selected, max_width=4)
            canvas.put(x + 14, y + row, str(event.get("label", "")), "text.primary", background, selected, max_width=label_width)
            value = self._format_value(event.get("value"), event.get("unit", ""))
            canvas.put(x + width - value_width, y + row, value, role, background, selected, max_width=value_width)
            self._register(x, y + row, width, 1, "event_open", index)

    def _draw_sensors_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        canvas.put(1, 3, "ALL HWiNFO READINGS", "accent.primary", "surface.base", True)
        self._register(1, 3, width - 2, 1, "command", "sensor.filter")
        sort_mode = self.config.get("sensor_sort", "category")
        kind = self.config.get("sensor_kind", "all")
        quality = self.config.get("sensor_quality", "all")
        if width < 80:
            sort_label = {"category": "Cat", "sensor": "Dev", "label": "Name", "value": "Val"}.get(sort_mode, "Cat")
            kind_label = kind[:4]
            quality_label = {"all": "All", "available": "OK", "problems": "Bad"}.get(quality, "All")
        else:
            sort_label = "value/unit" if sort_mode == "value" else sort_mode
            kind_label = kind
            quality_label = quality
        controls = (
            (f"[S {sort_label}]", "sensor.sort_next"),
            (f"[K {kind_label}]", "sensor.kind_next"),
            ("[O pins]" if self.config.get("sensor_pinned_only") else "[O all]", "sensor.pinned_only"),
            (f"[L {quality_label}]", "sensor.quality_next"),
        )
        x = 1
        for label, command in controls:
            if x + len(label) > width - 1:
                break
            canvas.put(x, 4, label, "accent.secondary", "surface.base", True)
            self._register(x, 4, len(label), 1, "command", command)
            x += len(label) + 1
        table_y = 5
        self._draw_sensor_table(canvas, 1, table_y, width - 2, height - table_y - 2, records, mini=False)

    def _draw_history_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        if records and not self.selected_sensor:
            featured = self._featured_records(records)
            self.selected_sensor = featured[0].reading.key if featured else next(iter(records))
        average_state = "on" if self.config.get("history_show_averages") else "off"
        canvas.put(1, 3, f"HISTORY · {self._history_axis_label()} · Z axis · {{/}} zoom · A averages {average_state}", "accent.primary", "surface.base", True, max_width=width - 2)
        self._register(1, 3, width - 2, 1, "command", "sensor.filter")
        if height - (4 if self.config.get("chrome_hidden") else 0) < 14:
            self._draw_compact_history(canvas, 2, 4, width - 4, height - 6, records)
            return
        self._draw_history_graph(canvas, 2, 5, width - 4, height - 8, records, mini=False)

    def _draw_compact_history(self, canvas: Canvas, x: int, y: int, width: int, height: int,
                              records: dict[str, SensorRecord]) -> None:
        if not self.selected_sensor:
            self._draw_empty_history(canvas, x, y, width, height, "surface.base")
            return
        record = self._card_record(records, self.selected_sensor)
        label = f"{record.reading.label} · {record.reading.sensor}"
        canvas.put(x, y, label, "accent.primary", "surface.base", True, max_width=width)
        quality = self.store.quality(record)
        current = self._current_value(record)
        if self.store.source_mode == "replay":
            current += " · REPLAY"
        elif quality == "good":
            current += " · DEMO" if self.demo else " · GOOD"
        canvas.put(x, y + 1, current, self._value_role(record), "surface.base", True, max_width=width)
        samples = self._history_values(record.reading.key)
        columns = self._history_columns(samples, width)
        chart_height = max(1, height - 3)
        if columns:
            self._draw_history_chart(canvas, x, y + 2, width, chart_height, samples, background="surface.base",
                                     style=self._history_chart_style(record.reading.key), unit=record.reading.unit)
            low, high = self._history_axis_range(columns, record.reading.unit)
            dash = "-" if self.ascii_only else "–"
            kind = "bins" if self.config.get("history_x_axis") == "time" else "samples"
            summary = f"Y {self._format_value(low)}{dash}{self._format_value(high)} · {len(columns)} {kind}"
            if columns.gaps:
                summary = "! gap · " + summary
        else:
            message = "No observations in window" if samples else "No retained samples"
            canvas.put(x, y + 2, message, "text.disabled", "surface.base", max_width=width)
            summary = f"{self._history_axis_label()} · {len(samples)} retained samples"
        canvas.put(x, y + height - 1, summary, "text.secondary", "surface.base", max_width=width)

    def _draw_empty_history(self, canvas: Canvas, x: int, y: int, width: int, height: int, background: str) -> None:
        if self.store.source_mode == "replay":
            complete = getattr(getattr(self.reader, "info", None), "complete", None)
            ended = bool(getattr(self.reader, "finished", False)) and complete is True
            message = "Replay ended: no readings available" if ended else "No recorded readings available"
        elif self.store.source_mode == "demo":
            message = "No synthetic readings available"
        else:
            message = "No HWiNFO readings available"
        canvas.put(x, y, message, "text.secondary", background, max_width=width)
        button = "[6 Source]"
        if height > 1 and width >= len(button):
            canvas.put(x, y + 1, button, "accent.secondary", background, True)
            self._register(x, y + 1, len(button), 1, "command", "view.source")
            canvas.put(x + len(button) + 1, y + 1, "status and controls", "text.secondary", background,
                       max_width=width - len(button) - 1)

    def _draw_recent_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        self._initialize_recent_history(records)
        canvas.put(1, 3, "RECENT HISTORY", "accent.primary", "surface.base", True)
        configured_columns = min(6, max(1, int(self.config.get("history_columns", 3))))
        columns = min(configured_columns, max(1, min(6, (width - 3) // 24)))
        minus, plus = "[-]", "[+]"
        column_label = f"{columns} col"
        plus_x = width - len(plus) - 2
        label_x = plus_x - len(column_label) - 1
        minus_x = label_x - len(minus) - 1
        canvas.put(minus_x, 3, minus, "accent.secondary", "surface.base", True)
        self._register(minus_x, 3, len(minus), 1, "command", "history.columns_less")
        canvas.put(label_x, 3, column_label, "text.secondary", "surface.base")
        canvas.put(plus_x, 3, plus, "accent.secondary", "surface.base", True)
        self._register(plus_x, 3, len(plus), 1, "command", "history.columns_more")

        group_name = self._active_history_group()
        group_keys = self._active_history_keys()
        selected_key = self.selected_sensor if self.selected_sensor in group_keys else (group_keys[0] if group_keys else None)
        if selected_key:
            self.selected_sensor = selected_key
        selected_record = records.get(selected_key) if selected_key else None
        selected_label = selected_record.reading.label if selected_record else selected_key or "none"
        selected_rows = self._history_chart_rows(selected_key) if selected_key else 1
        selected_style = self._history_chart_style(selected_key) if selected_key else "block"
        chart_controls = f"{selected_label} · {selected_style.title()} {selected_rows}L · ,/. height ; style"
        split_hint = "| divider" if self.ascii_only else "↔ divider"
        averages_status = f"Avg {'on' if self.config.get('history_show_averages') else 'off'} [A] · drag {split_hint}"
        averages_x = max(2, width - len(averages_status) - 2)
        if height < 14:
            canvas.put(2, 5, "↑↓ select · Enter history · Z axis", "text.secondary", "surface.base", max_width=width - 4)
        else:
            canvas.put(2, 5, chart_controls, "text.secondary", "surface.base", max_width=max(1, averages_x - 3))
            canvas.put(averages_x, 5, averages_status, "accent.secondary", "surface.base", max_width=width - averages_x - 2)
        previous_x = 2
        previous, following = "[<]", "[>]"
        canvas.put(previous_x, 4, previous, "accent.secondary", "surface.raised", True)
        self._register(previous_x, 4, len(previous), 1, "history_group_cycle", -1)
        name_x = previous_x + len(previous) + 1
        manage = "[G groups]" if width < 70 else "[ Manage groups · G ]"
        manage_x = max(name_x + 12, width - len(manage) - 2)
        name_text = f"Group: {group_name}  ·  {len(group_keys)} metric(s)"
        canvas.put(name_x, 4, name_text, "text.primary", "surface.raised", True, max_width=max(1, manage_x - name_x - len(following) - 2))
        next_x = manage_x - len(following) - 1
        canvas.put(next_x, 4, following, "accent.secondary", "surface.raised", True)
        self._register(next_x, 4, len(following), 1, "history_group_cycle", 1)
        canvas.put(manage_x, 4, manage, "accent.secondary", "surface.raised", True)
        self._register(manage_x, 4, len(manage), 1, "command", "history.group_manage")

        item_records = [self._card_record(records, key) for key in group_keys]
        if not item_records:
            if not self.config.get("history_keys"):
                message, button, command = "No recent-history metrics.", "[2 Sensors]", "view.sensors"
                hint = "then Insert to track"
            else:
                message, button, command = "This group has no metrics.", "[G Add group metrics]", "history.group_manage"
                hint = "Space toggles"
            canvas.put(2, 6, message, "text.secondary", "surface.base", max_width=width - 4)
            canvas.put(2, 7, button, "accent.secondary", "surface.base", True)
            self._register(2, 7, len(button), 1, "command", command)
            canvas.put(len(button) + 3, 7, hint, "text.secondary", "surface.base", max_width=width - len(button) - 5)
            return

        grid_top = 6
        grid_bottom = height - 2
        grid_height = max(1, grid_bottom - grid_top)
        if grid_height < 6:
            selected_index = group_keys.index(self.selected_sensor) if self.selected_sensor in group_keys else None
            self._draw_compact_collection(canvas, 2, grid_top, width - 4, grid_height, records, group_keys, selected_index, "recent")
            return
        total_rows = math.ceil(len(item_records) / columns)
        column_widths = self._recent_column_widths(width, columns)
        selected_index = group_keys.index(self.selected_sensor) if self.selected_sensor in group_keys else None
        scroll_row = self._grid_offset("recent", group_keys, columns, column_widths, grid_height, selected_index)
        column_xs: list[int] = []
        column_x = 1
        for column_width in column_widths:
            column_xs.append(column_x)
            column_x += column_width + 1

        visible_card_count = 0
        for column, column_width in enumerate(column_widths):
            x = column_xs[column]
            y = grid_top
            column_records = item_records[column + scroll_row * columns :: columns]
            for record in column_records:
                chart_rows = self._history_chart_rows(record.reading.key)
                card_height = self._card_height(record.reading.key, column_width)
                remaining = grid_bottom - y
                if remaining < 6:
                    break
                rendered_height = min(card_height, remaining)
                self._draw_recent_metric_card(
                    canvas,
                    x,
                    y,
                    column_width,
                    rendered_height,
                    record,
                    record.reading.key == self.selected_sensor,
                    chart_rows,
                )
                visible_card_count += 1
                y += card_height

        for column in range(columns - 1):
            divider_x = column_xs[column] + column_widths[column]
            grip = "↔" if not self.ascii_only else "|"
            canvas.put(divider_x, grid_top, grip, "accent.secondary", "surface.base", True)
            self._register(
                divider_x,
                grid_top,
                1,
                grid_height,
                "recent_column_resize",
                {"column": column, "widths": column_widths.copy()},
            )
        if visible_card_count < len(item_records) - scroll_row * columns:
            canvas.put(max(2, width - 30), height - 3, f"Card set {scroll_row + 1} of {total_rows} · wheel scrolls", "text.disabled", "surface.base", max_width=28)

    def _draw_cards_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        self._initialize_cards(records)
        chrome_hidden = bool(self.config.get("chrome_hidden"))
        keys = self.config.setdefault("cards_keys", [])
        if keys:
            if self.cards_selected_index is None:
                self.cards_selected_index = 0
            self.cards_selected_index = min(max(0, self.cards_selected_index), len(keys) - 1)
            self.selected_sensor = keys[self.cards_selected_index]
        else:
            self.cards_selected_index = None

        configured_columns = min(6, max(1, int(self.config.get("cards_columns", 3))))
        columns = min(configured_columns, max(1, min(6, (width - 3) // 24)))
        if not chrome_hidden:
            canvas.put(1, 3, "CARDS", "accent.primary", "surface.base", True)
            add_label = "[ + Add card ]"
            plus, minus = "[+]", "[-]"
            add_x = width - len(add_label) - 2
            plus_x = add_x - len(plus) - 1
            columns_label = f"{columns} col"
            label_x = plus_x - len(columns_label) - 1
            minus_x = label_x - len(minus) - 1
            canvas.put(minus_x, 3, minus, "accent.secondary", "surface.base", True)
            self._register(minus_x, 3, len(minus), 1, "command", "history.columns_less")
            canvas.put(label_x, 3, columns_label, "text.secondary", "surface.base")
            canvas.put(plus_x, 3, plus, "accent.secondary", "surface.base", True)
            self._register(plus_x, 3, len(plus), 1, "command", "history.columns_more")
            canvas.put(add_x, 3, add_label, "accent.secondary", "surface.base", True)
            self._register(add_x, 3, len(add_label), 1, "command", "cards.add")

            selected_key = keys[self.cards_selected_index] if self.cards_selected_index is not None else None
            selected_record = records.get(selected_key) if selected_key else None
            selected_label = selected_record.reading.label if selected_record else selected_key or "none"
            selected_rows = self._history_chart_rows(selected_key) if selected_key else 1
            selected_style = self._history_chart_style(selected_key) if selected_key else "block"
            canvas.put(2, 4, f"N add · Enter assign · Del remove · Ctrl+↑/↓ move · {selected_label} · {selected_style.title()} {selected_rows}L", "text.secondary", "surface.base", max_width=width - 4)

        item_cards = [(index, self._card_record(records, key)) for index, key in enumerate(keys)]
        if not item_cards:
            empty_y = 3 if chrome_hidden else 6
            canvas.put(2, empty_y, "No sensor cards yet.", "text.secondary", "surface.base", max_width=width - 4)
            button = "[N Add card]"
            canvas.put(2, empty_y + 1, button, "accent.secondary", "surface.base", True)
            self._register(2, empty_y + 1, len(button), 1, "command", "cards.add")
            canvas.put(len(button) + 3, empty_y + 1, "Search readings", "text.secondary", "surface.base", max_width=width - len(button) - 5)
            return

        grid_top = 3 if chrome_hidden else 5
        grid_bottom = height - 2
        grid_height = max(1, grid_bottom - grid_top)
        if grid_height < 6:
            self._draw_compact_collection(canvas, 2, grid_top, width - 4, grid_height, records, keys, self.cards_selected_index, "cards")
            return
        total_rows = math.ceil(len(item_cards) / columns)
        column_widths = self._cards_column_widths(width, columns)
        scroll_row = self._grid_offset("cards", keys, columns, column_widths, grid_height, self.cards_selected_index)
        column_xs: list[int] = []
        column_x = 1
        for column_width in column_widths:
            column_xs.append(column_x)
            column_x += column_width + 1

        visible_card_count = 0
        for column, column_width in enumerate(column_widths):
            x = column_xs[column]
            y = grid_top
            column_cards = item_cards[column + scroll_row * columns :: columns]
            for card_index, record in column_cards:
                chart_rows = self._history_chart_rows(record.reading.key)
                card_height = self._card_height(record.reading.key, column_width)
                remaining = grid_bottom - y
                if remaining < 6:
                    break
                rendered_height = min(card_height, remaining)
                self._draw_recent_metric_card(
                    canvas,
                    x,
                    y,
                    column_width,
                    rendered_height,
                    record,
                    card_index == self.cards_selected_index,
                    chart_rows,
                    selection_action="cards_card",
                    selection_payload=card_index,
                )
                visible_card_count += 1
                y += card_height

        for column in range(columns - 1):
            divider_x = column_xs[column] + column_widths[column]
            grip = "↔" if not self.ascii_only else "|"
            canvas.put(divider_x, grid_top, grip, "accent.secondary", "surface.base", True)
            self._register(
                divider_x,
                grid_top,
                1,
                grid_height,
                "cards_column_resize",
                {"column": column, "widths": column_widths.copy()},
            )
        if visible_card_count < len(item_cards) - scroll_row * columns:
            canvas.put(max(2, width - 30), height - 3, f"Card set {scroll_row + 1} of {total_rows} · wheel scrolls", "text.disabled", "surface.base", max_width=28)

    def _draw_recent_metric_card(
        self,
        canvas: Canvas,
        x: int,
        y: int,
        width: int,
        height: int,
        record: SensorRecord,
        selected: bool,
        chart_rows: int | None = None,
        selection_action: str = "recent_metric_select",
        selection_payload: Any = None,
    ) -> None:
        border = "accent.primary" if selected else "border.normal"
        canvas.rect(x, y, width, height, border, "surface.tile")
        value = self._current_value(record)
        value_width = min(max(0, width - 4), sum(cell_width(char) for char in value))
        label_width = max(0, width - value_width - 5)
        canvas.put(x + 2, y + 1, record.reading.label, "text.primary", "surface.tile", selected, max_width=label_width)
        value_x = x + max(2, width - value_width - 2)
        canvas.put(value_x, y + 1, value, self._value_role(record), "surface.tile", True, max_width=value_width)
        samples = self._history_values(record.reading.key)
        values = [sample for _, sample in samples]
        plot_x, plot_y = x + 2, y + 2
        inner_width = max(1, width - 4)
        stats_width = self._metric_history_stats_width(record.reading.key, width)
        max_stats_width = max(7, min(20, width - 12)) if stats_width else 0
        plot_width = max(1, inner_width - stats_width)
        available_plot_height = max(1, height - 4)
        plot_height = min(available_plot_height, max(1, chart_rows)) if chart_rows is not None else available_plot_height
        chart_columns = self._history_columns(samples, plot_width)
        if chart_columns:
            axis_low, axis_high = self._history_axis_range(chart_columns, record.reading.unit)
            self._draw_history_chart(
                canvas,
                plot_x,
                plot_y,
                plot_width,
                plot_height,
                samples,
                style=self._history_chart_style(record.reading.key),
                unit=record.reading.unit,
            )
            gap_label = " · ! gap" if chart_columns.gaps else ""
            footer = f"{self._history_axis_label()}{gap_label} · Y {self._format_value(axis_low, record.reading.unit)}–{self._format_value(axis_high, record.reading.unit)}"
        else:
            message = "No observations in window" if values else "Waiting for sensor…" if record.value is None else "Collecting samples…"
            canvas.put(plot_x, plot_y, message, "text.disabled", "surface.tile", max_width=plot_width)
            footer = f"{self._history_axis_label()} · {len(values)} retained samples" if values else "No samples yet"
        if stats_width:
            self._draw_history_stats_panel(
                canvas,
                plot_x + plot_width,
                plot_y,
                stats_width,
                available_plot_height,
                record,
                samples,
                plot_width,
            )
        if self.store.source_mode == "replay":
            footer = "REPLAY · " + footer
        canvas.put(x + 2, y + height - 2, footer, "text.disabled", "surface.tile", max_width=max(0, width - 4))
        self._register(x, y, width, height, selection_action, record.reading.key if selection_payload is None else selection_payload)
        if stats_width:
            splitter_x = plot_x + plot_width
            splitter_y = plot_y + max(0, available_plot_height // 2)
            splitter = "↔" if not self.ascii_only else "|"
            canvas.put(splitter_x, splitter_y, splitter, "accent.secondary", "surface.tile", True)
            self._register(
                splitter_x,
                plot_y,
                1,
                available_plot_height,
                "recent_chart_split",
                {
                    "key": record.reading.key,
                    "stats_width": stats_width,
                    "max_stats_width": max_stats_width,
                },
            )
        resize_grip = "◢" if not self.ascii_only else "+"
        canvas.put(x + width - 1, y + height - 1, resize_grip, "accent.secondary", "surface.tile", True)
        self._register(x + width - 1, y + height - 1, 1, 1, "recent_card_resize", record.reading.key)

    def _draw_alerts_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        toggle = "[Tab Watches]" if self.alerts_show_events else "[Tab Events]"
        toggle_x = width - len(toggle) - 2
        title = f"WATCH EVENTS · {len(self.config.get('events', []))}" if self.alerts_show_events else f"THRESHOLD WATCHES · {len(self.config.get('watches', []))}"
        canvas.put(1, 3, title, "accent.primary", "surface.base", True, max_width=toggle_x - 2)
        canvas.put(toggle_x, 3, toggle, "accent.secondary", "surface.base", True)
        self._register(toggle_x, 3, len(toggle), 1, "command", "alerts.toggle_events")
        if self.alerts_show_events:
            position = f"{self.event_index + 1}/{len(self.config.get('events', []))}" if self.config.get("events") else "0/0"
            canvas.put(2, 4, "Time     State Reading / value", "text.secondary", "surface.base", max_width=width - len(position) - 5)
            canvas.put(width - len(position) - 2, 4, position, "text.disabled", "surface.base")
            self._draw_event_list(canvas, 2, 5, width - 4, height - 7)
            return
        x = 1
        for label, command in (("[W add]", "watch.add"), ("[Edit]", "watch.edit"), ("[Pause]", "watch.toggle_enabled"), ("[X remove]", "watch.delete")):
            if x + len(label) > width - 1:
                break
            canvas.put(x, 4, label, "accent.secondary", "surface.base", True)
            self._register(x, 4, len(label), 1, "command", command)
            x += len(label) + 1
        self._draw_watch_list(canvas, 2, 5, width - 4, height - 7, records, mini=False)

    def _draw_palette_bar(self, canvas: Canvas, x: int, y: int, width: int) -> None:
        if width <= 0:
            return
        lut = self.theme.lut
        anchors = (self.theme_working or {}).get("palette", self.theme.palette).get("anchors", [])
        for column in range(width):
            idx = round(column * (len(lut) - 1) / max(1, width - 1))
            colour = lut[idx]
            canvas.put(x + column, y, " ", "text.primary", colour)
        if self.theme_editing and anchors:
            for index, anchor in enumerate(anchors):
                try:
                    position = float(anchor["position"])
                except (KeyError, TypeError, ValueError):
                    continue
                column = x + round(position * max(0, width - 1))
                mark = "▲" if not self.ascii_only else "^"
                canvas.put(column, y - 1, mark, "state.focus" if index == self.theme_anchor_index else "text.primary", "surface.base", index == self.theme_anchor_index)
                self._register(max(x, column - 1), y - 1, 3, 2, "theme_anchor", index)

    def _draw_theme_page(self, canvas: Canvas, width: int, height: int) -> None:
        editing = self.theme_editing and self.theme_working is not None
        title = f"PALETTE · {self.theme_name}" if editing else f"THEMES · {self.colour_mode}"
        canvas.put(1, 3, title, "accent.primary", "surface.base", True, max_width=width - 12)
        for offset, label, command in ((10, "[<]", "theme.anchor_prev" if editing else "theme.previous"),
                                       (6, "[>]", "theme.anchor_next" if editing else "theme.next")):
            canvas.put(width - offset, 3, label, "accent.secondary", "surface.base", True)
            self._register(width - offset, 3, len(label), 1, "command", command)

        compact = height < 20
        if not compact:
            canvas.put(2, 4, "Palette anchors define the sampled colour ramp. L marks a locked stop.", "text.secondary", "surface.base", max_width=width - 4)
            self._draw_palette_bar(canvas, 2, 7, width - 4)
            summary_y, list_y = 9, 11
        elif height >= 14:
            self._draw_palette_bar(canvas, 2, 5, width - 4)
            summary_y, list_y = 6, 7
        else:
            summary_y, list_y = 4, 5

        buttons_y = height - 3
        if editing:
            palette = self.theme_working.get("palette", {})
            anchors = palette.get("anchors", [])
            self.theme_anchor_index = min(max(0, self.theme_anchor_index), max(0, len(anchors) - 1))
            cyclic = "on" if palette.get("cyclic") else "off"
            summary = f"{palette.get('interpolation', 'srgb')} · cyclic {cyclic} · seed {palette.get('seed', 0)} · var {palette.get('variation', 0)}%"
            canvas.put(2, summary_y, summary, "text.secondary", "surface.base", max_width=width - 4)
            help_lines = []
            if height >= 22:
                help_lines = ["←→ anchor · ↑↓ hue · A add · X remove · L lock · H hex",
                              ",/. position · C cyclic · I interpolation · +/- variation · S seed",
                              "Home/End first/last · wheel selects · Ctrl+P lists every editor command"]
            elif height >= 14:
                help_lines = ["←→ anchor · ↑↓ hue · H hex · Ctrl+P more"]
            capacity = max(1, buttons_y - len(help_lines) - list_y)
            start = min(max(0, len(anchors) - capacity), max(0, self.theme_anchor_index - capacity + 1))
            for offset, anchor in enumerate(anchors[start:start + capacity]):
                index, row_y = start + offset, list_y + offset
                selected = index == self.theme_anchor_index
                background = "state.selected" if selected else "surface.base"
                colour = anchor.get("colour", "#ffffff")
                canvas.put(2, row_y, "*" if self.ascii_only else "●", colour, background, selected)
                text = f"{index + 1:2} {float(anchor.get('position', 0)):.3f} {colour} {'L' if anchor.get('locked') else ' '}  {anchor.get('label') or 'anchor'}"
                canvas.put(5, row_y, text, "text.primary" if selected else "text.secondary", background, selected, max_width=width - 7)
                self._register(1, row_y, width - 2, 1, "theme_anchor", index)
            for offset, line in enumerate(help_lines):
                canvas.put(2, buttons_y - len(help_lines) + offset, line, "text.secondary", "surface.base", max_width=width - 4)
            save, cancel = "[Commit Enter]", "[Cancel Esc]"
            canvas.put(2, buttons_y, save, "status.success", "surface.base", True)
            canvas.put(width - len(cancel) - 2, buttons_y, cancel, "status.warning", "surface.base", True)
            self._register(2, buttons_y, len(save), 1, "theme_commit")
            self._register(width - len(cancel) - 2, buttons_y, len(cancel), 1, "theme_cancel")
        else:
            names = theme_names()
            selected_index = names.index(self.theme_name) if self.theme_name in names else 0
            canvas.put(2, summary_y, "↑↓ / T / wheel selects · E edits", "text.secondary", "surface.base", max_width=width - 4)
            capacity = max(1, buttons_y - list_y)
            start = min(max(0, len(names) - capacity), max(0, selected_index - capacity + 1))
            for offset, name in enumerate(names[start:start + capacity]):
                row_y = list_y + offset
                selected = name == self.theme_name
                background = "state.selected" if selected else "surface.base"
                canvas.put(2, row_y, "*" if self.ascii_only and selected else " " if self.ascii_only else "●" if selected else "○", "accent.primary" if selected else "text.secondary", background, selected)
                canvas.put(5, row_y, name, "text.primary" if selected else "text.secondary", background, selected, max_width=width - 7)
                self._register(1, row_y, width - 2, 1, "theme_select", name)
            edit = "[Edit palette E]"
            canvas.put(2, buttons_y, edit, "accent.secondary", "surface.base", True)
            self._register(2, buttons_y, len(edit), 1, "command", "theme.editor")

    def _replay_provenance_details(self) -> list[tuple[str, str]]:
        info = self.reader.info
        header = info.header
        details: list[tuple[str, str]] = []
        if header is not None:
            provider = "Synthetic demo (simulated-demo)" if header.provider == "simulated-demo" else "HWiNFO shared memory (HWiNFO-SM2)"
            details.extend([
                ("Original provider", provider),
                ("Captured at (UTC)", dt.datetime.fromtimestamp(header.created_at, dt.timezone.utc).isoformat(timespec="seconds")),
                ("Recorder version", header.application_version or "not recorded"),
                ("Recorded poll interval", f"{header.poll_interval:g} s"),
                ("Recorded stale timeout", f"{header.stale_after:g} s"),
            ])
            if not header.selection_known:
                details.append(("Capture selection", "Unknown (older recording)"))
            elif not header.selection_query and not header.selection_keys:
                details.append(("Capture selection", "All readings requested"))
            else:
                details.append(("Capture filter", header.selection_query or "None"))
                if header.selection_keys:
                    # Metadata can contain 10,000 explicit keys. Keep this
                    # diagnostic preview bounded while reporting the full count.
                    shown = header.selection_keys[:8]
                    keys = ", ".join(shown)
                    if len(shown) < len(header.selection_keys):
                        keys += f" · {len(header.selection_keys) - len(shown):,} more in recording"
                    details.append((f"Requested keys ({len(header.selection_keys):,})", keys))
                    if header.selection_query:
                        details.append(("Selection rule", "Filter and explicit keys both apply"))
                else:
                    details.append(("Requested keys", "No key restriction"))
            details.append(("Requested byte budget", f"{header.max_bytes:,} bytes" if header.max_bytes is not None else "Not recorded"))
        else:
            details.append(("Recording header", "Unavailable" if info.complete is False else "Loading"))
        if info.complete is None:
            details.append(("File validation", "Pending until the full recording is read"))
        else:
            validation = "Complete recording" if info.complete else "Invalid recording" if info.end_reason == "invalid" else "Incomplete recording"
            details.append(("File validation", validation))
            reasons = {
                "samples": "Requested sample count reached", "duration": "Requested duration reached",
                "size": "Requested byte budget reached", "interrupted": "Capture interrupted",
                "complete": "Capture completed", "incomplete": "End marker missing", "invalid": "File validation failed",
            }
            details.append(("Recording ended", reasons.get(info.end_reason, info.end_reason or "Not recorded")))
        return details

    def _draw_source_page(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord], status: SourceStatus) -> None:
        replay = self.store.source_mode == "replay"
        title = "REPLAY · RECORDED SESSION" if replay else "SIMULATED DEMO SOURCE" if self.demo else "HWiNFO SHARED MEMORY SOURCE"
        canvas.put(1, 3, title, "accent.primary", "surface.base", True, max_width=width - 2)
        if replay:
            phase = self._replay_phase()
            pause_label = "[F4 Resume]" if phase == "Paused" else "[F4 Ended]" if phase == "Ended" else "[F4 Pause]"
            buttons = [(pause_label, "replay.toggle_pause"), ("[-]", "replay.slower"),
                       ("[+]", "replay.faster"), ("[Restart]", "replay.restart")]
        else:
            buttons = [("[F3 Settings]", "ui.settings"), ("[Ctrl+R Retry]", "source.retry")]
        x = 2
        for label, command in buttons:
            canvas.put(x, 4, label, "accent.secondary", "surface.base", True)
            self._register(x, 4, len(label), 1, "command", command)
            x += len(label) + 1
        if replay:
            canvas.put(x, 4, f"{self.reader.speed:g}×", "accent.primary", "surface.base", True, max_width=width - x - 1)
        details = [
            ("Provider", "HWiNFO Sensors · Shared Memory Support"),
            ("Mapping", "Global\\HWiNFO_SENS_SM2 (read-only)"),
            ("Mutex", "Global\\HWiNFO_SM2_MUTEX"),
            ("State", f"{status.state.upper()} · {status.message}"),
            ("Readings", str(len(records))),
            ("Provider poll field", str(status.poll_time) if status.poll_time is not None else "not seen"),
            ("Samples", str(status.sample_count)),
            ("Poll interval", f"{self.config.get('poll_interval', 0.75):g} s"),
            ("Stale after", f"{self.config.get('stale_after', 5):g} s without a provider update"),
        ]
        if replay:
            details = [
                ("Provider", "Recorded session · historical values"),
                ("File", str(self.replay_path or "recorded session")),
                ("State", f"{status.state.upper()} · {status.message}"),
                ("Playback", self._replay_phase()),
                ("Recorded elapsed", f"{getattr(self.reader, 'position', getattr(self.reader, 'elapsed', 0.0)):g} s"),
                ("Playback speed", f"{self.reader.speed:g}× recorded timing"),
                ("Readings", str(len(records))),
                ("Samples", str(status.sample_count)),
                ("Threshold watches", "Disabled during replay"),
            ]
            details.extend(self._replay_provenance_details())
        elif self.demo:
            details[0] = ("Provider", "Explicit synthetic demo · no hardware reads")
            details = [item for item in details if item[0] not in {"Mapping", "Mutex"}]
        if status.notification_error:
            details.append(("Update notification", status.notification_error))
        details.extend([
            ("History", f"{self.store.history_sample_count:,} retained samples · up to {self.store.history_sample_limit:,} per sensor"),
            ("Settings folder", str(self.state_dir)),
        ])
        lines = [f"{label}: {value}" for label, value in details]
        if replay:
            lines.extend(["", "F4 pauses recorded time for inspection. On Source, -/+ keys or [-]/[+] buttons change speed. Restart replays from the beginning and keeps the workspace layout.",
                          "REPLAY reads only the chosen recording. Recorded values remain historical, including after playback ends."])
        elif not self.demo:
            lines.extend(["", "HWiNFO remains the sensor provider. HWiNFOterm only opens the published mapping and mutex; it never changes HWiNFO settings.", "", "If unavailable: open the Sensors window, check Shared Memory Support, then wait for the next poll or press Ctrl+R."])
        self._draw_text_page(canvas, width, height, lines, "source")

    def _draw_help_page(self, canvas: Canvas, width: int, height: int) -> None:
        canvas.put(1, 3, "HWiNFOterm · KEYBOARD AND POINTER GUIDE", "accent.primary", "surface.base", True)
        lines = [
            "This is a native terminal dashboard. HWiNFOterm reads HWiNFO SM2 and does not install a background service.",
            "The Dashboard is a persistent tile workspace: focus, hide, restore, maximize, reorder, and resize its splits.",
            "All application commands appear in the mouse-operable command palette (Ctrl+P or the top-right Commands button).",
            "Command and card pickers: arrows select; Home/End jump to first/last; PageUp/PageDown move by visible rows. Enter runs/assigns; Escape cancels; Ctrl+A clears search.",
            "",
            "1 Dashboard   2 Sensors   3 History   7 Recent   8 Cards   4 Alerts   5 Theme   6 Source   ? Help",
            "Tab focus   M maximize   H hide   R restore   V move tile   0 reset layout   [ ] / - = adjust splits",
            "/ filter   P pin/unpin   Insert track history   W watch   B in-bar labels   G history groups   T theme   E palette   Q quit",
            "Sensors: S sort; K type; O pinned only; L quality; Ctrl+L clear filters. Search accepts words, quoted phrases, field:terms, and -exclusions.",
            "Paging: PageUp/PageDown selects a visible entry on the previous/next page in Sensors, Cards, Recent, and focused dashboard Metrics/Catalog/History lists.",
            "Wheel browsing in these lists preserves selection. Enter opens the selected reading's History; on Cards it assigns the selected slot.",
            "Catalog actions require a reading that still matches the active filters. If a source change excludes it, reselect or use Ctrl+L to clear filters.",
            "Alerts: W add; Enter edit; Space pause/resume; X delete. In the watch form, D switches above/below, Ctrl+A clears a field, Ctrl+S saves.",
            "Alerts: Tab switches Watches and Events. Events support arrows, Home/End, PageUp/PageDown, and wheel. Enter/click opens a scrollable event snapshot; Enter/H opens its sensor history.",
            "Recent: 7 tab   ←→ group   [ ] columns   G manage metric groups   ↑↓ select metric.",
            "Cards: N add; Enter assign; Delete remove; Ctrl+Up/Down move; Home/End first/last. Mouse: click assign, drag reorder, double-right-click remove.",
            "F2 or the fixed HIDE/SHOW button hides/restores the title, tabs, source status, and footer.",
            "F3 settings: adjust polling, stale timeout, history window, colours, ASCII, and mouse input. Ctrl+R retries the source immediately.",
            "Replay: F4 pauses/resumes recorded time; Source has -/+ speed keys/buttons, Restart, and original recording details. F3 keeps recorded polling and freshness fixed. Watches stay disabled.",
            "Recent chart: ,/. set 1–8 rows; ; cycles Block/Stem/Point; A toggles 1m/5m averages.",
            "History charts: Z toggles sample columns and elapsed-time bins; { / } zooms the time window. ! marks a source gap. Time bins retain min/max spikes without interpolating missing observations.",
            "Recent cards: drag the chart/readout divider to resize plot width; the bottom-right corner changes chart height. Column gutters resize all cards in that column.",
            "Dashboard history tile: click a metric row to select it, then use the same chart controls.",
            "Dashboard Metrics/History: arrows select within the focused tile; Home/End and wheel reach every saved reading; Delete removes the selected entry.",
            "Mouse: double-click a sensor to add it to Live Metrics; double-click a metric to track its history.",
            "Double-right-click a Live Metrics or Recent History row to remove it; wheel scrolls the tile under the pointer.",
            "Drag split dividers or Recent card edges to resize. Escape cancels an active drag or closes a dialog.",
            "",
            "Sensor labels are treated as plain text. ANSI escapes and terminal control characters from readings are stripped.",
            "History is bounded by the configured window and stays in memory for this session. Threshold watches/events persist locally.",
            "The LUTEXskin-inspired theme editor previews anchor edits; Enter commits, Escape restores the last committed palette.",
            "Palette drafts stay visible while browsing other views or applying F3 display settings. Return to Theme to edit, commit, or cancel; other views keep their normal navigation keys.",
            "Demo mode is synthetic and explicitly marked; it is never used as a fallback for missing HWiNFO data.",
        ]
        canvas.put(2, 4, "↑↓ / PgUp/PgDn scroll · Home/End · wheel", "accent.secondary", "surface.base", max_width=width - 4)
        self._draw_text_page(canvas, width, height, lines, "help")

    @staticmethod
    def _wrap_info_line(text: str, width: int) -> list[str]:
        width = max(1, width)
        lines: list[str] = []
        current = ""
        cells = 0
        for word in _safe_text(text).split(" "):
            if not word:
                continue
            word_cells = sum(cell_width(char) for char in word)
            if current and cells + 1 + word_cells <= width:
                current += " " + word
                cells += 1 + word_cells
                continue
            if current:
                lines.append(current)
                current, cells = "", 0
            for char in word:
                size = cell_width(char)
                if cells + size > width and current:
                    lines.append(current)
                    current, cells = "", 0
                current += char
                cells += size
        if current or not lines:
            lines.append(current)
        return lines

    def _draw_text_page(self, canvas: Canvas, width: int, height: int, paragraphs: list[str], target: str) -> None:
        lines = [line for paragraph in paragraphs for line in self._wrap_info_line(paragraph, width - 4)]
        capacity = max(0, height - 7)
        self._page_sizes[target] = max(1, capacity)
        offset = self._list_offset(target, len(lines), capacity)
        for index, line in enumerate(lines[offset:offset + capacity]):
            role = "accent.secondary" if line.startswith(("Provider:", "State:", "1 Dashboard", "Cards:", "Alerts:")) else "text.secondary"
            canvas.put(2, 5 + index, line, role, "surface.base", max_width=width - 4)

    def _filtered_commands(self) -> list[CommandSpec]:
        query = self.overlay_query.casefold().strip()
        rows = COMMANDS
        if query:
            rows = [
                command for command in COMMANDS
                if query in command.label.casefold()
                or query in command.category.casefold()
                or query in command.description.casefold()
                or any(query in key.casefold() for key in command.keys)
            ]
        return rows

    def _overlay_box(self, canvas: Canvas, width: int, height: int, box_width: int, box_height: int, title: str) -> tuple[int, int, int, int]:
        box_width = min(max(24, box_width), width - 2)
        box_height = min(max(7, box_height), height - 2)
        x = max(1, (width - box_width) // 2)
        y = max(1, (height - box_height) // 2)
        canvas.rect(x, y, box_width, box_height, "accent.primary", "surface.raised")
        canvas.put(x + 2, y, f" {title} ", "accent.primary", "surface.raised", True, max_width=box_width - 10)
        self._register(x, y, box_width, box_height, "overlay_surface")
        close = "[×]"
        canvas.put(x + box_width - 6, y, close, "status.warning", "surface.raised")
        self._register(x + box_width - 6, y, 4, 1, "palette_close")
        return x, y, box_width, box_height

    def _draw_overlay(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        if self.overlay == "settings":
            self._draw_settings(canvas, width, height)
        elif self.overlay == "palette":
            self._draw_command_palette(canvas, width, height)
        elif self.overlay == "cards_edit":
            self._draw_cards_edit(canvas, width, height, records)
        elif self.overlay == "filter":
            self._draw_filter_overlay(canvas, width, height)
        elif self.overlay == "watch_form":
            self._draw_watch_form(canvas, width, height)
        elif self.overlay == "theme_hex":
            self._draw_theme_hex(canvas, width, height)
        elif self.overlay == "watch_delete":
            self._draw_watch_delete(canvas, width, height)
        elif self.overlay == "history_groups":
            self._draw_history_groups(canvas, width, height, records)
        elif self.overlay == "history_group_name":
            self._draw_history_group_name(canvas, width, height)
        elif self.overlay == "history_group_delete":
            self._draw_history_group_delete(canvas, width, height)
        elif self.overlay == "event_detail":
            self._draw_event_detail(canvas, width, height)

    def _draw_overlay_notice(self, canvas: Canvas, width: int, height: int) -> None:
        """Keep dialog feedback outside even the minimum-size modal border."""
        if not self.overlay:
            return
        if time.monotonic() < self.status_deadline and self.status_message:
            notice, role = self.status_message, "status.warning"
        elif self.save_error or self.config_error:
            notice, role = self.save_error or self.config_error, "status.warning"
        else:
            hints = {
                "palette": "↑↓ PgUp/PgDn Home/End  Enter/Esc",
                "cards_edit": "↑↓ PgUp/PgDn Home/End  Enter/Esc",
                "filter": "Ctrl+A clear  Enter apply  Esc cancel",
                "watch_form": "Tab next  Ctrl+A clear  Ctrl+S save",
                "settings": "Tab next  Ctrl+A clear  Enter apply",
                "theme_hex": "Ctrl+A clear  Enter apply  Esc cancel",
                "history_group_name": "Ctrl+A clear  Enter save  Esc cancel",
                "history_groups": "↑↓ metric  Space toggle  Esc close",
                "history_group_delete": "Enter delete  Esc cancel",
                "watch_delete": "Enter delete  Esc cancel",
                "event_detail": "↑↓ scroll  Enter history  Esc close",
            }
            notice, role = hints.get(self.overlay, "Esc close"), "text.secondary"
        canvas.fill(0, height - 1, width, " ", role, "surface.base")
        canvas.put(1, height - 1, notice, role, "surface.base", role != "text.secondary", max_width=width - 2)

    def _search_tail(self, text: str, width: int) -> str:
        """Display the editing end without splitting a wide/combining glyph."""
        value = _safe_text(text)
        if sum(cell_width(char) for char in value) <= width:
            return value
        remaining = max(0, width - 1)
        tail = []
        for char in reversed(value):
            size = cell_width(char)
            if size > remaining:
                break
            tail.append(char)
            remaining -= size
        value = "".join(reversed(tail))
        while value and cell_width(value[0]) == 0:
            value = value[1:]
        return ("<" if self.ascii_only else "…") + value

    def _draw_event_detail(self, canvas: Canvas, width: int, height: int) -> None:
        event = self.event_detail
        if event is None:
            return
        unit = event.get("unit", "")
        source = {"live": "HWiNFO live", "demo": "SIMULATED DEMO", "replay": "REPLAY"}.get(event.get("source_mode"), "Not recorded")
        details = [
            f"State: {str(event.get('state', '')).upper()}",
            f"When: {event.get('time', '')}",
            f"Reading: {event.get('label', '')}",
            f"Observed: {event.get('value')!r} {unit}".rstrip(),
            f"Sensor key: {event.get('sensor', '')}",
            f"Watch id: {event.get('watch', '')}",
            f"Source: {source}",
        ]
        if event.get("direction") in {"above", "below"}:
            low = event["direction"] == "below"
            if event.get("trigger") is not None:
                details.append(f"Trigger: {self._threshold_symbol(low)} {event['trigger']:g} {unit}".rstrip())
            if event.get("rearm") is not None:
                details.append(f"Rearm: {self._threshold_symbol(not low)} {event['rearm']:g} {unit}".rstrip())
        if event.get("duration") is not None:
            details.append(f"Continuous duration: {event['duration']:g} s")
        box_width = min(80, width - 4)
        lines = [line for detail in details for line in self._wrap_info_line(detail, box_width - 4)]
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, box_width, len(lines) + 3, "EVENT · ↑↓ scroll")
        capacity = max(1, box_height - 3)
        self.event_detail_scroll = min(max(0, self.event_detail_scroll), max(0, len(lines) - capacity))
        for row, line in enumerate(lines[self.event_detail_scroll:self.event_detail_scroll + capacity]):
            canvas.put(x + 2, y + 1 + row, line, "text.primary", "surface.raised", max_width=box_width - 4)
        for button_x, label, action in ((x + 2, "[History Enter]", "event_history"),
                                         (x + box_width - 13, "[Close Esc]", "event_close")):
            canvas.put(button_x, y + box_height - 2, label, "accent.secondary", "surface.raised", True)
            self._register(button_x, y + box_height - 2, len(label), 1, action)

    def _draw_settings(self, canvas: Canvas, width: int, height: int) -> None:
        if self.settings_draft is None:
            return
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(74, width - 4), 13, "SETTINGS")
        canvas.put(x + 2, y + 1, "↑↓ select · ←→ adjust · type numbers", "text.secondary", "surface.raised", max_width=box_width - 4)
        capacity = min(len(SETTINGS_FIELDS), max(1, box_height - 5))
        start = max(0, min(len(SETTINGS_FIELDS) - capacity, self.settings_index - capacity + 1))
        for offset, (key, label, _) in enumerate(SETTINGS_FIELDS[start:start + capacity]):
            index = start + offset
            row_y = y + 2 + offset
            selected = index == self.settings_index
            background = "state.selected" if selected else "surface.raised"
            recorded = self._recorded_setting(key)
            value = self.settings_draft[key]
            value_text = ("On" if value else "Off") if isinstance(value, bool) else str(value)
            if recorded:
                info = self.reader.info
                if info.header is None:
                    value_text = "Unknown" if info.complete is False else "Loading"
                else:
                    value_text = f"{getattr(info.header, key):g} s"
            value_width = min(14, max(7, box_width // 3))
            if not recorded and key in NUMERIC_SETTINGS and len(value_text) > value_width:
                value_text = ("…" + value_text[-value_width + 1:] if selected and self.settings_editing
                              else value_text[:value_width - 1] + "…")
            value_x = x + box_width - value_width - 10
            canvas.fill(x + 1, row_y, box_width - 2, " ", "text.primary", background)
            canvas.put(x + 2, row_y, label, "text.primary" if selected else "text.secondary", background, selected, max_width=max(1, value_x - x - 3))
            canvas.put(value_x, row_y, value_text, "text.disabled" if recorded else "accent.primary", background, selected, max_width=value_width)
            self._register(x + 1, row_y, box_width - 2, 1, "settings_field", index)
            if recorded:
                canvas.put(x + box_width - 8, row_y, "fixed", "text.disabled", background)
            else:
                for delta, button_x, symbol in ((-1, x + box_width - 8, "[-]"), (1, x + box_width - 4, "[+]")):
                    canvas.put(button_x, row_y, symbol, "accent.secondary", background, True)
                    self._register(button_x, row_y, 3, 1, "settings_adjust", (index, delta))
        help_text = SETTINGS_FIELDS[self.settings_index][2]
        if self._recorded_setting(SETTINGS_FIELDS[self.settings_index][0]):
            help_text = "Replay keeps recorded timing"
        canvas.put(x + 2, y + box_height - 3, help_text, "text.disabled", "surface.raised", max_width=box_width - 4)
        for button_x, label, action in ((x + 2, "[Apply Enter]", "settings_save"), (x + box_width - 14, "[Cancel Esc]", "settings_cancel")):
            canvas.put(button_x, y + box_height - 2, label, "status.success" if action == "settings_save" else "status.warning", "surface.raised", True)
            self._register(button_x, y + box_height - 2, len(label), 1, action)

    def _draw_cards_edit(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        candidates = self._card_candidates(records)
        box_height = min(height - 2, max(9, min(17, len(candidates) + 6)))
        x, y, box_width, box_height = self._overlay_box(
            canvas,
            width,
            height,
            min(84, width - 4),
            box_height,
            "ADD SENSOR CARD" if self.cards_edit_append else "SET CARD SENSOR",
        )
        prompt_label = "Search readings:"
        canvas.put(x + 2, y + 2, prompt_label, "text.secondary", "surface.raised")
        canvas.fill(x + 2, y + 3, box_width - 4, " ", "text.primary", "surface.tile")
        search = self._search_tail(self.overlay_query, box_width - 6) if self.overlay_query else "type to filter by sensor, reading, unit, or key…"
        canvas.put(x + 3, y + 3, search, "text.primary" if self.overlay_query else "text.disabled", "surface.tile", max_width=box_width - 6)
        visible_rows = max(1, box_height - 6)
        self._page_sizes["cards_edit"] = visible_rows
        self.cards_candidate_index = min(max(0, self.cards_candidate_index), max(0, len(candidates) - 1))
        first = max(0, min(max(0, len(candidates) - visible_rows), self.cards_candidate_index - visible_rows + 1))
        for offset, record in enumerate(candidates[first : first + visible_rows]):
            index = first + offset
            row_y = y + 4 + offset
            selected = index == self.cards_candidate_index
            background = "state.selected" if selected else "surface.raised"
            reading = record.reading
            text = f"{reading.label}  ·  {reading.sensor}  ·  {reading.unit}"
            canvas.put(x + 2, row_y, text, "text.primary" if selected else "text.secondary", background, selected, max_width=box_width - 4)
            self._register(x + 1, row_y, box_width - 2, 1, "cards_candidate", reading.key)
        if not candidates:
            canvas.put(x + 2, y + 4, "No readings match.", "text.disabled", "surface.raised", max_width=box_width - 4)
            canvas.put(x + 2, y + 5, "Clear search or check Source.", "text.disabled", "surface.raised", max_width=box_width - 4)
        footer_y = y + box_height - 2
        canvas.put(x + 2, footer_y, "Enter assign", "text.disabled", "surface.raised", max_width=box_width - 4)
        if not self.cards_edit_append:
            remove = "[Remove card]"
            remove_x = x + box_width - len(remove) - 2
            canvas.put(remove_x, footer_y, remove, "status.error", "surface.raised", True)
            self._register(remove_x, footer_y, len(remove), 1, "cards_remove")

    def _draw_command_palette(self, canvas: Canvas, width: int, height: int) -> None:
        commands = self._filtered_commands()
        box_height = min(height - 2, max(11, min(19, len(commands) + 5)))
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(76, width - 4), box_height, "COMMAND PALETTE")
        prompt = "> " + self._search_tail(self.overlay_query, box_width - 8)
        canvas.fill(x + 2, y + 2, box_width - 4, " ", "text.primary", "surface.tile")
        canvas.put(x + 3, y + 2, prompt, "text.primary", "surface.tile", max_width=box_width - 6)
        visible_rows = max(1, box_height - 5)
        self._page_sizes["palette"] = visible_rows
        self.overlay_index = min(max(0, self.overlay_index), max(0, len(commands) - 1))
        first = max(0, min(max(0, len(commands) - visible_rows), self.overlay_index - visible_rows + 1))
        for offset, command in enumerate(commands[first : first + visible_rows]):
            row_y = y + 3 + offset
            selected = first + offset == self.overlay_index
            background = "state.selected" if selected else "surface.raised"
            key = ", ".join(command.keys)
            compact = box_width < 56
            label = command.label if compact else f"{command.category:10} {command.label}"
            key_width = 9 if compact else 12
            canvas.put(x + 2, row_y, label, "text.primary" if selected else "text.secondary", background, selected, max_width=box_width - key_width - 6)
            canvas.put(x + box_width - key_width - 3, row_y, key, "accent.secondary", background, selected, max_width=key_width)
            self._register(x + 1, row_y, box_width - 2, 1, "palette_command", command.id)
        footer_y = y + box_height - 2
        canvas.put(x + 2, footer_y, f"{len(commands)} command(s) · Enter run · Esc close · pointer selects", "text.disabled", "surface.raised", max_width=box_width - 4)

    def _draw_filter_overlay(self, canvas: Canvas, width: int, height: int) -> None:
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(64, width - 4), 9, "FILTER SENSORS")
        canvas.put(x + 2, y + 2, "Words or phrases; kind:fan -sensor:gpu", "text.secondary", "surface.raised", max_width=box_width - 4)
        canvas.fill(x + 2, y + 3, box_width - 4, " ", "text.primary", "surface.tile")
        search = self._search_tail(self.overlay_query, box_width - 6) if self.overlay_query else "type to search…"
        canvas.put(x + 3, y + 3, search, "text.primary" if self.overlay_query else "text.disabled", "surface.tile", max_width=box_width - 6)
        label = "[ Apply · Enter ]"
        canvas.put(x + 2, y + box_height - 2, label, "status.success", "surface.raised", True)
        self._register(x + 2, y + box_height - 2, len(label), 1, "filter_apply")

    def _draw_watch_form(self, canvas: Canvas, width: int, height: int) -> None:
        form = self.watch_form
        if not form:
            return
        title = "EDIT WATCH" if form.get("edit_index") is not None else "ADD WATCH"
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(72, width - 4), 13, title)
        compact = box_height < 13
        canvas.put(x + 2, y + (1 if compact else 2), f"{form['label']} · {form.get('unit', '')}", "accent.secondary", "surface.raised", True, max_width=box_width - 4)
        low_direction = form.get("direction") == "below"
        direction = "[D BELOW · low value]" if low_direction else "[D ABOVE · high value]"
        direction_y = y + (2 if compact else 3)
        canvas.put(x + 2, direction_y, direction, "accent.secondary", "surface.raised", True, max_width=box_width - 4)
        self._register(x + 2, direction_y, min(len(direction), box_width - 4), 1, "watch_direction")
        short_labels = box_width < 52
        trigger_symbol, rearm_symbol = self._threshold_symbol(low_direction), self._threshold_symbol(not low_direction)
        if short_labels:
            labels = [f"Trig{trigger_symbol}" if self.ascii_only else f"Trig {trigger_symbol}",
                      f"Arm{rearm_symbol}" if self.ascii_only else f"Reset{rearm_symbol}", "For s"]
        else:
            labels = [f"Trigger {trigger_symbol}", f"Rearm {rearm_symbol}", "Duration (s)"]
        value_width = min(24, box_width - 12)
        value_x = x + box_width - value_width - 3
        for index, label in enumerate(labels):
            row_y = y + (3 + index if compact else 5 + index * 2)
            active = index == self.watch_form_field
            background = "state.selected" if active else "surface.raised"
            canvas.put(x + 2, row_y, label, "text.primary" if active else "text.secondary", background, active, max_width=value_x - x - 3)
            canvas.fill(value_x - 1, row_y, value_width + 2, " ", "text.primary", "surface.tile")
            draft = self._search_tail(form["fields"][index], value_width)
            canvas.put(value_x, row_y, draft, "text.primary", "surface.tile", True, max_width=value_width)
            self._register(x + 2, row_y, box_width - 4, 1, "watch_field", index)
        save = "[Save Ctrl+S]"
        cancel = "[Cancel Esc]"
        canvas.put(x + 2, y + box_height - 2, save, "status.success", "surface.raised", True)
        cancel_x = x + box_width - len(cancel) - 2
        canvas.put(cancel_x, y + box_height - 2, cancel, "status.warning", "surface.raised", True)
        self._register(x + 2, y + box_height - 2, len(save), 1, "watch_save")
        self._register(cancel_x, y + box_height - 2, len(cancel), 1, "watch_cancel")

    def _draw_watch_delete(self, canvas: Canvas, width: int, height: int) -> None:
        watches = self.config.get("watches", [])
        if not watches:
            self.overlay = None
            return
        index = min(self.watch_delete_index, len(watches) - 1)
        watch = watches[index]
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(60, width - 4), 9, "REMOVE WATCH?")
        canvas.put(x + 2, y + 2, f"Remove {watch.get('label', 'this sensor')} watch?", "text.primary", "surface.raised", True, max_width=box_width - 4)
        yes, no = "[Remove Enter]", "[Keep Esc]"
        canvas.put(x + 2, y + 5, yes, "status.error", "surface.raised", True)
        no_x = x + box_width - len(no) - 2
        canvas.put(no_x, y + 5, no, "text.secondary", "surface.raised")
        self._register(x + 2, y + 5, len(yes), 1, "watch_delete_confirm")
        self._register(no_x, y + 5, len(no), 1, "watch_delete_cancel")

    def _draw_history_groups(self, canvas: Canvas, width: int, height: int, records: dict[str, SensorRecord]) -> None:
        keys = self.config.get("history_keys", [])
        if keys:
            self.group_metric_index = min(max(0, self.group_metric_index), len(keys) - 1)
        else:
            self.group_metric_index = 0
        box_height = min(height - 2, max(12, min(21, len(keys) + 10)))
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(88, width - 4), box_height, "HISTORY GROUPS")
        active = self._active_history_group()
        previous, following = "[<]", "[>]"
        canvas.put(x + 2, y + 1, previous, "accent.secondary", "surface.raised", True)
        self._register(x + 2, y + 1, len(previous), 1, "history_group_cycle", -1)
        group_label = f"{active}  ·  {len(self._history_groups()) + 1} groups"
        canvas.put(x + 7, y + 1, group_label, "text.primary", "surface.raised", True, max_width=max(1, box_width - 15))
        self._register(x + 7, y + 1, max(1, box_width - 15), 1, "history_group_cycle", 1)
        following_x = x + box_width - 7
        canvas.put(following_x, y + 1, following, "accent.secondary", "surface.raised", True)
        self._register(following_x, y + 1, len(following), 1, "history_group_cycle", 1)

        actions = (
            [("[ New · N ]", "new"), ("[ Rename · R ]", "rename"), ("[ Delete · D ]", "delete"), ("[ Done · Esc ]", "done")]
            if box_width >= 64
            else [("[N New]", "new"), ("[R Ren]", "rename"), ("[D Del]", "delete"), ("[Done]", "done")]
        )
        action_x = x + 2
        for label, action in actions:
            if action_x + len(label) >= x + box_width - 1:
                break
            role = "status.error" if action == "delete" else "status.success" if action == "new" else "accent.secondary"
            canvas.put(action_x, y + 2, label, role, "surface.raised", True)
            self._register(action_x, y + 2, len(label), 1, "history_group_action", action)
            action_x += len(label) + 1

        list_y = y + 4
        list_height = max(1, box_height - 6)
        hint = "All metrics · N creates a group" if active == "All" else "Enter/Space or click toggles a metric"
        canvas.put(x + 2, y + 3, hint, "text.secondary", "surface.raised", max_width=box_width - 4)
        list_start = min(max(0, len(keys) - list_height), max(0, self.group_metric_index - list_height + 1))
        visible_keys = keys[list_start : list_start + list_height]
        group = next((item for item in self._history_groups() if item.get("name") == active), None)
        members = set(group.get("metrics", [])) if group else set()
        for index, key in enumerate(visible_keys):
            record = records.get(key)
            label = record.reading.label if record else key
            value = f"  {self._current_value(record)}" if record else "  (not connected)"
            checked = active == "All" or key in members
            marker = "✓" if checked else "□"
            if self.ascii_only:
                marker = "*" if checked else "[ ]"
            text = f"{marker}  {label}{value}"
            selected = list_start + index == self.group_metric_index
            background = "state.selected" if selected else "surface.raised"
            canvas.put(x + 2, list_y + index, text, "text.primary" if selected else "text.secondary", background, selected, max_width=box_width - 4)
            self._register(x + 2, list_y + index, box_width - 4, 1, "history_group_metric", key)
        if not keys:
            canvas.put(x + 3, list_y, "Add metrics from Live Metrics before making groups.", "text.disabled", "surface.raised", max_width=box_width - 6)
        canvas.put(x + 2, y + box_height - 2, "↑↓ select metric   ←→ switch group   Enter/Space toggle   G close", "text.disabled", "surface.raised", max_width=box_width - 4)

    def _draw_history_group_name(self, canvas: Canvas, width: int, height: int) -> None:
        title = "NEW HISTORY GROUP" if self.group_name_mode == "new" else "RENAME HISTORY GROUP"
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(66, width - 4), 10, title)
        canvas.put(x + 2, y + 2, f"Group name (up to {MAX_GROUP_NAME_LENGTH} characters):", "text.secondary", "surface.raised", max_width=box_width - 4)
        canvas.fill(x + 2, y + 4, box_width - 4, " ", "text.primary", "surface.tile")
        draft = self._search_tail(self.overlay_query, box_width - 6) if self.overlay_query else "type a name…"
        canvas.put(x + 3, y + 4, draft, "text.primary" if self.overlay_query else "text.disabled", "surface.tile", max_width=box_width - 6)
        save, cancel = "[Save Enter]", "[Cancel Esc]"
        canvas.put(x + 2, y + box_height - 2, save, "status.success", "surface.raised", True)
        cancel_x = x + box_width - len(cancel) - 2
        canvas.put(cancel_x, y + box_height - 2, cancel, "status.warning", "surface.raised")
        self._register(x + 2, y + box_height - 2, len(save), 1, "history_group_name_save")
        self._register(cancel_x, y + box_height - 2, len(cancel), 1, "history_group_name_cancel")

    def _draw_history_group_delete(self, canvas: Canvas, width: int, height: int) -> None:
        name = self.group_delete_name or "this group"
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(62, width - 4), 9, "DELETE HISTORY GROUP?")
        canvas.put(x + 2, y + 2, f"Delete {name}? Its metrics remain in Recent History.", "text.primary", "surface.raised", True, max_width=box_width - 4)
        yes, no = "[Delete Enter]", "[Keep Esc]"
        canvas.put(x + 2, y + 5, yes, "status.error", "surface.raised", True)
        no_x = x + box_width - len(no) - 2
        canvas.put(no_x, y + 5, no, "text.secondary", "surface.raised")
        self._register(x + 2, y + 5, len(yes), 1, "history_group_delete_confirm")
        self._register(no_x, y + 5, len(no), 1, "history_group_delete_cancel")

    def _draw_theme_hex(self, canvas: Canvas, width: int, height: int) -> None:
        x, y, box_width, box_height = self._overlay_box(canvas, width, height, min(58, width - 4), 9, "EXACT ANCHOR COLOUR")
        canvas.put(x + 2, y + 2, "Enter a six-digit RGB colour in #RRGGBB form.", "text.secondary", "surface.raised", max_width=box_width - 4)
        canvas.fill(x + 2, y + 3, 18, " ", "text.primary", "surface.tile")
        canvas.put(x + 3, y + 3, self.theme_colour_draft, "text.primary", "surface.tile", True, max_width=16)
        preview = self.theme_colour_draft if len(self.theme_colour_draft) == 7 else "surface.raised"
        canvas.fill(x + 23, y + 3, 8, " ", "text.primary", preview)
        save, cancel = "[Apply Enter]", "[Cancel Esc]"
        canvas.put(x + 2, y + box_height - 2, save, "status.success", "surface.raised", True)
        cancel_x = x + box_width - len(cancel) - 2
        canvas.put(cancel_x, y + box_height - 2, cancel, "status.warning", "surface.raised")
        self._register(x + 2, y + box_height - 2, len(save), 1, "theme_hex_save")
        self._register(cancel_x, y + box_height - 2, len(cancel), 1, "theme_hex_cancel")
