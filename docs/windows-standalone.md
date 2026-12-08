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
exit and terminal-mode restoration. Removing the private interpreter must make
the launcher fail even when the host has a working Python installation.

The workflow uploads the standalone artifact only after this native gate
passes. These synthetic source and native-console checks do not establish
manual Windows Terminal or live HWiNFO acceptance.

## Completed qualification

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
