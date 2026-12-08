# Monitoring, recording and reviewing a session

HWiNFOterm 0.2 adds offline session capture and review, more complete keyboard controls, richer sensor selection and a portable application package. Its live source remains HWiNFO's read-only shared-memory mapping. Demo and recorded data are labelled explicitly throughout the workflow.

## Choose a source

| Mode | Start command | Source | Default settings |
| --- | --- | --- | --- |
| Live | `.\Start-HWiNFOterm.cmd` | HWiNFO shared memory on Windows | `%LOCALAPPDATA%\HWiNFOterm` |
| Demo | `.\Start-HWiNFOterm.cmd --demo` | Six synthetic readings | `%LOCALAPPDATA%\HWiNFOterm\demo` |
| Recorded | `.\Start-HWiNFOterm.cmd --replay session.jsonl` | A previously captured session | `%LOCALAPPDATA%\HWiNFOterm\replay` |

An explicit `--state-dir` is used exactly as supplied in every mode. This lets you keep separate layouts for different machines or sessions. Replay does not open the HWiNFO mapping, and it does not evaluate threshold watches against historical samples.

Python 3.11 or newer is required. The optional Windows x64 standalone bundle includes its own private runtime; use its root `Start-HWiNFOterm.cmd` with `runtime/` and `application/` kept together. A source checkout or the smaller portable package uses an already-installed Python. Package installation and internet access are optional. On Linux, use `python hwinfo-term.py` with demo or recorded data. If you installed the Python package, `hwinfo-term` is the equivalent command.

For live monitoring, open the HWiNFO Sensors window and enable Shared Memory Support. The Source tab (`6`) shows connection information. HWiNFOterm never turns on Shared Memory Support or changes HWiNFO's license settings.

## Diagnose startup without changing settings

```powershell
# Check the live source, Python, terminal and local configuration
.\Start-HWiNFOterm.cmd --doctor

# Save a machine-readable report
.\Start-HWiNFOterm.cmd --doctor --json > diagnostics.json

# Check the application without requiring HWiNFO
.\Start-HWiNFOterm.cmd --demo --doctor

# Check a recorded session and its final source state
.\Start-HWiNFOterm.cmd --replay session.jsonl --doctor
```

Diagnostics read settings and the selected source without writing configuration. Redirected input or output is an informational condition because scans, recording, summaries and exports do not need an interactive terminal. A readable mapping proves that a snapshot can be copied; the report does not infer that the provider is still updating from that single observation.

An invalid configuration can produce a recovery warning if a usable backup is available. A source error includes a next step, such as starting HWiNFO's Sensors window. `--doctor` exits with code `2` when an error remains and `0` when its checks have no error; informational or recovery warnings remain in the report.

Diagnostic JSON distinguishes effective runtime `settings` from `saved_settings`. Each field's `settings_origin` identifies recorded timing, a command-line override or saved/default values. Replay polling and stale timing come from the fully validated recording header; when that recording is invalid, those effective timings are unavailable. Plain diagnostics also print the effective polling/stale values and their origins.

If a publisher terminates while updating shared memory, an abandoned mutex can leave a partially updated buffer. HWiNFOterm reports that condition instead of accepting potentially mixed readings. During a live run or recording, recovery requires a different provider poll token before the buffer is trusted again; a retry alone does not turn the interrupted copy into fresh data.

## Find the readings you want

Press `2` for Sensors or focus the dashboard's sensor tile. `/` edits the search. Search terms are case-insensitive and combined with AND. Quoted phrases preserve spaces, and a leading `-` excludes a term.

| Search | Meaning |
| --- | --- |
| `gpu temperature` | Both words somewhere in the reading's searchable metadata |
| `sensor:gpu kind:temperature` | A temperature reading from a device whose name contains GPU |
| `"physical memory"` | The complete phrase |
| `kind:temperature -label:memory` | Temperature readings except those with memory in their label |
| `unit:RPM` | Fan-speed readings expressed in RPM |
| `key:demo:cpu_temp` | A match against a stable reading key |

Supported fields are `sensor:`, `label:`, `kind:`, `unit:` and `key:`. Cards' assignment search uses the same query language. The separate `K` type selector, `L` availability selector and `O` pinned-only toggle combine with the text search. `Ctrl+L` clears all of these filters when you want the complete catalog again.

