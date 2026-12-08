# Qualification evidence and reproducible source inputs

This index separates individual measured experiments from the current branch's
continuous-integration result. Each report names the code and workload actually
executed. A passing earlier checkpoint does not automatically qualify later edits.
The [Quality workflow](https://github.com/techrote/HWiNFOterm/actions/workflows/quality.yml)
tests each published pull-request head independently.

## Evidence index

| Area | Evidence | What was exercised |
| --- | --- | --- |
| Windows/Linux delivery | [Hosted delivery qualification](delivery-qualification-2026-12-08.md) | Python 3.11/3.14, real Windows mappings and mutexes, cross-process publication, Unicode and paste, terminal restoration, exact portable application and wheel parity |
| Private Windows runtime | [Standalone delivery and evidence](windows-standalone.md) | Actual pinned CPython execution with system Python off PATH, module origins, five private reader fixtures and a 60-second/1,000-reading native console load; independently verified downloads and byte-identical Linux rebuilds |
| Recording file budget | [Real-clock portable capture](recording-budget-qualification.md) | Actual 1 MiB size stop after 776 fresh demo snapshots; complete JSONL prefix, preserved timing/selection, matching summary and 4,656 CSV rows |
| Recording encoding allocation | [Allocation/encoding-time comparison](recording-encoding-qualification.md) | Same runner and clean unchanged input trees; 100,000 expanded-label readings used 88.2% less additional traced allocation on size refusal, with documented ordinary-record encoding overhead |
| Parser and concurrency | [Initial telemetry report](evidence/telemetry-initial-qualification-2026-12-08.json) | 50,000 parser mutations compared with the previous reliability candidate; 21,250 interleaved ingest, display, settings and interruption operations |
| History capacity | [Retention analysis](telemetry-retention.md) and [budget measurements](evidence/telemetry-history-budgets-2026-12-08.json) | Fair per-reading allocation at several explicit total budgets; actual retained time spans and measured Python allocation tradeoffs |
| Headless source tracking | [Allocation comparison](evidence/telemetry-history-disabled-2026-12-08.json) | 1,000 readings across 1,900 input polls; zero retained chart samples for recording, with current values and freshness preserved |
| Large catalog changes | [Churn report](evidence/telemetry-catalogue-churn-2026-12-08.json) | 1,000/5,000/10,000 active readings, 48,000 pooled identities and 2,366,000 reading updates through replacement, missing values, failures, clock changes and expiry |
| Replay/source semantics | [Independent event-prefix oracle](session-semantics-qualification.md) | 514 traces, 50,936 playback updates and 201,536 per-reading history comparisons, including nonfresh reads, recovery, gaps and final state |
| Session statistics | [Independent statistics report](qualification/session-statistics-2026-12-08.json) | 1,000 cases, 60,184 events and 11,997 series; exact count/extrema/coverage checks and a largest observed mean difference of about 3.41×10⁻¹³ |
| Redraw cost | [Reproducible terminal comparison](redraw-performance.md) | Identical 1,000-reading terminal workloads at two public checkpoints, including equal provider update/notification counts and restored terminal state |
| Real-time terminal endurance | [Completed 30- and 90-minute runs](terminal-endurance-qualification.md) | The later frozen-source run completed 2,646 actions and 317 resizes; all 179 periodic samples stayed within bounds, with 67.52 MiB maximum sampled RSS, three descriptors and verified exit/restoration |
| Compact interaction | [Cards, Recent and dedicated History witnesses](compact-views-qualification.md) | Initial 24-frame collection check and 48-frame follow-up from real 40×10 terminals, including synthetic live styling, demo, actual replay, history gaps and zoom, missing slots, full/hidden chrome and restored terminal state |
| Keyboard workflows | [Dialog and navigation witness](dialog-workflow-qualification.md) | 58 real terminal frames at 40×10 and 100×30; exact long-key assignment and filter persistence, validation/correction, hidden chrome, command/card picker paging and complete Help traversal |
| Pointer transactions | [Resize and background-save witness](pointer-workflow-qualification.md) | 19 real terminal frames; SGR mouse gestures, dialogs, focus events, physical resize, unrelated watch-event saves during a preview, cancellation and explicit release commits |
| Collection paging | [Visible action targets](paging-workflow-qualification.md) | 458 real-terminal input/frame checkpoints; complete variable-height grid traversal in both directions, missing slots, hidden headers, selected Enter targets and physical grow/shrink |
| Earlier-reader compatibility | [Recording compatibility report](evidence/recording-compatibility.json) | An earlier published version-1 reader accepted a new size-limited capture, its complete end marker and its statistical observations |

The parser report found 25,355 accepted and 24,645 rejected mutations, with no
unexpected exception or result difference from the declared baseline. Its
timing experiment improved the median combined poll/display fixture at all
three tested catalog sizes, while ingestion itself became more expensive and
some tail latencies were noisy. It supports the measured workload, not a
universal speed claim.

The redraw comparison reduced measured CPU time by 88.3% for its frozen source
and 81.8% for its active source. These are short, synthetic POSIX checkpoint
comparisons with the limitations documented alongside the raw reports.
Allocation-tracing results measure the Python allocations named by each report,
not whole-process RSS. The recording-encoding comparison measures peak additional
allocation and separately reports untraced encoding times; retention reports measure
retained allocation. Simulated replay time is not a substitute for real elapsed
endurance time.

## Exact source snapshots

Some experiments were run in local integration or specialist worktrees before
publication. Their original commit identities remain in the reports. To make
those inputs available from a fresh clone, the
[qualification checkpoint branch](https://github.com/techrote/HWiNFOterm/tree/qualification/checkpoints-20261208)
archives an identical complete Git tree for each measured source. The published
commit IDs differ because publication used the GitHub API. Every tree equality
was checked before the archive branch was created.

The complete machine-readable mapping is
[source-checkpoints.json](evidence/source-checkpoints.json).

| Experiment | Original measured commit | Public source snapshot |
| --- | --- | --- |
| 30-minute terminal run | `758debee2948` | [`fa334ad896d6`](https://github.com/techrote/HWiNFOterm/commit/fa334ad896d6185015b281a32cbb7d1683e7bc4b) |
| Parser, concurrency and initial retention | `c68043e959b8` | [`ca7e64ea10d2`](https://github.com/techrote/HWiNFOterm/commit/ca7e64ea10d2f520f46ca6b07368638f15cc261b) |
| Independent session statistics | `fa8d6ea6758d` | [`daf9bcaf1b16`](https://github.com/techrote/HWiNFOterm/commit/daf9bcaf1b16a513627dbf0f1d22f676783d79d4) |
| History budgets | `9b523614d7f2` | [`af0f43c695d3`](https://github.com/techrote/HWiNFOterm/commit/af0f43c695d3abb4224978af25e9b283b105879d) |
| Replay and summary semantics | `37383f0d5da4` | [`c9639121f818`](https://github.com/techrote/HWiNFOterm/commit/c9639121f818460dee6865ed9320b608bb6be171) |
| History-disabled tracking | `1c784c753371` | [`0693a27180c3`](https://github.com/techrote/HWiNFOterm/commit/0693a27180c3aa17b712dc389947b03a78d20c5c) |
| Large-catalogue churn | `cbe9fbbd8a2b` | [`d7df3274413a`](https://github.com/techrote/HWiNFOterm/commit/d7df3274413a0dcb6b3ab52e29204a1dc31aee4d) |
| Recording limits and later terminal source | `cef44ed8176a` | [`9c99c9117721`](https://github.com/techrote/HWiNFOterm/commit/9c99c91177211b88ee06cb080683dab07c4d0535) |
| Earlier-reader compatibility | `f45f2d7b83c8` | [`8c7548eeef99`](https://github.com/techrote/HWiNFOterm/commit/8c7548eeef9955398b06d2dcf17c64e3167e5ba6) |
| Compact Cards and Recent | `a76334605dc4` | [`d563a7a1c15c`](https://github.com/techrote/HWiNFOterm/commit/d563a7a1c15cf0ed86982447054429b097b316eb) |
| Compact dedicated History | `7292ca7342bd` | [`53d04205509f8`](https://github.com/techrote/HWiNFOterm/commit/53d04205509f82db8d0e6e275226cea2ae2f6574) |
| Exact queries, dialog feedback and paging | `69b90c563b9b` | [`9d28a3881c09`](https://github.com/techrote/HWiNFOterm/commit/9d28a3881c0944c13c8e68e2b3b6aa847b74667c) |
| Pointer preview transactions | `15231c8d2212` | [`e840d4109886`](https://github.com/techrote/HWiNFOterm/commit/e840d410988639a91b0c2a99fbe73d4892a91c14) |
| Later 90-minute terminal campaign input | `3653f46cff87` | [`3c9cc6f00d1f`](https://github.com/techrote/HWiNFOterm/commit/3c9cc6f00d1fe1352623b7aaee538d53a3cd0c51) |
| Collection paging and action targets | `91e71d7f1793` | [`e4f4330febfa`](https://github.com/techrote/HWiNFOterm/commit/e4f4330febfa175e9d28a9c936d024b87b2f2ef2) |
| Recording encoding before | `c22485211398` | [`c94dac4deca4`](https://github.com/techrote/HWiNFOterm/commit/c94dac4deca4078d4bc7eac0bd1aaeb7016f8bb7) |
| Recording encoding after | `66c5a72be3fc` | [`b2d04d231580`](https://github.com/techrote/HWiNFOterm/commit/b2d04d231580acf61906a0d6ef7071b7d092e0c5) |

For example, to repeat the archived semantics campaign in an isolated checkout:

```console
git fetch origin qualification/checkpoints-20261208
git worktree add --detach ../HWiNFOterm-semantics c9639121f818460dee6865ed9320b608bb6be171
cd ../HWiNFOterm-semantics
python scripts/qualify_session_semantics.py --cases 500 --ticks 100 --seed 20261208 --output session-semantics.json
```

The reproduction report will name the public commit. Its application tree is
identical to the local input recorded in the original report. The source branch
is an archive of experiment inputs; normal development continues on the
monitoring-workbench branch.

## Interrupted attempts

Three longer terminal attempts did not complete and are retained as interrupted
evidence, without a passing result:

- [The first attempt](evidence/pty-soak-interrupted-9603069.json) stopped after
  its last completed 811-second report when the shared workspace volume ran out
  of space during the next report write. Its controller terminated the worker
  during cleanup; final terminal restoration was not verified.
- [The next attempt](evidence/pty-soak-interrupted-acdd742.json) lost its managed
  execution session after the last 600-second report. The last application
  checkpoint had no reported failure, but the exit cause and terminal restoration
  were not captured.
- [The later two-hour attempt](evidence/pty-soak-interrupted-cef44ed.json)
  lost its managed execution session after the last 6,371-second report
  (about 106 minutes), despite periodic heartbeat reads. That report recorded
  3,121 input actions, 374 resizes, a 66.7 MiB sampled RSS maximum, three file
  descriptors and no application failure. Reporting and worker progress then
  stopped; final exit status, termination cause and terminal restoration are
  unknown. These observations do not constitute a completed two-hour run.

None is counted as completed endurance qualification. The subsequent
[90-minute campaign](terminal-endurance-qualification.md) completed successfully
on archived `3653f46`, with verified exit and terminal restoration. It used a
separate temporary reporting volume and execution-session heartbeat checks.

## Acceptance boundary

The native fixtures use real Windows kernel objects and real pseudoconsole
processes with synthetic payloads. They establish the tested reader/input/
packaging behavior without installing HWiNFO. Final comparison with an owner's
actual HWiNFO Sensors window and Windows Terminal setup remains a separate
acceptance step. The application never turns on Shared Memory Support, changes
HWiNFO licensing, or substitutes demo data for an unavailable live source.
