# Session recording format, version 1

This is a contributor reference for reading or producing HWiNFOterm recordings.
The implemented contract lives in [sessions.py](../src/hwinfo_term/sessions.py),
with interpretation in [model.py](../src/hwinfo_term/model.py) and
[session_stats.py](../src/hwinfo_term/session_stats.py). For commands and examples
of normal use, see the [monitoring guide](monitoring-guide.md).

## Framing and validation

Write UTF-8 JSON Lines: one JSON object per physical line, beginning with a
header. The current writer emits ASCII JSON with Unicode escapes and LF line
endings. A final newline is conventional; a complete final JSON object without
one is still readable. Blank lines and malformed or truncated JSON are errors.

The reader rejects duplicate members in any JSON object and nonstandard JSON
constants such as `NaN` and `Infinity`. Required numeric fields must be finite;
booleans do not count as numbers. Validated strings cannot contain lone Unicode
surrogates. String limits below count Unicode code points, not UTF-8 bytes or
UTF-16 code units; a non-BMP character counts once.
Unknown fields are ignored after JSON parsing, allowing compatible extensions.

Each encoded line, including its newline when present, is limited to 64 MiB.
Each snapshot is limited to 100,000 readings. These limits apply regardless of
the capture's optional total file-size budget. The reader processes one event
at a time; it does not load an entire recording into memory.

## Header

The first object has `type: "header"` and these fields:

| Field | Required | Contract |
| --- | --- | --- |
| `format` | Yes | Exactly `"hwinfo-term-session"`. |
| `version` | Yes | Integer `1`. |
| `provider` | Yes | `"HWiNFO-SM2"` or `"simulated-demo"`. |
| `created_at` | Yes | Unix wall-clock seconds, representable as a UTC datetime. |
| `poll_interval` | Yes | Finite number from 0.25 through 5 seconds. |
| `stale_after` | Yes | Finite number from 1 through 120 seconds. |
| `application_version` | No | String of at most 64 characters; absent means `"unknown"`. |
| `selection` | No | Capture selection object described below. |
| `max_bytes` | No | Integer from 1,024 through 1,099,511,627,776, or `null`; absent/null means no declared byte budget. |

The provider identifies the source that was captured. Replay is a presentation
mode, so `"replay"` is not a provider value. A recorded live-provider snapshot
remains historical when reviewed; the header never establishes a current live
connection.

`selection` is an object with optional `query` and `keys` members. `query` is a
string of at most 4,096 characters, defaulting to `""`. `keys` is a list of at
most 100,000 nonempty strings, each at most 128 characters, defaulting to `[]`.
Repeated keys are deduplicated in first-occurrence order. Query terms and keys
intersect. An empty key list does not restrict keys; an empty query does not
restrict metadata.

New writers always include `selection`, even when it is
`{"query":"","keys":[]}`. That establishes that all source readings were
requested. An older file with no `selection` has **unknown capture selection**;
it does not establish that all readings were captured. Inspection exposes that
distinction as `capture_selection: null` versus an explicit object.

`max_bytes` records the requested capture ceiling, including the header and end
marker. The writer enforces it; the reader validates the metadata's type and
range without treating it as an alternative to its own line/catalogue bounds.
The Python capture API accepts byte budgets starting at 1 KiB; the CLI accepts
whole MiB through `--max-size-mib`, starting at 1 MiB.

## Event clocks

Every object after the header requires `type`, `elapsed` and `observed_at`:

- `elapsed` is finite, nonnegative seconds from capture start. It cannot decrease
  between events; equal timestamps are valid and event order still matters.
- `observed_at` is the event's Unix wall-clock time, representable as UTC.
  It may move backwards when the capture machine's wall clock is corrected.
- `created_at + elapsed` must also be representable as a UTC datetime.

Capture timestamps a successful read immediately after its provider returns,
before copying the reading map or processing/serializing it. It timestamps a
failed read in the exception path. Slow processing must not move an already
received observation or outage forward in the recorded timeline.

Elapsed time controls replay scheduling, source age, retention and statistical
coverage. Replay derives its chart wall clock from `created_at + elapsed`;
changing speed changes real playback pacing, while pausing freezes that cursor.
Original `observed_at` values remain available in inspection and CSV export.
Do not infer sample spacing or coverage from wall-clock differences alone.

