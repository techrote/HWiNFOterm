# Changelog

## 0.2.0 — Unreleased

This development milestone expands HWiNFOterm from a live sensor workspace into
a tool for capturing, reviewing and sharing monitoring sessions. The
[monitoring guide](docs/monitoring-guide.md) covers the workflows and controls;
the [visual tour](docs/interface-tour.md) shows the actual interface with
explicitly simulated readings.

### Capture and review

- Added read-only `--doctor` diagnostics with machine-readable output, effective
  settings and their origins, source status and actionable startup information.
- Added JSONL recording with duration, polling-attempt and file-size bounds.
  Captures preserve selection, source errors and freshness. Size stops and
  successfully recovered first interruptions finalize the retained prefix;
  repeated interrupts or failed rollback can leave an incomplete recording.
- Added historical replay with recorded-time history, pause/resume, adjustable
  speed and restart. The final window and source quality remain visible at EOF;
  historical samples do not evaluate live watches.
- Added per-reading extrema, sample means, time-weighted means and coverage
  summaries, plus transactional CSV export with spreadsheet-safe text.
- Unified interactive and command-line selection: words, quoted phrases,
  exclusions, metadata fields and exact stable keys. Review filters evaluate
  each observation using the metadata captured at that time.

### Workspace and interaction

- Added catalog sorting and combined type, availability and pinned-only filters.
  Keyboard actions follow matching selections and lists keep their selected
  targets reachable through compact paging.
- Completed Cards keyboard addition, assignment, removal and reordering, while
  preserving missing assignments and the order of other cards.
- Added live monitor/display settings, explicit replay controls, and above/below
  threshold watches with editing, pause/resume and contextual event details.
  The newest 256 watch events are retained.
- Added elapsed-time chart bins, zoom, interruption markers and spike envelopes.
  Rolling averages require full uninterrupted elapsed-time coverage.
- Improved 40×10 views, scrollable dialogs, help and Source pages, numeric editing,
  palette draft handling and pointer resize cancellation.
- Added bounded bracketed-paste handling and native Windows input support for
  accented, CJK and non-BMP text without confusing text with arrow keys.

### Reliability and resource use

- Tightened shared-memory layout and identity validation. Abandoned mutex reads
  are rejected; persistent consumers require a new provider poll token before
  trusting recovery.
- Preserved source access errors, stale status, missing readings and chart gaps
  across polling, replay, metadata changes and clock interruptions.
- Added a fair total history budget of 250,000 samples alongside the existing
  per-reading and age limits. Retired metadata is bounded and expires; headless
  capture avoids retaining chart samples. See the
  [retention analysis](docs/telemetry-retention.md) for actual coverage limits.
- Reduced unnecessary redraw work, while source notifications, input, transient
  messages and settings continue to refresh the display. The
  [measured comparison](docs/redraw-performance.md) records the workload and
  its limits.
- Improved configuration recovery, interrupted recording writes, exclusive CSV
  publication and redirected output on legacy Windows encodings.

### Delivery and development

- Added a direct source launcher, an explicit Python choice for optional setup,
  and deterministic portable ZIP/zipapp builds with an offline guide and exact
  source/payload manifests.
- Added a separate Windows x64 bundle with pinned official CPython 3.14.10 and
  its unchanged license. Its launcher uses only the private interpreter; the
  small Python-required package remains available. See the
  [standalone guide](docs/windows-standalone.md) for provenance and installation.
- Expanded Windows/Linux qualification to installed wheels, exact portable
  modules, private named mappings and mutexes, native console interaction,
  Unicode paths, a Linux terminal smoke and a bundled Windows console load.
- Added a [contributor architecture guide](docs/architecture.md), reusable
  qualification scripts and an [evidence index](docs/qualification.md) with
  reproducible public source checkpoints.

Qualification reports identify the exact source and artifact they exercised.
Synthetic native fixtures and completed terminal workloads establish their
documented paths; live HWiNFO comparison and manual Windows Terminal acceptance
remain separate owner checks.
