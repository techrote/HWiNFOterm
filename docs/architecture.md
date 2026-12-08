# Contributor architecture and invariants

This guide describes the boundaries that changes must preserve. The
[monitoring guide](monitoring-guide.md) explains user workflows;
[session-format reference](session-format.md) describes the JSONL contract;
[qualification](qualification.md) records measured evidence and its limits.

## Module ownership

| Area | Main modules | Responsibility |
| --- | --- | --- |
| Native source | [hwinfo.py](../src/hwinfo_term/hwinfo.py) | Acquire a private SM2 byte copy, validate layouts, produce readings, quarantine abandoned updates. |
| Current telemetry | [model.py](../src/hwinfo_term/model.py) | Provider identity, freshness, bounded history, source status, live/demo worker lifecycle. |
| Recorded sessions | [sessions.py](../src/hwinfo_term/sessions.py), [session_stats.py](../src/hwinfo_term/session_stats.py) | Streaming JSONL, capture transactions, replay clocks, validation, statistics and CSV export. |
| Shared interpretation | [queries.py](../src/hwinfo_term/queries.py), [analytics.py](../src/hwinfo_term/analytics.py), [history.py](../src/hwinfo_term/history.py) | Query semantics, finite numeric calculations, chart sampling and gaps. |
| Application and presentation | [cli.py](../src/hwinfo_term/cli.py), [diagnostics.py](../src/hwinfo_term/diagnostics.py), [tui.py](../src/hwinfo_term/tui.py) | Dispatch, diagnostics, commands, settings, watches, rendering and application shutdown. |
| Persistence and terminal | [config.py](../src/hwinfo_term/config.py), [theme.py](../src/hwinfo_term/theme.py), [terminal.py](../src/hwinfo_term/terminal.py), [windows_input.py](../src/hwinfo_term/windows_input.py) | Normalized state, palette data, terminal mode restoration and input decoding. |

Keep source acquisition, state interpretation and rendering separate. Headless
capture uses the same freshness rules without creating a terminal or retaining
unused charts. Replay supplies observations through the store, with a separate
time domain and explicit historical provenance.

## Provider identity, freshness and clocks

`TelemetryStore.source_mode` identifies the provider. `SourceStatus.state`
describes its current condition; `quality(record)` describes one cached value.
These are different questions.

| Mode | Healthy source state | Valid numeric value quality |
| --- | --- | --- |
| `live` | `connected` | `good` |
| `demo` | `demo` | `good`, with synthetic source labelling |
| `replay` | `replay`, then `replay_complete` | `historical` |

Missing values remain `missing`; errors and stale observations can override
numeric quality. Replay completion preserves those quality latches even though
its source state becomes `replay_complete`. A completed recording must never
appear to be a live connection.

Select a mode before accepting data. Repeating the same mode is harmless, but
a store with accepted samples, an error/stale latch, an attached replay clock,
or a completed replay cannot change provider. Switching sources or restarting a
replay requires a new store and worker, including for an empty completed file.

A live observation is fresh when the opaque provider poll token **or** the
reading map changes. Tokens are compared for equality; do not assume they are
ordered timestamps. An unchanged read updates access status but adds no chart
sample and does not reset source age. A successful unchanged read can clear an
access error; it cannot clear a stale latch. Initial nonfresh replay observations
do not install values. Replay's recorded `fresh` boolean is authoritative:
filtering can make two globally fresh source observations look identical.

`Snapshot` is frozen, but its reading dictionary is mutable. The store applies
the same private dictionary copy that it retains for freshness comparison.
Capture also copies a provider's map before ingesting or selecting rows, so
reusing that map cannot change what gets persisted after acceptance. Immutable
`Reading` values can be shared.

Live observation timestamps use wall time; elapsed durations also use a
monotonic clock. Workers capture both provider clock values immediately after a
successful read or demo generation, before waiting for the publication lock.
A queued sample must retain its receipt age and history timestamp; acquiring
the lock cannot make it new again. Failed reads likewise retain receipt wall
time. Age is the maximum of zero, wall elapsed and monotonic elapsed.
A clock rollback therefore cannot revive stale data. A backwards wall timestamp
clears ordered chart history. Ingest registers a missed stale interval even if
the UI never rendered during that gap. Status/snapshot reads refresh clocks
after acquiring the store lock, so time spent waiting cannot return an already
expired sample as a healthy source or postpone required retention pruning.

Replay uses recorded elapsed seconds and a wall origin from the file header.
Speed controls real scheduling, not sample spacing, history age or average
windows. Pause freezes that cursor. Parsing delays cannot advance it past the
next unprocessed event. Completion refreshes stale quality at the final cursor
and freezes the retained window. Use `observation_time()`,
`observation_monotonic()` and `source_age()` for provider time; using the UI's
real clock would distort replay calculations or ignore injected clock domains.
Original recorded wall timestamps remain available for inspection and export.

