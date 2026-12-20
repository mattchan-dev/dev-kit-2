# Review guide from lessons learned, and suggested updates

Asked by the Owner on Dec 20, 2026: write dev-kit-2 a review guide from lessons learned, and have the kit regularly suggest updates to a project's guide from new lessons. Suggestions only: the kit never changes a guide on its own.

## Part 1: dev-kit-2's own guide

- docs/REVIEW.md (added in this PR): 20 points in 6 groups, each from problems found in past reviews. Sources: the last review and To fix comment on PRs 30 to 66 (34 blocker and should-fix findings), the backlog, and earlier review notes.
- It turns on with `option review-guide docs/REVIEW.md` in kit-settings (owner-only). That line only works once a release with PR 63 is pinned on main, so:
  - Now: one small PR adds docs/REVIEW.md (it changes nothing yet).
  - After the release with PR 63 is pinned: a one-line kit-settings PR turns it on.

## Part 2: suggested guide updates

### What counts as a lesson

At merge, the Runner already keeps unanswered reviewer notes for the backlog (state `review_notes`). Next to it, it would keep every BLOCKER and SHOULD-FIX finding from the PR's counting or advisory reviews, plus the Owner's own To fix comments, with the PR number and how each ended (fixed, deferred, won't fix, Owner tick). These go in state `review_lessons`, never in the repo.

### When it suggests

A new nightly step, only when the project names a guide (`option review-guide`) and has a reviewer row. It runs at most once a month (`option review-guide-suggest monthly`, or `off`; default monthly), and only when the new lessons show the same problem in at least 3 PRs. The guide stays lean: most runs should suggest nothing.

### How it suggests

The Runner builds a lessons packet: the current guide from main, the new lessons, and the backlog titles. It runs the first trusted reviewer row on it (else the first row), as the reviewer user, read-only, with a prompt that keeps the guide lean:
- first, sharper wording for points that findings show were missed or misread, or two points merged into one;
- points no lesson has touched in a long time, as candidates to drop (never dropped without the Owner);
- a new point only for a problem seen in 3 or more PRs that no point covers; once the guide has 20 points, a new point must name the point it merges with or replaces;
- at most 3 suggestions a run, and "nothing to suggest" is a good answer;
- each suggestion cites the PRs and finding ids it comes from, in the issue only; the guide itself names no PRs.
The packet is data, as in a review.

### Where the suggestion goes (Owner's choice: an issue)

One GitHub issue, opened by the Gatekeeper and labelled `kit:review-guide`, titled "Review guide suggestions". It holds every open suggestion as one checkbox each, with the PRs and finding ids it cites. A later run updates that same issue (new suggestions added, old unticked ones kept), so there is never more than one open.

- The Owner ticks the suggestions to keep. Nothing changes in the repo on its own. The Runner finds the issue by the Gatekeeper as author plus the label, never by title, and a tick counts only when the Owner's own edit made it, as in the sign-off box.
- On the next nightly, ticked suggestions go to the Agent as one task, the same way kit watch hands it To fix items: the agent session edits the guide, runs kit check and opens a normal PR with kit pr, citing the issue. The Owner approves that PR as usual.
- The Owner can strike out or delete a line to reject it; a rejected suggestion is not offered again. A later suggestion counts as the same one when it cites no finding ids beyond those of a rejected one.
- Closing the issue rejects every unticked suggestion in it and restarts the lesson count; a new issue opens only when new lessons reach the bar again.

## Order

- Part 1 PR (docs/REVIEW.md) can open now, from main.
- Part 2 touches src/kit/review.py and runner.py, so it builds on PR 63's branch and opens after PR 63 merges.
- Turning the guide on (kit-settings line) waits for a release with PR 63 to be pinned.

## Feature proof (owner-only row, needs the Owner's yes)

`feature "review guide suggestions" proof="python3 tests/proofs/review_guide_suggestions.py" suite=src`: a sandbox where 3 PRs merge with repeated findings; the next nightly opens one suggestions issue citing them, nothing changes on main, a second nightly with no new lessons adds nothing, and ticking a box hands that suggestion to a stand-in agent.

## Done when

tests/test_review_guide_suggestions.py:
- findings are kept at merge with their outcome, and notes stay out (they go to the backlog);
- no suggestion run without a guide, without a reviewer row, before the monthly mark, or without a problem seen in 3 PRs;
- at most 3 suggestions a run, and with 20 or more points a new point that names nothing to merge or replace is dropped;
- one issue holds all open suggestions and a later run updates it; ticked items go to the agent as one task and the agent's PR is the only thing that edits the guide; struck or deleted items are not offered again;
- the packet scrubs secrets and the prompt treats it as data.

Also updated: docs/setup/doors-and-review.md, docs/HOW_IT_WORKS.md and the README diagram (one short line each for the new step), the kit-settings template, docs/GLOSSARY.md, a release note.