Sensor and card queries accept up to 4,096 characters. Oversized insertions are rejected as a whole, with visible feedback and the existing draft retained.

`S` cycles sorting by category, device, label and value. Value sorting groups readings by unit before comparing numbers, so temperatures, percentages and fan speeds do not compete in one numerical ranking. `L` cycles all readings, available values and readings with a stale, missing or unavailable state. All these catalog preferences persist with the layout.

Catalog actions use a selection that still matches these filters. If a source update or metadata change excludes the selected reading, `P`, `W`, `Insert`, `Enter` and double-click actions cannot reuse it. Select another matching reading, or use `Ctrl+L` to clear the filters.

For scripting, list stable keys with `--scan` and select exact keys with repeated `--sensor` options:

```powershell
.\Start-HWiNFOterm.cmd --scan
.\Start-HWiNFOterm.cmd --demo --once --json --sensor demo:cpu_temp --sensor demo:gpu_temp
.\Start-HWiNFOterm.cmd --demo --once --json --filter "GPU Temperature"
.\Start-HWiNFOterm.cmd --once --json --filter "sensor:gpu kind:temperature -label:memory"
```

The command-line `--filter` uses the same words, quoted phrases, field prefixes and exclusions as the dashboard. A phrase must occur within a single field; it cannot accidentally join the end of a device name to the beginning of a reading label. When combined with `--sensor`, both constraints apply. Use stable keys for a reproducible selection when device names are similar.

For an interactive start, omitting `--filter` keeps the saved text query. Use
`--filter=` to clear that query explicitly, or supply a new query to replace it.
This changes the text query only; `Ctrl+L` in Sensors also clears its separate
type, availability and pinned-only selectors. Headless scans, recordings and
exports use all readings unless their command line supplies a selection.
Plain scans retain complete stable keys, including long keys that share a prefix;
`--scan --json` preserves the exact text through redirected output encodings.

## Arrange the dashboard and Cards

The dashboard (`1`) keeps four independently managed tiles: live metrics, the catalog, history and watches. `Tab` changes focus; `M` maximizes the focused tile; `H` hides it; `R` restores hidden tiles. Drag dividers or use `[` / `]` and `-` / `=` to change their proportions. A small terminal switches to one focused tile instead of requiring a large window.

Pin a selected reading with `P`. Double-clicking a sensor row also adds it to Live Metrics. All pinned readings remain reachable by scrolling or keyboard selection. Double-click a metric, or press `Insert` for the selected reading, to add it to Recent History; its chart then appears in the Recent grid (`7`). `Delete` removes a focused Live Metrics or Recent/History tile entry. Recent retains up to 256 entries without evicting an older entry when a ninth is added. `G` manages named Recent groups. Chart heights, styles, groups, column widths and the optional 1-minute and 5-minute averages remain adjustable.

In Sensors, Cards, Recent and the focused dashboard Metrics/Catalog/History lists, `PageUp` / `PageDown` moves to the previous or next page and keeps the selection visible. The mouse wheel browses independently without changing the selected reading. `Enter` opens that reading's History in Sensors, Recent and those dashboard tiles; on Cards it opens the selected slot's assignment picker.

Cards (`8`) keeps its own ordered assignments. It initially copies Recent but can then be changed independently, including showing the same reading in several slots.

| Cards action | Keyboard | Pointer |
| --- | --- | --- |
| Add a card | `N` | Command palette action |
| Assign the selected card | `Enter`, then search and choose a reading | Click a card and type to search |
| Remove the selected card | `Delete` | Double-right-click a card |
| Move a card | `Ctrl+Up` / `Ctrl+Down` | Drag it to its new position |
| Select first or last card | `Home` / `End` | Scroll and click |
| Change chart height | `,` / `.` | Drag the bottom-right corner |
| Change chart style | `;` | Command palette action |

Keyboard selection follows off-screen cards. Moving a card preserves the relative order of the other cards. A saved assignment whose reading is absent remains an editable placeholder, so a temporary hardware or provider change does not silently delete the slot.

Tile and chart resize gestures preview their geometry and commit on mouse release. Opening a dialog, switching views, resizing the terminal or losing focus cancels an unfinished resize.

Cards and Recent remain usable at 40×10 with compact current values, explicit source/missing states and a sparkline. The Recent toolbar retains the active group name in that narrow layout.

