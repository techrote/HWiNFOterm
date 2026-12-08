# Actual portable recording size-limit qualification

The downloaded portable application completed a real-clock recording up to its
minimum 1 MiB size budget, then successfully summarized, replayed and exported
the saved prefix. This exercises the file-size stop itself, alongside the fast
unit fixtures and the three-sample installed/portable smoke checks.

## Exact application and delivery inputs

The application came from
[Quality run 47980275877](https://github.com/techrote/HWiNFOterm/actions/runs/47980275877),
which passed at public source
[`86f8d18e1cd3b4bd23acd3081f6cf95d2f40aec0`](https://github.com/techrote/HWiNFOterm/commit/86f8d18e1cd3b4bd23acd3081f6cf95d2f40aec0),
tree `418e31a02b1b020b5eb2919b6fe855c804b22e54`. Windows and Linux each
passed the 465-test suite on Python 3.11 and 3.14, with one POSIX-only skip on
Windows and 19 Windows-only skips on Linux.

The [hosted portable report](evidence/portable-qualification-86f8d18.json)
preserves native ConPTY restoration, Unicode-path launch/recording, original
selection/budget checks, and exact parity between all 16 application modules in
the wheel and zipapp. The
[downloaded artifact](https://github.com/techrote/HWiNFOterm/actions/runs/47980275877/artifacts/16132781301)
was independently hashed before the real-clock check:

| Input | SHA-256 |
| --- | --- |
| GitHub artifact wrapper | `052cf878b27c9b9ec719c61642baea355410a0bb0f49c5488ee5262498076bf1` |
| Portable ZIP | `c36205d0e87bf3f822068fb74f3dced6adc49c527d82c6a4eae0b892138b7fb1` |
| Actual executed zipapp | `59f8d63dc4799a46222d062991001e0fb99ab209273584477f6953d4efe02ec9` |
| Wheel | `c8593153253b61768e91f0bee8d0f4fb77079dccecda66191de9c49798100d4c` |
| Recording qualification script | `28fcb2c7e7bdda6c1eae6a2f51874ac953b73bd69cb41c3fd7958c55fe045c9b` |

## Measured result

The [raw report](evidence/recording-budget-86f8d18.json) records a Linux/Python
3.12.16 run using the exact downloaded zipapp with isolated Python, an unrelated
temporary directory, Unicode filenames, real clocks and real file writes. The
six-reading demo was polled every 0.25 seconds with `--max-size-mib 1`; no sample
or duration limit ended the application. The child had a 300-second timeout.

| Observation | Result |
| --- | --- |
| Capture process wall time | 194.359 seconds |
| Included recording duration | 193.750 seconds |
| Fresh snapshots | 776 |
| Requested maximum bytes | 1,048,576 |
| Actual recording bytes | 1,047,360 |
| Unused budget | 1,216 bytes |
| Exported CSV reading rows | 4,656 |
| Completion | Valid end marker; stop reason `size` |
| Final elapsed timestamp | Exactly the last included observation |

The harness independently parsed every JSONL record before comparing the
application's summary, final historical snapshot and CSV. It required complete
lines, an explicit unfiltered capture selection, the original byte budget,
matching sample counts and no source errors. The final timestamp check prevents
the omitted next observation from extending the held-value analysis interval.
The file finishing below the cap is expected: only whole records are written,
with space reserved for completion.

This is a bounded synthetic capture on Linux. It demonstrates actual packaged
size-stop behavior, without claiming live HWiNFO acceptance, indefinite
recording endurance or a real-clock Windows size-stop run. The separate hosted
Windows tests establish their stated native API, launcher and console paths.

## Repeat the check

Use the artifact linked above to repeat this exact application checkpoint, or
build a new clean portable ZIP to qualify a later source. The script validates
the supplied archive before the long capture and records its identity in the
new report:

```console
python scripts/qualify_recording_budget.py path/to/HWiNFOterm-0.2.0-86f8d18e1cd3-portable.zip --report recording-budget.json
```

The check takes several minutes. Its byte counts, timestamps and synthetic
values may differ on a repeat; the required ceiling, complete prefix, metadata
and export consistency remain the same. GitHub retains these downloadable
artifacts for 30 days; the committed reports preserve the measured evidence.
