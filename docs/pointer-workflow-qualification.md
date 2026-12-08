# Pointer resize transaction qualification

A pointer resize now remains a preview until mouse release. Settings dialogs, keyboard navigation, a new pointer gesture, loss of focus, terminal-size changes, and shutdown cancel the preview and restore the preceding layout. An unrelated save during the drag keeps its new watch events and other state while writing the preceding geometry. Cancelling that drag therefore leaves no abandoned resize on disk.

This applies to card/history plot heights, chart/readout splits, Cards/Recent column widths, and Dashboard row/column splits. Ordinary release still commits the visible adjustment. Clicking a height handle without moving it uses the effective default safely, without creating a per-reading override. Losing focus also resets both double-click trackers, so a click after returning cannot complete an earlier pin or removal gesture.

## Actual terminal witness

The [retained report](evidence/pointer-transactions-15231c8.json) records **19 frames** from a short POSIX pseudo-terminal session through the ordinary parser and `TUIApp.run()` loop. The fixture publishes synthetic readings and generates one fresh threshold event on request. It does not access live HWiNFO.

The driver sends actual SGR mouse press/move/release sequences and focus reports, and changes the PTY window size from 120×40 to 40×10 and back. The captured steps verify:

- Opening F3 during a height drag cancels the preview; further held-button movement inside the settings dialog does not change the hidden card.
- A new threshold event is saved while a resize remains active, but its uncommitted height is absent from the saved configuration.
- Focus-out restores the earlier height; focus-in permits a fresh gesture.
- A physical terminal resize cancels coordinates from the previous layout; a late mouse release does not commit them.
- After returning to the full layout, an ordinary press/move/release commits the new three-row plot height and retains the saved event.

The source marker remains visible in each witness frame. The process exits with status 0, restores the original POSIX terminal settings, and produces no traceback. These checks establish the described synthetic POSIX interactions, not native Windows mouse behavior, live hardware access, endurance, or performance.

## Reproduce

```sh
PYTHONDONTWRITEBYTECODE=1 python3 scripts/qualify_pointer_transactions.py --output /tmp/hwinfo-pointer-transactions.json
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_drag_transactions.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_pointer_resize.py' -v
```

The standard-library harness uses temporary state, bounded waits, a synthetic provider, and a failing exit status if an expected interaction or persisted result is not reached. `--root PATH` can test a separate checkout. Its report retains the input-step names, actual cell grids, source-module SHA-256 hashes, harness hash, Python/platform details, and cleanup result.

The retained run used clean source checkpoint `15231c8d221214cf11a5e966126c6122fc6f7dc5`, tree `2fb5c40a7537726fba1f491c56387ad47ae8a694`. Its [public source snapshot](https://github.com/techrote/HWiNFOterm/commit/e840d410988639a91b0c2a99fbe73d4892a91c14) has that identical complete tree, verified before publication. Fetch `qualification/checkpoints-20261208` and use the current harness with `--root` pointing to that exact checkout to reproduce the application input. Original and public identities are retained in the [qualification source mapping](evidence/source-checkpoints.json).

Focused regressions cover all seven resize geometries, saved and implicit heights, unchanged clicks, committed releases, background saves, Escape/focus cancellation, dialog and header interruptions, terminal sizes below the supported minimum, late releases, EOF/Ctrl+C/KeyboardInterrupt cleanup, and double-click boundaries across focus changes.