`F2` collapses or reveals the full title, tabs, source row and footer. A compact source and health marker remains visible, and current values continue to identify stale, unavailable or missing readings. `Ctrl+P` opens the searchable command palette; `?` opens help.

Bracketed clipboard paste inserts text into the active search or editable field without interpreting its embedded characters as dashboard shortcuts. Outside an editable field it is ignored. An oversized paste is rejected as a whole. Theme and palette lists support `Home`, `End` and wheel navigation; the Recent group manager also supports `PageUp` and `PageDown`, including in compact terminals.

Command searches and numeric drafts allow 128 characters; group names allow 32. Numeric paste accepts a complete finite value and displays an exact round-trip representation. Typed numeric text remains in the draft until it is applied. Input-limit and validation feedback remains visible in compact dialogs.

On Theme (`5`), `E` opens the palette composer. Edits preview immediately; `Enter` commits the preview and `Escape` discards it while Theme is active. Navigating to another view or changing colour/ASCII settings with F3 preserves the in-memory draft. **Commit palette preview** and **Cancel palette preview** remain explicit command-palette actions from other views.

Help and Source pages wrap to the terminal width and scroll with arrows, `PageUp` / `PageDown`, `Home` / `End` or the wheel, including in a 40×10 terminal.

### Read history in samples or elapsed time

The dedicated History view (`3`) keeps the selected reading's value, quality and plot visible at 40×10, as well as in larger terminals.

The default **Samples** chart shows observations in sequence. `Z` switches between Samples and **Time**. In Time mode, `{` and `}` zoom the visible span from 10 seconds through 24 hours; F3 also exposes the axis and span settings. Empty time bins remain empty. Bins containing several values retain their minimum/maximum envelope so a brief spike is not hidden by the final sample alone.

`!` marks an explicit source interruption, missing/invalid value or stale segment, including an outage shorter than the polling interval. Charts do not interpolate those gaps. Replay uses recorded elapsed time, and the last window freezes at the end of the recording.

## Adjust monitoring without restarting

`F3` opens the monitor and display settings panel. It exposes the polling interval, stale threshold, retained history duration, colour capability, ASCII rendering and mouse input.

| Setting | Supported range or choices |
| --- | --- |
| Polling interval | 0.25–5 seconds |
| Stale threshold | 1–120 seconds |
| History duration | 30–86,400 seconds, subject to the sample budgets below |
| Colour | Auto, truecolour, 256 colours, 16 colours, monochrome |
| Character set | Unicode or ASCII |
| Mouse | Enabled or disabled |
| Chart axis | Samples or Time |
| Time span | 10 seconds–24 hours |

During replay, the polling interval and stale threshold are fixed to the recording's original values. Display and history settings remain adjustable, and the playback controls change the speed without rewriting those source timings.

Use `Up` / `Down` or `Tab` to choose a setting, `Left` / `Right` to adjust it, or type a numeric replacement. `Ctrl+A` clears a numeric field. `Enter` or `Ctrl+S` applies the entire panel; `Escape` discards uncommitted changes. Invalid values leave the current settings intact. Applying colour, ASCII or mouse settings updates the running terminal; choosing Auto keeps that preference for the next launch.

`Ctrl+R` requests an immediate live source retry. An error remains visible until a read actually succeeds. Settings and source commands are also available through `Ctrl+P`, including when the header is hidden. Save failures remain visible in compact mode.

## Configure a useful threshold watch

Choose a reading and press `W`. A watch has a direction, trigger threshold, rearm threshold and optional continuous duration. Above watches are useful for high temperatures or utilization; below watches are useful for unexpectedly low fan speed. Newly created fan watches default to Below.

| Example | Direction | Trigger | Rearm | Duration |
| --- | --- | --- | --- | --- |
| Sustained CPU temperature | Above | 85 °C | 75 °C | 10 seconds |
| Low fan speed | Below | 500 RPM | 700 RPM | 3 seconds |

These are examples for demonstrating the controls, not recommended hardware limits. Set thresholds appropriate to the selected reading.

Within the watch form, `D` switches direction, `Tab` / `Shift+Tab` moves between fields, `Ctrl+A` clears the active field, and `Ctrl+S` saves. On Alerts (`4`), `Enter` edits the selected watch, `Space` pauses or resumes it, and `X` removes it.

