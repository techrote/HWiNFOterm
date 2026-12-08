# Telemetry history, continuity, and resource limits

HWiNFOterm keeps recent observations in memory. The requested history duration
is an age ceiling; it does not reserve that much history for every reading.
Recordings are separate: the JSONL capture stream writes observations to disk
independently of this in-memory chart budget.

## Which limits apply

The current store applies all of these limits together:

| Limit | Default or bound | Effect |
| --- | --- | --- |
| History age | 900 seconds by default; configurable from 30 to 86,400 seconds | Older observations are discarded. A smaller duration can shorten an otherwise full sample buffer. |
| Samples per retained reading | At most 1,800 | This limit still applies when there are few readings or a larger total budget is used by an embedding application. |
| Samples across the store | 250,000 | Every retained reading receives the same sample allowance. |
| Removed reading metadata | At most 1,024 recently removed readings | A disconnected reading can retain its old chart briefly, but catalogue churn cannot retain metadata forever. |

The total budget is divided across **active readings and removed readings still
in the cache**. Searching the sensor list, hiding a group, or showing fewer
cards does not reduce the source catalogue. A missing numeric value does not
append a sample, but its retained record still participates in that division.
Rounding can leave some budget unused.

With a total budget `B` and `N` retained readings, the per-reading allowance is:

```text
C = min(1800, floor(B / max(1, N)))
```

The default budget exceeds the maximum supported active HWiNFO catalogue, so
active readings receive a nonzero allowance. Programmatic custom budgets below
the catalogue size can intentionally leave no chart samples while current
values remain available.

## How much time fits

For regularly spaced fresh observations separated by `d` seconds, `C` samples
span `(C - 1) × d` seconds between their first and last timestamps. The table
assumes a fresh observation every **0.75 seconds**, a 250,000-sample budget, no
removed records, and uninterrupted collection. The configured age limit can
shorten these spans further.

| Retained readings | Maximum samples per reading | Span from the sample allowance |
| ---: | ---: | ---: |
| 100 | 1,800 | 1,349.25 seconds; the default 900-second age limit applies first |
| 600 | 416 | 311.25 seconds |
| 623 | 401 | 300 seconds |
| 624 | 400 | 299.25 seconds |
| 1,000 | 250 | 186.75 seconds |
| 5,000 | 50 | 36.75 seconds |
| 10,000 | 25 | 18 seconds |

The polling interval and fresh-observation interval can differ. If HWiNFO
publishes a new poll only every two seconds, reading its unchanged shared memory
every 0.75 seconds does not add invented intermediate chart samples. A changed
poll token or changed contents establishes a fresh live observation; an exact
repeat does not.

An uninterrupted window of `T` seconds needs at least `ceil(T / d) + 1`
regularly spaced samples. At 0.75 seconds per fresh observation, a five-minute
window therefore needs 401 samples per reading. At 0.25 seconds, it needs
1,201. Increasing only `--history-seconds` cannot overcome the sample limit.

## Gaps and current quality

Only finite current values enter numeric history. A missing value, removed
reading, source error, or stale interval ends the continuous run used for local
rolling averages. Historical samples from before an interruption can remain
visible in separate chart segments. A rolling average stays unavailable until
the required uninterrupted window has been collected again.

Changing a reading's unit or kind clears its incompatible history. A backwards
wall-clock correction also starts fresh ordered history. Live sample age uses
both wall time and monotonic elapsed time, so changing the computer clock cannot
make a sample already known to be stale become fresh again. A later accepted
fresh observation can restore current quality.

Replay uses recorded elapsed time for sample spacing, expiry, and quality.
Changing playback speed does not change the chart's recorded durations. Pause
freezes the replay cursor. Completion freezes the retained window for review;
it preserves stale or unavailable final quality, and valid recorded values stay
labelled historical.

## Measured cost of larger budgets

