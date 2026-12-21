# No peer review for designated experiment folders

Asked by the Owner on Dec 20, 2026, for crochet-robot: PRs that only add or change experiments (for example `mechanical/experiments/`, one dated folder per try at the hug arm) should need no peer review and merge quickly. It applies only to folders the project designates, not to every PR.

## Change

- New kit-settings row (owner-only, like every row): `skip-review in=<folders or globs>`, for example `skip-review  in=mechanical/experiments/`.
- A PR skips peer review when every file it changes, leaving out the kit's own bookkeeping files, matches the `in=` of a `skip-review` row on the target. Bookkeeping: `changelog.d/`, `docs/overview.d/` and the generated files (`docs/CHANGELOG.md`, `docs/BACKLOG.md`, `docs/CODE_OVERVIEW.md`), which `kit changelog add` and `kit overview confirm` write. `docs/overview/` and `docs/backlog/` hold hand-written text and deferred review findings, so a PR that edits them is reviewed. A PR that changes only bookkeeping is reviewed. A PR that changes any owner-only file is always reviewed.
- The Runner decides it once per full check, from kit-settings on the target tip (never the PR's own), and keeps it in the check record, so a PR cannot exempt itself.
- On such a PR the Runner runs no reviewer, posts a review comment saying why, keeps no reviewer items from an earlier head on the To fix list, and the review gate does not hold the merge. The kit marks Peer review "not used" with the reason (also in `kit marks` on the agent's machine), so the sign-off box has no round count; it shows one line saying no peer review ran and which scope covered the PR.
- Nothing else changes: the full check, proofs, the Owner's comments and the Owner's approval (`approver=owner` on the target) still apply. Auto-merge still needs an approving review, so these PRs never auto-merge.
- Settings check: a `skip-review` row needs `in=`; a scope must be a path inside the repo and not the whole repo (`.`, `*`, `**`); a scope that covers an owner-only file or the review guide (`option review-guide`) fails, since those are always reviewed. A refused row exempts nothing.
- An older kit warns that it does not know `skip-review` rows and ignores them, so a project that adds the row before its pinned kit knows it just gets the usual review.

## First take, dropped

A softened review (reviewer told to go light, blockers shown as notes, one round). The Owner asked for no review at all for experiment folders instead.

## Also updated

- docs/setup/doors-and-review.md (Peer review) and docs/HOW_IT_WORKS.md (step 5).
- The commented row in the kit-settings template (src/kit/templates.py).
- docs/GLOSSARY.md: "skip review".
- A changelog.d release note.

## Feature proof (owner-only row, needs the Owner's yes)

`feature "skip review" proof="python3 tests/proofs/skip_review.py" suite=src`. A sandbox with a fake GitHub, a real Runner, a trusted stand-in reviewer that always asks for changes with a blocker, and `skip-review in=app/experiments/` on main. It shows: a PR that changes only that folder gets no review, nothing is open for the agent, the kit marks Peer review not used, and it merges on the Owner's approval; a PR that also changes `app/util.py` is reviewed and held by the blocker. Writes $KIT_EVIDENCE_DIR/skip-review.log.

## Done when

tests/test_skip_review.py:
- which PRs skip review: all files in scope (bookkeeping left out) yes; one file outside, only bookkeeping, an owner-only file, no rows, or a refused row no;
- the settings check refuses a row with no `in=`, a whole-repo scope, a path outside the repo, or a scope over an owner-only file;
- the merge rule needs no review for a skipped PR, and still does for others;
- the Peer review mark is "not used" with the scope, and the review comment says why;
- in a sandbox: an experiment PR with a trusted reviewer that would block merges on the Owner's approval with no review; a PR that also touches a file outside the scope is held; a PR that adds a `skip-review` row for itself is reviewed.