Pending duration requires fresh, continuous trigger evidence. A sample that no longer meets the trigger condition, missed observation, stale reading, unavailable source or clock interruption restarts the pending timer. Once active, a watch remains active until fresh evidence reaches its rearm threshold. Pausing does not fabricate a clear event. Evaluation is blocked while a reading's unit or kind differs from the watch's saved expectation. Edit the watch to review changed metadata, or resume when the original metadata returns; pending duration must then be collected again from fresh observations.

### Review the event that triggered a watch

On Alerts, `Tab` or a pointer click switches focus between Watches and Events. The Events list has its own selection and scroll position; use arrows, `Home`, `End`, `PageUp`, `PageDown` or the wheel to browse it. `Enter` or a click opens a scrollable event detail panel, including in a 40×10 terminal. Within that panel, `Enter` or `H` opens the reading's retained history, and `Escape` closes the detail.

New events preserve the observed value, unit, watch direction, trigger/rearm thresholds, continuous duration and live/demo source context from when the event occurred. Later watch edits therefore do not relabel old events or change their thresholds. Older saved events remain readable; details that were never recorded are left absent instead of being reconstructed from today's watch settings. The latest 256 watch events are retained locally, separately from JSONL session recordings.

## Capture a monitoring session

Recording is a noninteractive command and can run beside your normal dashboard. It writes one JSON object per line, preserving source identity, snapshot data, source errors and an end marker.

```powershell
# Record one hour of live monitoring at a one-second polling interval
.\Start-HWiNFOterm.cmd --record .\captures\gaming.jsonl --duration 3600 --poll-interval 1

# Record a bounded synthetic example without HWiNFO
.\Start-HWiNFOterm.cmd --demo --record .\captures\demo.jsonl --samples 120 --poll-interval 0.5

# Capture only selected stable keys
.\Start-HWiNFOterm.cmd --demo --record .\captures\temperatures.jsonl --samples 10 --sensor demo:cpu_temp --sensor demo:gpu_temp

# Keep a longer temperature capture within a 256 MiB file budget
.\Start-HWiNFOterm.cmd --record .\captures\overnight.jsonl --duration 28800 --max-size-mib 256 --filter "kind:temperature"
```

Destination files are created exclusively: an existing recording is never overwritten. Parent folders are created as needed. Relative paths are resolved against the directory you launch from, even when the Windows launcher lives elsewhere. Each complete record is flushed as it is written.

`--samples` counts polling attempts, including source errors. `--duration` bounds elapsed time, and `--max-size-mib` bounds the file size in whole MiB (1 MiB = 1,048,576 bytes). These limits can be combined; the first reached limit stops the capture. Size accepts an integer from 1 through 1,048,576 MiB and is unlimited by default. With no bounds, recording continues until `Ctrl+C`. Slow provider calls skip missed deadlines rather than accumulating a burst of catch-up reads. If the source goes away, the recording retains explicit outage events and continues trying.

A size-limited recording writes complete records and reserves room for a valid end marker. If the next observation or outage record cannot fit, it is omitted and the summary reports `end_reason: "size"`. The budget is an upper bound: the file can finish below it because the next complete record would need more space. The recorded timeline ends at the last included event, so an omitted observation cannot extend the final value's statistical coverage. The capture's console report distinguishes recorded duration from actual polling time when the latter is longer.

Status messages and final counts go to stderr. A bounded capture exits `0` when at least one snapshot was saved, or `2` if it obtained none. `Ctrl+C` preserves committed whole records, writes a clean end marker and returns `130`; a partially written record is rolled back before finalization. The interrupted recording's timeline ends at the last included record, with longer actual polling time reported separately. A valid recording prefix without an end marker can still be inspected, but it is reported as incomplete. A malformed or truncated JSON line is an error, rather than being silently discarded.

New recordings preserve the capture's filter query, selected stable keys and optional byte budget in the header. Summaries and replay diagnostics expose these as `capture_selection` and `recording_max_bytes`. An empty query/key list explicitly means the capture used no selection filter. Older files without selection metadata report `capture_selection: null`, because their original selection is unknown. Applying a new filter during review does not change that original capture metadata.

Session files grow with every observation. Select the needed readings, a suitable polling interval and a file budget for a long run. The in-memory chart limits do not limit the duration of a recording on disk.

## Review and export the session

