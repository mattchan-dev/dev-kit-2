# Plan: model rows

## Why

PR 1 (docs/plans/skipped-marks.md) gave the Reusable verify driver and Property tests habits rows the kit can run.
Formal model still had no row type, so it could never be applied and PR 1 kept it off the sign-off box. The hotspots
report found the state machines where a model pays off; the most important one is the Runner's own PR lifecycle
(check, To fix rounds, sign-off, certificate, merge, revert), where the Dec 18 bug lived.

## What changes

- **The `model` row kind**: `model "name" run="..."` in kit-settings. It runs like a property row (KIT_EVIDENCE_DIR,
  touched when its row or a file its command names changes, `kit test-drive --feature "name"`), without a seed.
- **`covers=` on model rows**: the source files the model stands for. A PR that changes one of them touches the row
  ("code it models changed"), so the model runs on that PR. Only model rows take it (the quick check says so, and that
  each file exists); feature rows keep no files option. "runner pr lifecycle" covers `src/kit/runner.py`,
  `src/kit/tofix.py` and `src/kit/preflight.py`, the kit modules the model imports, and a test keeps the two in step.
- **Formal model mark**: applied when a model row ran on the checked commit and passed; skipped when one failed or the
  Runner has yet to run main's model rows; otherwise not used, with the "consider a model row" hint when the PR adds a
  state list. The mark code for property and model rows is now one function.
- **Formal model back on the sign-off box**: `preflight.NO_ROW_HABITS` is gone, so a skip of Formal model reaches the
  Owner like any other skip.
- **Hotspots report**: a state machine is covered by a property or a model row and says "no model row" until a model
  row covers it; parsers count only property rows. The summary counts state machines without a model row.
- **The lifecycle model** `tests/models/pr_lifecycle.py` (row "runner pr lifecycle"): a stdlib, breadth-first,
  explicit-state model check. It explores every order of poll, push, approve, tick, answer, merge and main moving on,
  within small bounds (two pushes, one move of main, a round limit of two), merging states whose futures are equal.
  It is a model of the merge gate's rules, not the real merge path: its gate follows `runner.merge`'s refusals in order
  and its To fix list follows `runner.to_fix_state`, built from the kit's own helpers (`tofix.collect`,
  `tofix.merge_blockers`, `runner.owner_approved`, `runner.earlier_reviews`, `preflight.cleared`); git, certificates,
  GitHub and the reviewer are stood in for. Like `runner.poll`, it never polls a merged PR; a test shows that a Runner
  that did would merge twice.
  Invariants: nothing merges without a passing check for the current head and main tip; nothing merges with an open
  blocker or a waiting sign-off line; nothing merges twice; a new push needs a new approval; a failed check never drops
  open review items; auto-revert never has work; the loop ends (at the round limit the Agent owes nothing, and every
  state whose check passed or has not run can still merge). `--old-carry` runs the To fix list as it was before Dec 18
  and finds that bug in three steps.
- **A test-harness race**: the parallel test runner (from main) forks its workers after the harness made its build
  folder, so on Linux two workers built kit.pyz into one folder at once and broke each other's build; the Runner's first
  check of this PR failed on it. The harness now builds kit.pyz once per process (a fraction of a second each), and a
  test forks six builders at once.
- **Feature proof** "model rows" (tests/proofs/model_row.py, on the verify driver): a project with an order status and
  a model row; the report names the row and the Runner writes Formal model applied.

## Not in this PR

- Models for the other state machines the report lists (the host handover state).
- Property rows for more of the parsers the report lists.
- Pulling `runner.merge`'s decision into one pure function that both the Runner and the model call, so the model checks
  the real gate rather than a copy of its order. Until then a change to the gate runs the model through `covers=`, and
  the model catches a gate that breaks a rule only where it follows the changed code.

## Done when

- `tests/test_model_rows.py`: the row kind runs and is touched, Formal model skips reach the box, the report counts model
  rows, the lifecycle model holds, and each of approval, cleared, certified and carry breaks when the gate drops the
  check it stands for.
- `kit test-drive` runs the "runner pr lifecycle" model row and the "model rows" feature proof.
