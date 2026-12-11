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
- Release 2 built (branch release-2, stacked on release-1): `feature` and `property` rows with proofs, `kit test-drive`, evidence published by the Runner to `refs/kit/evidence/pr-<n>` and shown in a short PR comment (pictures inline, diagrams as Mermaid, logs scrubbed), a failing proof retried once and recorded, proofs advisory until `proof-min-runs` green runs on main or the Owner marks `required=yes`, flaky report (`kit flaky`, dashboard, PR comment), shared verify driver (`verify` row, `kit verify`), property-test seeds, old-code test report (`kit report tests`), iOS helpers (`kit ios simctl/xcodebuild/screenshot/layout`, queue rules for Xcode projects), and (Owner add) `kit app create` (Gatekeeper App by GitHub's manifest flow, key saved 0600 for the gatekeeper user) with `kit host set-app` and docs/setup/github-app.md. Its "done when" passes locally: a planted bug in a required feature turns the PR red and shows in the evidence.

## Pending (needs the Owner or real infrastructure)

- Owner's Mac as Runner host: `kit host setup` passed (Dec 10, 2026); its key is in `kit.lock` as `host-key.mac`.
- Create the Gatekeeper GitHub App: `sudo python3 kit.pyz app create --org mattchan-dev` on the Mac (release 2), or by hand per docs/setup/github-app.md.
- Then on the real sandbox repo: rerun the "done when" list against real GitHub, including `kit merge` through the `dev-kit-2` ruleset with the App on the bypass list, the deploy-key audit, and a fresh session on another platform resuming from AGENTS.md and this file.

- Release 2 on real GitHub: confirm evidence pictures render in a PR comment on the private sandbox (blob links on `refs/kit/evidence/pr-<n>`), and an iOS proof on the Mac with a booted simulator.

## Next step

- Owner: review and merge the release 1 PR by hand; then create the Gatekeeper App and fill the `github` row in /etc/kit/host on the Mac.

## Flaky checks

None recorded yet (the nightly run fills this from release 4).
