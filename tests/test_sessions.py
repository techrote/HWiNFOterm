import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hwinfo_term.cli import main
from hwinfo_term.hwinfo import Reading, SharedMemoryError, Snapshot
from hwinfo_term.model import TelemetryStore
from hwinfo_term.sessions import (
    ReplayThread, SessionError, SessionReader, SessionWriter, capture_session, export_csv,
    inspect_session, reading_document, select_snapshot,
)


def snapshot(token=1, value=70.0, **changes):
    reading = Reading("00000001:0:00000002", 1, 0, 2, "CPU 温度", "Package temperature", "°C", "temperature", value, 50.0, 90.0, 65.0)
    reading = replace(reading, **changes)
    return Snapshot(token, {reading.key: reading})


class Clock:
    def __init__(self):
        self.value = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.value

    def time(self):
        return 1_700_000_000.0 + self.value

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.value += delay


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "capture.jsonl"

    def record(self, *, outage=False, finished=True, **changes):
        with SessionWriter(self.path, "HWiNFO-SM2", 0.75, 5.0) as writer:
            writer.snapshot(snapshot(**changes), 0.0, 1_700_000_000.0, "connected", True)
            if outage:
                writer.error("mapping unavailable", 1.0, 1_700_000_001.0)
            if finished:
                writer.finish(2.0, "samples")

    def mutate(self, callback):
        documents = [json.loads(line) for line in self.path.read_text().splitlines()]
        callback(documents)
        self.path.write_text("\n".join(json.dumps(row) for row in documents) + "\n", encoding="utf-8")

    def test_round_trip_preserves_unicode_identity_missing_values_and_provider_stats(self):
        self.record(value=None)
        with SessionReader(self.path) as reader:
            events = list(reader)
            self.assertTrue(reader.complete)
            self.assertEqual(reader.header.provider, "HWiNFO-SM2")
        self.assertEqual(events[0].snapshot, snapshot(value=None))
        self.assertEqual(events[1].reason, "samples")
        summary = inspect_session(self.path)
        self.assertEqual(summary.snapshots, 1)
        self.assertEqual(summary.fresh_samples, 1)
        self.assertEqual(summary.elapsed, 2.0)

    def test_valid_prefix_without_end_marker_is_explicitly_incomplete(self):
        self.record(finished=False)
        summary = inspect_session(self.path)
        self.assertFalse(summary.complete)
        self.assertEqual(summary.reason, "incomplete")
        self.assertEqual(summary.snapshots, 1)

    def test_truncated_json_is_rejected_instead_of_silently_losing_an_observation(self):
        self.record(finished=False)
        with self.path.open("a") as output:
            output.write('{"type":"snapshot","readings":[')
        with self.assertRaisesRegex(SessionError, "line 3"):
            inspect_session(self.path)

    def test_reader_rejects_schema_errors_with_a_line_number(self):
        mutations = [
            lambda docs: docs[1].update(elapsed=-1),
            lambda docs: docs[1].update(elapsed=True),
            lambda docs: docs[1].update(fresh="yes"),
            lambda docs: docs[1].update(state="invented"),
            lambda docs: docs[1].update(state=[]),
            lambda docs: docs[1].update(observed_at=1e300),
            lambda docs: docs[1].update(elapsed=1e300),
            lambda docs: docs[1].update(poll_time=2**64),
            lambda docs: docs[1].update(readings={}),
            lambda docs: docs[1]["readings"][0].update(value="70"),
            lambda docs: docs[1]["readings"][0].update(value=True),
            lambda docs: docs[1]["readings"][0].update(sensor_id=-1),
            lambda docs: docs[1]["readings"][0].update(label="\ud800"),
            lambda docs: docs[1]["readings"].append(docs[1]["readings"][0].copy()),
            lambda docs: docs[1]["readings"][0].pop("unit"),
            lambda docs: docs[2].update(elapsed=-1),
            lambda docs: docs[2].update(reason={}),
            lambda docs: docs.append(docs[1]),
        ]
        self.record()
        original = self.path.read_bytes()
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                self.path.write_bytes(original)
                self.mutate(mutate)
                with self.assertRaisesRegex(SessionError, "line"):
                    inspect_session(self.path)

    def test_nonfinite_numbers_and_duplicate_json_members_are_rejected(self):
        self.record()
        original = self.path.read_text()
        for text in (original.replace('"value":70.0', '"value":NaN'),
                     original.replace('"value":70.0', '"value":1e999'),
                     original.replace('"value":70.0', '"value":70,"value":80')):
            with self.subTest(text=text[:50]):
                self.path.write_text(text)
                with self.assertRaises(SessionError):
                    inspect_session(self.path)

    def test_header_rejects_wrong_format_version_and_provider(self):
        self.record()
        original = self.path.read_bytes()
        for name, value in (("format", "other"), ("version", True), ("version", 2), ("provider", "remote"), ("poll_interval", 0)):
            self.path.write_bytes(original)
            self.mutate(lambda docs: docs[0].update({name: value}))
            with self.subTest(name=name), self.assertRaises(SessionError):
                inspect_session(self.path)

    def test_per_record_line_limit_is_enforced(self):
        self.path.write_bytes(b"x" * 1025)
        with patch("hwinfo_term.sessions.MAX_LINE_BYTES", 1024), self.assertRaisesRegex(SessionError, "limit"):
            inspect_session(self.path)

    def test_elapsed_cannot_go_backwards_but_wall_clock_may(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 1.0, 100.0, "connected", True)
            writer.snapshot(snapshot(2), 2.0, 90.0, "connected", True)
            writer.finish(3.0, "complete")
        self.assertEqual(inspect_session(self.path).snapshots, 2)
        self.mutate(lambda docs: docs[2].update(elapsed=0.5))
        with self.assertRaisesRegex(SessionError, "backwards"):
            inspect_session(self.path)

    def test_source_outage_at_end_does_not_look_like_a_fresh_last_snapshot(self):
        self.record(outage=True)
        summary = inspect_session(self.path)
        self.assertEqual(summary.errors, 1)
        self.assertEqual(summary.last_state, "unavailable")
        self.assertEqual(summary.last_error, "mapping unavailable")
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.read_snapshot") as live:
            self.assertEqual(main(["--replay", str(self.path), "--once", "--json"]), 0)
        document = json.loads(output.getvalue())
        self.assertTrue(document["historical"])
        self.assertEqual(document["source_state"], "unavailable")
        self.assertEqual(document["source_error"], "mapping unavailable")
        live.assert_not_called()

    def test_summary_and_snapshot_derive_stale_state_from_the_final_recorded_gap(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
            writer.finish(10.0, "complete")
        summary = inspect_session(self.path)
        self.assertEqual(summary.last_state, "stale")
        self.assertEqual(summary.source_age_seconds, 10.0)
        for option, field in (("--once", "source_state"), ("--summary", "final_source_state")):
            with self.subTest(option=option):
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(main(["--replay", str(self.path), option, "--json"]), 0)
                result = json.loads(output.getvalue())
                self.assertEqual(result[field], "stale")
                self.assertEqual(result["source_age_seconds"], 10.0)

    def test_summary_does_not_accept_changed_values_in_an_explicit_nonfresh_read(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(1, 50.0), 0.0, 1_700_000_000.0, "connected", True)
            writer.snapshot(snapshot(2, 99.0), 0.5, 1_700_000_000.5, "connected", False)
            writer.finish(0.5, "complete")
        summary = inspect_session(self.path, include_statistics=True)
        self.assertEqual(summary.last_snapshot, snapshot(1, 50.0))
        self.assertEqual(summary.last_observed_at, 1_700_000_000.0)
        self.assertEqual(summary.source_age_seconds, 0.5)
        self.assertEqual(summary.statistics[0]["samples"], 1)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--replay", str(self.path), "--once", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["readings"][0]["value"], 50.0)

    def test_a_session_with_only_nonfresh_reads_has_no_accepted_snapshot(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", False)
            writer.finish(0.1, "complete")
        summary = inspect_session(self.path)
        self.assertIsNone(summary.last_snapshot)
        self.assertIsNone(summary.source_age_seconds)
        self.assertEqual(summary.last_state, "empty")
        self.assertEqual(summary.sensor_keys, set())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["--replay", str(self.path), "--once"]), 2)

    def test_successful_nonfresh_read_recovers_empty_source_without_inventing_values(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.error("mapping stopped", 0.0, 1_700_000_000.0)
            writer.snapshot(snapshot(), 0.5, 1_700_000_000.5, "connected", False)
            writer.finish(0.5, "complete")
        summary = inspect_session(self.path)
        self.assertIsNone(summary.last_snapshot)
        self.assertEqual(summary.last_state, "empty")
        self.assertEqual(summary.last_error, "")

    def test_summary_recovers_read_access_without_restarting_freshness_or_stale_latch(self):
        for elapsed, expected in ((2.0, "connected"), (6.0, "stale")):
            with self.subTest(recovery_at=elapsed):
                self.path.unlink(missing_ok=True)
                with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
                    writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
                    writer.error("mapping stopped", 1.0, 1_700_000_001.0)
                    writer.snapshot(snapshot(), elapsed, 1_700_000_000.0 + elapsed, "connected", False)
                    writer.finish(elapsed, "complete")
                summary = inspect_session(self.path)
                self.assertEqual(summary.last_state, expected)
                self.assertEqual(summary.last_error, "")
                self.assertEqual(summary.source_age_seconds, elapsed)

    def test_existing_recording_is_never_overwritten_or_read_from_provider(self):
        self.record()
        original = self.path.read_bytes()
        with patch("hwinfo_term.cli.read_snapshot") as read, redirect_stderr(io.StringIO()):
            result = main(["--record", str(self.path), "--samples", "1"])
        self.assertEqual(result, 2)
        read.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)

    def test_csv_retains_values_and_outages_without_spreadsheet_formulas(self):
        self.record(outage=True, sensor="=CMD()", label="  +danger\nline", unit="@unit", value=-12.0)
        destination = self.path.with_suffix(".csv")
        self.assertEqual(export_csv(self.path, destination), 2)
        with destination.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["sensor"], "'=CMD()")
        self.assertEqual(rows[0]["label"], "'  +danger line")
        self.assertEqual(rows[0]["unit"], "'@unit")
        self.assertEqual(rows[0]["value"], "-12.0")
        self.assertEqual(rows[1]["source_state"], "unavailable")
        self.assertEqual(rows[1]["value"], "")
        self.assertEqual(rows[1]["error"], "mapping unavailable")

    def test_csv_never_overwrites_an_existing_file_or_creates_output_for_invalid_input(self):
        self.record()
        destination = self.path.with_suffix(".csv")
        destination.write_text("keep me")
        with self.assertRaises(FileExistsError):
            export_csv(self.path, destination)
        self.assertEqual(destination.read_text(), "keep me")
        invalid = self.path.with_name("invalid.jsonl")
        invalid.write_text("not json")
        missing = self.path.with_name("missing.csv")
        with self.assertRaises(SessionError):
            export_csv(invalid, missing)
        self.assertFalse(missing.exists())

    def test_selection_combines_exact_keys_and_all_query_terms(self):
        original = snapshot()
        key = next(iter(original.readings))
        self.assertEqual(select_snapshot(original, "CPU °c", (key,)), original)
        self.assertEqual(select_snapshot(original, "GPU", (key,)).readings, {})
        self.assertEqual(select_snapshot(original, "CPU", ("absent",)).readings, {})
        self.assertEqual(select_snapshot(original, 'kind:temperature label:"package temperature" -sensor:gpu', (key,)), original)
        self.assertEqual(select_snapshot(original, 'kind:temperature -unit:°c').readings, {})

    def test_summary_json_is_machine_readable_and_does_not_enter_dashboard(self):
        self.record(outage=True)
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.TUIApp") as app:
            result = main(["--replay", str(self.path), "--summary", "--json"])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["source_errors"], 1)
        app.assert_not_called()

    def test_doctor_is_read_only_and_does_not_probe_live_source_in_demo(self):
        state = Path(self.temp.name) / "settings"
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.read_snapshot") as live:
            result = main(["--demo", "--doctor", "--json", "--state-dir", str(state)])
        self.assertEqual(result, 0)
        self.assertTrue(json.loads(output.getvalue())["ok"])
        self.assertFalse(state.exists())
        live.assert_not_called()

    def test_doctor_reports_real_source_failure_without_demo_substitution(self):
        output = io.StringIO()
        with redirect_stdout(output), patch("hwinfo_term.cli.read_snapshot", side_effect=SharedMemoryError("Enable shared memory")):
            result = main(["--doctor", "--json", "--state-dir", str(Path(self.temp.name) / "state")])
        report = json.loads(output.getvalue())
        self.assertEqual(result, 2)
        self.assertFalse(report["ok"])
        self.assertEqual(report["source"]["mode"], "live")
        self.assertTrue(any("Enable shared memory" in check["message"] for check in report["checks"]))

    def test_invalid_flag_combinations_fail_before_creating_files_or_reading_live_source(self):
        combinations = [
            ["--samples", "2"], ["--duration", "3"], ["--speed", "2"],
            ["--summary"], ["--export-csv", "unused.csv"], ["--sensor", "key"],
            ["--demo", "--replay", "unused"], ["--record", "unused", "--json"],
            ["--replay", "unused", "--record", "other"],
            ["--replay", "unused", "--speed", "101"],
            ["--record", "unused", "--samples", "0"], ["--record", "unused", "--duration", "nan"],
        ]
        with patch("hwinfo_term.cli.read_snapshot") as live:
            for arguments in combinations:
                with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                    main(arguments)
                self.assertEqual(caught.exception.code, 2)
            live.assert_not_called()


class CaptureTimingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "capture.jsonl"
        self.clock = Clock()
        for name in ("time", "monotonic", "sleep"):
            patcher = patch(f"hwinfo_term.sessions.time.{name}", getattr(self.clock, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sample_limit_counts_outages_and_does_not_fabricate_fresh_samples(self):
        readings = iter([snapshot(), SharedMemoryError("offline"), snapshot(2)])

        def read():
            value = next(readings)
            if isinstance(value, Exception):
                raise value
            return value

        result = capture_session(self.path, read, interval=0.25, samples=3)
        self.assertEqual((result.attempts, result.snapshots, result.errors), (3, 2, 1))
        self.assertEqual(result.elapsed, 0.5)
        self.assertEqual(result.reason, "samples")
        summary = inspect_session(self.path)
        self.assertTrue(summary.complete)
        self.assertEqual(summary.errors, 1)

    def test_unchanged_poll_is_recorded_without_a_fake_fresh_sample(self):
        result = capture_session(self.path, snapshot, interval=0.25, samples=3)
        self.assertEqual(result.snapshots, 3)
        self.assertEqual(result.fresh_samples, 1)
        self.assertEqual(inspect_session(self.path).fresh_samples, 1)

    def test_reused_provider_map_cannot_change_the_frame_between_ingest_and_write(self):
        expected = snapshot()
        shared = dict(expected.readings)
        accepted_ingest = TelemetryStore.ingest

        def ingest_then_reuse(store, accepted, *arguments, **options):
            result = accepted_ingest(store, accepted, *arguments, **options)
            shared.clear()
            return result

        with patch.object(TelemetryStore, "ingest", new=ingest_then_reuse):
            result = capture_session(self.path, lambda: Snapshot(expected.poll_time, shared), samples=1)
        self.assertEqual(result.fresh_samples, 1)
        self.assertEqual(shared, {})
        self.assertEqual(inspect_session(self.path).last_snapshot, expected)

    def test_abandoned_provider_poll_stays_quarantined_until_a_new_poll(self):
        readings = iter([
            SharedMemoryError("publisher interrupted", reason="abandoned_mutex", poll_time=7),
            snapshot(7, 999.0),
            snapshot(8, 72.0),
        ])

        def read():
            result = next(readings)
            if isinstance(result, Exception):
                raise result
            return result

        result = capture_session(self.path, read, interval=0.25, samples=3)
        self.assertEqual((result.attempts, result.errors, result.snapshots), (3, 2, 1))
        with SessionReader(self.path) as reader:
            snapshots = [event.snapshot for event in reader if event.snapshot is not None]
        self.assertEqual(snapshots, [snapshot(8, 72.0)])

    def test_duration_uses_monotonic_deadline_without_an_extra_read(self):
        result = capture_session(self.path, snapshot, interval=0.25, duration=0.6)
        self.assertEqual(result.attempts, 3)
        self.assertAlmostEqual(result.elapsed, 0.6)
        self.assertEqual(result.reason, "duration")
        self.assertEqual(self.clock.sleeps, [0.25, 0.25, 0.09999999999999998])

    def test_slow_provider_does_not_trigger_a_catch_up_burst(self):
        def read():
            self.clock.value += 0.4
            return snapshot()

        result = capture_session(self.path, read, interval=0.25, samples=3)
        self.assertEqual(result.attempts, 3)
        self.assertTrue(all(delay >= 0.24999 for delay in self.clock.sleeps))

    def test_control_c_writes_a_valid_interrupted_end_marker(self):
        with patch("hwinfo_term.sessions.time.sleep", side_effect=KeyboardInterrupt):
            result = capture_session(self.path, snapshot, interval=0.25)
        self.assertEqual(result.reason, "interrupted")
        summary = inspect_session(self.path)
        self.assertTrue(summary.complete)
        self.assertEqual(summary.reason, "interrupted")

    def test_filesystem_failure_is_not_converted_to_a_source_outage(self):
        with patch("hwinfo_term.sessions.SessionWriter.snapshot", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            capture_session(self.path, snapshot, samples=1)
        summary = inspect_session(self.path)
        self.assertFalse(summary.complete)
        self.assertEqual(summary.errors, 0)

    def test_provider_os_error_is_recorded_without_a_traceback(self):
        def read():
            raise OSError("reader failure")
        result = capture_session(self.path, read, samples=1)
        self.assertEqual(result.errors, 1)
        self.assertIn("OSError", inspect_session(self.path).last_error)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "capture.jsonl"
        self.clock = Clock()

    def run_replay(self, speed, *, history_seconds=900, stopped=False):
        store = TelemetryStore(history_seconds=history_seconds)
        runner = ReplayThread(store, self.path, speed)

        class StopEvent:
            def wait(inner, delay):
                self.clock.sleep(delay)
                return stopped

        runner.stop_event = StopEvent()
        with patch("hwinfo_term.sessions.time.monotonic", self.clock.monotonic), patch.object(runner.thread, "start", runner._run):
            runner.start()
        return store, runner

    def test_speed_changes_waits_without_changing_recorded_history_or_source_age(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0, created_at=1_700_000_000.0) as writer:
            for index, elapsed in enumerate((0.0, 30.0, 60.0, 90.0)):
                writer.snapshot(snapshot(index + 1, 50.0 + index), elapsed, 1_700_000_000.0 + elapsed, "connected", True)
            writer.finish(91.0, "complete")
        histories = []
        for speed in (0.1, 1.0, 100.0):
            self.clock.value = 0.0
            store, runner = self.run_replay(speed)
            self.assertTrue(runner.finished)
            rows, status = store.snapshot()
            key = next(iter(rows))
            self.assertEqual(status.state, "replay_complete")
            self.assertEqual(store.quality(rows[key]), "historical")
            self.assertAlmostEqual(store.source_age(), 1.0)
            histories.append(store.history_for(key))
            self.assertAlmostEqual(self.clock.value, 91.0 / speed, places=6)
        self.assertEqual(histories[0], histories[1])
        self.assertEqual(histories[1], histories[2])
        self.assertEqual([at for at, _ in histories[0]], [1_700_000_000.0 + at for at in (0.0, 30.0, 60.0, 90.0)])

    def test_replay_history_age_limit_uses_recorded_seconds_even_when_fast(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            for index in range(8):
                writer.snapshot(snapshot(index + 1), index * 20.0, 1_700_000_000.0 + index * 20.0, "connected", True)
            writer.finish(141.0, "complete")
        store, runner = self.run_replay(100.0, history_seconds=60)
        rows, _ = store.snapshot()
        values = store.history_for(next(iter(rows)))
        self.assertEqual(len(values), 3)
        self.assertLess(self.clock.value, 2.0)

    def test_ending_outage_is_not_revived_as_valid_historical_values(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
            writer.error("mapping stopped", 0.5, 1_700_000_000.5)
            writer.finish(0.6, "complete")
        store, _ = self.run_replay(100.0)
        rows, status = store.snapshot()
        self.assertEqual(status.state, "replay_complete")
        self.assertEqual(store.quality(next(iter(rows.values()))), "unavailable")

    def test_recorded_stale_tail_remains_stale_after_replay_finishes(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
            writer.snapshot(snapshot(), 1.0, 1_700_000_001.0, "stale", False)
            writer.finish(1.1, "complete")
        store, _ = self.run_replay(100.0)
        rows, status = store.snapshot()
        self.assertEqual(status.state, "replay_complete")
        self.assertEqual(store.quality(next(iter(rows.values()))), "stale")

    def test_long_final_gap_becomes_stale_without_intermediate_display_refreshes(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
            writer.finish(10.0, "complete")
        store, _ = self.run_replay(100.0)
        rows, _ = store.snapshot()
        self.assertEqual(store.quality(next(iter(rows.values()))), "stale")
        self.assertEqual(store.source_age(), 10.0)

    def test_filtered_recorded_freshness_preserves_unchanged_selected_observations(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0, created_at=1_700_000_000.0) as writer:
            for elapsed in (0.0, 1.0, 2.0):
                writer.snapshot(snapshot(), elapsed, 1_700_000_000.0 + elapsed, "connected", True)
            writer.finish(2.0, "complete")
        store, _ = self.run_replay(100.0)
        rows, status = store.snapshot()
        self.assertEqual(status.sample_count, 3)
        self.assertEqual(len(store.history_for(next(iter(rows)))), 3)
        self.assertEqual(store.source_age(), 0.0)

    def test_stop_interrupts_a_long_recorded_gap_before_ingesting_it(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 100_000.0, 1_700_100_000.0, "connected", True)
            writer.finish(100_001.0, "complete")
        store, runner = self.run_replay(1.0, stopped=True)
        self.assertFalse(runner.finished)
        self.assertEqual(store.snapshot()[0], {})
        self.assertLessEqual(self.clock.value, 0.25)

    def test_malformed_playback_file_becomes_an_explicit_source_error(self):
        self.path.write_text("invalid")
        store, runner = self.run_replay(1.0)
        self.assertTrue(runner.finished)
        self.assertEqual(store.snapshot()[1].state, "unavailable")
        self.assertIn("Replay failed", store.snapshot()[1].message)

    def test_replay_exposes_original_file_provenance_and_size_stop(self):
        with SessionWriter(self.path, "simulated-demo", 0.25, 20.0, max_bytes=2048,
                           query="kind:temperature", keys=("00000001:0:00000002",)) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "demo", True)
            writer.finish(0.0, "size")
        store, runner = self.run_replay(100.0)
        info = runner.info
        self.assertTrue(info.complete)
        self.assertEqual(info.end_reason, "size")
        self.assertEqual(info.header.provider, "simulated-demo")
        self.assertEqual(info.header.stale_after, 20.0)
        self.assertEqual(info.header.capture_selection,
                         {"query": "kind:temperature", "keys": ["00000001:0:00000002"]})
        self.assertEqual(info.header.max_bytes, 2048)
        self.assertEqual(store.stale_after, 20.0)

    def test_replay_does_not_claim_completion_until_trailing_content_is_validated(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 0.0, 1_700_000_000.0, "connected", True)
            writer.finish(0.0, "complete")
        with self.path.open("a", encoding="ascii") as output:
            output.write('{"type":"unexpected"}\n')
        store, runner = self.run_replay(100.0)
        self.assertFalse(runner.info.complete)
        self.assertEqual(runner.info.end_reason, "invalid")
        self.assertIsNotNone(runner.info.header)
        self.assertEqual(store.source_status().state, "unavailable")

    def test_stopped_and_incomplete_replays_keep_distinct_completion_metadata(self):
        with SessionWriter(self.path, "HWiNFO-SM2", 1.0, 5.0) as writer:
            writer.snapshot(snapshot(), 10.0, 1_700_000_010.0, "connected", True)
        _, stopped = self.run_replay(100.0, stopped=True)
        self.assertIsNotNone(stopped.info.header)
        self.assertIsNone(stopped.info.complete)
        self.assertEqual(stopped.info.end_reason, "")
        self.clock.value = 0.0
        _, finished = self.run_replay(100.0)
        self.assertFalse(finished.info.complete)
        self.assertEqual(finished.info.end_reason, "incomplete")


if __name__ == "__main__":
    unittest.main()
