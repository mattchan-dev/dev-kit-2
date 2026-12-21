# The Runner judges the author's proof of a new feature row

A PR that adds a `feature` row could never get Feature proof ticked: the Runner reads its rows from main, and the new
row is not there yet, so the line stayed "skipped: no feature proof ran" and the Owner ticked it by hand (PR #67).

## Decision (Owner, 2026-12-20)

The Runner does not re-run the new row's proof. It judges the author's posted `kit test-drive`:

- `kit pr` adds one machine-readable line to the author-evidence comment (`<!-- kit:author-summary <base64 JSON> -->`):
  the test-drive's head, whether the tree was dirty, the evidence commit, and each proof's name, result and command.
- On every poll the Runner finds the feature rows the PR's kit-settings adds (`proofs.new_feature_rows`), reads that
  line from the Agent's comment, and counts a row only when the run is fresh for the checked head (an ancestor, clean
  tree, only docs changed since), its evidence commit is set, and the feature passed with exactly the row's command.
- Feature proof is then applied with "author's proof on <commit>, checked by the Runner (not re-run)"; otherwise the
  line says why (no evidence, stale, wrong command, failed), so the sign-off box shows the reason.
- The peer reviewer's prompt asks it to check that a new row's proof really exercises the feature.

## Why it is safe enough

kit-settings is Owner-only, so the Owner sees and approves the new row's command; a PR cannot weaken a row already on
main, because those still come from main and the Runner runs them. The trade-off: the Runner trusts that the author's
run happened as posted. Once the row is on main, the Runner runs it on every PR that touches it and on the nightly run.

## Done when

`tests/test_new_feature_proof.py`: the summary line round-trips, each way a run does not count says why, the marks
apply or skip with the reason, the reviewer prompt names the check, and a sandbox PR that adds a row gets Feature
proof applied from a fresh author run and skipped when the code changed after it.
