# Scripted marks and the review loop

Approved by the Owner in the project thread ("looks good go"); the habit-row lines were approved there later.

## Goal

The kit sets every preflight mark it can prove from evidence. The agent writes only the judgment lines. Every problem goes back to the agent in a loop. Only skippable things reach the Owner.

## Habits: 14 become 13

1. **Plan and design first** merges Design first and Plan first. The kit marks it applied when the PR adds a `docs/plans/*.md` file. With no plan, the agent writes one line on the design and why no plan was needed.
2. **Every correction becomes a check.** The Runner runs the PR's changed or added test files against main. A test that fails on main and passes on the PR proves the fix is covered. A small change to an existing test counts the same as a new one. None found means "not used".
3. **Feature proof with evidence.** Applied when the proofs passed on this commit and the evidence is on the PR. Otherwise the agent says why.
4. **Peer review (fresh session).** The Runner sets it from the review that ran on this commit. It reads main's kit-settings, never the PR's own.
5. **One-way doors** (was Doors). Irreversible decisions only. The kit lists the Owner's yes ids, or says "no one-way door used". Ask-first doors stay in `kit door` but are not part of this habit.
6. **No comments.** A built-in check fails on new code comments in changed files. The mark is its result.
7. **Clean up old patterns.** Judgment. The kit shows lines and files removed as a hint.
8. **Property tests where useful.** Applied when a property row ran on this commit, else "not used".
9. **Formal model for hard state machines.** Applied when a model-check row ran, else "not used". There is no such row type yet.
10. **Reusable verify driver.** Applied when the feature rows ran on this commit, else "not used".
11. **Ban what is easy to misuse.** Judgment. The kit shows new rule rows as a hint.
12. **Keep written rules thin.** Applied when the PR adds no prose rules to AGENTS.md, CLAUDE.md or PREFLIGHT.md. Otherwise the agent says why each one cannot be a check.
13. **Script the chore.** Judgment.

"Not used" is a new status. It is a fact the kit states. It is not a skip, and it stays out of the sign-off box. Only skipped and waived marks, owner-only files and to-do items go to the sign-off box. Old 14-line lists still parse.

"Not used" must not stop agents from thinking about a habit. Habits 8, 9 and 10 say when to add a row: a parser, serializer or encoder gets a property row; a state machine with more than a few states gets a formal model; the third feature proof gets a verify row. When the diff shows one of these and kit-settings has no row for it, `kit marks` and the "not used" reason say "consider a ... row", so the author can add it and a reviewer can raise it. It is a hint, never a mark. The kit-managed AGENTS.md block tells agents to add a missing row in their PR, for the Owner to approve.

## One script: `kit marks`

`kit pr` runs it to preview. The Runner runs it on the checked commit and writes those lines into the PR body, so the agent cannot type over them. Proven marks show as ✅. The Runner recomputes the marks and rebuilds the sign-off box on every poll, so it follows body edits and new reviews. The certificate stays tied to the head commit.

## Review loop

- Every push reruns the GitHub quick check, the Runner's full check and certificate, `kit marks` and the sign-off box, then peer review on the same commit.
- Reviewer findings are tagged blocker, should-fix or note. A finding can challenge any mark.
- The Owner's comments on the PR, or a request-changes review, go back to the agent automatically. Only the Owner's comments and the Gatekeeper's own results count. Everyone else is ignored, because the repo is public.
- The Runner keeps one "To fix" comment per PR, with a box per open item and who raised it.
- `kit pr --watch` waits until the results for its commit are posted, then wakes the agent. The agent fixes each item or answers "won't fix: reason", and pushes again. If that session is gone, a scheduled watcher starts a new agent session with the To fix list.
- Owner items block the merge until they are answered and ticked, or the Owner approves. Reviewer blockers block only when the reviewer row is trusted. The Owner can override any item by ticking it.
- At most 3 rounds (`option review-rounds 3`). Then the loop stops and the sign-off box asks the Owner.
- Each round is a fresh review that sees earlier findings and the agent's answers. A new push still voids the Owner's old approval.

## Owner-only edits (approved)

- PREFLIGHT.md: 13 habits, "not used", the kit sets marks.
- kit-settings: turn on the comment check, `review-rounds 3`.
- AGENTS.md: add the loop step (watch the PR and answer every To fix item), and the line telling agents to add a missing habit row in their PR.
- PREFLIGHT.md: one "when to add a row" line each for habits 8, 9 and 10.

## Delivery

1. Scripted marks: `kit marks`, the habit merge and rename, "not used", the live sign-off box, the Peer review mark from main's settings, the comment check, this plan.
2. Fix proof for habit 2.
3. To fix list, Owner comment routing, `kit pr --watch`, the round limit.
4. Merge gate for blocker findings and Owner items.
