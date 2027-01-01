# Changelog

Newest first. Each PR adds a file in `changelog.d/` with `kit changelog add`; the runner folds them in here.

## 2027-01-01

- Show current Runner results, recover missing review screenshots and name failing nightly proofs

## 2026-12-31

- Kit stops a publishing retry if the checksum file on GitHub disagrees with the release archive.
- Reviewers see the latest test checklist before they review a PR.
- The handoff points to current PRs, test results and release reports.
- Show pending checks and unresolved findings before PR approval
- Skip repeat nightly checks after a clean run and check every project weekly
- Register a Kit-ready project on the Runners without editing any existing project
- See how Kit runs a proof and where each part runs in two README illustrations.
- Feature proofs now match a claim to recorded output from the same run. Projects choose how to demonstrate it. Missing evidence stays open for Owner sign-off.
- Kit allows 12 review rounds by default. Existing project limits still apply.

## 2026-12-30

- Kit publishes reviews against the live target branch and shows how to verify automatic release downloads.
- Run GitHub macOS tests on demand and keep Linux checks automatic on PRs and main

## 2026-12-29

- Reviewers can pick up earlier decisions after a restart, so authors can avoid explaining the same fix again.
- Keep Mac updates from rolling back when a healthy dashboard restarts after a Kit version change.
- Show PR evidence and exceptions, check new comments by default and distinguish properties from feature proofs.

## 2026-12-28

- Upgrade the project to Kit 14
- Show which GitHub Apps can bypass main protection and use the installed Kit during host setup from any folder.
- Let reviewers reconsider evidence on automatic Kit upgrades without reopening unrelated questions.
- Keep a warning about missing GitHub push history from interrupting automatic Kit updates.

## 2026-12-27

- Every git call the kit makes, except the Runner user's own fetch, goes through gitutil, so running git as another user covers them; a secret scan whose git fails now stops instead of passing; kit github protect reads tag patterns one way and stops when the default branch is unknown
- Merge ready PRs while other checks run, explain changes with evidence and focus follow-up reviews.
- Check advisory reviewer readiness automatically without manual host commands
- Move to dev-kit release-13 for faster merges and clearer PR reviews
- Approve one verified release for enrolled projects and Runner hosts

## 2026-12-26

- Make kit install move existing docs into the 2.0 layout instead of overwriting them
- Let a project run the quick check only on the Runner, tell agents never to act as the Owner, and fix the last review findings on kit install
- Upgrade the kit from release-11 to release-12
- 18 small notes from older reviews are fixed, and changing the review guide needs the Owner's yes
- kit github protect changes nothing when it cannot read a ruleset, and always covers main
- Release tests run in parallel and show on the dashboard
- Reviewer notes are fixed in the PR that raised them, with one tidy-up push, and no longer filed in the backlog by themselves
- The nightly run no longer reports a failure for a missing PR checklist

## 2026-12-23

- Use OpenAI Codex for dev-kit-2 peer review
- Use Codex by default for new reviewer and PR follow-up setups

## 2026-12-21

- PRs that change only folders named by a skip-review row (experiments, say) get no peer review and merge on the Owner's approval
- The Owner can ask for a review on a PR that skip-review exempts by commenting request-review
- Upgrade the kit from release-9 to release-11

## 2026-12-20