Relevant regressions: [model retention](../tests/test_model_retention.py),
[poller receipt clocks](../tests/test_poller_observation_clock.py),
[queued status reads](../tests/test_store_read_clocks.py),
[replay controls](../tests/test_replay_controls.py) and the independent
[session semantics oracle](../tests/test_telemetry_session_semantics.py).

## Bounded history and explicit interruptions

History has three simultaneous bounds: age, at most 1,800 samples per retained
reading, and a default 250,000 samples across the store. The fair per-reading
allowance is `min(1800, floor(budget / max(1, retained_records)))`. Active and
retired metadata both participate, including readings whose current value is
missing. UI visibility and filters do not change this allocation. Retired
metadata is separately capped at 1,024 and expires; pinned UI slots must tolerate
their key being absent. See [retention](telemetry-retention.md) for exact spans
and resource measurements.

Only finite current values enter history. Missing values, removed readings,
errors and stale intervals break continuity. Unit or kind changes discard
incompatible history. Keep sample tuples, monotonic timestamps, run identifiers
and continuous-run counts aligned through every append, trim and rebalance.

The history APIs serve different consumers:

- `history_for()` returns detached retained tuples, including older runs.
- `history_segments_for()` preserves explicit interruptions, including two
  events at the same timestamp; charts must not join those segments.
- `continuous_history_for()` returns the uninterrupted trailing run used by
  rolling averages. Retained older samples cannot fill a gap in that window.

`max_history_samples=0` disables chart allocation while preserving current
values, freshness, clocks and interruption accounting. Headless capture also
sets `max_retired_records=0`. `source_status()` performs the same freshness and
expiry maintenance as `snapshot()` without copying the catalogue. A snapshot
copies records and status, but deliberately omits histories; separate history
reads are not an atomic whole-frame snapshot.

Regressions cover [catalogue churn](../tests/test_telemetry_churn.py),
[history calculations](../tests/test_history_analytics.py) and
[chart axes/gaps](../tests/test_history_axes.py). Avoid ordinary sums of extreme
finite values: the shared analytics helpers scale inputs to prevent overflow.

## Native memory ownership and recovery

`read_snapshot()` opens the named mutex and read-only mapping for each read. It
waits for the mutex with a bound, validates the header and copy dimensions, and
copies the bounded mapping into private bytes while holding the mutex. The
copied header must agree with the initially validated one. Cleanup releases an
owned mutex, unmaps views and closes handles on failure as well as success.
Parsing and constructing Python rows happen after releasing the native mutex.

The parser recognizes supported packed/aligned layouts, rejects impossible or
ambiguous bounds, invalid sensor references and duplicate identities, and
converts nonfinite numeric values to missing values. Do not broaden layout
acceptance by guessing through inconsistent dimensions. Bounds must be checked
before pointer reads or allocation.

An abandoned mutex indicates that a writer died while owning it. Syntactically
valid rows can still contain mixed generations. That read is rejected while
ownership is released normally. The consumer's `ReadRecoveryGuard` quarantines
the captured token until a different token arrives. If the interrupted header
provided no token, the first subsequent valid token establishes the quarantine.
This state belongs to each consumer; a process-global token cache would couple
independent readers. The live worker and capture both use the guard.

[Parser tests](../tests/test_hwinfo.py), [reader reliability](../tests/test_reader_reliability.py),
[Windows mapping tests](../tests/test_reader_windows.py) and
[cross-process publisher tests](../tests/test_reader_process_windows.py) cover
these boundaries. Synthetic native publishers establish API and synchronization
behaviour; they do not substitute for a particular installed HWiNFO version.

## Locks, notifications and worker lifetime

`TelemetryStore.lock` is an `RLock` protecting records, history and source state.
The store can call a replay clock while holding this lock; that clock acquires
`ReplayThread._timing_lock`. **Release the replay timing lock before calling any
store method or observer.** Reversing this order can deadlock a render against
playback or a pause/speed change. Read immutable `ReplayInfo` through its accessor.

`notify_update()` calls the observer outside the store lock. Observer exceptions
produce a separate `notification_error`, cleared by a later successful callback;
they must not become provider failures or terminate polling. Notify after failed
polls too, so an otherwise unchanged display can show an outage. Callbacks can
inspect state and stop a worker, so `stop()` must avoid joining its own thread.