## Snapshot events

A snapshot has `type: "snapshot"` and these additional required fields:

| Field | Contract |
| --- | --- |
| `poll_time` | Signed 64-bit integer, from −2⁶³ through 2⁶³−1. It is an opaque provider token, not a guaranteed epoch or ordered timestamp. |
| `state` | `"connected"`, `"demo"` or `"stale"`. Current writers use `connected` for available live reads and `demo` for available synthetic reads. |
| `fresh` | Boolean. `state: "stale"` cannot have `fresh: true`. |
| `readings` | List of at most 100,000 reading objects, with unique `key` values within the list. An empty list is valid. |

Each reading requires all of the following fields:

| Field | Contract |
| --- | --- |
| `key` | Nonempty string of at most 128 characters; the stable identity used by selection and saved assignments. |
| `sensor_id`, `sensor_instance`, `reading_id` | Each an integer from 0 through 2³²−1. |
| `sensor`, `label` | Each a string of at most 4,096 characters. |
| `unit` | String of at most 128 characters; empty is valid for a unitless reading. |
| `kind` | String of at most 64 characters. |
| `value`, `minimum`, `maximum`, `average` | Each a finite number or `null`. |

Except for `key`, the string fields may be empty. Imported keys need not be
derived from the numeric IDs. Stable key identity is case-sensitive and is not
normalized. A null value is missing data, not zero. The
minimum/maximum/average fields are provider-supplied statistics and need not
describe the recording's own observed interval.

`fresh` is authoritative during replay and analysis. Live capture marks a frame
fresh when its poll token or reading map changes, then applies any selection.
Two identical selected payloads can therefore both be fresh because something
outside that selection changed. Never recompute recorded freshness from only
the filtered payload or from token ordering.

A fresh frame replaces the accepted current catalogue. Absent keys become
missing, and a fresh empty frame ends held-value coverage for every previously
selected reading. A nonfresh payload does not install new values, change
accepted metadata, add samples or restart coverage. Its successful access can
clear an unavailable-source error, but it cannot clear a stale latch. An initial
nonfresh snapshot does not establish accepted current values.

An explicit stale snapshot latches stale quality until a fresh observation.
Numeric payloads may still describe cached data. Statistics do not extend
coverage past a stale event or past the stale deadline of the last fresh value.

## Source errors

An outage has `type: "error"` and a required `message` string of at most 8,192
characters. It has no reading catalogue and represents unavailable source access.
Cached values can remain visible for historical context, but this event ends
their statistical coverage and continuous-history segment.

A later successful nonfresh read clears the access error when appropriate;
source age still runs from the last fresh observation. Coverage does not restart
until fresh evidence arrives. Stale and unavailable therefore remain distinct
conditions even when both prevent a rolling average or pending watch from using
the cached value as continuous evidence.

## End records and valid prefixes

An end object has `type: "end"` and required `reason`, one of `"complete"`,
`"duration"`, `"samples"` or `"interrupted"`. Its optional `limit` is either
`""` or `"size"`; `"size"` is valid only with `reason: "complete"`.

The compatible size-limit extension is:

```json
{"type":"end","elapsed":12.5,"observed_at":1700000013,"reason":"complete","limit":"size"}
```

New inspectors report that as an end reason of `size`. Earlier v1 readers can
ignore the optional field and still recognize a completed file. Writing
`reason: "size"` directly is not valid v1.

Normal sample/duration completion uses actual elapsed capture time for EOF.
Size stops and interruptions use the last complete included event's elapsed
time, or zero if none was included. Extending EOF through an omitted fresh,
missing or failed observation would invent held-value coverage. The final
`observed_at` can consequently be later than the included elapsed timeline.
`CaptureResult.elapsed` and the CLI report preserve actual elapsed capture time;
the file's EOF preserves the included timeline.

The writer reserves 256 bytes for EOF before accepting another ordinary record.
Large catalogues and expanded metadata use incremental JSON encoding, so a
budget refusal does not first construct their entire escaped output. The
incoming snapshot and sorted row dictionaries still require memory proportional
to catalogue size; a file-size budget is not a total process-memory limit.
Early size refusal leaves the omitted tail unencoded. Imported-record validation
remains the responsibility of `SessionReader`.
The writer commits complete records transactionally, rolls back partial writes and derives
counts from committed progress. If rollback cannot be completed, it fails without
claiming a valid EOF. These are process-interruption guarantees, not a power-loss
durability promise.

