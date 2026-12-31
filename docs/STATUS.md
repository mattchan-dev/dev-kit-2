# Status

<!-- kit:compliance -->
**Compliant**: the migration to-do list is empty.

Kit release: release-18
<!-- /kit:compliance -->

## Steps done

- Release 1 built: every release 1 command in the plan, the runner and supervisor, signing, pass certificates, `kit merge`, auto-revert, secret guard, queues, check levels, dashboard, overview freshness, generated files, permission audit, `kit upgrade`, `kit host setup` (macOS, Linux, WSL2).
- Two Runner hosts, one active (Owner change, Dec 10, 2026): each host has its own signing key (`host-key.<name>` in `kit.lock`), certificates name their host, the registry lives in `refs/kit/hosts` (compare-and-swap, so two hosts are never active), and `kit host switch <name>` drains the old host's job in flight before handing over. The dashboard has a switch button per host. The first host is the Owner's Mac (active); the WSL2 host joins later with `kit host setup` and `kit host switch`.
- "Done when" tests pass locally on a sandbox with a fake GitHub (`python3 -m unittest discover -s tests`, Python 3.9 and 3.13).
- dev-kit-2 uses its own kit (this install).
- Release 1 merged to `main` (PR #1, Dec 10, 2026) and tagged `release-1`. The `main` ruleset has the kit-gatekeeper App on its bypass list and requires the status check `quick-check` (the job name in `.github/workflows/kit-quick-check.yml`; keep it stable).
- Release 2 built (branch release-2, on `main`): `feature` and `property` rows with proofs, `kit test-drive`, evidence published by the Runner to `refs/kit/evidence/pr-<n>` and shown in a short PR comment (pictures inline, diagrams as Mermaid, logs scrubbed), a failing proof retried once and recorded, proofs advisory until `proof-min-runs` green runs on main or the Owner marks `required=yes`, flaky report (`kit flaky`, dashboard, PR comment), shared verify driver (`verify` row, `kit verify`), property-test seeds, old-code test report (`kit report tests`), iOS helpers (`kit ios simctl/xcodebuild/screenshot/layout`, queue rules for Xcode projects), and (Owner add) `kit app create` (Gatekeeper App by GitHub's manifest flow, key saved 0600 for the gatekeeper user) with `kit host set-app` and docs/setup/github-app.md. Its "done when" passes locally: a planted bug in a required feature turns the PR red and shows in the evidence.

- Release 3 built (branch release-3, on release-2): doors (`door` rows one-way / two-way (first called ask-first), each locking its command with `run=`; `kit door <name>` on a clean tree whose commit is on the target or an open PR's head; the Owner's yes from the "kit: door requests" issue, only the Owner's unedited comments, batch yes for two-way only, one-way yes single-use, issue text scrubbed), fresh-session peer review (`reviewer` rows, read-only starting rows, `kit peer-review --test <tool>` and `--pr`, run as the reviewer user, author session rejected, trust bound to the tested command and tool version, same-user reviews never count, last-line `VERDICT:`, a skip a reviewer agrees with stays on the Owner's box with a note, per-row timeout and isolation, reviews keyed on head and target tip, two tools for owner-only files (now `option owner-only-review-tools N`, default 1)), `kit host check` both ways. How-to: docs/setup/doors-and-review.md. Its "done when" passes locally (`tests/test_doors_review.py`, `tests/test_review_hardening.py`).

- Release 4 built (branch release-4, on release-3): stats in `refs/kit/status` and `kit stats`; dashboard repo view (`kit dashboard --repo-view FILE` regenerates it); scheduled runs `kit runner nightly`, `kit runner release-run`, `kit runner maintenance` (maintenance bots are `maintenance` rows), each opening a PR or an issue and merging nothing; auto-merge per project, opt-in (`option auto-merge on`), with its five conditions (clean audit under two days old, `auto-merge-min-prs` certified PRs since the last revert or override (never under 5), no one-way door slip from a trusted author, empty to-do list, a trusted reviewer row) and never without an approving trusted review, never for owner-only changes. How-to: docs/setup/automation.md. Its "done when" passes locally (`tests/test_automation.py`).

- Release door built (branch feat/release-door; plans docs/plans/release-door.md and docs/plans/two-way-doors.md): the ask-first door kind is now two-way (old rows and `kit door yes ask-first` still work, with a note; no door may be named one-way, two-way or ask-first), and the one-way `release-tag` door. To release: on `main`'s tip run `kit door release-tag` (every habit marked), the Owner answers `kit door yes <id>` in "kit: door requests", run `kit door release-tag` again; `scripts/release_tag.py` checks the tip, runs the tests on Python 3.9, builds kit.pyz twice and posts a tag request; the Runner's Gatekeeper then creates `release-N` once for that yes. Feature proof `release-door` (tests/proofs/release_door.py); "done when" `tests/test_release_door.py`. How-to: docs/setup/doors-and-review.md.

- Publish on tag built (plan docs/plans/publish-on-tag.md): `.github/workflows/kit-release.yml` runs `scripts/publish_release.py` from the default branch on each `release-*` tag (or, started by the Owner by hand, for an existing tag): a read-only build job runs the tag's tests on Python 3.9 and makes two identical builds; the publish job, the only one that can write, runs no code from the tag and checks the sha256 against the tag request the Gatekeeper honoured, then attaches `kit.pyz` and `kit.pyz.sha256` to the GitHub release, never replacing a published kit.pyz. The agent now pushes under its own login (GitHub refused workflow-file pushes sent as `x-access-token`). Feature proof `publish on tag` (tests/proofs/publish_on_tag.py); "done when" `tests/test_publish_release.py`.

- Skipped habits, PR 1 (branch feat/skipped-marks; plan docs/plans/skipped-marks.md): `kit report hotspots` (also in the nightly output), the reusable verify driver `tests/verify.py` (three proofs moved onto it), property rows in `tests/props/`, To fix keeps review items when a new head's check fails, marks read only from the preflight section, Formal model never on the sign-off box.

- Model rows, PR 2 (branch feat/model-rows, PR #57, main merged in; plan docs/plans/model-rows.md): the `model` row kind, Formal model applied when a model row ran and held, the hotspots report counting model rows for state machines, and `tests/models/pr_lifecycle.py`, a model check of the Runner's PR lifecycle (row "runner pr lifecycle"). Formal model skips reach the sign-off box again. Next: property rows for more of the parsers the report lists, and a model for the host handover state.

- Notes fixed in the PR (plan docs/plans/notes-fixed-in-pr.md): the reviewer tags only what should change; a note is owed like any other item; the first review with only notes is the PR's tidy-up round, and notes on later heads are shown as not owed; the Runner keeps no notes at merge and the nightly run opens no notes PR. The backlog was sorted in the same PR.

## Pending (needs the Owner or real infrastructure)

- Release door and publish on tag, required: the Owner adds a GitHub tag ruleset for `release-*` that lets only the kit-gatekeeper App create a release tag and blocks deleting or moving one. A tag push runs the workflow file from the tagged commit, so without the ruleset anyone who can tag a commit of their own can change the check. Optional: immutable releases in the repo settings.
- Publish on tag: once the kit release workflow is on `main`, the Owner publishes release-7 (tagged before the workflow existed) with **Run workflow** in Actions.
- Release door, first use: the Runner judges with the kit.pyz that `kit.lock` pins (release-4 today), which does not tag. The Gatekeeper tags through this door only once `kit.lock` and `kit.pyz` name a kit built from this branch (an Owner change), so the first tag after this merges is the Owner's call (bump the pinned kit first, or tag that one release by hand).

- Owner's Mac as Runner host: `kit host setup` passed (Dec 10, 2026); its key is in `kit.lock` as `host-key.mac`.
- Gatekeeper GitHub App: exists and is on the ruleset bypass list. Fill the `github` row in /etc/kit/host on the Mac with `kit host set-app` (release 2) and run `kit host check`.
- Then on the real sandbox repo: rerun the "done when" list against real GitHub, including `kit merge` through the `dev-kit-2` ruleset with the App on the bypass list, the deploy-key audit, and a fresh session on another platform resuming from AGENTS.md and this file.

- Release 4 on the Mac: the nightly and maintenance launchd jobs after a fresh `kit host setup`, and a first real `kit runner release-run`.
- Release 3 on real tools: confirm the starting reviewer rows (claude, codex, agy flags and session fields) with `kit peer-review --test` on the Mac as the reviewer user; `kit door` against the real doors issue.
- Release 2 on real GitHub: confirm evidence pictures render in a PR comment on the private sandbox (blob links on `refs/kit/evidence/pr-<n>`), and an iOS proof on the Mac with a booted simulator.

## Next step

- Owner: review and merge the release 2 PR (head `mattchantk-agent:release-2`, base `main`).
- Agent: releases 3 and 4 are built on `release-3` and `release-4` (fork only). After the Owner merges release 2: rebase `release-3` onto `main`, open its PR (head `mattchantk-agent:release-3`, base `main`), check its quick check; after that merges, the same for `release-4`.
- After release 4: the 3-day trial on a private project. It touches that project, so it waits for the Owner's yes. Stop before anything that touches the trial project (it needs the Owner's yes).

## Resume here (for any agent picking this up)

- Plan: the Owner's dev-kit 2.0 plan (PLAN.md and APPENDIX.md, "Kit releases"); each release's "done when" is a test in `tests/`.
- Branches: `main` = release 1. `release-2` = PR #3 to `main`. `release-3`, `release-4` stack on it in the fork `mattchantk-agent/dev-kit-2`; rebase each onto the one below after a merge (`git rebase --onto main <old base tip> release-3`).
- With Python 3.9 (`uv python install 3.9`), run `cd tests && python3.9 run_tests.py`. The tests run in parallel against a local fake GitHub. GitHub runs them on Linux for PRs and pushes to `main`. For an extra Mac run, choose **Actions → Kit macOS tests (manual) → Run workflow**.
- Prepare releases with `kit release` on the Mac so the full suite runs there before the Owner receives the approval request.
- Build: `python3 scripts/build_pyz.py --version <name> --out kit.pyz` prints the sha256 for `kit.lock` (reproducible byte for byte). The committed `kit.pyz` stays the released kit until the Owner bumps it.
- Commits: small, authored by the Agent account, no co-author trailers. Push after every step.

## Flaky checks

None flagged.
