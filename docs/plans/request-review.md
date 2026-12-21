# Ask for a review on a PR that skip-review exempts

Asked by the Owner on Dec 21, 2026, right after `skip-review` shipped in release-10: "I can still request an optional review right?"

## Change

- The Owner comments `request-review` on a PR (the whole comment, case and spaces aside, from the Owner's own account and never edited). A PR that `skip-review` would exempt then gets the usual peer review from the next poll on, for that head and every later one.
- The review counts like any other: its findings land on the To fix list, a trusted blocker holds the merge, the sign-off box shows the rounds, and the kit marks Peer review from that review.
- The comment is not a To fix item, like `owner-override:`.
- The Runner keeps the skip scope in the stored check record and applies the request on each poll and in `kit merge` (`runner.with_review_request`), so `kit merge` cannot merge past a requested review.
- The "Not run" review comment says how to ask for one.
- A PR that is reviewed anyway is unchanged by the comment.

## Not doing

- A label instead of a comment: anyone with triage rights can add a label, while a comment's author and edit history show it came from the Owner.
- Taking a request back: tick the review's items, or override the review, as for any PR.

## Feature proof

The existing "skip review" row covers it: tests/proofs/skip_review.py now also shows a `request-review` PR reviewed and held by its blocker, so no new owner-only row.

## Done when

tests/test_skip_review.py: only the Owner's unedited comment of exactly `request-review` counts; after it, a skipped PR is reviewed, its blocker is on the To fix list and holds the merge, the request is not an item, and Peer review is marked applied.
