"""Command-line entry points for the HWiNFOterm TUI and one-shot reader."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

from . import __version__
from .config import default_state_dir, load_config, startup_config
from .diagnostics import diagnostic_report
from .hwinfo import MAX_READING_KEY_LENGTH, SharedMemoryError, read_snapshot
from .model import demo_snapshot
from .queries import MAX_QUERY_LENGTH
from .sessions import SessionError, capture_session, export_csv, inspect_session, select_snapshot, snapshot_document
from .terminal import _safe_text
from .tui import TUIApp


def _print(*values: object, file=None, end: str = "\n") -> None:
    """Keep redirected plain output usable under legacy Windows code pages.

    JSON remains lossless because it uses ASCII escapes. Plain text keeps every
    representable character and escapes others rather than aborting a scan.
    """
    stream = sys.stdout if file is None else file
    rendered = " ".join(str(value) for value in values) + end
    encoding = getattr(stream, "encoding", None)
    if encoding:
        rendered = rendered.encode(encoding, errors="backslashreplace").decode(encoding)
    stream.write(rendered)


def _snapshot(args: argparse.Namespace) -> int:
    observed_at = time.time()
    summary = None
    try:
        if args.replay is not None:
            summary = inspect_session(args.replay, collect_sensor_keys=False)
            snap = summary.last_snapshot
            if snap is None:
                raise SessionError("recording contains no accepted fresh snapshots")
            observed_at = summary.last_observed_at
        else:
            snap = demo_snapshot(1) if args.demo else read_snapshot()
            observed_at = time.time()
    except (SharedMemoryError, SessionError, OSError) as exc:
        _print(f"HWiNFOterm: {_safe_text(str(exc))}", file=sys.stderr)
        return 2
    snap = select_snapshot(snap, args.filter, tuple(args.sensor))
    readings = sorted(snap.readings.values(), key=lambda item: (item.sensor.casefold(), item.label.casefold()))
    provider = summary.header.provider if summary else "simulated-demo" if args.demo else "HWiNFO-SM2"
    if args.json:
        document = snapshot_document(snap, provider, observed_at)
        if summary:
            document.update(historical=True, source_state=summary.last_state, recording_complete=summary.complete,
                            source_error=summary.last_error or None, source_age_seconds=summary.source_age_seconds)
        # ASCII escapes keep JSON lossless when Windows redirects stdout through
        # a legacy code page. Console text modes still display Unicode labels.
        _print(json.dumps(document, ensure_ascii=True, allow_nan=False, indent=2))
        return 0
    if summary:
        _print(f"RECORDED SESSION · historical data · final source state: {summary.last_state}")
        if summary.last_error:
            _print(f"Source: {_safe_text(summary.last_error)}")
        if not summary.complete:
            _print("Recording has no end marker; showing its valid recorded prefix.")
    if args.scan:
        _print(f"HWiNFOterm sensor catalog · {len(readings)} readings · poll token {snap.poll_time}")
        # Keys are action targets for --sensor. A shared prefix must never make
        # distinct accepted identities look identical in the catalog.
        key_width = max(35, max((len(_safe_text(item.key)) for item in readings), default=0))
        _print(f"{'KEY':{key_width}} {'SENSOR':30} {'READING':31} VALUE")
        for item in readings:
            value = "—" if item.value is None else f"{item.value:g} {_safe_text(item.unit)}".rstrip()
            _print(f"{_safe_text(item.key):{key_width}} {_safe_text(item.sensor):30.30} {_safe_text(item.label):31.31} {value}")
        return 0
    for item in readings:
        value = "—" if item.value is None else f"{item.value:g} {_safe_text(item.unit)}".rstrip()
        _print(f"{_safe_text(item.sensor)} · {_safe_text(item.label)}: {value} [{_safe_text(item.key)}]")
    return 0


def _finite_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a finite number") from exc
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError("must be a finite number")
    return number


def _positive_float(value: str) -> float:
    number = _finite_float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _sensor_query(value: str) -> str:
    if len(value) > MAX_QUERY_LENGTH:
        raise argparse.ArgumentTypeError(f"must contain at most {MAX_QUERY_LENGTH} characters")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise argparse.ArgumentTypeError("must contain valid Unicode text")
    return value


def _sensor_key(value: str) -> str:
    if not value or len(value) > MAX_READING_KEY_LENGTH:
        raise argparse.ArgumentTypeError(f"must contain 1 to {MAX_READING_KEY_LENGTH} characters")
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise argparse.ArgumentTypeError("must contain valid Unicode text")
    return value


class _TerminalArgumentParser(argparse.ArgumentParser):
    def _print_message(self, message, file=None):
        # argparse writes help, usage and errors directly; use the same
        # encoding fallback as snapshots when a Windows pipe uses an OEM page.
        if message:
            _print(message, file=sys.stderr if file is None else file, end="")


def build_parser() -> argparse.ArgumentParser:
    parser = _TerminalArgumentParser(
        prog="hwinfo-term",
        description="A Windows Terminal dashboard for HWiNFO shared-memory sensors.",
    )
    parser.add_argument("--version", action="version", version=f"HWiNFOterm {__version__}")
    parser.add_argument("--state-dir", type=Path, default=None, help="settings and watch storage directory")
    parser.add_argument("--poll-interval", type=_finite_float, default=None, help="provider poll interval in seconds (0.25–5)")
    parser.add_argument("--stale-after", type=_finite_float, default=None, help="mark readings stale after this many seconds")
    parser.add_argument("--history-seconds", type=int, default=None, help="bounded chart history window")
    parser.add_argument("--color", choices=("auto", "truecolor", "256", "16", "mono"), default=None, help="terminal colour capability")
    parser.add_argument("--ascii", action="store_true", help="use ASCII borders, graph and markers")
    parser.add_argument("--no-mouse", action="store_true", help="disable terminal mouse reporting")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--demo", action="store_true", help="run an explicitly labelled synthetic-data demo")
    source.add_argument("--replay", type=Path, metavar="SESSION", help="read a recorded session as explicitly historical data")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--scan", action="store_true", help="print the sensor catalog and exit")
    modes.add_argument("--once", action="store_true", help="read one snapshot (last snapshot for replay) and exit")
    modes.add_argument("--doctor", action="store_true", help="report source, settings and terminal diagnostics without writing settings")
    modes.add_argument("--record", type=Path, metavar="SESSION", help="record observations and outages to a new JSONL file until Ctrl+C or a bound")
    modes.add_argument("--summary", action="store_true", help="validate and summarize --replay SESSION without entering the TUI")
    modes.add_argument("--export-csv", type=Path, metavar="CSV", help="export --replay SESSION to a new spreadsheet-safe CSV file")
    parser.add_argument("--duration", type=_positive_float, metavar="SECONDS", help="stop --record after this elapsed duration")
    parser.add_argument("--samples", type=_positive_int, metavar="COUNT", help="stop --record after this many poll attempts, including source errors")
    parser.add_argument("--max-size-mib", type=_positive_int, metavar="MIB", help="stop --record cleanly before this file-size budget (1-1048576 MiB; default unlimited)")
    parser.add_argument("--speed", type=_positive_float, default=None, metavar="FACTOR", help="replay speed, 0.1–100 (default 1)")
    parser.add_argument("--filter", type=_sensor_query, default=None, metavar="QUERY", help="sensor query: words, quoted phrases, kind:/unit:/sensor:/label:/key: and -exclusions (up to 4096 characters); an empty query clears the saved dashboard filter")
    parser.add_argument("--sensor", type=_sensor_key, action="append", default=[], metavar="KEY", help="select an exact stable key for snapshots, recording, summaries or CSV; repeatable")
    parser.add_argument("--json", action="store_true", help="emit a snapshot, diagnostic report or session summary as JSON")
    return parser


def _state_directory(args: argparse.Namespace) -> Path:
    if args.state_dir is not None:
        return args.state_dir
    base = default_state_dir()
    return base / "replay" if args.replay is not None else base / "demo" if args.demo else base


def _record(args: argparse.Namespace) -> int:
    config, config_warning = load_config(_state_directory(args))
    config = startup_config(config, **_startup_options(args))
    interval, stale_after = config["poll_interval"], config["stale_after"]
    sequence = 0

    def read():
        nonlocal sequence
        sequence += 1
        return demo_snapshot(sequence) if args.demo else read_snapshot()

    if config_warning:
        _print(f"HWiNFOterm settings: {_safe_text(config_warning)}", file=sys.stderr)
    _print(f"Recording {'SIMULATED DEMO' if args.demo else 'HWiNFO'} to {_safe_text(str(args.record))}; Ctrl+C stops cleanly.", file=sys.stderr)
    _print(f"Effective timing: poll interval {interval} s; stale timeout {stale_after} s.", file=sys.stderr)
    try:
        result = capture_session(args.record, read, provider="simulated-demo" if args.demo else "HWiNFO-SM2",
                                 interval=interval, stale_after=stale_after, duration=args.duration, samples=args.samples,
                                 query=args.filter, keys=tuple(args.sensor),
                                 max_bytes=args.max_size_mib * 1024**2 if args.max_size_mib is not None else None)
    except (OSError, SessionError, ValueError) as exc:
        _print(f"HWiNFOterm: {_safe_text(str(exc))}", file=sys.stderr)
        return 2
    _print(f"Saved {result.snapshots} snapshots ({result.fresh_samples} fresh), {result.errors} source errors, "
          f"{result.recorded_elapsed:.2f}s recorded, {result.bytes_written:,} bytes; stopped by {result.reason}.", file=sys.stderr)
    if result.reason in {"size", "interrupted"} and result.elapsed > result.recorded_elapsed:
        _print(f"Capture ran for {result.elapsed:.2f}s; only complete included records contribute to its timeline.", file=sys.stderr)
    if result.reason == "interrupted":
        return 130
    return 0 if result.snapshots else 2


def _summary(args: argparse.Namespace) -> int:
    try:
        summary = inspect_session(args.replay, include_statistics=True, query=args.filter, keys=tuple(args.sensor))
    except (OSError, SessionError) as exc:
        _print(f"HWiNFOterm: {_safe_text(str(exc))}", file=sys.stderr)
        return 2
    document = {
        "historical": True, "provider": summary.header.provider,
        "application_version": summary.header.application_version, "created_at": summary.header.created_at,
        "elapsed_seconds": summary.elapsed, "snapshots": summary.snapshots,
        "fresh_samples": summary.fresh_samples, "source_errors": summary.errors,
        "distinct_readings": len(summary.sensor_keys), "complete": summary.complete,
        "end_reason": summary.reason, "final_source_state": summary.last_state,
        "final_source_error": summary.last_error or None,
        "source_age_seconds": summary.source_age_seconds,
        "capture_selection": summary.header.capture_selection,
        "recording_max_bytes": summary.header.max_bytes,
        "analysis_selection": {"query": args.filter, "keys": list(dict.fromkeys(args.sensor))},
        "selected_readings": len({row["key"] for row in summary.statistics}),
        "selected_series": len(summary.statistics),
        "statistics": summary.statistics,
        "statistics_method": "Selection is applied to each fresh observation. Held-value time means cover matching intervals only; outages, missing readings, excluded intervals and stale tails are omitted. Unit/kind changes are separate series.",
    }
    if args.json:
        _print(json.dumps(document, ensure_ascii=True, allow_nan=False, indent=2))
    else:
        _print(f"HWiNFOterm recorded session · {summary.header.provider} · historical data")
        _print(f"Duration: {summary.elapsed:.2f}s | Snapshots: {summary.snapshots} ({summary.fresh_samples} fresh) | Source errors: {summary.errors}")
        _print(f"Readings: {len(summary.sensor_keys)} | Final source: {summary.last_state} | End: {summary.reason}")
        if not summary.header.selection_known:
            _print("Capture selection: unknown (not recorded by this file)")
        elif summary.header.selection_query or summary.header.selection_keys:
            _print(f"Capture selection: {_safe_text(summary.header.selection_query) or '(no text filter)'} | {len(summary.header.selection_keys)} exact keys")
        else:
            _print("Capture selection: all readings")
        if summary.header.max_bytes is not None:
            _print(f"Recording size budget: {summary.header.max_bytes:,} bytes")
        if args.filter or args.sensor:
            _print(f"Analysis selection: {_safe_text(args.filter) or '(no text filter)'} | {len(set(args.sensor))} exact keys")
        _print(f"Analysed: {document['selected_readings']} readings in {document['selected_series']} key/unit/kind series")
        if summary.last_error:
            _print(f"Source error: {_safe_text(summary.last_error)}")
        if not summary.complete:
            _print("No end marker: this is an incomplete recording with a valid recorded prefix.")
        if summary.statistics:
            _print("\nOBSERVED SESSION STATISTICS · means exclude unavailable intervals")
            _print("READING                                  MIN         MAX    TIME MEAN    COVERAGE")
            for row in summary.statistics:
                def number(value):
                    return "—" if value is None else f"{value:.6g}"
                title = _safe_text(f"{row['sensor']} · {row['label']}")
                coverage = "—" if row["coverage_fraction"] is None else f"{100 * row['coverage_fraction']:.1f}%"
                _print(f"{title:38.38} {number(row['observed_minimum']):>11} {number(row['observed_maximum']):>11} "
                       f"{number(row['time_weighted_mean']):>12} {coverage:>11} {_safe_text(row['unit'])}")
        elif args.filter or args.sensor:
            _print("No fresh readings matched the analysis selection.")
    return 0


def _startup_options(args: argparse.Namespace) -> dict[str, object]:
    return {
        "poll_interval": args.poll_interval, "stale_after": args.stale_after,
        "history_seconds": args.history_seconds, "colour_mode": args.color,
        "ascii_only": True if args.ascii else None,
        "mouse": False if args.no_mouse else None,
    }


def _doctor(args: argparse.Namespace) -> int:
    report = diagnostic_report(_state_directory(args), demo=args.demo, replay=args.replay,
                               read=read_snapshot, **_startup_options(args))
    if args.json:
        _print(json.dumps(report, ensure_ascii=True, allow_nan=False, indent=2))
    else:
        _print(f"HWiNFOterm {__version__} · startup diagnostics")
        for check in report["checks"]:
            _print(f"[{check['status'].upper()}] {check['name']}: {_safe_text(check['message'])}")
        _print(f"Settings: {_safe_text(report['state_dir'])}")
        settings = report.get("settings", {})
        if settings.get("poll_interval") is not None:
            origin = report["settings_origin"]
            _print(f"Effective timing: poll interval {settings['poll_interval']} s ({origin['poll_interval']}); "
                   f"stale timeout {settings['stale_after']} s ({origin['stale_after']}).")
    return 0 if report["ok"] else 2


def _main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # An explicit empty query clears a saved TUI filter. Headless modes always
    # start with all readings when no command-line selection was supplied.
    filter_supplied = args.filter is not None
    args.filter = args.filter or ""
    if args.json and not (args.once or args.scan or args.doctor or args.summary):
        parser.error("--json requires --once, --scan, --doctor or --summary")
    if (args.summary or args.export_csv is not None) and args.replay is None:
        parser.error("--summary and --export-csv require --replay SESSION")
    if args.record is not None and args.replay is not None:
        parser.error("--record cannot be combined with --replay")
    if args.replay is not None and (args.poll_interval is not None or args.stale_after is not None):
        parser.error("--replay uses recorded polling and stale timing; --poll-interval and --stale-after apply to live or demo sources")
    if (args.duration is not None or args.samples is not None or args.max_size_mib is not None) and args.record is None:
        parser.error("--duration, --samples and --max-size-mib require --record SESSION")
    if args.max_size_mib is not None and args.max_size_mib > 1024**2:
        parser.error("--max-size-mib must be between 1 and 1048576")
    if args.speed is not None and (args.replay is None or not 0.1 <= args.speed <= 100):
        parser.error("--speed requires --replay and must be between 0.1 and 100")
    if args.sensor and not (args.once or args.scan or args.record is not None or args.summary or args.export_csv is not None):
        parser.error("--sensor requires --once, --scan, --record, --summary or --export-csv")
    if args.scan or args.once:
        return _snapshot(args)
    if args.doctor:
        return _doctor(args)
    if args.record is not None:
        return _record(args)
    if args.summary:
        return _summary(args)
    if args.export_csv is not None:
        try:
            count = export_csv(args.replay, args.export_csv, query=args.filter, keys=tuple(args.sensor))
        except (OSError, SessionError) as exc:
            _print(f"HWiNFOterm: {_safe_text(str(exc))}", file=sys.stderr)
            return 2
        _print(f"Exported {count} recorded rows to {_safe_text(str(args.export_csv))}.")
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        _print("HWiNFOterm needs an interactive terminal. Use --once, --scan, --record or --doctor for non-interactive operation.", file=sys.stderr)
        return 2

    if args.replay is not None:
        try:
            # Playback retains a bounded current/retired catalogue. Preflight
            # validates the entire file without accumulating every past key.
            summary = inspect_session(args.replay, collect_sensor_keys=False)
            if not summary.snapshots:
                raise SessionError("recording contains no successful snapshots to display")
        except (OSError, SessionError) as exc:
            _print(f"HWiNFOterm: {_safe_text(str(exc))}", file=sys.stderr)
            return 2
    state_dir = _state_directory(args)
    config, config_error = load_config(state_dir)
    config = startup_config(config, **_startup_options(args))
    if filter_supplied:
        config["filter_text"] = args.filter
    replay_options = {"replay_path": args.replay, "replay_speed": args.speed or 1.0} if args.replay is not None else {}
    app = TUIApp(
        state_dir=state_dir,
        config=config,
        config_error=config_error,
        demo=args.demo,
        ascii_only=True if args.ascii else None,
        mouse=False if args.no_mouse else None,
        **replay_options,
    )
    return app.run()


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except BrokenPipeError:
        # A downstream consumer may stop after enough rows; no traceback is
        # useful. Avoid a second flush failure during interpreter teardown.
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