A controlled Linux/Python 3.12.16 experiment filled 1,000 readings with 1,900
fresh observations each, using an 86,400-second age limit so that sample limits
were the deciding bound. All four runs used commit
`9b523614d7f2eb65cadbe3d4a856123cd615582a` with a clean worktree. The complete
machine-readable results are in
[the experiment report](evidence/telemetry-history-budgets-2026-12-08.json).
The identical complete source tree is publicly available at
[checkpoint af0f43c](https://github.com/techrote/HWiNFOterm/commit/af0f43c695d3abb4224978af25e9b283b105879d).
Original measured commit identities remain in the reports; the
[checkpoint mapping](evidence/source-checkpoints.json) verifies their public
counterparts by full Git tree identity.

| Configured total budget | Samples actually retained | Traced retained allocations | Span at 0.75 seconds per fresh sample, before an age limit |
| ---: | ---: | ---: | ---: |
| 250,000 | 250,000 | 21.81 MiB | 186.75 seconds |
| 500,000 | 500,000 | 41.24 MiB | 374.25 seconds |
| 1,000,000 | 1,000,000 | 80.05 MiB | 749.25 seconds |
| 2,000,000 | 1,800,000 | 142.45 MiB | 1,349.25 seconds |

These are `tracemalloc` measurements of Python allocations made while filling
the store, including sample tuples and continuity bookkeeping. They exclude
the already-created immutable fixture readings and are **not whole-process
memory or Windows RSS measurements**. Other catalogues, Python builds, metadata,
and running dashboard work consume different amounts. The 2,000,000 budget
retains only 1,800,000 samples in this experiment because the 1,800-per-reading
limit applies first. Timings in the raw report include tracing overhead and
are not application throughput measurements.

The 250,000 default keeps resource use bounded across large catalogues. An
embedding application can explicitly pass `max_history_samples` to
`TelemetryStore` when longer dense histories justify the additional memory.
The dashboard currently has no sample-budget setting. A future user setting
would need an explicit upper bound, a clear estimated span, and atomic
rebalancing of history and continuity metadata. Lowering a budget must discard
excess samples immediately; raising it cannot recover previously discarded
samples. A larger budget still cannot promise five-minute coverage for every
catalogue: 5,000 readings at 0.75 seconds require at least 2,005,000 samples,
before accounting for any retained removed readings.

To repeat one bounded experiment from a source checkout:

```console
python scripts/qualify_telemetry.py --phase memory --history-budget 500000 --output memory-budget.json
```

For the original measured implementation, use a clean checkout of the public
checkpoint above. The [qualification guide](qualification.md) explains how to
fetch the `qualification/checkpoints-20261208` branch and reproduce exact source
trees without relying on local-only commit identifiers.

The qualification script allows experimental budgets from 0 to 2,000,000
samples and limits the total input workload. It does not change dashboard
defaults or write configuration.

## Consumers without charts

An embedding or headless consumer that only needs source freshness and current
values can construct `TelemetryStore(max_history_samples=0)`. This explicitly
disables numeric chart buffering without changing accepted observations,
current reading metadata, source age, stale/error transitions, interruption
counts, or observer notifications. History queries return empty lists. The
consumer can additionally use `max_retired_records=0` to discard removed reading
metadata immediately when no pinned chart needs it.

`store.source_status()` returns an independent status copy with the same
freshness and expiry maintenance as `snapshot()`, without constructing a copied
sensor catalogue. A headless consumer that only needs source state can use this
method to avoid allocating and discarding a full set of display records.

This mode does not change the ordinary dashboard's 250,000-sample default, and
it does not suppress observations written separately to a recording file.

[A controlled comparison](evidence/telemetry-history-disabled-2026-12-08.json)
used the same 1,000-reading, 1,900-observation fixture described above. Clean
candidate `1c784c753371abc159486c0104f60100444a1f0f` retained no numeric history
and 2,522,368 bytes of traced Python allocations; the preceding integrated model
at `37383f0d5da4e1616bab787d3014e65b8aed865d` retained 250,000 samples and
22,869,712 bytes. Current reading records were still retained. This is about
89% less traced retained allocation for that fixture, with the same exclusions
as the budget experiment. The report's timings include allocation tracing;
they do not measure recording throughput, disk I/O, native provider performance,
or whole-process memory.
Public [candidate checkpoint 0693a27](https://github.com/techrote/HWiNFOterm/commit/0693a27180c3aa17b712dc389947b03a78d20c5c)
and [baseline checkpoint c963912](https://github.com/techrote/HWiNFOterm/commit/c9639121f818460dee6865ed9320b608bb6be171)
preserve the two measured source trees. In a clean candidate checkout with the
qualification branch fetched, the equivalent command is:

```console
python scripts/qualify_telemetry.py --phase memory --history-budget 0 --baseline-ref c9639121f818460dee6865ed9320b608bb6be171 --output history-disabled.json
```

## Catalogue churn qualification

[A bounded catalogue replacement campaign](evidence/telemetry-catalogue-churn-2026-12-08.json)
at clean commit `cbe9fbbd8a2bda8607083bba33c01031c3a6909d` first filled each
store's 250,000-sample allowance, then replaced half of the active identities
per round for 100 rounds. Each case used a pool three times its active size.
The campaign also introduced missing values, source failures, stale gaps,
retention-setting changes, and one backwards wall-clock correction. A final
31-second stall under a 30-second age limit expired history and removed metadata
before a fresh observation recovered current values.
The same full tree is published as
[checkpoint d7df327](https://github.com/techrote/HWiNFOterm/commit/d7df3274413a0dcb6b3ab52e29204a1dc31aee4d).

| Active readings | Identity pool | Maximum retained records | Maximum retained samples | Removed records after final expiry |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 3,000 | 2,024 | 250,000 | 0 |
| 5,000 | 15,000 | 6,024 | 250,000 | 0 |
| 10,000 | 30,000 | 11,024 | 250,000 | 0 |

All assertions passed across 2,366,000 reading updates. The observed retired
cache never exceeded 1,024 records; current values and metadata matched each
accepted source catalogue. Numeric histories remained finite, ordered, within
their fair allowance, and aligned with their interruption segments. This was
a 93.698-second, allocation-traced Linux/Python 3.12.16 run with synthetic data.
It checks these bounded workloads; it does not establish unlimited leak freedom,
native provider performance, or whole-process memory requirements.

To repeat it:

```console
python scripts/qualify_telemetry.py --phase churn --counts 1000 5000 10000 --churn-rounds 100 --output telemetry-churn.json
```

The script limits a churn campaign to 5,000,000 input readings. The regular test
suite also runs smaller versions with constrained metadata caches and with
numeric history disabled.
