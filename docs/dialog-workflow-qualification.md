# Dialog keyboard qualification

Long sensor queries now remain intact in the sensor filter and card picker. Both editors accept the shared 4,096-character query bound; an insertion that would exceed the bound is rejected in full. This prevents a shortened sensor key from matching and assigning a different reading. Command search retains its smaller 128-character bound. Search fields show the editing end with an explicit leading omission marker, preserving the final characters that distinguish similar keys.

Dialogs reserve the final terminal row for validation feedback and contextual keys. Settings and watch errors remain visible at 40×10, with the source marker retained at the top even when the normal header is hidden. Invalid watch fields receive focus so they can be cleared and corrected immediately. The card-removal button no longer overwrites the assignment hint.

Command and card pickers support arrows, Home/End, and PageUp/PageDown. Page jumps use the number of visible candidates. Help and Source also page by their rendered text capacity: the minimum terminal shows three text lines, so a six-line jump would have skipped part of the guide.

## Recorded terminal workflows

The [retained report](evidence/dialog-workflows-69b90c5.json) contains **58 actual rendered frames** from two short POSIX pseudo-terminal sessions, one at 40×10 and one at 100×30. The driver sends keyboard and bracketed-paste input through the ordinary terminal parser and `TUIApp.run()` loop. It copies the cell grid only after the ordinary renderer writes the frame.

Each session uses 100 synthetic readings, including two valid 128-character sensor keys sharing their first 127 characters. The 29 workflow steps per session cover:

- Pasting the full key of the second reading, seeing its distinguishing suffix, and assigning the intended card.
- Applying and saving the complete catalog filter, then checking that the card assignment and filter remain exact in the saved configuration.
- Entering an invalid freshness timeout, seeing the validation message, correcting the field, and applying the settings.
- Entering an invalid watch trigger, seeing the focused error, correcting and saving the watch, and cancelling a second invalid draft with hidden chrome.
- Opening the command palette, reaching its first/last command and next page, searching for Help, and reading its page/end/home positions.
- Navigating the full card candidate list with boundary/page keys and cancelling without changing the saved assignment.

| Terminal size | Captured steps | Exit code | POSIX terminal settings restored | Source marker and pointer bounds |
| --- | ---: | ---: | --- | --- |
| 40×10 | 29 | 0 | Yes | Checked at every step |
| 100×30 | 29 | 0 | Yes | Checked at every step |

The sessions finish with the requested card, complete filter, corrected timeout, and exactly one saved watch. Both exit without a traceback. All source data is synthetic. This is a keyboard interaction witness; it does not establish native Windows input, access to an actual HWiNFO mapping, endurance, or performance.

## Reproduce

From a source checkout on a POSIX system:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 scripts/qualify_dialog_workflows.py --output /tmp/hwinfo-dialog-workflows.json
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_dialog_*.py' -v
```

The standard-library harness uses temporary application state, bounded waits, a synthetic reader, and a failing exit status if a required frame or final configuration is not reached. `--root PATH` can select a separate source checkout while retaining the same harness.

The retained run used clean source checkpoint `69b90c563b9b3c4de06cb11c9dcc773aa9332891`, tree `d05fc555baa4a545a735f58c94b345a0c56a46e9`. Its [public source snapshot](https://github.com/techrote/HWiNFOterm/commit/9d28a3881c0944c13c8e68e2b3b6aa847b74667c) has that identical complete tree, verified before publication. Fetch `qualification/checkpoints-20261208` to obtain the exact application input; use the current harness with `--root` pointing to that checkout. The report records every Python module's SHA-256, the harness SHA-256, Python/platform details, input-step names, and captured cell rows. Original and public identities are retained in the [qualification source mapping](evidence/source-checkpoints.json).

Focused tests additionally cover the exact query limit, rejection of an oversized paste as a whole, Unicode display width and combining characters, persisted query round trips, numeric field focus, save-error visibility, empty candidate lists, resize-dependent page sizes, and page-by-page coverage of narrow Help/Source text.
