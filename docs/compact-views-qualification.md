# Compact monitoring view qualification

Cards and Recent History now show a compact reading list when there is not enough vertical room for full chart cards. At the supported minimum of 40 columns by 10 rows, each visible entry keeps its selected marker, reading label, current value or explicit `MISSING`/`STALE`/`OFFLINE` state, list position, and a sample or elapsed-time history line. Recorded values retain a `REPLAY` marker. The ordinary card grid returns when it fits; no extra display preference is saved.

The compact list uses the existing card assignment, reordering, removal, history selection, and group controls. Keyboard selection reveals its reading after a resize between compact and full layouts. Wheel scrolling can still inspect other entries without changing the selection. Narrow Recent toolbars retain the active group name and the group-management button.

## Real terminal witness

The [qualification report](evidence/compact-views-a763346.json) captures **24 actual rendered frames** from three separate 40×10 POSIX pseudo-terminal sessions. Each session drives the ordinary `TUIApp.run()` input and rendering loop through Cards and Recent, first and last entries, and full and hidden chrome. The frame grids are copied after the ordinary renderer has written to the terminal.

| Source case | Captured frames | Exit status | Terminal restored | Source data |
| --- | ---: | ---: | --- | --- |
| Live UI styling | 8 | 0 | Yes | Injected synthetic reader |
| Demo | 8 | 0 | Yes | Injected synthetic reader |
| Replay | 8 | 0 | Yes | Real session file and `ReplayThread`, containing synthetic readings |

All cases kept the source marker visible, displayed a current value or `MISSING` for the selected slot, and kept every pointer region within the terminal. Neither view displayed the earlier resize-only message. Separate interaction regressions exercise offline/stale values, keyboard boundaries, independent wheel scrolling, assignment, removal, pointer drag reordering, and resize transitions.

Every reading in this qualification is synthetic. The live case verifies live-source UI presentation; it does **not** establish access to an actual HWiNFO mapping or Windows terminal behavior. The three short sessions are an interaction witness, not an endurance or performance claim. Native Windows and longer-running checks have separate qualification reports.

## Dedicated History follow-up

The [History follow-up report](evidence/compact-history-7292ca7.json) extends the same real-terminal driver to **48 captured frames**, 16 for each synthetic source case. It retains the Cards/Recent scenarios and adds dedicated History inspection with Samples, Time 30s, and Time 1m axes, visible and hidden chrome, and missing selected readings. Every actual history plot retains an injected interruption marker. The driver checks the selected reading's label as well as its value, quality, and source provenance.

At 40×10, dedicated History now reserves space for the selected label, current value or quality, chart, and visible range/count. Hiding the header gives that chart additional height. `Z` still toggles sample/time axes, and `{`/`}` still change the recorded time window. Empty time windows say that no observations are visible while retaining the original sample history. Larger terminal layouts keep the full chart and statistical readouts.

All three follow-up sessions exited with status 0 and restored their terminal settings. Focused tests also cover a retained stale history outside the selected time window, live source errors, absent sensors, and finite values at both extremes of the floating-point range.

## Reproduce

From a source checkout on a POSIX system:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 scripts/qualify_compact_views.py --output /tmp/hwinfo-compact-views.json
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_compact_collections.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_compact_history.py' -v
```

The terminal harness uses only the standard library. It creates temporary application state and a recording, checks exit and terminal restoration, and retains the rendered cell rows in its JSON report. It has bounded waits and a failing exit status if a required frame, value, provenance marker, pointer bound, or cleanup check fails.

The retained report was produced from clean local checkpoint `a76334605dc46e0daa7b33cbef5cdf54d230ce7a`. Its [public source snapshot](https://github.com/techrote/HWiNFOterm/commit/d563a7a1c15cf0ed86982447054429b097b316eb) has the identical complete tree `15374e74e2fe4231bcf85fd70304be02a40389b4`, verified before publication. Fetch `qualification/checkpoints-20261208` to obtain that exact input from a fresh clone. The report also retains the SHA-256 of each Python source module and of the qualification harness; the [source mapping](evidence/source-checkpoints.json) preserves the original and public commit identities.

The History follow-up was produced from clean local checkpoint `7292ca7342bdcaf9c679fe74245a26e0f9a07da9`. Its [public source snapshot](https://github.com/techrote/HWiNFOterm/commit/53d04205509f82db8d0e6e275226cea2ae2f6574) has the identical complete tree `3ce9d5e1d758aab3fe2f68c76b93ab6ebd5b6e61`, verified before publication. Its report also retains the SHA-256 of each Python source module and of the qualification harness. Both original and public identities are in the source mapping above.
