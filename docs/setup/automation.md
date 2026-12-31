# Automation (kit release 4)

## Scheduled runs

`kit host setup` installs these jobs on the Runner host (launchd on macOS, systemd timers on Linux), run as the gatekeeper user. The poll checks PRs and merges eligible ones. A second job, `kit runner merge-ready --all`, looks for approvals every two minutes while the poll is busy. Both jobs use the same merge gate.

### When an approved PR can merge

The active host looks for a saved pass for the PR number, current target tip and current head. It skips a busy PR and never starts checks, proofs or reviews in the merge job. The Gatekeeper verifies the certificate, approval, review, To fix list, sign-off and secrets before pushing. A moved target needs another poll and another check. Aim for about three minutes from approval when all gates are clear. A blocked review, a busy PR or slow network can take longer.

A PR full check has one hour once it gets a heavy slot, shared by its check rows, retries and proofs. On expiry the Runner stops the command group and posts a failed check without signing a certificate. Waiting for a slot and the reviewer's own timeout are separate.

Before upgrading a repo with a Codex reviewer, verify `kit peer-review --test codex --repo <org>/<repo>` on its active Runner as the Gatekeeper. After all repos are pinned, the Owner updates the launcher, previews `kit host setup` and applies it once per host with `sudo kit host setup --apply` to install the new job. Updating a launcher alone leaves the existing schedule in place. An older pin without this command gets a skip message. To run just one repo use `kit runner merge-ready --repo <org>/<repo>`.

Which kit runs them:

