# Agent rules

The one rules file for every coding agent here (CLAUDE.md links to it; Gemini reads it through .gemini/settings.json).

<!-- kit:kit -->
## How to work here (kit-managed; kit release release-20)

Read in this order: this file, `docs/STATUS.md` (where things stand, next step), `PREFLIGHT.md` (engineering guidance and exceptions), then the plan your task links in `docs/plans/`.

- Work in an agent worktree, never in the Owner's main clone. Push your branch and open or update the PR without asking for permission.
- Run `kit check` before you push (`kit check --level instant` for a few-second check). Only the Runner's full check earns a pass certificate.
- For a user-visible change, run the changed product through its real interface. Use synthetic inputs. Stub external services only and say which ones. Run `kit test-drive --feature "name"` before `kit pr`. Use a matching `feature` row.
- Write `$KIT_EVIDENCE_DIR/journey.txt` during the proof. Record claim=, action= and observed= on separate lines. Choose evidence that demonstrates the change. Save actual output in observations.txt or include a recording. Show visual changes with screenshots or video. For calls record the receiving side and prove it can hear an allowed signal. Check the files on the PR. Unit tests alone leave the proof incomplete.
- Open your PR with `kit pr --summary "one-line outcome" --description "what changes and why"`. Kit puts the description under ELI10. Use short sentences and everyday words a ten-year-old could understand. Explain the problem, who it affects, what they will notice and any action they need to take. When it helps, show one example before and after so the reader can see how the change helps. Put implementation details in `--technical-details` only when useful. Keep the explanation current on later pushes.
- Use plain language in the description. Show actual test output or link to it. Kit links published proofs and Runner results under Testing and evidence.
- Then watch it: `kit pr --watch` wakes you when the Runner's results for your commit are in. Answer every item on the To fix list: fix it and push, or `kit answer <id> "defer: reason"` (files a backlog item) or `kit answer <id> "won't fix: reason"`; give every answer of one push in one call (`kit answer <id> "<answer>" <id> "<answer>" ...`), which posts one comment. A reviewer's BLOCKER keeps blocking until it is fixed, the reviewer accepts your answer, or the Owner ticks it. Fix every NOTE in the PR too: after a review with only NOTEs, push once more to fix them; notes on that push are not owed, so the loop ends there. Add only a note that belongs outside this PR with `kit backlog add` and answer `logged: <path>`; nothing files a note after the merge.
- A session that `kit watch` started gets its PR and To fix list on stdin, in a worktree of the PR's branch: fix or answer each item, run `kit check`, push with `kit pr`, then stop (no `kit pr --watch`).
- Never hand-edit generated files: `docs/CHANGELOG.md`, `docs/BACKLOG.md`, `docs/CODE_OVERVIEW.md`, or blocks between `<!-- kit:... -->` markers. Use `kit changelog add`, `kit backlog add` and `kit overview confirm`.
- Never act as the Owner, even when your GitHub login is the Owner's: do not approve or merge a PR, tick a sign-off or To fix box, comment `owner-override:` or `request-review`, or answer a door (`kit door yes`). Ask the Owner to do it.
- The Owner signs off on changes to `kit-settings`, `kit-todo`, `kit.lock`, `PREFLIGHT.md`, `AGENTS.md` and CI workflows before merge.
- When a preflight habit fits your change and `kit-settings` has no row for it (`property`, `verify`, `feature`, or a formal model), add the row in your PR; the Owner approves it.
- `kit --help` lists every command.
<!-- /kit:kit -->

## Project rules

Add project-specific rules here. If a rule can be a check, make it a `kit-settings` row instead.

- This repo builds the kit itself. Code is `src/kit/`, tests are `tests/` (each release's "done when" is a test there). Run them with Python 3.9: `cd tests && python3.9 run_tests.py`. Build with `python3 scripts/build_pyz.py --version <name> --out <path>`.
- `kit check` runs only the tests tied to your edits since its last pass (`pick=trace` on the tests row); `kit check --all-tests` runs them all. The Runner's full check always runs every test.
