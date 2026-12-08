# Dashboard redraw qualification

The dashboard used to build a new canvas and copy the sensor catalogue on every input poll, even between provider updates. The updated loop redraws after provider notifications, input, resize, and relevant time boundaries. A periodic refresh still updates clocks and source health; stale transitions and toast expiry have their own deadlines, and moving time-axis charts refresh every 250 ms.

This report measures two publicly reachable development checkpoints using the real `TUIApp.run()` loop in a POSIX pseudo-terminal. It is a checkpoint comparison: the later checkpoint includes the redraw change together with terminal-input and telemetry corrections. The measurements do not isolate every contribution to CPU time.

## Source checkpoints and evidence

- Before: [`4d788cb4754c4230a4e8aefd6c93e69ad921de92`](https://github.com/techrote/HWiNFOterm/commit/4d788cb4754c4230a4e8aefd6c93e69ad921de92).
- After: [`1d235935d1aa17c7019889ef09e9cce655d5ab81`](https://github.com/techrote/HWiNFOterm/commit/1d235935d1aa17c7019889ef09e9cce655d5ab81).
- Reproducer: [`scripts/benchmark_redraws.py`](../scripts/benchmark_redraws.py).
- Frozen provider reports: [before](qualification/redraw/before-frozen.json), [after](qualification/redraw/after-frozen.json).
- Updating provider reports: [before](qualification/redraw/before-active.json), [after](qualification/redraw/after-active.json).

Each JSON report includes the exact Git revision and source tree, a SHA-256 digest of all Python source files, separate per-module digests, the reproducer's SHA-256, Python/platform information, and whether the source was dirty. The recorded worktrees were clean. The script verifies that source identity remains unchanged during each scenario.

## Workload

Each scenario displays 1,000 deterministic synthetic temperature readings at 160×50 cells in monochrome. Eight readings are pinned, six are selected for history, and eight cards are configured. The pseudo-terminal sends the actual keyboard commands to spend six seconds each on Dashboard, Sensors, and Cards, then quits normally.

The frozen case publishes one catalogue and leaves it unchanged, exercising source ageing and the stale transition. The active case publishes changing values every 0.75 seconds. Both checkpoints receive the same provider notifications; the older loop has no UI observer registered, whereas the newer loop uses that callback to invalidate its frame. The report counts provider updates and notifications separately and requires them to match.

The CPU measurement uses `time.process_time()` around `TUIApp.run()`, so it includes the synthetic provider thread and the application loop. The canvas counter records every `Canvas.render()` call, including calls that emit no changed cells. `canvas_diff_cpu_seconds` records process CPU accumulated while that final comparison/encoding step runs; it excludes preceding canvas construction and drawing, but may overlap provider-thread work. `snapshot_calls` counts catalogue snapshots made by the UI, including navigation actions.

## Recorded results

| Source | Checkpoint | Updates / notifications | Canvas builds | Snapshot calls | Process CPU (s) | Wall time (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Frozen | Before | 1 / 1 | 177 | 178 | 3.254 | 17.967 |
| Frozen | After | 1 / 1 | 18 | 19 | 0.382 | 18.014 |
| Active | Before | 24 / 24 | 180 | 181 | 3.527 | 17.965 |
| Active | After | 24 / 24 | 26 | 27 | 0.643 | 17.999 |

For this run, process CPU time fell by **88.3%** in the frozen case and **81.8%** in the active case. The active cases both delivered 24 updates and 24 notifications; reduced frame work therefore does not come from publishing fewer observations.

Every scenario exited successfully and restored its original POSIX terminal settings. The real UI-loop regressions in [`tests/test_render_scheduling.py`](../tests/test_render_scheduling.py) separately cover same-count value changes, source errors, updates arriving during drawing, input and resize, stale watch resets, toast deadlines, and moving charts. Those checks establish behavior that a CPU counter alone cannot establish.

## Reproduce

Run this from a current checkout containing the reproducer, using Python 3.11 or newer on a POSIX host. Choose unused worktree directories if these paths already exist. The benchmark uses temporary application state and does not access HWiNFO or existing user settings.

```sh
git fetch origin improvement/monitoring-workbench-20261208
git worktree add --detach /tmp/hwinfo-redraw-before 4d788cb4754c4230a4e8aefd6c93e69ad921de92
git worktree add --detach /tmp/hwinfo-redraw-after 1d235935d1aa17c7019889ef09e9cce655d5ab81

PYTHONDONTWRITEBYTECODE=1 python3 scripts/benchmark_redraws.py \
  --repo /tmp/hwinfo-redraw-before --output /tmp/hwinfo-redraw-results --label before
PYTHONDONTWRITEBYTECODE=1 python3 scripts/benchmark_redraws.py \
  --repo /tmp/hwinfo-redraw-after --output /tmp/hwinfo-redraw-results --label after

git worktree remove /tmp/hwinfo-redraw-before
git worktree remove /tmp/hwinfo-redraw-after
```

Run the checkpoints sequentially so the benchmark processes do not compete with each other. The defaults match this report. `--readings`, `--columns`, `--rows`, and `--seconds` support bounded additional experiments; comparisons should retain the same arguments and confirm equal provider-update counts.

## Limits

These are short synthetic measurements on a shared Linux execution host. They do not measure physical HWiNFO hardware, Windows console CPU cost, a graphical terminal emulator's rendering cost, or a long-running reliability guarantee. A real provider's update frequency, catalogue size, chart configuration, and terminal dimensions will change the absolute cost. Timing and output-byte counts can vary with scheduling and clock display boundaries; the raw reports retain those values instead of presenting them as fixed budgets.

The later checkpoint contains multiple fixes, so CPU differences describe the complete tested checkpoint. The substantial reduction in full canvas and catalogue-copy counts is direct evidence that repeated idle drawing was removed. It should not be interpreted as a universal percentage improvement for every deployment.