A header and valid events without an end marker form an **incomplete prefix**.
They can still be inspected. A truncated JSON line, malformed event or any content
after EOF is invalid. Reading an end object is insufficient proof of completion:
consume the entire iterator and verify there is no tail before claiming success.
A header-only capture is an incomplete prefix; header plus a valid end at zero is
a completed recording with no observations.

## Analysis budgets and export

Full summaries collect at most 100,000 cumulative stable keys. Statistics have a
separate budget of 100,000 `(key, unit, kind)` series. Those are analysis memory
limits, distinct from the per-snapshot schema bound: a stream can remain valid
while a small catalogue changes keys many times.

Consumers that only need final state or the last accepted snapshot can call
`inspect_session(..., collect_sensor_keys=False)`. They still validate every
event, but `sensor_keys` is `None`, explicitly uncollected. Full summary and
diagnostic counts retain default collection and report an analysis-budget error
when it is exceeded. Requesting statistics retains its own series budget.

CSV export validates with the streaming reader, writes to a temporary file,
validates the complete second pass and publishes exclusively. It does not inherit
the cumulative identity budget. CSV includes raw recorded observations, including
nonfresh rows, and explicit outage rows; it is not a pre-deduplicated sample series.
Selection never hides source-error rows. Text is sanitized for terminal controls
and spreadsheet formulas; JSONL remains the original observation representation.

## Checked example

This synthetic protocol example has three snapshots, two fresh observations,
one outage and a four-second included timeline. Save the following six lines as
`example.jsonl`; they are complete JSONL, not separate pretty-printed documents.

```jsonl
{"type":"header","format":"hwinfo-term-session","version":1,"provider":"simulated-demo","application_version":"0.2.0","created_at":1700000000,"poll_interval":1,"stale_after":5,"selection":{"query":"","keys":[]}}
{"type":"snapshot","elapsed":0,"observed_at":1700000000,"poll_time":1,"state":"demo","fresh":true,"readings":[{"key":"00000001:0:00000002","sensor_id":1,"sensor_instance":0,"reading_id":2,"sensor":"Example CPU","label":"Package","unit":"°C","kind":"temperature","value":70,"minimum":null,"maximum":null,"average":null}]}
{"type":"snapshot","elapsed":1,"observed_at":1700000001,"poll_time":1,"state":"demo","fresh":false,"readings":[{"key":"00000001:0:00000002","sensor_id":1,"sensor_instance":0,"reading_id":2,"sensor":"Example CPU","label":"Package","unit":"°C","kind":"temperature","value":70,"minimum":null,"maximum":null,"average":null}]}
{"type":"error","elapsed":2,"observed_at":1700000002,"message":"Synthetic provider unavailable"}
{"type":"snapshot","elapsed":3,"observed_at":1700000003,"poll_time":2,"state":"demo","fresh":true,"readings":[{"key":"00000001:0:00000002","sensor_id":1,"sensor_instance":0,"reading_id":2,"sensor":"Example CPU","label":"Package","unit":"°C","kind":"temperature","value":72,"minimum":null,"maximum":null,"average":null}]}
{"type":"end","elapsed":4,"observed_at":1700000004,"reason":"complete"}
```

```powershell
.\Start-HWiNFOterm.cmd --replay example.jsonl --summary --json
.\Start-HWiNFOterm.cmd --replay example.jsonl --once --json
.\Start-HWiNFOterm.cmd --replay example.jsonl --export-csv example.csv
```

The summary has two samples, a sample mean of 71, three covered seconds, 75%
coverage and a time-weighted mean of `212 / 3` (approximately 70.6667). There is
no coverage from elapsed 2 through 3. Final source state is `demo`, with a
one-second source age; the one-shot result is explicitly historical. CSV has
three observation rows and one outage row, in addition to its column header.

Relevant regressions: [session validation](../tests/test_sessions.py),
[recording boundaries](../tests/test_recording_boundary_audit.py),
[capture clocks](../tests/test_capture_observation_clock.py),
[interruption recovery](../tests/test_recording_interruptions.py),
[analysis budgets](../tests/test_session_identity_budget.py) and
[CSV publication](../tests/test_csv_export_transaction.py).
