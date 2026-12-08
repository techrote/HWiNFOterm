# A visual tour of HWiNFOterm

These images are rendered from the application's actual cell grid using its
explicitly synthetic demo source. The values and example watch are illustrative;
they do not represent a measured machine or recommended hardware thresholds.
The SVGs remain sharp when enlarged, and contain the application-source digest
used to create them.

## Dashboard: arrange the readings that matter

![A simulated dashboard with six pinned metrics, a searchable catalog, recent history and a threshold watch](screenshots/dashboard.svg)

`Tab` changes tile focus, `M` maximizes a tile and `F2` collapses the header.
Select a catalog reading and press `P` to pin it or `Insert` to add its history.
The selected metric stays visible while navigating. Unavailable, stale and
missing readings retain their quality labels instead of displaying invented
measurements.

## Recent History: review values over recorded time

![Six simulated readings shown as recent history cards with chart and average readouts](screenshots/recent-history.svg)

`Z` changes between a Samples axis and a Time axis; `{` and `}` change the
visible time span. Time bins retain the low/high envelope of brief spikes.
Missing intervals stay empty and `!` marks source interruptions. `A` shows
1-minute and 5-minute averages after enough uninterrupted data has been retained.
The [retention note](telemetry-retention.md) explains why a configured duration
does not guarantee that much history for a very large sensor catalog.

## Sensors: use the same query in the dashboard and scripts

![The simulated sensor catalog, with source, reading, value and quality information](screenshots/sensor-catalog.svg)

`/` opens the query editor. For example,
`sensor:gpu kind:temperature -label:memory` selects GPU temperature readings
whose labels do not contain “memory”. `S` changes sorting; `K`, `L` and `O`
change type, quality and pinned-only filters. `Ctrl+L` clears these filters.
The same query grammar works with `--filter` when recording or exporting.

## Alerts: inspect a watch's original event context

![The event list for the simulated temperature watch, including source and original units](screenshots/watch-events.svg)

On the Alerts page (`4`), `Tab` switches between Watches and Events. Each list
scrolls independently, and `Enter` opens the selected event's details. A new
event preserves the unit, direction, trigger/rearm thresholds, duration and
live/demo source that applied when it occurred. Editing a watch later therefore
does not relabel an older event. The latest 256 events remain available.

## Settings: apply a group of changes together

![The monitoring settings panel over the simulated dashboard](screenshots/settings.svg)

`F3` exposes polling, stale detection, retained history and display settings.
Use arrows to select and adjust a field, or type a numeric value. `Enter`
applies the draft; `Esc` leaves the current settings in effect. Source and
diagnostic views explain active retention limits and configuration-save errors.
During replay, the original polling and stale timing are fixed by the recording;
display and retention changes leave that source timing intact.

## Replay: inspect the recording's original provenance

![The Source page of an actual synthetic recording, with original provider, selection, timing, byte budget and validated completion](screenshots/replay-source.svg)

This illustration is produced by recording synthetic temperature readings to a
1 MiB budget, then running that file through the real playback worker. The
illustration generator accelerates its clock. The Source page identifies the
original provider and capture time, recorded polling and stale intervals,
original selection and requested size budget, and validated end reason.
An older file that did not record its selection policy shows that policy as
unknown. A complete file is distinguished from an incomplete prefix or invalid
trailing data.

`F4` freezes recorded time for inspection; the Source controls also change
playback speed or restart the recording while retaining the workspace. These
controls do not turn historical values into live monitoring or enable watches.

## Compact terminals: keep the selected control visible

![A 40-by-10 Cards screen with the selected simulated reading, current value, history and position visible](screenshots/cards-compact.svg)

![A 40-by-10 Recent History screen preserving the active group and selected simulated reading](screenshots/recent-compact.svg)

Cards and Recent switch to a compact list when full chart cards do not fit.
The selected entry keeps its value or explicit quality state, a history line,
and its position in the collection. Keyboard navigation reveals off-screen
selections; wheel scrolling remains independent. Full cards return when the
terminal has enough room. The [compact interaction witness](compact-views-qualification.md)
includes actual terminal sessions for synthetic live styling, demo, and replay.

![A 40-by-10 dedicated History screen showing the selected simulated reading, chart and time-axis controls](screenshots/history-compact.svg)

The dedicated History page also fits the minimum supported terminal size. Its
selected reading, quality state and visible time span remain available, with
`Z` for the axis and `{` / `}` for the Time span. The full chart returns when the
terminal grows.

![A 40-by-10 terminal editing palette stop 32 with Commit and Cancel visible](screenshots/theme-compact.svg)

This is a real 40×10 layout with the last of 32 palette anchors selected.
Theme and group editors keep the selected row and their commit/cancel actions
inside the viewport. Help and Source wrap and scroll. In replay, `F4` pauses
or resumes recorded time; the Source page also offers speed controls and Restart.
The historical source marker remains visible when the full header is hidden.
Palette previews remain active while visiting other screens or changing
display settings, until Commit or Cancel is explicitly selected.

## Source failures: keep cached values visibly unavailable

![A compact Cards screen with its header hidden and its synthetic source explicitly marked OFFLINE](screenshots/source-unavailable.svg)

This fixture injects a source error after collecting synthetic observations.
The reading remains available for historical context, while its current value
and source banner say `OFFLINE`. Hiding the header does not hide that condition.
`STALE` similarly identifies a source that has stopped supplying fresh evidence,
and a reading absent from a later snapshot becomes `MISSING`.

## Regenerate the illustrations

From a checkout, run:

```console
python scripts/render_demo_screens.py
```

The script uses the standard library, never opens HWiNFO, and does not read or
write the user's settings. It fixes the demo clock, produces the same cell grid
for the same application source, and writes SVGs under `docs/screenshots`.
For a local visual review, `--output dist/screenshots --png` additionally makes
PNG previews if Pillow and the DejaVu Sans Mono fonts are already installed.
