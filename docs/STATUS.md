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

## Pending (needs the Owner or real infrastructure)

- Owner's Mac as Runner host: run `sudo python3 kit.pyz host setup --os macos --name mac --repo mattchan-dev/dev-kit-2 --apply` once, then add the printed `host-key.mac=...` line to `kit.lock` in a PR.
- Create the Gatekeeper GitHub App and put its `.pem` with the gatekeeper user only (APPENDIX, Before release 1, step 8).
- Then on the real sandbox repo: rerun the "done when" list against real GitHub, including `kit merge` through the `dev-kit-2` ruleset with the App on the bypass list, the deploy-key audit, and a fresh session on another platform resuming from AGENTS.md and this file.

## Next step

- Owner: review and merge the release 1 PR by hand (the gate is not on until the Mac's host key is in `kit.lock`).

## Flaky checks

None recorded yet (the nightly run fills this from release 4).
