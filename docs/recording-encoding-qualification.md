# Recording encoding: allocation and elapsed-time tradeoffs

The revised encoder reduced peak additional traced Python allocation from
411,307,319 to 48,596,886 bytes in the measured 100,000-reading, expanded-label
size-refusal case: **88.2% less**. Ordinary records retain Python's C JSON encoder,
but selecting that path adds work. The measured median for 1,000 ordinary rows
rose from **1.443 to 2.002 ms**; 10,000 ordinary rows rose from **13.881 to
20.803 ms**. This is an allocation improvement with a measured encoding cost.

The complete results are preserved unchanged in the
[before report](evidence/recording-encoding-before-2026-12-08.json) and
[after report](evidence/recording-encoding-after-2026-12-08.json). Both runs used
Linux and Python 3.12.16 on 8 December 2026. Each reports a clean input source
and confirms that its source identity remained unchanged during measurement.

## The problem and implementation boundary

A file-size budget previously checked the result of `json.dumps()`. A large
observation therefore constructed its entire escaped JSON string before learning
that it could not fit. The accepted native input already has limits, including
100,000 readings and a 64 MiB mapping. Those limits still allow a substantial
temporary expansion: non-ASCII labels use ASCII JSON escapes, and each sensor
name is repeated in every exported reading object.

`SessionWriter._encode()` now uses incremental encoding when a document has more
than 10,000 reading rows, more than 1,048,576 characters across its string-valued
reading fields, or more than 1,024 selection keys. The text threshold counts
Unicode code points; file and line limits count the resulting ASCII bytes.
Smaller documents retain the C encoder. The selection pass adds work even
when it decides to keep that path.

On the incremental path, an observation that exceeds the remaining file budget
is refused without encoding its whole omitted tail. The final newline and
256-byte EOF allowance count toward that decision. If a larger file budget
requires further counting after the independent record limit is crossed, the
encoder discards buffered output while deciding which limit applies. The
existing file-budget precedence and canonical version-one JSON bytes remain
unchanged. Early refusal is not validation of arbitrary caller-supplied data;
the omitted tail is not examined. Imported recordings still require
`SessionReader` validation.

The incoming `Snapshot`, sorted reading list and row dictionaries remain
proportional to catalogue size. **A 1 MiB file budget is not a process-memory
limit.** This correction bounds expanded output on the large-record path; it
does not make a 100,000-reading catalogue cost the same as a small one.

## Additional allocation under a 1 MiB file budget

The fixture constructs packed SM2 mappings and passes them through the actual
`parse_mapping()` implementation. It uses one sensor and distinct reading IDs.
The expanded case uses 127 Latin-1 bytes for both sensor name and reading label,
and 15 Latin-1 bytes for the unit. The 100,000-reading mapping is 31,600,308 bytes,
within the native parser's size and count bounds. These are deliberately large,
synthetic catalogues, not measurements of an installed HWiNFO instance.

Allocation tracing starts **after** the native `Snapshot` has been constructed,
before sorting rows, building the recording dictionaries and encoding them.
It measures additional Python allocations during that operation. It excludes
the existing snapshot and does not measure whole-process RSS, native allocations
or the memory of a complete capture/terminal session.

| Catalogue | Outcome under 1,048,576-byte budget | Before peak additional traced bytes | After peak additional traced bytes | Change |
| --- | --- | ---: | ---: | --- |
| 1,000 ordinary ASCII readings | Fits; 232,007-byte record | 1,001,239 | 1,001,303 | 64 bytes higher; effectively unchanged |
| 10,000 ordinary ASCII readings | Refused by size | 9,511,511 | 9,511,575 | 64 bytes higher; effectively unchanged |
| 100,000 ordinary ASCII readings | Refused by size | 94,107,319 | 48,597,762 | 48.4% lower |
| 100,000 expanded-label readings | Refused by size | 411,307,319 | 48,596,886 | 88.2% lower |

The 10,000-row ordinary case deliberately retains the C path and therefore
retains its earlier allocation profile. The largest reduction concerns refusing
an oversized escaped record, not retaining a larger history or reducing the
already accepted snapshot. The raw reports also contain timings with allocation
tracing enabled; those timings are not used as ordinary throughput measurements.

