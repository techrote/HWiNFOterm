"""Read-only startup diagnostics suitable for a terminal or a support report."""

from __future__ import annotations

import os
import platform
import stat
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import config_path, load_config, startup_config
from .hwinfo import MAPPING_NAME, MUTEX_NAME, SharedMemoryError, Snapshot
from .sessions import SessionError, inspect_session


def _state_location(state_dir: Path) -> tuple[str, str]:
    """Detect existing path blockers without creating a write-probe file."""
    candidate = state_dir
    while True:
        try:
            mode = candidate.stat().st_mode
        except FileNotFoundError:
            if candidate.is_symlink():
                return "error", f"Settings path contains a broken symbolic link: {candidate}"
            parent = candidate.parent
            if parent == candidate:
                return "error", f"Settings path has no accessible filesystem root: {state_dir}"
            candidate = parent
            continue
        except (OSError, ValueError) as exc:
            return "error", f"Settings directory cannot be inspected: {exc}"
        if not stat.S_ISDIR(mode):
            return "error", f"Settings path is blocked by a non-directory: {candidate}; choose a directory with --state-dir"
        if candidate == state_dir:
            return "ok", "Settings directory exists"
        return "info", "Settings directory does not exist yet; it is created when settings are saved"


def diagnostic_report(
    state_dir: Path,
    *,
    demo: bool = False,
    replay: Path | None = None,
    read: Callable[[], Snapshot],
    poll_interval: float | None = None,
    stale_after: float | None = None,
    history_seconds: int | None = None,
    colour_mode: str | None = None,
    ascii_only: bool | None = None,
    mouse: bool | None = None,
) -> dict[str, Any]:
    """Inspect startup conditions without changing settings or HWiNFO state."""
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, message: str) -> None:
        checks.append({"name": name, "status": status, "message": message})

    add("python", "ok" if sys.version_info >= (3, 11) else "error", f"Python {platform.python_version()} (3.11 or newer required)")
    interactive = bool(sys.stdin.isatty() and sys.stdout.isatty())
    add("terminal", "ok" if interactive else "info", "Interactive terminal detected" if interactive else "Redirected input/output: one-shot reads, recordings and diagnostics remain available")
    if os.name == "nt" and interactive:
        add("windows_terminal", "ok" if os.environ.get("WT_SESSION") else "info", "Windows Terminal detected" if os.environ.get("WT_SESSION") else "Use Windows Terminal for the dashboard's VT keyboard, mouse and colour support")
    cfg, warning = load_config(state_dir)
    location_status, location_message = _state_location(state_dir)
    add("settings_path", location_status, location_message)
    fields = ("poll_interval", "stale_after", "history_seconds", "colour_mode", "mouse", "ascii")
    saved_settings = {key: cfg[key] for key in fields}
    effective = startup_config(cfg, poll_interval=poll_interval, stale_after=stale_after,
                               history_seconds=history_seconds, colour_mode=colour_mode,
                               ascii_only=ascii_only, mouse=mouse)
    options = {"poll_interval": poll_interval, "stale_after": stale_after,
               "history_seconds": history_seconds, "colour_mode": colour_mode,
               "ascii": ascii_only, "mouse": mouse}
    settings_origin = {key: "command line" if options[key] is not None else "saved/defaults" for key in fields}
    path = config_path(state_dir)
    if warning:
        add("configuration", "warning", warning)
    elif path.exists():
        add("configuration", "ok", "Saved configuration is readable")
    else:
        add("configuration", "info", "First-run defaults; no settings have been written")
    source: dict[str, Any] = {"mode": "replay" if replay is not None else "demo" if demo else "live"}
    if replay is not None:
        source["historical"] = True
        for key in ("poll_interval", "stale_after"):
            effective[key], settings_origin[key] = None, "unavailable"
        try:
            summary = inspect_session(replay)
            for key in ("poll_interval", "stale_after"):
                effective[key] = getattr(summary.header, key)
                settings_origin[key] = "recording"
            source.update(provider=summary.header.provider, historical=True, snapshots=summary.snapshots,
                          fresh_samples=summary.fresh_samples,
                          errors=summary.errors, elapsed_seconds=summary.elapsed, complete=summary.complete,
                          final_source_state=summary.last_state, source_age_seconds=summary.source_age_seconds,
                          readings=len(summary.sensor_keys), end_reason=summary.reason,
                          capture_selection=summary.header.capture_selection,
                          recording_max_bytes=summary.header.max_bytes)
            add("source", "ok" if summary.fresh_samples else "warning", f"Recorded session: {summary.snapshots} snapshots ({summary.fresh_samples} fresh), {summary.errors} source errors; historical data")
            if not summary.complete:
                add("recording", "warning", "The recording has no end marker; only its valid recorded prefix is available")
        except (OSError, SessionError) as exc:
            add("source", "error", str(exc))
    elif demo:
        source.update(provider="simulated-demo", synthetic=True)
        add("source", "ok", "Explicit synthetic demo; live HWiNFO has not been read")
    else:
        source.update(provider="HWiNFO-SM2", mapping=MAPPING_NAME, mutex=MUTEX_NAME)
        try:
            snapshot = read()
            source.update(poll_time=snapshot.poll_time, readings=len(snapshot.readings),
                          unavailable_readings=sum(row.value is None for row in snapshot.readings.values()))
            add("source", "ok", f"Read-only HWiNFO mapping is readable ({len(snapshot.readings)} readings). One snapshot does not establish that the provider is updating")
        except (SharedMemoryError, OSError, ValueError, OverflowError) as exc:
            add("source", "error", str(exc))
            add("next_step", "info", "Run on Windows, open HWiNFO Sensors, enable Shared Memory Support and check its license/time limit; retry --doctor")
    return {
        "application": "HWiNFOterm", "version": __version__,
        "platform": platform.system(), "python": platform.python_version(),
        "state_dir": str(state_dir), "source": source,
        "settings": {key: effective[key] for key in fields},
        "saved_settings": saved_settings, "settings_origin": settings_origin,
        "checks": checks, "ok": not any(check["status"] == "error" for check in checks),
    }
