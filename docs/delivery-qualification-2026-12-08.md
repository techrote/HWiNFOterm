# Delivery qualification — 8 December 2026

This note records completed, reproducible checkpoints of the ongoing
HWiNFOterm improvements. Each result applies to its stated source; later commits
need their own qualification. The application remains Python 3.11+ with no runtime dependencies;
portable archives contain the application and its offline guide, while Python
and HWiNFO are supplied separately.

## Initial qualified source and hosted results

[Quality run 47973174160](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160)
completed successfully on 8 December 2026. All jobs checked out the pull
request's exact head, rather than a generated merge commit:

| Identity | Value |
| --- | --- |
| Source commit | [`1bfdecb5da50b4a3f14d787965d8786aacd34419`](https://github.com/techrote/HWiNFOterm/commit/1bfdecb5da50b4a3f14d787965d8786aacd34419) |
| Source tree | `714548b769a742bf2af290f2ddfff3511a1c55c0` |
| Modified source | `false` in both portable and PTY reports |
| Application version | `0.2.0` |

| Hosted job | Outcome | Test disposition and additional execution |
| --- | --- | --- |
| [Windows / Python 3.11](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/job/147164050189) | Pass | 390 tests, one POSIX-only test skipped; compilation, installed CLI workflows, setup and source launcher pass. Setup explicitly uses Python 3.11.9. |
| [Windows / Python 3.14](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/job/147164050475) | Pass | 390 tests, one POSIX-only test skipped; the same delivery checks pass with Python 3.14.10. |
| [Linux / Python 3.11](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/job/147164050528) | Pass | 390 tests, 19 Windows-only tests skipped; compilation, installed CLI workflows and the real 30-second PTY gate pass. |
| [Linux / Python 3.14](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/job/147164050441) | Pass | 390 tests, 19 Windows-only tests skipped; compilation and installed CLI workflows pass. |
| [Portable package](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/job/147164497676) | Pass | The built archive, all launchers, capture/review/export, exact wheel parity and the extracted zipapp's native dashboard pass. |

The [portable report](evidence/portable-qualification-1bfdecb.json) and
[Linux PTY report](evidence/pty-smoke-1bfdecb.json) are copied from those hosted
artifacts. The downloaded artifact wrappers and the contained portable ZIP and
wheel were independently hashed against the published metadata/report before
these copies were made.

## Exact artifact provenance

The [portable artifact](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/artifacts/16129516712)
contains the portable ZIP, standalone manifest/checksum, wheel and qualification
report. The [terminal artifact](https://github.com/techrote/HWiNFOterm/actions/runs/47973174160/artifacts/16127984360)
contains the PTY report. GitHub artifact retention is 30 days for this workflow;
the report copies above retain the measured evidence after that download window.

| Object | SHA-256 |
| --- | --- |
| GitHub portable artifact wrapper | `8217112002da6521ad4044813038be3c8bd91cbaa86523f86ea53adf2dc047bf` |
| `HWiNFOterm-0.2.0-1bfdecb5da50-portable.zip` | `943e61485e9e5a4bf15bb23f4a17e677008d787eba61be9fbfbc70ccc5260d07` |
| `hwinfo-term.pyz` inside that archive | `c965d0ab0bb5ade9adb2d48337b8f255f9e87ca6759d7737648993bbf17d5e4b` |
| `hwinfo_term-0.2.0-py3-none-any.whl` | `b381329cb277042a10946c6dbc57261b4aa6573934cf4aeacbd56b8fc48c7ab0` |
| GitHub terminal artifact wrapper | `d70c2e7c5d54f6acdba03c2cbe2ab85cbd17bcbc00cda5c77909cad9fdb51cf3` |

All 16 application modules in the wheel match their portable-manifest hashes.
The verifier also checks package identity/version, the Python requirement,
absence of runtime dependencies and the `hwinfo-term` console entry point.
Corrupt, missing, extra or differently versioned payloads are rejected before
application execution.

Portable output uses fixed timestamps, member ordering and stored ZIP entries.
Python/text files use LF, and the Windows launcher uses CRLF. Rebuilding the same
source and Git identity produces the same portable bytes; the wheel has separate
hash and module-parity evidence, without a claim that its container is
byte-reproducible across build environments.

## What native Windows execution establishes

The native console checks use a real Windows ConPTY and Win32 APIs. The host
drains output while the child runs, bounds waits and cleanup, and binds the
child's CRT and Win32 standard handles to its own console. These checks found
and then verified repairs for two concrete problems during this work:

- Literal `àM` was consumed as a legacy Right-arrow scan sequence by
  `msvcrt.getwch()` handling. The primary backend now uses separate Unicode and
  virtual-key fields from `ReadConsoleInputW`.
- Supplementary-plane text such as `🔥` can arrive as UTF-16 halves committed
  on `VK_MENU` key release. The decoder retains those commits, combines the
  surrogate pair and still ignores ordinary key-release duplicates.

The passing input witness preserves `àM温度🔥`, distinguishes a real Right-arrow,
and retains bracketed clipboard text containing `q`, Ctrl+C, `à` and `🔥` as one
paste event. Portable record-translation tests additionally cover native key
modifiers, repeat counts, mouse coordinates/buttons/wheel, invalid surrogates
and bounded polling.

The dashboard lifecycle witness enters Cards, resizes to 68×18, opens the
command palette, exits with Ctrl+C and verifies that original console modes
were restored. The **exact extracted zipapp** repeats that interaction from an
unrelated temporary directory. Its 14 loaded application modules all originate
inside that zipapp, including `hwinfo_term.windows_input`; installed or
checkout modules cannot hide an interactive packaging omission.

Native reader tests separately create isolated named mappings and mutexes.
Real publisher processes exercise coherent generations, a deliberately held
half-write, process replacement and abandoned-mutex recovery. These are native
Windows API tests with synthetic publishers, not a live HWiNFO installation.

## What the Linux PTY checkpoint establishes

The 30-second smoke ran the real terminal loop with 1,000 synthetic readings,
provider-update notifications, 256-colour rendering, keyboard/mouse actions and
resizing. It completed in 30.254 seconds with 15 driven actions, two resizes,
exit code 0 and restored termios/alternate-screen state. The report observed
50,316 KiB of process RSS at its resource sampling points, at most three open
file descriptors, and three threads in the last telemetry checkpoint.

The last saved telemetry checkpoint was at 25.276 seconds: 100 polls, 100,000
retained history samples and 64 retired readings. These stayed within the
250,000-sample and 1,024-retired-reading bounds. This short run is not evidence
that every injection phase executed: its saved checkpoint reports zero
interruptions, while the harness version used an outage period of 120 polls.
Longer endurance runs and any later shortened injection periods must be cited
with their own source/harness identities and results.

## Later hosted checkpoint with injected outages

[Quality run 47976194497](https://github.com/techrote/HWiNFOterm/actions/runs/47976194497)
subsequently passed all five jobs at exact source
[`9d7f9c526ccaa884c839267ad1d2f2a519a0a22c`](https://github.com/techrote/HWiNFOterm/commit/9d7f9c526ccaa884c839267ad1d2f2a519a0a22c),
tree `3ea7f0b78ea414ce8501997d3980aa3d6fa770a4`. Both Windows versions ran
423 tests with one POSIX skip; both Linux versions ran 423 tests with 19 Windows
skips. Installed workflows, explicit Windows setup and the portable job passed.
The [packaged application report](evidence/portable-qualification-9d7f9c5.json)
again records native ConPTY restoration, all three launchers, complete
capture/review/export operations and 16-module wheel parity. Both reports
identify an unmodified checkout.

The [Linux PTY report](evidence/pty-smoke-9d7f9c5.json) records an outage every
40 polls and missing-value injection every 31 polls. It passed after 30.216
seconds with 15 actions, two resizes, exit code 0 and terminal restoration.
Its last telemetry checkpoint at 25.239 seconds contains 100 polls, 98 accepted
samples, **two interruptions** and four watch events. Retained state stayed at
97,664 history samples and 64 retired readings, within the configured bounds.
The maximum observed resource sample was 50,952 KiB RSS with three file
descriptors; the last telemetry checkpoint reported three threads. These are
bounded synthetic observations at this checkpoint, not an unbounded leak test.

The [portable artifact](https://github.com/techrote/HWiNFOterm/actions/runs/47976194497/artifacts/16129254200)
and [terminal artifact](https://github.com/techrote/HWiNFOterm/actions/runs/47976194497/artifacts/16130311640)
were downloaded and their wrapper hashes checked independently. The downloaded
portable ZIP also passed isolated Linux launch, recording/review/export and
wheel-parity verification.

| Object | SHA-256 |
| --- | --- |
| GitHub portable artifact wrapper | `aa6dbfe71309cae9606bd89af8507f5e94f560ff02f7738452f9481eca4d3e81` |
| `HWiNFOterm-0.2.0-9d7f9c526cca-portable.zip` | `8aa10e3d0ce0160db782ff7913ebb9f1deef59dee89f8a691b9b0717b0f433cb` |
| `hwinfo-term.pyz` inside that archive | `35817f2f5de670912ba77bb01e286d93ccb2b7de652a52b1f978fb780544c41c` |
| `hwinfo_term-0.2.0-py3-none-any.whl` | `38a61e8c85dd194dcf58fca103765172cdcfc0361a28f276fc989950e71706a8` |
| GitHub terminal artifact wrapper | `6821aa8c8c7caf9ecd67a5329ac0e0be11726eff54d08ef145a1b64556efbe38` |

## Repeating the delivery checks

From a clean source checkout on Windows:

```powershell
py -3 scripts/build_portable.py --require-clean
py -3 -m pip wheel --no-deps --wheel-dir dist .
$archive = (Get-ChildItem dist/*-portable.zip).FullName
$wheel = (Get-ChildItem dist/*.whl).FullName
py -3 scripts/verify_portable.py $archive --wheel $wheel --report dist/portable-qualification.json
```

The verifier validates hashes and metadata before executing the packaged
application. It then checks version/demo launch, read-only diagnostics, an
actual three-observation demo recording, session summary, historical snapshot
and CSV export. Windows also exercises the `.cmd` launcher and the native
packaged dashboard. Installed-wheel workflows are separately exercised by
`scripts/smoke_installed.py` outside the source checkout.

For the Linux terminal gate:

```console
python scripts/soak_tui.py --seconds 30 --sensors 1000 --outage-every 40 --missing-every 31 --report dist/pty-smoke.json
```

The complete [monitoring guide](monitoring-guide.md) explains user workflows;
the [retention note](telemetry-retention.md) explains the fair sample budget and
its effect on five-minute averages. A successful synthetic/native check does
not replace comparison with live HWiNFO values or manual Windows Terminal
pointer, focus and display acceptance. Full grapheme-cluster rendering also
remains outside the scope of the single-symbol input witness.
