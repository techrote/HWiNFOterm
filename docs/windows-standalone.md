# Windows bundle with a private Python runtime

The optional Windows x64 bundle includes HWiNFOterm and its own Python runtime.
Extract the complete application ZIP and use `Start-HWiNFOterm.cmd`; Python
installation, pip, administrator access and network access at launch are not
required. Live monitoring still requires an independently installed HWiNFO with
its Sensors window and Shared Memory Support enabled.

The small Python-required portable package remains available. Both variants
contain identical application files for the same source commit.

## Choose a package

| Package | Python requirement | Intended use |
| --- | --- | --- |
| `HWiNFOterm-windows-x64-<commit>` workflow artifact | Includes private CPython 3.14.10 | Windows 10 or newer on x64, including machines without a Python installation |
| `HWiNFOterm-portable-<commit>` workflow artifact | Python 3.11 or newer already installed | Smaller Windows delivery; demo, replay and other offline commands on Linux |
| Source checkout | Python 3.11 or newer already installed | Development or direct source launch |

The Windows bundle targets x64. Its Windows requirement follows the bundled
[CPython 3.14 Windows support policy](https://docs.python.org/3.14/using/windows.html).
It does not include HWiNFO or install a system-wide Python command.

## Extract and run

Open a successful [Quality workflow run](https://github.com/techrote/HWiNFOterm/actions/workflows/quality.yml)
and choose its `HWiNFOterm-windows-x64-<commit>` artifact. The GitHub artifact is
an outer download containing the application ZIP, checksum, manifest and
qualification report. Extract the contained `HWiNFOterm-…-windows-x64.zip` into a
folder, keeping `runtime/`, `application/` and the root launcher together.

Open Windows Terminal with PowerShell in that extracted folder:

```powershell
# Explore explicitly synthetic readings
.\Start-HWiNFOterm.cmd --demo

# Check the live source and settings
.\Start-HWiNFOterm.cmd --doctor

# Run live monitoring
.\Start-HWiNFOterm.cmd
```

The launcher always invokes `runtime\python.exe` from its own folder. It fails
with extraction guidance when that interpreter is absent. It does not switch
to an unrelated Python installation. Relative capture and export filenames use
the terminal's current directory, even when you invoke the launcher by an
absolute path.

All commands in the [monitoring guide](monitoring-guide.md) work with this
launcher. A complete offline copy is `application/MONITORING-GUIDE.md` inside
the bundle. For example:

```powershell
.\Start-HWiNFOterm.cmd --record session.jsonl --duration 300 --max-size-mib 256
.\Start-HWiNFOterm.cmd --replay session.jsonl --summary --json
.\Start-HWiNFOterm.cmd --replay session.jsonl --speed 4
.\Start-HWiNFOterm.cmd --replay session.jsonl --export-csv session.csv
```

Settings use the same user-local directory as other distributions, with
separate demo and replay defaults. `--state-dir` selects a different directory.
Updating or deleting the extracted application folder does not remove that
user-local configuration.

## Runtime provenance

The build uses the official [Python 3.14.10 release](https://www.python.org/downloads/release/python-31410/)
[Windows x64 embeddable archive](https://www.python.org/ftp/python/3.14.10/python-3.14.10-embed-amd64.zip).
The pinned upstream SHA-256 is:

```text
90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159
```

The archive is 12,619,664 bytes. All 37 runtime files are preserved byte for
byte, including `runtime/LICENSE.txt`, the standard library and the original
`python314._pth` file. The lock in
[`scripts/windows_runtime.json`](../scripts/windows_runtime.json) records the
upstream URL, archive size and digest, and each extracted file's size and hash.
The build refuses a different download before creating the final bundle.

CPython's [embeddable distribution](https://docs.python.org/3.14/using/windows.html#the-embeddable-package)
uses its private module-search configuration and does not require pip. The
HWiNFOterm bootstrap explicitly loads the adjacent application zipapp. It does
not modify the upstream runtime or enable global site packages.

`manifest-standalone.json` records the application source commit/tree and
modified-checkout status, the original small portable ZIP's digest, runtime
provenance, normalized build-recipe hashes and every payload file's digest.
The companion `SHA256SUMS.txt` identifies the complete Windows application ZIP.
The runtime version is fixed for that bundle; runtime upgrades require a new
pin, build and native qualification.

## Reproduce and verify a build

A developer needs Python 3.11 or newer to run the standard-library-only builder.
From a clean checkout:

```powershell
python scripts/build_portable.py --require-clean --output-dir dist/small
$application = (Get-ChildItem dist/small/*-portable.zip).FullName
python scripts/build_standalone.py $application --download-runtime --output-dir dist/standalone
$bundle = (Get-ChildItem dist/standalone/*-windows-x64.zip).FullName
python scripts/verify_standalone.py $bundle --report dist/standalone/standalone-qualification.json
```

For an offline build, replace `--download-runtime` with
`--runtime-zip C:\Downloads\python-3.14.10-embed-amd64.zip`. The same upstream
pin and extracted-file checks apply. Network access is used only when the
explicit download flag is supplied.

The builder preserves the original portable application and every runtime file.
Identical application inputs, upstream archive and normalized build recipes
produce identical ZIP bytes, with fixed member timestamps and deterministic
ordering. The qualification report identifies the ZIP it actually executed.

On Linux, or for structural inspection without executing the bundled program,
use:

```console
python scripts/verify_standalone.py HWiNFOterm-0.2.0-<commit>-windows-x64.zip --inspect-only
```

That mode reports `structure-pass` and `runtime_executed: false`. Full Windows
qualification additionally executes the exact private interpreter with system
Python removed from `PATH`, invalid `PYTHONHOME` and a poisoned `PYTHONPATH`.
It checks interpreter identity and module origins; records, summarizes,
replays and exports a selected demo session; runs the root launcher; and drives
the packaged dashboard through a real Windows pseudoconsole, resize, palette,
exit and terminal-mode restoration. It also exercises five private Windows
mapping/mutex fixtures through the packaged reader and a bounded 60-second
console workload with 1,000 synthetic readings. Removing the private interpreter
must make the launcher fail even when the host has a working Python installation.

The workflow uploads the standalone artifact only after this native gate
passes. These synthetic source and native-console checks do not establish
manual Windows Terminal or live HWiNFO acceptance.

## Completed qualification

The latest application-source checkpoint preserved here is
[`b6b0d0125a7927ce94b7868f699b1ec32f4c7bff`](https://github.com/techrote/HWiNFOterm/commit/b6b0d0125a7927ce94b7868f699b1ec32f4c7bff),
Git tree `bed8454a664db0e7283a60da25f12264dddd8ed7`.
[Quality run 47998551496](https://github.com/techrote/HWiNFOterm/actions/runs/47998551496)
passed all six jobs; both Windows source jobs completed 696 tests with three
platform-specific skips.

The complete [standalone report](evidence/standalone-qualification-b6b0d01.json)
and [portable report](evidence/portable-qualification-b6b0d01.json) retain the
actual native results. The private reader passed all five required fixtures.
The bundled 1,000-reading console workload ran for 60.024 seconds with 75 input
actions, nine resizes, 228 fresh snapshots and five interruptions. Peak private
commit was 51,683,328 bytes and the maximum sampled handle count was 117;
terminal modes were restored and the worker stopped.

The [independent download witness](evidence/standalone-download-b6b0d01.json)
checks the public Git tree, all 16 application modules and remaining portable
payloads, both artifact wrappers, every upstream runtime file, and the exact
application/interpreter identities in the native reports. Linux headless and
wheel checks passed, and the published build recipes reproduced identical
Windows application ZIP bytes. Earlier measured checkpoints remain below to
show when each qualification path was first established.

| Qualified application ZIP | Bytes | SHA-256 |
| --- | ---: | --- |
| Windows x64 standalone | 25,004,380 | `a3ac76a79b28a5e65f1de9048e9677de74b5ae894fbea74a97ab9e7e4cd44c2a` |
| Small Python-required portable | 538,376 | `7714597b291070b6a5f6f17b377754148b01adb376cc1ee10460bc3f4be56551` |

The standalone GitHub wrapper is 12,727,351 bytes with SHA-256
`00b84dc30631f233dcd41f5056bea2ca444316917c847143ce36cd5721169c76`.
The full witness also records wheel and zipapp digests and separates original
CRLF hosted-report bytes from the compact LF copies checked into this repository.
All JSON values are retained; the original indented artifact reports were also
reconstructed byte for byte from those values before the copies were compacted.

### First bundled-runtime baseline

The first completed native qualification is [Quality run 47986589397](https://github.com/techrote/HWiNFOterm/actions/runs/47986589397),
with all six jobs passing on 8 December 2026. Its source is
[`8ab2d5e811bac914d930748e3836f10b45cedaef`](https://github.com/techrote/HWiNFOterm/commit/8ab2d5e811bac914d930748e3836f10b45cedaef),
Git tree `27c5ac6456e59b146ce09d398f5ed3295e05a132`.

The preserved [hosted Windows report](evidence/standalone-qualification-8ab2d5e.json)
records execution of the actual 64-bit CPython 3.14.10 interpreter, 95 imported
file origins within the private bundle, the selected three-observation capture
and subsequent review/export commands, successful native console interaction
and resize, and restoration of the original Win32 console modes. The root
launcher also passed with poisoned Python environment settings and refused to
fall back when its private interpreter was removed.

The [download and rebuild report](evidence/standalone-download-8ab2d5e.json)
independently checks both GitHub download digests, every unchanged application
and upstream runtime file, and a Linux rebuild using the exact published build
scripts. That rebuild produced byte-identical Windows application ZIP bytes.
The checked-in hosted JSON report uses LF line endings; the download witness
records both its original Windows artifact digest and its stored digest.
The small application also ran its headless qualification on Linux with Python
3.12.16, and all 16 wheel modules matched. The Windows interpreter was executed
by the hosted Windows job; Linux inspection does not claim native execution.

| Qualified application ZIP | Bytes | SHA-256 |
| --- | ---: | --- |
| Windows x64 standalone | 24,978,985 | `cc9324f7da2b2c423db11b478be043aca59a20d32a7a541031c27c206c736408` |
| Small Python-required portable | 512,981 | `637855a709aaa6d3dbdeb1a6ef911dd64a17f04dd19621e3f3f845907e0813f3` |

The GitHub download wrapper for the standalone artifact was 12,719,964 bytes,
SHA-256 `48d8a2558817fd348ed45c8364497ee7e4d2a981a767b7b36e767b9e9ec12ba2`.
These identities refer to this exact completed checkpoint. Later builds retain
their own qualification report and must pass the workflow again. Actions
artifacts have a 30-day retention period; the checked-in evidence and pinned
reproduction inputs preserve the result after the hosted download expires.

### Packaged reader and load checkpoint

[Quality run 47990491317](https://github.com/techrote/HWiNFOterm/actions/runs/47990491317)
completed all six jobs successfully for
[`a0724cc545344d007c13f54f7571dc46fc2f6c39`](https://github.com/techrote/HWiNFOterm/commit/a0724cc545344d007c13f54f7571dc46fc2f6c39),
Git tree `581326a45de891001797fc429a8a19621fa80916`. This later checkpoint
extends the baseline above with actual execution of the bundled reader and a
60-second workload in the bundled interpreter. The complete
[hosted report](evidence/standalone-qualification-a0724cc.json) retains every
resource sample, fixture identity and application/interpreter digest.

The reader check ran all five required fixtures with no skipped case, using
uniquely named private Windows mappings and mutexes. It covered a successful
mapping read, missing mapping, invalid layout bounds, parser failure and
recovery, and a contended mutex timeout without taking another thread's
ownership. Both fixture files were copied into an isolated directory before
launch; their executed bytes and digests match this published source. Application
imports came from the private copy of the downloaded zipapp, using the bundled
CPython executable. These checks do not open a real HWiNFO mapping.

The load check used the same application and interpreter bytes in a real
Windows pseudoconsole. It generated 1,000 synthetic readings, missing values,
source outages and replaced sensor identities while sending input and resizing
the terminal. The report records rendered frames in all nine main views, both
palette and settings overlays, and input processed by the native Windows backend.

| Measured result | Value |
| --- | ---: |
| Controller workload duration | 60.023 seconds |
| Input actions / terminal resizes | 75 / 9 |
| Fresh source snapshots / interruptions | 228 / 5 |
| Retained history samples at exit | 215,388 of the 250,000-sample budget |
| Retained removed records at exit | 160 of the 1,024-record budget |
| Process peak private commit | 52,076,544 bytes |
| Process peak working set | 59,863,040 bytes |
| Maximum sampled handle count | 117 |
| Terminal modes restored / worker stopped | Both verified |

Private commit and working-set peaks are Windows process counters. The handle
figure is the maximum among periodic samples, not a lifetime peak. The workload
was below its 512 MiB private-commit and 256 sampled-handle limits; the complete
sample series is available for inspection. This is a bounded functional and
load check, not a long-duration leak test or a measurement of hardware polling.

The [independent download witness](evidence/standalone-download-a0724cc.json)
verifies both GitHub wrapper digests, all six unchanged application payload
files, all 37 upstream runtime files and the native report's application and
interpreter identities. It also checks the native fixture/harness hashes against
the exact published source. A Linux rebuild using that source's build recipes
produced byte-identical Windows ZIP bytes. Headless portable commands passed
again on Linux, and all 16 application modules matched the downloaded wheel.
The witness distinguishes the original CRLF hosted report from its LF-normalized
checked-in copy.

| Qualified application ZIP | Bytes | SHA-256 |
| --- | ---: | --- |
| Windows x64 standalone | 24,988,538 | `384e79ec1b469acda598d63ca9e05bd63de6c4e0f8a19be10f158119d0aa4b7b` |
| Small Python-required portable | 522,534 | `faa286aa86ebb3adc73d95bcde29af8f0568daf0cd206e4f9fcfff4e536a4727` |

The standalone GitHub wrapper is 12,723,446 bytes with SHA-256
`9269ec80c215f0e35d79158a0e67158118b97f51182e0c92a26550538ff3aad5`.
The executable's digest remains the pinned upstream value. Native execution
occurred in the hosted Windows job; independent Linux inspection and rebuilding
do not claim to execute the Windows interpreter.

### Qualification after freezing console inputs

[Quality run 47995949647](https://github.com/techrote/HWiNFOterm/actions/runs/47995949647)
passed all six jobs for
[`43517ff6991b1b5f17775c7b8169140cc2e5fb76`](https://github.com/techrote/HWiNFOterm/commit/43517ff6991b1b5f17775c7b8169140cc2e5fb76),
Git tree `9ba67fd1d889136f55c6a996a4caef1206c9f8ae`. Both Windows source
jobs completed the 675-test suite with three platform-specific skips.

The console qualifier now copies bounded application bytes into a private
directory before launch and binds module origins and the reported digest to
that copy. This checkpoint exercised that path through real ConPTY processes
using both the [small package with Python 3.11.9](evidence/portable-qualification-43517ff.json)
and the [bundle's private CPython 3.14.10](evidence/standalone-qualification-43517ff.json).
Controlled source-suite regressions separately verify that replacing the
caller's archive cannot relabel the executed snapshot, sibling archive names
cannot impersonate its module origins, and changes to the private copy or
interpreter are rejected.

The bundled reader again passed all five required fixtures. Its 1,000-reading
native load ran for 60.050 seconds with 75 input actions, nine resizes, 227 fresh
snapshots and five interruptions. Peak private commit was 51,961,856 bytes;
the maximum sampled handle count was 117. Terminal-mode restoration and worker
shutdown both passed. This retains the same bounded synthetic workload and
acceptance limits described above.

The [download and source-parity witness](evidence/standalone-download-43517ff.json)
checks both GitHub artifact digests and every unchanged application/runtime file.
It additionally compares all 16 application modules, the generated zipapp entry
point, both source launchers, portable readme and offline guide with the published
Git tree. The public commit/tree relationship was independently read through the
GitHub API. The exact published build recipes again produced a byte-identical
Windows ZIP on Linux; portable headless operations and wheel parity also passed.

| Qualified application ZIP | Bytes | SHA-256 |
| --- | ---: | --- |
| Windows x64 standalone | 24,999,053 | `7ba4165806b2bf661acd95f9aeaeff6ab3bfc68021dde982706df3bf14c958aa` |
| Small Python-required portable | 533,049 | `093e16abff0120d9d4cc88799ba92633ed1221de4f969aa4cc0da6c2362cc78b` |

The standalone GitHub wrapper is 12,725,778 bytes with SHA-256
`c4587e6b13bc101d2c008873981ba52101412495946539dfd3e8e52e19a3b0da`.
The witness records the original artifact and stored LF digests for both hosted
JSON reports, keeping those report identities distinct from application hashes.