Workers are started once. Live/demo `set_interval()` and `retry_now()` wake their
waits; retrying does not clear an error before a successful read. Shutdown signals
and wakes the worker, then uses a bounded join. Replay has its own short,
interruptible waits and freezes its cursor when stopped. Do not reuse a Python
thread object for replay restart.

Live/demo workers recheck stop after clearing the wake event, after acquiring
the store lock and around observer notification. Clearing a wake must not lose
a concurrent stop and enter another read/backoff cycle. A native read or queued
store operation can outlast the bounded join; its eventual sample or error is
discarded instead of changing a stopped source.

Replay rechecks cancellation after acquiring the store lock, before applying
queued events, header settings, completion or failure state. A bounded `stop()`
can return while a file read or store-lock acquisition is still blocked; its
late result must not mutate the stopped view. After a callback stops its own
worker, do not parse another record. Unvalidated EOF remains unknown rather
than becoming complete or invalid through later work.

[Reader reliability tests](../tests/test_reader_reliability.py),
[live/demo stop-boundary tests](../tests/test_poller_stop_boundaries.py),
[replay control tests](../tests/test_replay_controls.py),
[stop-boundary tests](../tests/test_replay_stop_boundaries.py) and
[render scheduling tests](../tests/test_render_scheduling.py) exercise callback
reentry, shutdown and lost-update boundaries.

## Recording transactions and validated completion

`SessionWriter` exclusively creates its destination. It validates header timing,
selection and byte limits before creating output. Records are ASCII-encoded JSON
with exact byte accounting. The optional size budget reserves 256 bytes for an
end marker; a record that cannot fit is omitted whole.

Ordinary records retain the C JSON encoder. Large catalogues, expanded metadata
and long selection lists use incremental encoding with the same ASCII bytes,
newline accounting and EOF allowance. Budget refusal stops before encoding an
omitted tail; it does not validate arbitrary caller-supplied dictionaries. The
independent line limit caps retained encoded text, while snapshot construction
still allocates row metadata proportional to the accepted catalogue.

Raw unbuffered binary writes and writer-owned immutable progress define the
committed prefix: bytes, last event time, snapshot/fresh/error counts and EOF
state advance together. Partial writes roll back to the previous byte offset.
An interrupted or failed rollback leaves a pending-write guard and raises an
error; it cannot append an apparently valid EOF. Capture derives its final
counts from committed progress, including an interrupt after a record commits
but before the caller updates its counters. A first interrupt during EOF can
retry finalization; an already committed EOF is never duplicated. These are
process-level transaction guarantees, not a power-loss durability promise.

Size stops and interrupts end the recorded timeline at the last included event,
or zero if none was written. `CaptureResult.elapsed` reports actual capture time;
`recorded_elapsed` reports the included timeline. Extending EOF through an
omitted fresh, missing or failed observation would invent held-value coverage.
The v1 size extension writes `reason="complete", limit="size"`, retaining older
readers' ability to recognize a completed file.

Capture timestamps successful reads immediately after the provider returns,
before copying the reading map; failed reads are stamped in the exception path.
Ownership copying, state processing and serialization do not move that boundary.
An observation's wall time, elapsed time and source state describe that same read;
do not refresh its status later and accidentally write a fresh-but-stale record.
Normal EOF retains actual elapsed time, so slow processing can make final values
stale without moving the earlier observation or extending coverage through an
already observed outage.

`SessionReader` bounds line and catalogue sizes, rejects duplicate JSON fields,
nonfinite numbers, invalid identities/timestamps and backwards elapsed time.
An otherwise valid prefix without EOF is incomplete. Malformed JSON or content
after EOF is invalid. **Consume the entire iterator before claiming validation**:
seeing an end marker alone does not rule out a bad tail. `inspect_session()` does
this; replay exposes completion as unknown until validation finishes.

Boundary regressions are in [recording limits](../tests/test_recording_limits.py),
[exact-byte/serialization tests](../tests/test_recording_boundary_audit.py),
[observation clock tests](../tests/test_capture_observation_clock.py),
[interruptions](../tests/test_recording_interruptions.py) and
[session validation](../tests/test_sessions.py).

## Selection, statistics and export

Query terms and exact keys intersect through the shared query implementation.
New headers always record capture selection, including an explicit empty
selection for all readings. Older headers without that metadata mean
**unknown selection**, not proof that the full source was captured.

Analysis filters each event using its metadata at that time. A stable key that
changes label must not make its earlier values retroactively match a query.
Keep fresh frames that become empty after selection: they end held-value
coverage for excluded keys. Errors, stale markers and time boundaries also
remain in the analysis stream. A nonfresh payload cannot introduce a value or
restart coverage.

