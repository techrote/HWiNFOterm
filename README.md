# HWiNFOterm

A Windows Terminal-first live hardware dashboard for HWiNFO Shared Memory Support. HWiNFOterm reads the SM2 mapping in read-only mode and presents it as a keyboard- and mouse-operable tile workspace.

![HWiNFOterm dashboard with explicitly simulated readings, recent history and a threshold watch](docs/screenshots/dashboard.svg)

The image uses synthetic demo values rendered by the real interface. See the
[visual tour](docs/interface-tour.md) for the sensor catalog, history cards,
settings and compact palette editor, or start with `--demo` to explore them.

## Start

On Windows x64, the optional [standalone package](docs/windows-standalone.md) includes a private Python runtime. Extract its complete application ZIP and open PowerShell in that folder. To run from a source checkout instead, install Python 3.11 or newer and extract or clone this project.

```powershell
.\Start-HWiNFOterm.cmd
```

The source launcher runs directly from this checkout with no pip installation, internet access or administrator rights. It prefers a usable local `.venv`, then tries the Windows Python launcher and `python`. The standalone launcher uses its bundled interpreter. To preview without HWiNFO, append `--demo`. From a source checkout or small portable folder, `python hwinfo-term.py --demo` also runs the application with an installed Python.

From a source checkout, the optional `.\setup.ps1` creates a virtual environment and installs the `hwinfo-term` command. To choose the interpreter for a new environment, use `.\setup.ps1 -Python "C:\Path\To\Python\python.exe"`; an existing usable `.venv` is reused. That installation may need internet access for Python build tools; direct launch and the portable packages do not.

Before starting HWiNFOterm, open HWiNFO's Sensors window and enable **Shared Memory Support**. The TUI starts in live HWiNFO mode. If the mapping is absent, inactive, or stops updating, it reports that state; it never fills the dashboard with synthetic readings unless `--demo` was explicitly requested.

Live interactive monitoring uses a Windows Terminal session. The application needs Python 3.11 or newer; the standalone Windows package supplies it. HWiNFOterm uses the Python standard library and Windows shared-memory APIs, and HWiNFO is not bundled. Demo mode and offline operations also run on Linux.

### Portable packages