```powershell
# Check duration, counts, completeness and final source health
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --summary
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --summary --json

# Focus the statistical report on temperature readings
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --summary --json --filter "kind:temperature"

# Open the recorded session in the dashboard at four times normal speed
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --speed 4

# Read the last successful recorded snapshot
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --once --json

# Export observations and source outages for a spreadsheet
.\Start-HWiNFOterm.cmd --replay .\captures\gaming.jsonl --export-csv .\captures\gaming.csv
```

Replay speed accepts `0.1` through `100`; the default is `1`. It changes playback pacing while history, source age and rolling averages use the recording's elapsed timeline. Playback remains explicitly historical, and the final retained chart window stays available when the recording ends. The final source state is preserved: a cached successful reading does not erase an outage later in the recording. A one-shot replay includes `historical`, `recording_complete`, `source_state` and any final `source_error` alongside the last successful snapshot.

The recording's polling interval and stale threshold are authoritative during review. `--poll-interval` and `--stale-after` cannot be combined with `--replay`; use `--speed` or the Source playback controls to change playback rate while preserving the recorded timing and quality rules.

Press `F4` in any view to pause or resume replay. Pausing freezes the recorded cursor, chart time and source ages while you inspect the workspace. On Source (`6`), use the `[-]` and `[+]` buttons or the `-` / `+` keys to change playback speed; `=` also increases it. **Restart** returns to the beginning with a fresh recorded-data store while keeping the current layout and assignments. The command palette exposes the same actions. The display identifies **PAUSED** and **ENDED** even with the header hidden; a completed replay needs Restart to play again. Watches remain disabled throughout replay.

Source also shows the original provider, capture time in UTC, recorder version, recorded timing, original filter and requested keys, and any saved byte budget. Large key selections have a counted, bounded preview. File validation distinguishes pending, complete, incomplete and invalid recordings; the stop reason identifies sample, duration, size or interrupted capture. This keeps the recording's origin and completion status visible while you browse historical values.

The summary includes one statistics row per stable key, unit and reading kind. Each row reports observed minimum and maximum, fresh sample count, missing sample count, sample mean, time-weighted mean, covered seconds and coverage fraction. It also retains the first/last observation times and last observed value. Unit or kind changes produce separate rows, so unlike units are not averaged together.

The **sample mean** weights each fresh observation equally. The **time-weighted mean** holds each fresh valid value until the next observation, source interruption or stale deadline, and averages only covered intervals. For example, 10 held for one second followed by 30 held for three seconds gives a time-weighted mean of 25 and a sample mean of 20. Missing values, outages and recovery without a fresh observation do not extend coverage. Observed extrema are calculated from this recording, independently of HWiNFO's supplied minimum/maximum fields.

Coverage is measured against the complete recording duration. A reading which appears partway through the recording can therefore have partial coverage even if its subsequent source updates are healthy. A zero-duration session has observations but no invented time mean or coverage fraction.

`--filter` and repeated `--sensor` select each fresh observation using the metadata recorded at that time. If a reading is renamed so it no longer matches the query, its excluded interval has no held-value coverage; earlier matching statistics remain available. JSON summaries distinguish the original `capture_selection` from this review's `analysis_selection`, and report `selected_readings` (distinct keys) and `selected_series` (key/unit/kind combinations). The top-level source state, observation counts and `distinct_readings` continue to describe the complete session.

Full summaries and replay diagnostics retain at most 100,000 distinct reading keys across the recording. Statistical analysis also has a separate limit of 100,000 key/unit/kind series. These bound analysis memory: exceeding either produces an explicit analysis error. A valid session with extensive sensor-identity changes can still be played, inspected with `--once` or `--scan`, or exported as CSV, because those operations validate the stream without retaining its entire lifetime identity inventory. Summary filters narrow the statistics while the global distinct-reading count still covers the whole file.

CSV is long-form: each row is one reading at one observation. Its columns identify elapsed seconds, the UTC observation time, provider, source state, freshness, stable key, sensor, label, unit, kind, current value, minimum, maximum, average and error. Outages have their own rows. Unicode labels are retained in UTF-8 with a byte-order mark for spreadsheet compatibility; text which could be treated as a spreadsheet formula is escaped. Unavailable numeric values stay blank.

CSV export also refuses to overwrite an existing file. It validates the recording and publishes the destination only after the whole CSV has been written. A failed or interrupted conversion leaves no partial CSV at that path, and a file created there by another process during the export is preserved. Use `--filter` or repeated `--sensor` to narrow the exported readings. Outage rows remain visible so filtered data still carries its source interruptions.