Statistics split series by `(key, unit, kind)`. Sample averages use accepted
finite samples. Time averages hold a value only until the next relevant event,
source failure or stale deadline; missing/excluded intervals remain uncovered.
Global source counts and final state remain global. JSON's `analysis_selection`,
`selected_readings` and `selected_series` describe the analyzed subset.

Full summaries retain at most 100,000 cumulative reading identities; statistics
also have an independent 100,000-series budget. Those are analysis memory bounds,
not a per-file schema limit: a valid stream can replace a small catalogue many
times. `inspect_session(collect_sensor_keys=False)` validates the entire stream
and preserves final values, times and event counts without collecting identities;
its `sensor_keys` is explicitly `None`. Callers needing exact distinct counts,
including full summaries and diagnostics, must retain the default collection.
They report an analysis-budget error when the cumulative inventory exceeds it.

CSV exports recorded observations, including nonfresh rows, and explicit outage
rows. It is not an already-deduplicated sample series. Export validates, writes a
same-directory temporary file, fully validates that second read, then publishes
exclusively without overwriting another destination. A failed conversion must
not leave an apparently completed CSV at the requested path. Its validation pass
uses `SessionReader` directly, so cumulative key churn does not prevent a selected
streaming export; each individual catalogue remains bounded.

See [statistics regressions](../tests/test_session_statistics.py),
[differential statistics tests](../tests/test_session_statistics_differential.py),
[query tests](../tests/test_queries.py),
[analysis-budget boundaries](../tests/test_session_identity_budget.py) and
[CSV transaction tests](../tests/test_csv_export_transaction.py).

## UI settings and persistence

The TUI invalidates on input, source changes, resize and time deadlines; input
polling does not require rendering every poll. Clear the source update event
**before** taking the frame snapshot, so a notification arriving during render
survives for the next frame.

Replay source timing comes from its header. F3's poll/stale fields are read-only
and excluded from settings validation and persistence. Applying display/history
changes preserves the current `store.stale_after` under the store lock, including
when a dialog was opened before the replay header arrived. Live interval changes
use the worker API. Restart creates fresh replay state. Watches do not evaluate
historical replay observations; live pending durations depend on fresh,
continuous observations and reset on missing, stale or unavailable input.
Measure dwell between accepted observation timestamps, not UI processing times:
a delayed frame cannot supply additional trigger evidence. Creating, editing or
resuming a watch captures its own accepted-sample count and receipt-time floor
together under the store lock. The next qualifying evidence must advance the
count and have a strictly later receipt, excluding both already accepted samples
and pre-action receipts queued for publication. Use the provider's monotonic
clock domain, with a wall-time fallback only for records without a monotonic
timestamp. This boundary does not hide evidence from other watches. Boundaries
and pending duration are process-local; persisted active hysteresis state is
separate.

Palette drafts are independent of committed custom-theme data. Switching views
or colour capability can reapply the draft without committing it. Explicit
Commit/Cancel controls the transaction. On normal shutdown, the terminal context
restores its modes before final worker cleanup; an uncommitted draft is cancelled
before saving configuration.

Configuration normalizes all persisted sensor references to the shared
`MAX_READING_KEY_LENGTH` of 128 characters. Invalid overlong references are
rejected, not truncated into a different sensor identity. Independent watch IDs
and group names retain their own limits. Unit and kind metadata share the session
reader's 128- and 64-character bounds, including watch guards and the catalogue
kind filter. An explicitly invalid watch guard rejects the affected watch with a
warning; silently dropping that guard would broaden threshold evaluation after
restart. Legacy watches without optional metadata guards remain supported.
Atomic configuration saves and backups must remain compatible with legacy files.

A first save failure can occur after the final canvas has disappeared. An
unresolved `save_error` therefore produces a sanitized, encoding-safe stderr
diagnostic after terminal restoration and worker cleanup, with exit status 2.
A successful final retry clears that error. A load-time `config_error` protects
the damaged primary from automatic replacement merely on quit. Headless capture
loads settings read-only, reports recovery/default warnings and prints the
effective polling/stale intervals; explicit CLI timing still takes precedence.

Focused tests include [replay settings](../tests/test_replay_settings.py),
[theme transactions](../tests/test_theme_transactions.py),
[watch controls](../tests/test_watch_controls.py),
[watch timing and restart](../tests/test_watch_observation_timing.py),
[watch metadata persistence](../tests/test_watch_metadata_persistence.py),
[identity persistence](../tests/test_sensor_identity_persistence.py),
[persistence diagnostics](../tests/test_persistence_diagnostics.py) and
[terminal restoration](../tests/test_terminal.py). Use the
[qualification guide](qualification.md) for larger bounded campaigns and native
Windows checks when a change crosses those boundaries.
