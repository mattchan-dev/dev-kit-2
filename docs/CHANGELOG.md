# Changelog

Newest first. Each PR adds a file in `changelog.d/` with `kit changelog add`; the runner folds them in here.

## 2026-12-18

- Raise the review loop limit from 3 to 12 rounds

## 2026-12-17

- The Runner no longer posts a new sign-off box on every poll when another comment quotes the box's tag
- Overview fingerprints are written by the Runner at merge time, so open PRs stop conflicting
- Upgrade the kit to release-5: overview fingerprints at merge time and the sign-off box fix
- A PR runs and shows only the feature proofs it touches or names as fixed or added (kit pr --feature); the nightly and release runs still drive every feature
- Owner-only changes now need 1 trusted reviewer tool by default (was 2); set `option owner-only-review-tools 2` to keep the old rule
- Scheduled runs now update the body of their already-open PR through the same step that opens every kit PR, so its preflight list stays complete
- Upgrade the kit from release-5 to release-6
- Scheduled jobs (except the sweep and the audit) and the dashboard service run with the kit main pins in kit.lock (checksum-checked), so a new release or a rollback needs no install on the host; kit host check warns when the launcher is old

## 2026-12-16

- Ask the machine about OS users in one place, so tests pass the same on every host
- kit dashboard prints its address and can open the ThinkPad dashboard from the Mac
- Every problem goes back to the agent: the Runner keeps a To fix list per PR (failed checks, tagged reviewer findings, the Owner's comments), kit pr --watch wakes the agent, kit answer replies, and the loop stops after 3 rounds
- kit pr posts the author's test-drive evidence on the PR
- One-way release-tag door: Gatekeeper tags main after the Owner's yes; ask-first renamed two-way
- The kit now sets every preflight mark it can prove from evidence (kit marks), with 13 habits, a "not used" status, a comment check and a sign-off box that follows the PR body
- The Runner now holds the merge while the Owner's own To fix items are open, or a trusted reviewer's blocker is not ticked by the Owner
- The Runner now proves "Every correction becomes a check": with a fix-proof row it runs the PR's changed tests on main and on the PR

## 2026-12-11

- Every kit command now fails with one plain sentence and the exact command to run, never a Python traceback (wrong OS user, missing files, taken port, missing admin rights); kit dashboard opens the dashboard that already runs; kit host setup skips the first-time checklist once the Gatekeeper App is set up; the dashboard page is a dark card layout (queues, host health, repos and open PRs, logs) that updates live without reloading; kit no longer fails when run as another user from a folder it cannot read
- PR #6 review fixes: auto-merge is opt-in (`option auto-merge on`), needs a trusted reviewer row and never merges a change without the Owner's approval or a counting trusted review; door requests and scheduled reports count only the Owner's, the Agent's and the Gatekeeper's issues and comments; state.json changes go through one locked update so a slow poll cannot wipe a revert or a bot stamp; a kit bug says so, leaves its scrubbed trace in last-error.log and on a non-terminal stderr; every error message is scrubbed; the dashboard listens on 127.0.0.1 by default, refuses framing and bad Content-Length, and its local checks skip proxies; one failing maintenance bot or repo no longer stops the rest
- Scheduled runs (kit runner nightly, release-run, maintenance) that open a PR or a report and merge nothing; kit stats; auto-merge once four conditions hold (owner-only changes never auto-merge); dashboard repo view per PR
- The kit's own tests pass when the Runner's own user runs them: the sandbox no longer shares user names or KIT_* variables with the outer run, the iOS command check uses a stand-in xcrun, and tests that need sudo are reported as skipped where there is none (they still fail on GitHub Actions)
- Upgrade the kit from release-1 to release-4 and record its download source in kit.lock
- Add the ThinkPad Runner host's signing key
- Add read-only Claude peer reviewer row to kit-settings (trusted=no, advisory until tested)
- Dashboard: Open PRs and Logs side by side with a draggable divider, full-height panes, 150-line logs, and kit dashboard opens your browser (--no-open to skip)
- PRs the kit opens itself (upgrade, rollback, revert, scheduled runs) now always carry a complete preflight list

## 2026-12-10

- Doors and peer review (kit door with the command locked in kit-settings, kit peer-review, trusted reviewers); a reviewer's skip agreement is a note, the Owner still ticks; kit host check both ways; PR body preflight list shows plain marks; kit pr finds the Agent's login from KIT_AGENT_GITHUB_TOKEN; macOS launchd logs and cross-user temp folders fixed
- Feature proofs with evidence, flaky tracking and kit app create; review fixes: multi-line secret scrub, safe key writing, evidence allowlist, per-feature proof history, proof-min-runs default 15
