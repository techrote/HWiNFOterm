# Completed terminal endurance qualification

The frozen `3653f46` application completed **90 minutes** in a real POSIX
pseudoterminal on 8 December 2026. It processed 2,646 input actions and 317
resizes, exited with status 0, restored the original terminal attributes and
left the alternate screen. The complete [90-minute report](evidence/pty-soak-5400s-3653f46.json)
is retained unchanged, alongside the earlier
[completed 30-minute report](evidence/pty-soak-1800s-758debe.json).

## Workload and observed results

The later run used Python 3.12.16 on Linux, 1,000 synthetic readings and
256-colour rendering. The fixture injected an unavailable source every 120
polls and missing readings every 113 polls. The controller exercised the
ordinary application loop with view changes, keyboard actions and physical
terminal resizing for 5,400.317 seconds of real elapsed time.

| Result | Observed value |
| --- | ---: |
| Input actions | 2,646 |
| Terminal resizes | 317 |
| Periodic resource samples | 179 |
| Maximum sampled RSS | 69,144 KiB, or 67.52 MiB |
| Maximum sampled open file descriptors | 3 |
| Largest interval between resource samples | 30.100 seconds |
| Process exit status | 0 |
| Original terminal attributes restored | Yes |
| Alternate screen entered and exited | Yes |
| Reported failures | None |

All periodic samples stayed within the harness's declared 512 MiB RSS and
64-descriptor ceilings. Its telemetry checks also remained within the history,
retired-record and thread bounds, without reported observer or
configuration-save errors.

The last saved telemetry checkpoint was **2.595 seconds before controller
completion**. It reported 20,760 polls, 20,587 accepted observations and 173
source interruptions. Those counts reconcile with the injected outage cadence.
It retained 160,908 of 250,000 permitted history samples, 1,024 of 1,024 permitted
retired records, 2,024 total records, three threads and 256 watch events. Its
`unavailable` source state coincided with the 173rd injected outage; this was
an expected fixture condition, not an application failure.

RSS and descriptor values are maxima of periodic `/proc` samples, not lifetime
operating-system high-water counters. The harness proves process exit and
terminal restoration and records sampled thread counts; it does not produce a
separate reader-thread-joined flag at shutdown. The last telemetry checkpoint
is not presented as a simultaneous snapshot of the exact exit instant.

## Exact input and reproduction

The measured local source was `3653f46cff87f62e19e60335530dda9f000f0413`, Git tree
`581326a45de891001797fc429a8a19621fa80916`, with a clean working tree. Its complete
identical public input is
[`3c9cc6f00d1f`](https://github.com/techrote/HWiNFOterm/commit/3c9cc6f00d1fe1352623b7aaee538d53a3cd0c51).
All 16 application-module digests and the harness digest match that input.
The same tree was published as application checkpoint `a0724cc`.

The retained report SHA-256 is:

```text
0daa7edfa4b59ad23068d7744fa9263221c55272a30c2cc11b02180bfeb95594
```

To repeat on a POSIX system from a checkout:

```console
git fetch origin qualification/checkpoints-20261208
git worktree add --detach ../HWiNFOterm-soak 3c9cc6f00d1fe1352623b7aaee538d53a3cd0c51
cd ../HWiNFOterm-soak
python scripts/soak_tui.py --seconds 5400 --sensors 1000 --report ../pty-soak-5400s.json
```

The reproduced report names the public archive commit, whose complete source
tree matches the original input. This result qualifies the declared synthetic
workload at that frozen checkpoint. Later receipt-clock, watch, serialization
and clipping corrections have separate regression and hosted native checks;
this run is not retroactively attributed to those later changes.

Three earlier incomplete attempts remain documented in the
[qualification index](qualification.md#interrupted-attempts), including a
two-hour attempt whose managed session was lost after its last 106-minute
report. Their elapsed time is not added to this run or counted as completed
qualification. No live HWiNFO mapping or manual Windows Terminal acceptance is
claimed by the POSIX workload.
