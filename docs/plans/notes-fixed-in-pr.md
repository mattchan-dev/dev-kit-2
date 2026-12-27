# Reviewer notes are fixed in the PR, not filed in the backlog

Asked by the Owner on Dec 26, 2026. Every PR left a few small reviewer notes, and each one became a backlog ticket: 37 open tickets, and 39 more waiting in the Gatekeeper's notes PR. About half of those notes asked for no change at all. The Owner chose: fix notes in the PR that raised them, keep no list of leftovers, and do it in one PR.

## Why the pile grew

- The reviewer had three tags (`BLOCKER`, `SHOULD-FIX`, `NOTE`), so every remark ("fine as is", "I could not check this", praise) became a `NOTE`.
- A note was never owed. A review with only notes ended the loop, the Runner kept every unanswered note at merge, and the nightly run opened a Gatekeeper PR with one ticket per note.

## Change

- Reviewer instructions: a tagged line asks for a change. What is fine, what the reviewer could not check, praise and reminders for the Owner are plain sentences with no tag.
- A note is owed like any other item. The agent fixes it (`fixed in <sha>`), declines it (`won't fix: <reason>`), or files one that belongs outside the PR with `kit backlog add` (`logged: <path>`).
- The tidy-up round: the first head whose finished review has only notes (no blocker, should-fix or challenge). The Runner keeps that head per PR. The agent fixes those notes in one more push.
- On every later head of that PR, notes are shown with `not owed: the tidy-up push is done` and are not counted in "Open for the agent", so they wake nobody. A blocker or should-fix on such a head keeps the loop going as before.
- Notes are not owed past the round limit (`not owed: round limit reached`), so only blockers, should-fix, checks and Owner items can stop the loop for the Owner. They are not owed on a PR the Agent did not write (a Gatekeeper or Owner PR), since no agent session follows it.
- Nothing keeps a note after the merge: the Runner's `review_notes` state, the nightly Gatekeeper PR (branch `kit/review-notes`) and the one-ticket-per-note files are removed. An open notes PR from an older kit is closed by the Owner.
- The agent's rules line in AGENTS.md and the `kit watch` prompt say the same.

## This changes an Owner rule

Dec 19 rule: a round with only notes ends the loop. New rule: a round with only notes gets one tidy-up push, and the loop ends on the next round that has only notes. The mixed-round rule (fix the notes along with the other items) stays.

## Considered and dropped

- One running list of leftover notes (a GitHub issue) that agents fix in passing. The Owner pointed out that it only moves the pile.
- Dropping leftover notes at merge with no tidy-up push. Simplest, but those notes are never fixed.

## Backlog cleanup in the same PR

Sorted against main on Dec 26. Five tickets that main already covers are marked done (B-008, B-010, B-011, B-012, B-020), and two that this change makes moot (B-017, B-019). Four advice tickets are removed (B-021, B-022, B-023, B-027). B-006 and B-007 are folded into B-004, and B-034 into B-035. Of the 19 notes in the notes PR that ask for a real change, 18 are fixed in this PR; one needs a real Codex session on a host and is a ticket. The other 20 are dropped. The Owner then decided the three tickets left for them: B-031 is done here (the review guide is owner-only), B-033 gets its rule here and the six files that still call git directly move in the next PR, and B-026 is closed with no change.

## Also updated

- README.md, docs/HOW_IT_WORKS.md (step 6), docs/setup/doors-and-review.md (Peer review).
- docs/GLOSSARY.md: "notes fixed in the PR".
- The lifecycle model (tests/models/pr_lifecycle.py): a note finding, the tidy-up head, round limit 3, and the invariant `tidy-once`.
- The `to fix list` property row: a note's not-owed reason reads back, and the open ids are what the agent owes.

## Feature proof (owner-only row, needs the Owner's yes)

`feature "notes fixed in the PR" proof="python3 tests/proofs/notes_fixed_in_pr.py" suite=src`. A sandbox with a fake GitHub, a real Runner and a trusted stand-in reviewer. A review with only a note shows 1 open for the agent; the agent fixes it and pushes; the review of that push raises a new note, shown as not owed with 0 open; the PR merges on the Owner's approval; the nightly run opens no PR about notes and main has no note tickets.

## Done when

- tests/test_agent_wake.py: only notes makes a tidy-up round and a mixed or clean review does not; notes are owed before and on the tidy-up round and spare after it, at the round limit and on a PR the Agent did not write; a list with only spare notes wakes nobody and owed notes start a session; in a sandbox, the tidy-up push, a blocker on it, and no notes PR from the nightly run.
- tests/test_review_loop.py and tests/test_skipped_marks.py: open counts include owed notes and leave out spare ones.
- tests/test_model_rows.py: the model holds, and `tidy-once` breaks when notes stay owed on every head.

## When it takes effect

The Runner judges with the kit that kit.lock pins on main, so the new loop starts for a project once it pins the release that has this change. Until then that project's PRs follow the old rule.