- The sweep always runs with the installed launcher (`/usr/local/lib/kit/kit.pyz`): it judges commits that skipped the gate, so such a commit must not choose its code. It exits 1 when any repo fails.
- Every other job starts from the launcher and, for each repo, hands over to the kit that repo's `kit.lock` pins on main's newest commit the gate let through (a merge with a pass certificate, or an Owner override). A newer commit that skipped the gate is not followed, and the job log says so. A new release, or a rollback, needs no install on the host. This protection starts once the launcher, and the kit main pins, have this change: a kit from before it reads `kit.lock` at main's tip, so a host does not hand over to one (it runs the launcher's kit instead and says so), and a rollback below this change keeps jobs on the launcher.
- A `kit.pyz` on main that does not match the checksum in `kit.lock`, a `kit.lock` with no checksum, or a pinned kit found neither on main nor in the host's release cache makes the job refuse for that repo; the other repos still run.
- `kit audit` also always runs with the launcher: it is a security control too.
- The dashboard service also runs as the gatekeeper user. It follows the first repo whose pinned kit can be run (so that repo decides its code for the whole host) and restarts itself into a new pin within a minute (it exits with code 75; launchd or systemd starts it again).
- No job replaces the launcher: it is root-owned. `kit host check` warns when it is old and prints the line an admin runs to update it (none when the repos pin different kits, or when `kit.lock`'s version or checksum is not plain; read the release first, since main chose it). That line downloads into a fresh `mktemp -d` folder, checks the checksum, installs beside the launcher, checks that copy, then moves it into place.

| Run | Command | When | Output |
|---|---|---|---|
| Merge approved PRs | `kit runner merge-ready --all` | every 120 seconds | Eligible certified PRs merge independently of checks in other repos. |
| Nightly | `kit runner nightly --all` | daily | Run the full suite on changed inputs or after seven days. Keep checking for review guide decisions daily. |
| Release run | `kit runner release-run --repo <org>/<repo>` | before a release, on request | Every feature proof and the verify driver on `main`, as a user would go through the app. The issue "kit release run <date>: <commit>" lists each feature, works or fails, with the command that reproduces a failure. Agents take one failure each and open a fix PR with `kit pr`. |
| Maintenance bots | `kit runner maintenance --all` | daily (a bot runs at most once per its `every=daily` or `every=weekly`) | Each due `maintenance` row runs as the runner user on a copy of `main`. If it changed files, the Gatekeeper opens a PR on branch `kit/bot-<name>` with exactly that change (checked for secrets first). A bot that fails, or runs past its `timeout=` (seconds, default 3600; the bot and everything it started are stopped), gets an issue. |

A PR's full check runs only the feature proofs the PR touches or names, so its evidence shows only those. Touched: a new or changed `feature` or `property` row, a changed proof script, or a changed helper in the proof script's folder (or below it, for a folder at least two deep such as `tests/proofs`) that no proof names. Named: when a PR fixes or adds a feature without changing its row or proof, the author names it with `kit pr --feature "name"`; that test-drives it, refuses if its proof fails, and writes `Feature proof with evidence: applied: feature "name"` in the PR body, and the Runner runs that proof too. A name kit-settings doesn't know fails the proofs check and lists the valid names. A `feature` row new in the PR has no row on main, so the Runner cannot run its proof yet; instead it judges the author's posted `kit test-drive` without running it. Feature proof counts ("author's proof on <commit>, checked by the Runner (not re-run)") only when that run was on an ancestor of the checked head with a clean tree and only docs changed since, its evidence was published, and the feature passed with exactly the new row's command; otherwise the line says why. The row is in kit-settings, so the Owner approves its command, and the reviewer is told to check that the proof really exercises the feature. Once the row is on main the Runner runs it like any other. A Feature proof mark that is applied but names no feature, on a PR that changes no feature row or proof, fails the preflight check: name the feature, or mark the habit skipped with a reason. A proof whose command names no file in the repo (a `make` target) runs on a PR only when its row changes or the PR names it. A proof's `suite=` only groups it in `kit report tests`. The nightly and release runs drive every feature; their results count toward a proof's `proof-min-runs` like a merged PR's, once per commit of the target. A `required=yes` or graduated feature a PR neither touches nor names is not run on that PR; the next nightly or release run catches a break.

### When the nightly suite runs

Each enabled host checks daily. It runs the full suite the first night, after a change to main (including dependency files), Kit, the runtime or tools detected in check and proof commands, and on the first wake at least seven calendar days after the last clean run. A failure, even an advisory proof failure, or an interrupted run gets another attempt next time. A quiet night records no new test result.

Tools hidden inside scripts and packages installed outside the repo can change undetected. A check with `cache=no` keeps that project's daily suite. To run immediately after an environment change, use `kit runner nightly --repo <org>/<repo> --now`. If a nightly run for the same project is already running on this host, Kit asks you to retry when it finishes. PR and release checks always follow their own rules.

Full runs check required docs, rules over every file and all features. A required failure opens a dated issue. Kit proposes changes to the flaky list in `docs/STATUS.md` by PR.

Use `kit runner maintenance --now` to run maintenance early or add `--bot <name>` to pick one bot.

```
maintenance  refresh-data  run="python3 scripts/refresh.py"  every=daily  title="refresh data"
```

## Stats and the repo view

The Runner writes stats into `refs/kit/status` on every poll: merges, auto-merges, reverts, owner-override pushes, full checks run and passed, mean full-check time, mean time from PR opened to merged. `kit stats` prints them with the auto-merge conditions.

The dashboard (`kit dashboard`) opens in your browser (the background service serves it with `--serve`; if it runs under the gatekeeper user and you cannot read its bookmark, the command prints the exact `open "$(sudo cat ...)"` line). It shows a repo view per project: each open PR's full check and certificate, failing and flaky checks, peer review verdicts, what waits in its sign-off box, compliance (to-do count), stats and auto-merge. Any agent can regenerate it without the dashboard: `kit dashboard --repo-view view.html`.

## Auto-merge

Auto-merge is opt-in. It stays off until the Owner adds `option auto-merge on` to `kit-settings`; after that it is on only while all five conditions hold, and off again as soon as one fails:

1. **Protected main verified**: the latest `kit audit` is clean, under two days old and not dated in the future.
2. **20 certified PRs, none reverted**: at least `auto-merge-min-prs` (default 20, never under 5; a value that is not a number counts as 20) PRs merged with a pass certificate since the last revert or `owner-override` push. Each one restarts the count.
3. **Nothing through a one-way door without a yes**: every `kit door used <id>` in the doors issue has an earlier `kit door yes <id>` from the Owner. Only the doors issue and comments from the Owner, the Agent and the Gatekeeper count; anyone else's are ignored (on a public repo anyone can comment).
4. **Compliant**: the migration to-do list (`kit-todo`) is empty.
5. **A trusted peer reviewer is set up**: at least one `reviewer ... trusted=yes` row.

While it is on, a PR with a passing full check merges without the Owner's approval only if it also has an approving review from a trusted reviewer in a fresh session and nothing waiting in its sign-off box (skips accepted by a trusted reviewer, no waivers, no new to-dos). Auto-merge never merges a change that neither the Owner nor a trusted reviewer approved. Owner-only file changes never auto-merge. To turn it off again, remove the row or set `option auto-merge off`.