## Understand chart retention and source quality

The configured history duration is an age ceiling, not a promise that every sample remains available for that entire period. History also has a ceiling of 1,800 samples per reading and a fair shared budget of 250,000 samples across active readings and temporarily retained removed readings. A large catalog therefore has a smaller per-reading allowance. The Source view identifies the source, connection state and available history information.

For example, 1,000 active readings can retain at most 250 samples each. At roughly one new observation per second, this keeps about four minutes per reading; a complete five-minute rolling average cannot fit at that rate. Increasing the polling interval allows those samples to span more elapsed time. Search, pinning and tile visibility do not reduce the live catalog's history allocation. Recording selected readings provides another way to review longer intervals without relying on the live chart's sample budget.

Removed readings keep their metadata and retained history temporarily, so saved cards can show what disappeared. Retired entries expire with their history; at most 1,024 retired records are retained. A unit or reading-kind change begins a new chart segment rather than combining incompatible values. A backward wall-clock correction also begins a new segment and records interruption evidence.

The 1-minute and 5-minute readouts are elapsed-time-weighted averages: each observed value applies until the next observation. They appear only after the full window is covered by the current uninterrupted sample segment. Stale periods, missing values and source interruptions therefore require a new complete window before an average becomes available. The retained-history summary's separate **Sample avg** is the arithmetic mean of its samples. HWiNFO's minimum, maximum and average fields are provider statistics and can describe a different measurement interval from the local chart. A chart's retained historical samples do not establish that its current reading is available.

## Validate a portable evaluator

The CI artifact contains a portable ZIP, an outer ZIP checksum, a manifest, a wheel and a qualification report. `manifest.json` inside the ZIP identifies the exact source commit/tree and the SHA-256 hash and length of every included module and payload file. Development builds disclose a modified or unknown checkout; hosted evaluator builds require a clean checkout. Clean builds compare the complete Python module inventory and normalized build inputs with that commit, so ignored additions and edits or removals hidden by Git index hints cannot claim clean provenance.

The extracted application includes this guide as `MONITORING-GUIDE.md`, so command examples and source-quality explanations remain available offline. To build and independently exercise an artifact from a source checkout:

```powershell
py -3 scripts/build_portable.py --require-clean
$archive = (Get-ChildItem dist/*-portable.zip).FullName
py -3 scripts/verify_portable.py $archive --report dist/portable-qualification.json
Get-FileHash $archive -Algorithm SHA256
```

Qualification checks the module and payload hashes, package version, isolated launch, diagnostics, a real synthetic recording, summary, historical one-shot read and CSV export. The capture combines a query, exact keys and a byte budget, then verifies the selected rows and retained metadata through summary and diagnostics. On Windows it also runs the `.cmd` launcher from an extracted path with spaces and shell punctuation. The extracted zipapp then runs the actual dashboard, Cards, resize and dialog exit through a native ConPTY; its report confirms terminal-mode restoration and checks that every loaded application module, including the Windows input backend, came from that exact zipapp. CI passes `--wheel <wheel-file>` to compare every wheel application module with the portable manifest and check the package version, Python requirement, lack of runtime dependencies and console entry point; its report records the wheel's SHA-256.

The installed wheel is separately exercised outside the source checkout, so local source cannot hide a missing packaged module. Native ConPTY input tests cover accented text, CJK text, a non-BMP symbol, arrows and bracketed-paste framing. One Linux matrix job runs a 30-second, 1,000-sensor real PTY session with resize and cleanup checks and retains its JSON report. Consult the exact run's results for the disposition of each check.

The optional Windows x64 standalone package adds the pinned official CPython runtime. Its separate native gate uses that exact interpreter with system Python removed from `PATH`, checks private reader mappings/mutexes, drives a 60-second workload with 1,000 synthetic readings, and verifies terminal restoration and worker shutdown. The source checkout's `docs/windows-standalone.md` contains complete provenance, offline build commands and preserved qualification reports.

Live HWiNFO and Windows Terminal interaction remain distinct checks. Compare live values, labels and statistics with the HWiNFO Sensors window; stop and restart the provider; resize the terminal; exercise mouse dragging and keyboard controls; quit from an open dialog and confirm the shell is restored. Automated native mapping tests and synthetic recordings establish their stated paths without claiming that live acceptance has occurred.
