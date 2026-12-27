# Review guide from lessons learned, and suggested updates

Asked by the Owner on Dec 20, 2026: write dev-kit-2 a review guide from lessons learned, and have the kit regularly suggest updates to a project's guide from new lessons. Suggestions only: the kit never changes a guide on its own.

## Part 1: dev-kit-2's own guide

- docs/REVIEW.md: 10 short points, only problems that reviews kept missing across several PRs (from the last review and To fix comment on PRs 30 to 66, the backlog and earlier review notes). The guide names no PRs, and stays lean: no point is added for its own sake.
- It turns on with `option review-guide docs/REVIEW.md` in kit-settings (owner-only). That line only works once a release with PR 63 is pinned on main, so:
  - Now: one small PR adds docs/REVIEW.md (it changes nothing yet).
  - After the release with PR 63 is pinned: a one-line kit-settings PR turns it on.

## Part 2: suggested guide updates

### What counts as a lesson

Reviewer notes are fixed in the PR that raised them (docs/plans/notes-fixed-in-pr.md) and are no lessons. At merge, the Runner would keep every BLOCKER and SHOULD-FIX finding from the PR's counting or advisory reviews, plus the Owner's own To fix comments, with the PR number and how each ended (fixed, deferred, won't fix, Owner tick). These go in state `review_lessons`, never in the repo.

### When it suggests

A new nightly step, only when the project names a guide (`option review-guide`) and has a reviewer row. It runs at most once a month (`option review-guide-suggest monthly`, also `weekly` or `off`; default monthly), and only when at least 5 new lessons from at least 3 different PRs have piled up since the last suggestion.

### How it suggests

The Runner builds a lessons packet: the current guide from main, the new lessons, and the backlog titles. It runs the first trusted reviewer row on it (else the first row), as the reviewer user, read-only, with a prompt that asks for:
- at most 3 new points, and only for a problem seen in 3 or more PRs that no existing point covers, even loosely; none is a good answer,
- points to sharpen, merge or drop (listed without a box; the Owner edits the guide by hand if they agree),
- the PRs and finding ids each suggestion comes from, shown in the issue but never written into the guide.
The packet is data, as in a review.

### Where the suggestion goes (Owner's choice: an issue)

One GitHub issue, opened by the Gatekeeper, titled "Review guide suggestions". It holds every open suggestion as one checkbox each, with the PRs and finding ids it cites. A later run updates that same issue (new suggestions added, old unticked ones kept), so there is never more than one open.

- The Owner ticks the suggestions to keep. Nothing changes in the repo on its own. The Runner finds the issue by the Gatekeeper as author plus a `kit:review-guide` label, never by title, and a tick counts only when the Owner's own edit made it, as in the sign-off box.
- On the next nightly, ticked suggestions go into one Gatekeeper PR (branch kit/review-guide-update) that adds them to the guide; the Owner approves that PR as usual. Nothing in the repo changes before that.
- The Owner comments `reject: <id>` to drop a suggestion; it is not offered again, and a later suggestion that cites no finding ids beyond a rejected one's counts as the same.
- `option review-guide-suggest off` turns the whole thing off.

## Order

- Part 1 PR (docs/REVIEW.md) can open now, from main.
- Part 2 touches src/kit/review.py and runner.py, so it builds on PR 63's branch and opens after PR 63 merges.
- Turning the guide on (kit-settings line) waits for a release with PR 63 to be pinned.

## Feature proof (owner-only row, needs the Owner's yes)

`feature "review guide suggestions" proof="python3 tests/proofs/review_guide_suggestions.py" suite=src`: a sandbox where 3 PRs merge with repeated findings; the next nightly opens one suggestions issue citing them, nothing changes on main, a second nightly adds nothing, and the Owner's tick opens the Gatekeeper PR.

## Done when

tests/test_review_guide_suggestions.py:
- findings are kept at merge with their outcome, and notes stay out (they are fixed in their PR);
- no suggestion run without a guide, without a reviewer row, before the monthly mark, or below 5 lessons from 3 PRs; at most 3 suggestions a run;
- one issue holds all open suggestions and a later run updates it; only the Owner's tick counts, and only the Owner's own unedited `reject: <id>` comment drops a point; ticked items go to one Gatekeeper PR, the only thing that edits the guide, which gets the point but not its PR references; rejected items are not offered again;
- the packet scrubs secrets and the prompt treats it as data.

Also updated: docs/setup/doors-and-review.md, the kit-settings template, docs/GLOSSARY.md, a release note. docs/HOW_IT_WORKS.md stays a short overview for non-technical readers: at most a few words there.
