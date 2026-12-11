# Status

<!-- kit:compliance -->
**Compliant**: the migration to-do list is empty.

Kit release: release-1
<!-- /kit:compliance -->

## Steps done

- Release 1 built: every release 1 command in the plan, the runner and supervisor, signing, pass certificates, `kit merge`, auto-revert, secret guard, queues, check levels, dashboard, overview freshness, generated files, permission audit, `kit upgrade`, `kit host setup` (macOS, Linux, WSL2).
- Two Runner hosts, one active (Owner change, Dec 10, 2026): each host has its own signing key (`host-key.<name>` in `kit.lock`), certificates name their host, the registry lives in `refs/kit/hosts` (compare-and-swap, so two hosts are never active), and `kit host switch <name>` drains the old host's job in flight before handing over. The dashboard has a switch button per host. The first host is the Owner's Mac (active); the WSL2 host joins later with `kit host setup` and `kit host switch`.
- "Done when" tests pass locally on a sandbox with a fake GitHub (`python3 -m unittest discover -s tests`, Python 3.9 and 3.13).
- dev-kit-2 uses its own kit (this install).
- Release 1 merged to `main` (PR #1, Dec 10, 2026) and tagged `release-1`. The `main` ruleset has the kit-gatekeeper App on its bypass list and requires the status check `quick-check` (the job name in `.github/workflows/kit-quick-check.yml`; keep it stable).
- Release 2 built (branch release-2, on `main`): `feature` and `property` rows with proofs, `kit test-drive`, evidence published by the Runner to `refs/kit/evidence/pr-<n>` and shown in a short PR comment (pictures inline, diagrams as Mermaid, logs scrubbed), a failing proof retried once and recorded, proofs advisory until `proof-min-runs` green runs on main or the Owner marks `required=yes`, flaky report (`kit flaky`, dashboard, PR comment), shared verify driver (`verify` row, `kit verify`), property-test seeds, old-code test report (`kit report tests`), iOS helpers (`kit ios simctl/xcodebuild/screenshot/layout`, queue rules for Xcode projects), and (Owner add) `kit app create` (Gatekeeper App by GitHub's manifest flow, key saved 0600 for the gatekeeper user) with `kit host set-app` and docs/setup/github-app.md. Its "done when" passes locally: a planted bug in a required feature turns the PR red and shows in the evidence.

- Release 3 built (branch release-3, on release-2): doors (`door` rows one-way / ask-first, each locking its command with `run=`; `kit door <name>` on a clean tree whose commit is on the target or an open PR's head; the Owner's yes from the "kit: door requests" issue, only the Owner's unedited comments, batch yes for ask-first only, one-way yes single-use, issue text scrubbed), fresh-session peer review (`reviewer` rows, read-only starting rows, `kit peer-review --test <tool>` and `--pr`, run as the reviewer user, author session rejected, trust bound to the tested command and tool version, same-user reviews never count, last-line `VERDICT:`, a skip a reviewer agrees with stays on the Owner's box with a note, per-row timeout and isolation, reviews keyed on head and target tip, two tools for owner-only files), `kit host check` both ways. How-to: docs/setup/doors-and-review.md. Its "done when" passes locally (`tests/test_doors_review.py`, `tests/test_review_hardening.py`).

## Pending (needs the Owner or real infrastructure)

- Owner's Mac as Runner host: `kit host setup` passed (Dec 10, 2026); its key is in `kit.lock` as `host-key.mac`.
- Gatekeeper GitHub App: exists and is on the ruleset bypass list. Fill the `github` row in /etc/kit/host on the Mac with `kit host set-app` (release 2) and run `kit host check`.
- Then on the real sandbox repo: rerun the "done when" list against real GitHub, including `kit merge` through the `dev-kit-2` ruleset with the App on the bypass list, the deploy-key audit, and a fresh session on another platform resuming from AGENTS.md and this file.

- Release 3 on real tools: confirm the starting reviewer rows (claude, codex, agy flags and session fields) with `kit peer-review --test` on the Mac as the reviewer user; `kit door` against the real doors issue.
- Release 2 on real GitHub: confirm evidence pictures render in a PR comment on the private sandbox (blob links on `refs/kit/evidence/pr-<n>`), and an iOS proof on the Mac with a booted simulator.

## Next step

- Owner: review and merge the release 2 PR (head `mattchantk-agent:release-2`, base `main`).
- Agent: release 3 is built on `release-3` (fork only; its PR opens after release 2 merges). Next: release 4 on `release-4` off `release-3` (stats, dashboard repo view, scheduled runs incl. nightly, release run, maintenance bots, auto-merge per project with its four conditions). Stop before anything that touches the trial project (it needs the Owner's yes).

## Resume here (for any agent picking this up)

- Plan: the Owner's dev-kit 2.0 plan (PLAN.md and APPENDIX.md, "Kit releases"); each release's "done when" is a test in `tests/`.
- Branches: `main` = release 1. `release-2` = PR to `main`. `release-3`, `release-4` stack on it in the fork `mattchantk-agent/dev-kit-2`; rebase each onto the one below after a merge.
- Tests: Python 3.9 (`uv python install 3.9`), then `cd tests && python3.9 -m unittest discover -s .` (about a minute; no network, fake GitHub in a temp folder). CI (`kit ci`) runs the same.
- Build: `python3 scripts/build_pyz.py --version <name> --out kit.pyz` prints the sha256 for `kit.lock` (reproducible byte for byte). The committed `kit.pyz` stays the released kit until the Owner bumps it.
- Commits: small, authored by the Agent account, no co-author trailers. Push after every step.

## Flaky checks

None recorded yet (the nightly run fills this from release 4).