## Encoding cost without allocation tracing

A separate measurement encodes already constructed recording dictionaries with
no file budget. Each case uses 15 repetitions and reports the median. Every
output is compared byte for byte with canonical ASCII `json.dumps()` output.
Provider reads, parsing, dictionary construction, sorting, disk writes and
terminal rendering are outside this timing interval. The timer is
`time.perf_counter()`: these are elapsed encoding medians, not process CPU-time
samples.

| Catalogue | Record bytes | Before median | After median | Additional median time |
| --- | ---: | ---: | ---: | ---: |
| 1,000 ordinary ASCII readings | 232,007 | 1.443 ms | 2.002 ms | 0.559 ms, 38.7% |
| 1,000 expanded-label readings | 1,818,007 | 2.285 ms | 3.081 ms | 0.796 ms, 34.8% |
| 10,000 ordinary ASCII readings | 2,329,007 | 13.881 ms | 20.803 ms | 6.923 ms, 49.9% |

All three cases still use the C encoder under the selected thresholds. Their
increase is consistent with the additional path-selection work in this implementation.
The results support the allocation/time tradeoff shown here; they do not establish
a faster overall capture, a Windows performance result or a universal bound on
process memory. A different interpreter, catalogue or machine can change these
timings. Exact unrounded measurements and interpreter/platform identifiers are
in the reports.

## Exact measured sources and runner

Both reports used the same runner SHA-256:

```text
6579e9d81b486696e0432c4b2bb3951f82bdb5e0ceb6f489607c64fd35a86aa1
```

The original measured commit identities are retained in the JSON. Public archive
commits make the complete identical trees available from a fresh clone:

| Input | Original measured commit | Public identical-tree source |
| --- | --- | --- |
| Before | `c22485211398125ebc88e7f956b0d14d92141626` | [`c94dac4deca4`](https://github.com/techrote/HWiNFOterm/commit/c94dac4deca4078d4bc7eac0bd1aaeb7016f8bb7) |
| After | `66c5a72be3fc456bbb40639dc65e9586fdb40262` | [`b2d04d231580`](https://github.com/techrote/HWiNFOterm/commit/b2d04d231580acf61906a0d6ef7071b7d092e0c5) |

The before tree is `9ba67fd1d889136f55c6a996a4caef1206c9f8ae`; the after tree is
`bed8454a664db0e7283a60da25f12264dddd8ed7`. The
[source mapping](evidence/source-checkpoints.json) records both relationships.
Each report also records the measured `sessions.py` hash, and the runner checks
source and runner identity before and after the operation. Neither report was
produced from a source tree changing during the benchmark.

To repeat the comparison, use the same runner from the after tree against both
clean inputs in separate Python processes. Write reports outside those inputs:

```console
git fetch origin qualification/checkpoints-20261208
git worktree add --detach ../HWiNFOterm-encoding-before c94dac4deca4078d4bc7eac0bd1aaeb7016f8bb7
git worktree add --detach ../HWiNFOterm-encoding-after b2d04d231580acf61906a0d6ef7071b7d092e0c5
python ../HWiNFOterm-encoding-after/scripts/qualify_recording_encoding.py --source-root ../HWiNFOterm-encoding-before --repeats 15 --report ../recording-encoding-before.json
python ../HWiNFOterm-encoding-after/scripts/qualify_recording_encoding.py --source-root ../HWiNFOterm-encoding-after --repeats 15 --report ../recording-encoding-after.json
```

The reproduction reports will identify the public archive commits. Their trees
match the original measured inputs. The runner opens no native HWiNFO mapping
and creates no recording file. Focused regression coverage is in
[encoding budget tests](../tests/test_recording_encoding_budget.py), with
[recording boundary](../tests/test_recording_boundary_audit.py) and
[interruption recovery](../tests/test_recording_interruptions.py) tests covering
the surrounding write contract. Current source, native-reader and delivery
qualification remain separate evidence in the [qualification index](qualification.md).
