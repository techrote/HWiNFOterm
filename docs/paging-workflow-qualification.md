# Keyboard paging and visible action targets

The [retained report](evidence/page-workflows-91e71d7.json) records **458
input/frame checkpoints** through the ordinary application loop and real POSIX
pseudo-terminals. Both terminal sessions exited with status 0 and restored their
original terminal modes. This is a short interaction witness, using synthetic
data; it makes no native Windows, live HWiNFO, performance or endurance claim.

## Problem and resulting behavior

Previously, PageDown could move a 40×10 Sensors viewport from the first reading
to a later reading while the selected action target remained off-screen. Enter
then opened the old reading's history. Cards and Recent shared the viewport-only
page path.

Keyboard pages now move selection with the visible viewport. List pages use the
actual row capacity. Grids account for each column's card heights so that neither
forward nor backward paging skips a saved slot. Deliberate wheel browsing keeps
its independent scrolling behavior.

## Exercised workflows

The fixture has 40 saved slots, one absent reading, three grid columns and chart
heights of one or eight rows. Each initial terminal size—40×10 and 100×24—runs
the following checks:

- Sensors PageDown selects the reading reached by the measured visible page;
  Enter opens that same reading's History.
- Cards and Recent visit every slot while paging in both directions, with full
  and hidden headers. Every keyboard action target remains among the rendered
  controls, including the missing saved slot.
- Enter edits the selected visible card or opens the selected visible reading's
  history. Cancel returns from a card draft without replacing its assignment.
- A physical grow or shrink preserves the selected reading in the new viewport;
  the next page uses that viewport.
- Every recorded frame keeps its pointer regions inside the terminal and keeps
  the synthetic source identity visible.

The parent waits for the input event to be processed before accepting its next
frame. A periodic redraw therefore cannot masquerade as completion of a command.
The report retains selection, visible control identities, input counters and
frame geometry at every checkpoint. Constant fixture identities are stored once.

## Exact source and reproduction

The clean measured source is local `91e71d7f17931afcff1384136a11a9822e138339`,
tree `487c54b2621cccfefa14469eb169d7c8bfefd1f0`. Its public archive
[`e4f4330febfa`](https://github.com/techrote/HWiNFOterm/commit/e4f4330febfa175e9d28a9c936d024b87b2f2ef2)
has exactly the same complete tree. The report includes every application module
digest and the harness digest. Later changes are checked separately by CI.

```console
git fetch origin qualification/checkpoints-20261208
git worktree add --detach ../HWiNFOterm-paging e4f4330febfa175e9d28a9c936d024b87b2f2ef2
cd ../HWiNFOterm-paging
python scripts/qualify_page_workflows.py --output paging-workflows.json
```

The reproduction names the public commit instead of the original local commit.
Direct workflow regressions also cover Insert, watch/event pages, focused
Dashboard lists and wheel scrolling in
[test_page_selection.py](../tests/test_page_selection.py).