- One command sets up a new machine or project: kit setup, setup status, a feature tour, and sudo kit host update-launcher after a release
- Add dev-kit-2's own review guide (docs/REVIEW.md) from lessons learned, and plan suggested guide updates
- The kit suggests review guide points from repeated review findings in one issue; only points the Owner ticks reach the guide, through a Gatekeeper PR
- A feature row new in a PR gets Feature proof from the author's posted test-drive, checked by the Runner without re-running it; the line says why when it does not count, and the reviewer checks the new row's proof
- Move dev-kit-2 to kit release-9 (one-command setup, review guide suggestions, the Runner judging the author's proof of a new feature row)

## 2026-12-19

- Test kit builds no longer fail when parallel test workers build the same kit.pyz at once
- Model rows: Formal model can now be applied, and a model of the Runner's PR lifecycle checks the merge gate's rules
- A standby Runner host's dashboard shows the active host's live PRs, and dead queue runs whose pid came back no longer show as running
- Upgrade the kit from release-7 to release-8: agent wakes on To fix, trusted reviewer agreement, parallel full checks, hotspots and verify driver, property and model rows, publish on tag, standby dashboard
- Answer review items in one comment per push and link the sign-off box
- kit check on the agent's machine runs only the tests tied to its edits (pick=trace); the Runner still runs every test
- Peer reviewers get the project's review guide (option review-guide <path>), read from main, never from the PR

## 2026-12-18

- Raise the review loop limit from 3 to 12 rounds
- New docs/HOW_IT_WORKS.md: a plain-language tour of the kit, with software and hardware examples
- PREFLIGHT.md is one line per habit; the kit's marks and hints say how each mark is set, including the design line when there is no plan and why a new prose rule cannot be a check
- Show how many review rounds ran in the sign-off box
- Publish kit.pyz automatically when the release door tags a release
- Upgrade the kit from release-6 to release-7
- Run 2-3 full checks at once per host and the tests in parallel
- Hotspots report, a shared verify driver and property rows for the always-skipped habits; a failed check keeps open review items
- Agents start on their own when a PR's To fix list gets new items (kit watch install); the agent can settle a reviewer's blocker by a reason the reviewer accepts, and the Owner can override a blocking review for one head; the Runner re-tests a reviewer tool after it updates; kit pr --title renames an open PR; stale proof evidence is replaced; an update without --summary keeps the PR's first line; the reviewer sees every answer the agent posted

## 2026-12-17

- The Runner no longer posts a new sign-off box on every poll when another comment quotes the box's tag
- Overview fingerprints are written by the Runner at merge time, so open PRs stop conflicting
- Upgrade the kit to release-5: overview fingerprints at merge time and the sign-off box fix
- A PR runs and shows only the feature proofs it touches or names as fixed or added (kit pr --feature); the nightly and release runs still drive every feature
- Owner-only changes now need 1 trusted reviewer tool by default (was 2); set `option owner-only-review-tools 2` to keep the old rule
- Scheduled runs now update the body of their already-open PR through the same step that opens every kit PR, so its preflight list stays complete
- Upgrade the kit from release-5 to release-6
- Scheduled jobs (except the sweep and the audit) and the dashboard service run with the kit main pins in kit.lock (checksum-checked), so a new release or a rollback needs no install on the host; kit host check warns when the launcher is old
- Dashboard: a PR that does not merge onto main shows as needing an update from main, not failed; a standby host says it is not the active Runner and how old its data is
- Dashboard: a standby host says its repo data is old and from when, and the last poll shows checked and merged as counts
- Fix the dashboard open anywhere proof on Linux Runner hosts: don't rely on stdout/stderr order
- kit pr titles a new PR from its summary, and its changelog and fingerprint commits always name the Agent
- kit refuses a KIT_FAKE_OS_USERS file it does not own or others can write, and a broken fake user (missing or bad uid, gid or home) is a plain error
- Runner hosts follow kit.lock only from the newest main commit the gate let through (a certified merge or an Owner override), and never hand over to a kit from before this rule; a pin pushed past the gate is ignored and the job log says so
- The dashboard's host card shows which Runner host last polled and how long ago, red past five poll intervals with what to check; each repo row shows its own poll age

## 2026-12-16

- Ask the machine about OS users in one place, so tests pass the same on every host
- kit dashboard prints its address and can open the ThinkPad dashboard from the Mac
- Every problem goes back to the agent: the Runner keeps a To fix list per PR (failed checks, tagged reviewer findings, the Owner's comments), kit pr --watch wakes the agent, kit answer replies, and the loop stops after 3 rounds
- kit pr posts the author's test-drive evidence on the PR
- One-way release-tag door: Gatekeeper tags main after the Owner's yes; ask-first renamed two-way
- The kit now sets every preflight mark it can prove from evidence (kit marks), with 13 habits, a "not used" status, a comment check and a sign-off box that follows the PR body
- The Runner now holds the merge while the Owner's own To fix items are open, or a trusted reviewer's blocker is not ticked by the Owner
- The Runner now proves "Every correction becomes a check": with a fix-proof row it runs the PR's changed tests on main and on the PR
- Dashboard answers at once while slow host checks (simctl) refresh in the background
- Dashboard log tails never start with a cut-off line; kit dashboard --help says how --serve and --no-open differ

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
- kit check reuses a project check's pass when nothing it depends on changed (same files, settings, kit, Python, tool variables and tools), so checking the same code twice skips the second run; any edit runs every check again; --no-cache, KIT_NO_CACHE=1 or cache=no on a check row run fresh; the Runner, CI and failures never use or fill the cache. Existing projects whose checks depend on git-ignored files (packages in .venv or node_modules) should add cache=no to those check rows, and so should checks that use packages installed outside the repo (pip install --user, global npm, Homebrew), since the cache does not see those installs

## 2026-12-10

- Doors and peer review (kit door with the command locked in kit-settings, kit peer-review, trusted reviewers); a reviewer's skip agreement is a note, the Owner still ticks; kit host check both ways; PR body preflight list shows plain marks; kit pr finds the Agent's login from KIT_AGENT_GITHUB_TOKEN; macOS launchd logs and cross-user temp folders fixed
- Feature proofs with evidence, flaky tracking and kit app create; review fixes: multi-line secret scrub, safe key writing, evidence allowlist, per-feature proof history, proof-min-runs default 15
