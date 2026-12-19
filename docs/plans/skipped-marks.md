# Plan: the habits that were always skipped

## Why

Three preflight habits were skipped on nearly every PR: Reusable verify driver, Property tests and Formal model. The
kit had no verify row, no property rows and no model row type, so each PR either wrote "not used" or asked the Owner to
tick a skip. A sweep of the code ranked where these habits pay off: the text the kit reads back (PR bodies, the To fix
list, the sign-off box, kit-settings) and the status strings it moves through. This is the first of the PRs that follow
from it.

## What changes

- **`kit report hotspots`** (new module `kit/sweep.py`): over all of the target's code, not one PR's added lines, it
  lists parsers (functions that read text the kit did not write: JSON, PR bodies, comments, command output, or named
  parse/serialize/encode/decode), text round trips (a writer and the readers in the same file that share a text
  constant with it) and state machines (a state/status/phase slot that takes three or more string values, two of them
  assigned). Each entry says which `property` row covers it; no state machine has a model row yet. The nightly run
  prints the report and puts its one-line summary in its result line.
- **The reusable verify driver** `tests/verify.py` (with `tests/verify.sh` for the `verify` row): one script built on
  the harness Sandbox that drives the real kit like a user in a scratch repo with a fake GitHub and writes the log a
  user would read. The scripted marks, fix proof and merge gate proofs move onto it, and two new proofs use it
  (hotspots report, review items survive a failed check). `kit verify -- list` names the scenarios.
- **Property rows** in `tests/props/`, stdlib `random` only, seeded from `KIT_SEED`/`KIT_RUNS`, each printing its
  reproduce line: PR-body marks, the To fix list, the sign-off box and settings rows.
- **Fixes the properties found or the Owner saw:**
  - Marks are read only from the PR body's preflight section. A mark pasted or quoted elsewhere (a bullet in the
    summary, a code block holding an old preflight list) no longer adds a mark or a sign-off line.
  - When the Runner's full check fails on a new head (Dec 18: a merge conflict), no review runs on it; the To fix list
    now keeps the reviewer items of the last list (marked "earlier head") instead of showing only the check item.
  - Item text in the To fix list loses its em dashes, so the answer and merge notes after it read back exactly.
  - A habit no row can serve yet (Formal model) never reaches the sign-off box, also on targets with the old habit
    list, where its "not used" is written as a skip.

## Not in this PR

- A model row type and model checks for the state machines the report lists. That PR also takes Formal model out of
  `preflight.NO_ROW_HABITS`, so its skips reach the Owner again.
- Property rows for the other parsers the report lists.
- `option review-rounds` and the loop limit (another thread owns them).

## Done when

- `tests/test_skipped_marks.py`: section-only marks, Formal model off the box on an old list, the Dec 18 case (ten open
  review items and a merge conflict), the sweep's three kinds and its coverage, the driver's scenario list, and each
  property holding for a fixed seed.
- `kit test-drive` runs the four property rows and the moved and new feature proofs.
