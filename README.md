# dev-kit 2.0

<!-- kit:badge -->
`kit: compliant`
<!-- /kit:badge -->

One gate between coding agents and `main`: agents open PRs from their fork, a Runner host checks each PR as an unprivileged user, signs a pass certificate for the exact tree, and only the Gatekeeper App merges that tree after the Owner's yes. Anything else that reaches `main` gets a revert PR. The kit sets every preflight mark it can prove (`kit marks`); the Runner writes those lines into the PR body on each poll and keeps the Owner's sign-off box current.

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

## How it fits together

```mermaid
flowchart LR
    scripts[scripts: build kit.pyz] --> pyz[kit.pyz + kit.lock in each project]
    src[src/kit] --> scripts
    tests[tests: sandbox with fake GitHub] --> src
    pyz --> runner[Runner host: full check, marks, sign, merge]
```
