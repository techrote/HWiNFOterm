# Recorded-state semantics qualification

The replay worker, one-shot recorded snapshot, and session summary must agree
about which observations were accepted and how old they are. Successful reads
marked `fresh: false` clear a source-access error but cannot replace accepted
values or restart their age. Explicit stale observations remain stale until a
fresh observation arrives. An empty recording has no accepted values, and a
long gap before the end marker can leave the last accepted values stale.

## Independent event-prefix oracle

`scripts/qualify_session_semantics.py` derives expected state directly from each
whole prefix of the recorded event list. It does not use the telemetry store or
the statistics implementation to calculate expected results. It then writes
the events through `SessionWriter`, plays them through the real `ReplayThread`,
and inspects the same file through `inspect_session`.

Every replay update is compared for current values, accepted sample count,
source age, quality, chart segment boundaries, and continuous history. The
finished file is also checked for final source state, counts, last accepted
snapshot and observation timestamp, final error, and completion marker.

The directed cases include empty recordings, initially nonfresh observations,
error recovery without a new observation, explicit stale state, same-timestamp
interruptions, removal and reappearance, missing numeric values, unit changes,
and long final gaps. Seeded random traces add contradictory nonfresh payloads,
changed or repeated poll tokens, wall-clock corrections, and incomplete
recordings. A deterministic virtual scheduler exercises 0.1×, 1×, 7.5×, and
100× playback without real waits.

## Recorded result

[The exact result](evidence/session-semantics-2026-12-08.json) was produced from
clean commit `37383f0d5da4e1616bab787d3014e65b8aed865d` on Linux/Python 3.12.16:

| Measure | Result |
| --- | ---: |
| Directed cases | 14 |
| Random cases | 500, with 100 random events each |
| Replay updates compared | 50,936 |
| Per-reading history comparisons | 201,536 |
| Recorded timeline duration across cases | 151,131 seconds |
| Mismatches | 0 |
| Wall execution time on the qualification host | 42.937 seconds |

The accumulated recorded duration is simulated event time. This result does
not claim an equivalent real-time endurance run, a native Windows qualification,
or a test against live HWiNFO hardware. Ordinary unit qualification runs three
smaller seeds through the same oracle.

The identical complete source tree is public at
[checkpoint c963912](https://github.com/techrote/HWiNFOterm/commit/c9639121f818460dee6865ed9320b608bb6be171).
The original measured identity stays in the report. The
[checkpoint mapping](evidence/source-checkpoints.json) records the verified full
Git tree match, and the [qualification guide](qualification.md) indexes the
other evidence and its limits.

## Repeat the campaign

From a source checkout:

```console
python scripts/qualify_session_semantics.py --cases 500 --ticks 100 --seed 20261208 --output session-semantics.json
```

To run the original measured tree in a clean, disposable checkout first:

```console
git fetch origin qualification/checkpoints-20261208
git switch --detach c9639121f818460dee6865ed9320b608bb6be171
```

The script limits a run to at most 50,000 random input events, plus the directed
cases and their end markers. It writes temporary recordings in an automatically
cleaned temporary directory and never connects to a live HWiNFO mapping. The
JSON report identifies the checked-out source commit and whether that worktree
was modified.
