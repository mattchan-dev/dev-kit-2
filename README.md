# dev-kit 2.0

<!-- kit:badge -->
`kit: compliant`
<!-- /kit:badge -->

One gate between coding agents and `main`: agents open PRs from their fork, a Runner host checks each PR as an unprivileged user, signs a pass certificate for the exact tree, and only the Gatekeeper App merges that tree after the Owner's yes, once the PR's To fix list has nothing that blocks the merge. Anything else that reaches `main` gets a revert PR. The kit sets every preflight mark it can prove (`kit marks`); the Runner writes those lines into the PR body on each poll and keeps the Owner's sign-off box current.

Review loop: the Runner keeps one To fix comment per PR with failed checks, reviewer findings and the Owner's own PR comments. The agent waits for it with `kit pr --watch`, fixes and pushes, or answers an item with `kit answer`; `kit watch` starts a new agent session when the list gets new items and no session is on it (a new push or a new Owner comment), and `kit watch install` runs it every 2 minutes on the agent's always-on machine. After `option review-rounds` rounds (3 here) the loop stops waking the agent and hands the PR to the Owner. The Owner's items and a trusted reviewer's blockers hold the merge until the Owner ticks them.

Install in a project: `python3 kit.pyz install --dry-run`, then without `--dry-run`. `python3 kit.pyz --help` lists every command. Where things stand: [docs/STATUS.md](docs/STATUS.md). GitHub org and Gatekeeper App setup: [docs/setup/github-app.md](docs/setup/github-app.md). Doors and peer review: [docs/setup/doors-and-review.md](docs/setup/doors-and-review.md). Scheduled runs, stats and auto-merge: [docs/setup/automation.md](docs/setup/automation.md).

## Dashboard

The live dashboard shows the queues, the host and open PRs. Each command prints the full address with its token on its own line, ready to copy.

```bash
kit dashboard                                    # open this machine's dashboard (starts it if nothing serves yet)
kit dashboard --print-url                        # print only the address; uses sudo when the background service owns it
kit dashboard --remote you@thinkpad              # from the Mac: open the ThinkPad's dashboard through an ssh tunnel on port 8766
kit dashboard --remote you@thinkpad --remote-kit "python3 /usr/local/lib/kit/kit.pyz"   # when kit is not on the remote PATH
kit dashboard --remote you@thinkpad --via-tailscale                                     # use the tailnet https address, no tunnel
```

`--via-tailscale` needs `tailscale serve --bg 8765` run once on the remote machine. Stop a tunnel with `pkill -f "ssh -f -N .*-L 8766:"`.

## Code overview

`docs/overview/` holds one file per code area, with one bullet per covered file. Agents never edit an area's `fingerprint:` or `last-confirmed:` lines: `kit overview confirm <area>` writes a note in `docs/overview.d/` for the branch, and the Runner turns the notes into those lines when it builds the merge, so open PRs do not conflict with each other. One bullet per file, with a blank line between bullets, lets git merge two PRs that describe different files; the cost is that an area reads as a file list, so how the parts work together goes in the paragraph above the bullets. A branch made before notes moves onto them once with `kit overview migrate`.

## How it fits together

```mermaid
flowchart LR
    scripts[scripts: build kit.pyz] --> pyz[kit.pyz + kit.lock in each project]
    src[src/kit] --> scripts
    tests[tests: sandbox with fake GitHub] --> src
    pyz -->|kit.lock pin, checksum-checked| pinned[pinned kit: poll, nightly, release run, maintenance, dashboard]
    pyz -.->|an admin installs a release| launcher[launcher /usr/local/lib/kit/kit.pyz: sweep, audit]
    launcher -->|hands over| pinned
    pinned --> gate[gate, per PR: build the merge, fold notes, full check, marks, review, To fix, sign, merge]
```

On a Runner host, `/usr/local/lib/kit/kit.pyz` is a launcher. The poll, nightly, release run, maintenance and dashboard hand over to the kit each project's `kit.lock` pins, so a new release needs no install there. The sweep and the audit run the launcher itself, and `kit host check` says when to update it ([docs/setup/automation.md](docs/setup/automation.md)).