A successful [Quality workflow](https://github.com/techrote/HWiNFOterm/actions/workflows/quality.yml) publishes two application choices:

| Workflow artifact | Requirement | Start after extracting the contained application ZIP |
| --- | --- | --- |
| `HWiNFOterm-windows-x64-<commit>` | Windows 10 or newer on x64; Python is included | Root `Start-HWiNFOterm.cmd`; keep `runtime/` and `application/` together |
| `HWiNFOterm-portable-<commit>` | Python 3.11 or newer already installed | `Start-HWiNFOterm.cmd`, or `python hwinfo-term.pyz` |

Both contain the complete monitoring guide for offline use, source identity, payload manifests and SHA-256 checksums. The small package remains about half a megabyte; the Windows variant adds the pinned official CPython runtime and its unchanged license. The [standalone guide](docs/windows-standalone.md) explains extraction, offline reproduction, runtime provenance and the completed native qualification.

The accompanying `portable-qualification.json` or `standalone-qualification.json` reports execution against that exact application ZIP. Source commit, tree and modified-checkout status are explicit; CI builds require a clean checkout. The standalone gate actually runs its bundled interpreter with system Python removed from `PATH`, checks module origins, exercises headless operations and private reader fixtures, drives a 60-second native console workload with 1,000 readings, and verifies that an incomplete bundle cannot silently use another Python. Package checks use synthetic data and do not imply acceptance against a live HWiNFO installation.

## Features

- Live HWiNFO sensor catalog with stable sensor/instance/reading keys, units, type, current value, and the provider's minimum, maximum, and average values.
- Search with words, quoted phrases, exclusions and `sensor:` / `label:` / `kind:` / `unit:` / `key:` fields; combine type, availability and pinned-only filters. Sort by category, device, label or descending values grouped by unit.
- Four persistent dashboard tiles for key metrics, a searchable sensor list, recent history, and threshold watches.
- Pin readings to the metrics tile; double-click a catalog row to add it; double-right-click a metric to remove it.
- Double-click a live metric to add it to Recent History, then double-right-click its history row to remove it. `B` toggles metric title/value labels inside the bars.
- The Recent tab shows history-only metric cards in 1–6 columns. Drag the chart/readout divider to resize that metric's plot width; drag its bottom-right corner to change chart height. Column gutters resize all cards in a column. Cards stack independently so a short chart does not leave a tall empty row. Create, rename, and delete metric groups; toggle recent metrics into a group and switch between groups.
- The Cards tab starts with a copy of the Recent list, then keeps its own sensor assignments, card order, column count, and column widths. Click a card and type to search the live catalog with autocomplete; drag cards to reorder them and double-right-click to remove one.
- Cards also supports keyboard addition, reassignment, removal and reordering. Missing readings keep an editable placeholder, and keyboard navigation follows off-screen selections.
- Collapse the full title, tabs, Cards controls, source row and footer with `F2` or the header button; the display expands to use those rows while retaining a compact source and health marker. A fixed top-left button switches between `HIDE` and `SHOW`.
- Set each tracked metric's history chart height from 1–8 rows with `,` and `.` and cycle its Block (default), Stem, or Point presentation with `;`. Settings persist per metric.
- History charts include a slim right-side readout for the visible Y-axis peak and recorded maximum. Press `A` on History, Recent, Cards, or the focused dashboard History tile to show or hide 1-minute and 5-minute rolling averages; averages appear after each full window has been collected.
- History colours map each chart's current visible value range across the full theme LUT, independently of chart height.
- Choose observation-based Samples charts or elapsed-time bins with `Z`, and zoom the Time span with `{` / `}`. Time bins retain brief min/max spikes, leave missing intervals empty and mark explicit source interruptions with `!`.
- Add Above or Below hysteresis watches with separate trigger and rearm values and an optional continuous duration. Edit or pause existing watches; fan watches default to Below. Pending durations restart after source interruptions or missed observations; active watches retain their state until a fresh reading reaches the rearm threshold. Evaluation is blocked while units or reading kind differ from the watch's expectations; review the changed metadata by editing the watch, or resume when the original metadata returns. Watch state and a bounded event log persist locally.
- Reorder, hide, restore, focus, and maximize tiles. Drag the one-cell split dividers or adjust them from the keyboard. Small terminals switch to a focused-tile view.
- A command palette exposes application actions to both keyboard and pointer users. Clickable tabs, tile controls, sensor rows, modal actions, SGR mouse support, and local wheel scrolling are available in Windows Terminal.
- `F3` exposes polling, stale detection, history, colour, ASCII and mouse settings in a transactional panel; changes apply while monitoring. `Ctrl+R` requests an immediate live source retry.
- Declarative semantic themes, including Cyberwave and Corrosion, deterministic colour-depth fallback, ASCII mode, monochrome mode, and a LUTEXskin-inspired 256-entry palette composer with anchor stops, sRGB/linear interpolation, cyclic palettes, exact hex editing, and seeded variation. The theme LUT colours metric bars and recent-history charts.
- One-shot CLI reads, exact sensor selection and read-only startup diagnostics for scripts and troubleshooting. Synthetic sample data is available only with the explicit `--demo` option.
- Bounded JSONL recordings retain observations and source outages. Replay them at adjustable speed, pause for inspection, restart while keeping the workspace, inspect per-reading extrema/means/coverage and final source state without the TUI, and export spreadsheet-safe CSV. Replay is always historical, uses a separate default settings directory and never evaluates live watches.
- Deterministic portable application ZIPs include exact-source manifests and SHA-256 checksums. Choose the small Python-required package or a separately qualified Windows x64 package with its own official CPython runtime; neither needs pip installation to run.

## Commands

These examples use the installed `hwinfo-term` command. From a source checkout or portable folder, replace `hwinfo-term` with `.\Start-HWiNFOterm.cmd`; after optional setup, `.\.venv\Scripts\hwinfo-term.exe` also works without activating the virtual environment.

```powershell
# Run the interactive dashboard
hwinfo-term

# List available HWiNFO readings and stable keys
hwinfo-term --scan

# Read one snapshot as JSON
hwinfo-term --once --json

# Preview the interface with explicitly synthetic data
hwinfo-term --demo

# Use ASCII and disable mouse input
hwinfo-term --ascii --no-mouse

# Diagnose source, settings and terminal without writing configuration
hwinfo-term --doctor --json

# Record up to five minutes of live observations, including source errors
hwinfo-term --record captures/session.jsonl --duration 300 --max-size-mib 256

# Validate and summarize a recording, then play it at four times normal speed
hwinfo-term --replay captures/session.jsonl --summary --json
hwinfo-term --replay captures/session.jsonl --speed 4

# Export recorded readings and outage rows to a new CSV
hwinfo-term --replay captures/session.jsonl --export-csv captures/session.csv
```

The scan and one-shot modes can run without an interactive terminal. They still require HWiNFO's shared-memory mapping unless `--demo` is supplied.

Recording, diagnostics, session summaries and CSV export also run without an interactive terminal. `--replay` reads a file without contacting HWiNFO. Recording and export refuse to replace existing files; `--samples` bounds polling attempts including failures, `--duration` bounds elapsed recording time, and `--max-size-mib` sets an optional file-size upper bound. A size-limited capture stops before the next complete record would exceed that budget, keeps a valid end marker and can therefore finish below the limit. New recordings preserve the original filter/key selection for later summary and diagnostics. See the [monitoring and session guide](docs/monitoring-guide.md) for practical workflows, source-quality semantics, filter examples and exit codes.

## Development checks

Run the standard-library unit suite and bytecode compilation from PowerShell:

```powershell
$env:PYTHONPATH = "src"
py -3 -m unittest discover -s tests -v
py -3 -m compileall -q src tests
```

To smoke-check the interactive screen without HWiNFO, run `py -3 -m hwinfo_term --demo` and press `Q` to quit.

The [Quality workflow](.github/workflows/quality.yml) installs the package and runs the suite on Windows and Linux with Python 3.11 and 3.14. Windows integration tests use isolated, real named mappings and mutexes to exercise the reader's Win32 API path; native ConPTY tests cover console input, Unicode, resizing, dialogs and mode restoration. Launcher qualification includes paths containing spaces and shell punctuation, and the exact extracted portable zipapp runs the interactive dashboard outside the checkout. A 30-second, 1,000-sensor Linux PTY check also gates delivery and retains a report. These checks do not require HWiNFO and do not establish live-provider compatibility or manual Windows Terminal acceptance. Installed-package checks run outside the checkout with isolated Python, and wheel modules must match the portable manifest.

The [December delivery qualification](docs/delivery-qualification-2026-12-08.md) records completed hosted runs, exact artifact hashes, native Unicode/paste and packaged-dashboard evidence, and their limits. The [November quality audit](docs/quality-audit-2026-11-04.md) preserves the earlier reliability findings and original baseline.

The [contributor architecture guide](docs/architecture.md) explains source, history, replay, recording and rendering boundaries. The [qualification index](docs/qualification.md) links measured experiments, preserved reports and public source snapshots for reproduction.

Build the portable evaluator with the standard library alone:

```powershell
py -3 scripts/build_portable.py --require-clean
$archive = (Get-ChildItem dist/*-portable.zip).FullName
py -3 scripts/verify_portable.py $archive --report dist/portable-qualification.json
```

Omit `--require-clean` for a local development build; its manifest and filename mark uncommitted source explicitly. Clean builds verify the complete module inventory and normalized archive inputs against the selected commit, including changes that Git status can hide. Build outputs go to `dist/`. Repeated builds of identical source and Git identity produce byte-identical ZIPs, with fixed timestamps, deterministic member order and no compression-library dependency. Local settings, recordings, tests and bytecode are excluded from the application bundle.

## Controls

| Key | Action |
| --- | --- |
| `1`–`6`, `?` | Dashboard, Sensors, History, Alerts, Theme, Source, Help |
| `7` | Recent History grid |
| `8` | Cards |
| `F2` | Collapse or reveal the full header; a compact source and health marker remains visible |
| `F3` | Open monitor/display settings; Enter or Ctrl+S applies, Escape cancels |
| `F4` | Pause or resume recorded playback; Source also provides speed and Restart controls |
| `Ctrl+R` | Retry the live source immediately |
| `Ctrl+P` | Search every command |
| `Tab`, `M`, `H`, `R`, `V` | Focus, maximize, hide, restore all, move a tile |
| `[`, `]`, `-`, `=` | Resize dashboard splits |
| `/`, `P`, `W`, `X` | Filter sensors, pin a sensor, add a watch, remove a watch |
| `S`, `K`, `O`, `L`, `Ctrl+L` | On Sensors: sort, type filter, pinned-only, availability filter, clear filters |
| `PageUp`, `PageDown` | Page through Sensors, Cards, Recent or focused dashboard reading lists, moving selection into the displayed page; wheel browsing preserves selection |
| `Enter` in reading views | Open the selected reading's History in Sensors, Recent or a dashboard Metrics/Catalog/History tile; assign the selected slot on Cards |
| `Enter`, `Space` | On Alerts: edit the selected watch, pause or resume it |
| `Tab`, `Enter` on Alerts | Switch Watches/Events focus; open the selected event's details, then its retained reading history |
| `B` | Toggle titles and values inside metric bars |
| `G` | Manage Recent History metric groups (on the Recent tab) |
| `←`, `→`, `[`, `]` | Change history group and grid columns (on the Recent tab); drag gutters to resize column widths |
| `,`, `.` | Reduce or increase the selected history chart's height (1–8 rows) on Recent, Cards, or the focused dashboard history tile |
| `;` | Cycle the selected history chart through Block, Stem, and Point styles |
| `A` | Show or hide 1-minute and 5-minute averages in history chart readouts |
| `Z`, `{`, `}` | Switch Samples/Time history axis, shorten/lengthen the Time span |
| `Insert`, `Delete` | Track the selected reading in Recent, remove a focused Metrics or History entry |
| Mouse on Cards | Click a card to assign a sensor with autocomplete; drag to reorder; double-right-click to remove |
| `N`, `Enter`, `Delete`, `Ctrl+Up/Down` | On Cards: add, assign, remove, move the selected card |
| `Home`, `End` | Select the first or last Cards entry |
| `T`, `E` | Select the next theme, edit the palette |
| `Q` | Quit and restore the terminal (`Ctrl+C` also exits from dialogs and palette editing) |

In Sensors or the focused dashboard catalog, pin, watch, track and open actions require a reading that still matches the active filters. If a source update removes that match, select another matching reading or use `Ctrl+L` to clear the filters.

On the dashboard, double-click a sensor row to add it to Live Metrics, double-click a metric row to add it to Recent History, and double-right-click a row in either tile to remove it. Tile maximize and close controls always act on the tile they are drawn on. Recent History charts rescale their LUT mapping to the values currently visible in each chart. On the Recent tab, drag the chart/readout divider to set the plot width per metric; drag the bottom-right corner to change its chart height, or a column gutter to resize all cards in that column. Cards starts as a copy of Recent and can then be independently assigned and reordered; its settings persist with the local configuration.

The palette editor uses arrow keys to select and adjust stops, `A` to add a stop, `X` to remove an unlocked stop, `L` to lock or unlock, `H` for exact hex input, `,` and `.` to move a stop, `C` for cyclic mode, `I` for interpolation, `+` and `-` for seeded variation, `S` to advance the seed, Enter to commit, and Escape to discard the preview.

Theme browsing and the palette stop list also support `Home`, `End` and the mouse wheel. The Recent group manager supports `Home`, `End`, `PageUp` and `PageDown`, keeping every membership row reachable in compact terminals. Bracketed clipboard paste goes into the active text or numeric editor as one operation; embedded key characters do not invoke dashboard commands.

## Local state

Configuration, tile layout, pinned or excluded metrics, Recent History entries and groups, Cards assignments and layout, header visibility, per-metric chart/readout widths, chart heights and styles, the in-bar label option, watches, and events live in `%LOCALAPPDATA%\HWiNFOterm\config.json`. A previous valid configuration is copied to `config.json.bak` before writes. If the primary file is missing or unreadable, a usable backup is recovered with a visible warning; a damaged primary does not overwrite that backup. Use `--state-dir` to select a different directory.

By default, `--demo` stores settings under `%LOCALAPPDATA%\HWiNFOterm\demo` and `--replay` under `%LOCALAPPDATA%\HWiNFOterm\replay`; synthetic and historical assignments therefore do not populate live settings. An explicit `--state-dir` is used exactly as supplied in every mode. History is held in memory and limited by `--history-seconds`, up to 1,800 samples per sensor, and a fair total budget of 250,000 samples. A large catalog receives a smaller per-reading allowance: 1,000 active readings retain at most 250 samples each, which cannot cover a five-minute average at one new sample per second. Increase the polling interval for longer elapsed coverage; hiding or filtering catalog rows does not reduce this allocation. Removed metadata expires with retained history and is capped at 1,024 retired readings. The configured time window is an age ceiling, not a guaranteed retained duration.

Replay keeps history and source age on the recorded elapsed timeline, independent of playback speed, and freezes the final retained window at completion. Rolling 1-minute and 5-minute averages require a complete uninterrupted window and weight values by elapsed time; a source interruption cannot bridge the window. The separate retained-history **Sample avg** is an arithmetic mean.

The [history retention note](docs/telemetry-retention.md) gives exact sample-span calculations, explains the difference between polling and fresh observations, and records bounded synthetic memory measurements for larger programmatic budgets. The dashboard retains the 250,000-sample default.

The reader opens `Global\HWiNFO_SENS_SM2` with read permission and coordinates access with `Global\HWiNFO_SM2_MUTEX`. It validates the signature, version, section ranges, element sizes, counts, and mapping bounds before reading. It accepts SM2 version 2 and explicitly supported reading strides of 316, 320, 460, and 464 bytes, including the known extended UTF-8 labels. Numeric values never override the declared layout; nonfinite readings stay unavailable, and unknown strides or duplicate reading identities are rejected. The mutex protects the coherent memory copy and is released before Python parsing. Sensor and reading labels are rendered as plain text; terminal control characters are stripped in both the TUI and plain CLI output. JSON snapshots preserve Unicode labels using escaped JSON strings for reliable redirection on Windows.

A successful read clears a source access error, including when the returned snapshot is unchanged. A latched stale state requires a genuinely changed snapshot before it clears. Cached values display as `OFFLINE` or `STALE` while those states apply, including with the header hidden or monochrome rendering; retained charts remain historical data. A reading removed from a new provider snapshot becomes missing immediately.

HWiNFO may deactivate Shared Memory Support after a time limit depending on its license. HWiNFOterm reports the resulting stale or unavailable state and does not alter HWiNFO settings or try to bypass that limit. See [HWiNFO's license comparison](https://www.hwinfo.com/licenses/).

## UI references

The workspace follows the tile, command parity, compact-mode, and capability-aware rendering guidance in the [TUI UI/UX specification](https://github.com/techrote/specdocz/tree/main/uiuxs/tuiuiux). Theme roles and editable LUT anchors follow the [LUTEXskin specification](https://github.com/techrote/specdocz/tree/main/uiuxs/lutexskin).

## Scope

HWiNFOterm is an independent implementation focused on live HWiNFO monitoring in Windows Terminal and offline review of those observations. It includes sensor browsing, pinning, history, local threshold watches, CLI snapshots, session recording/replay/export, diagnostics and TUI themes. It does not bundle HWiNFO or include the reference project's Qt tray process, generic agent/API service, or MCP gateway.

For the source-based feature review and coverage notes, see [ASSESSMENT.md](ASSESSMENT.md).
