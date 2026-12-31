# Start here: set up the kit

Three roles, often on two machines: the **Owner** (approves on GitHub), the **Runner host** (an always-on Mac or Linux/WSL2 machine that checks and merges), and the **Agent** (its own GitHub account, often on the Runner host as the `kit-agent` user). `kit setup status` shows, at any point, what is done and the next command for what is not.

## What only a person can do

GitHub needs a person for these, so the kit opens the right page and waits. `kit setup` starts by checking that the org and the Agent's account exist, and if not, gives the link and what to pick, then waits for you:

1. Make the GitHub organization (Free plan) and move the repos in ([github-app.md](github-app.md), section 1).
2. Make the Agent's GitHub account (its own email, with 2FA).
3. Click **Create** on the Gatekeeper App, then **Install** (during `kit app create`).
4. Make the Agent's token (during `kit agent setup`, which opens a filled-in token page).
5. Log the reviewer tool in (during `kit reviewer setup`).

## A new Runner host

```sh
curl -fsSL https://github.com/<kit-org>/dev-kit-2/releases/latest/download/install.sh | sh -s -- --role host --repo <org>/<repo> --with-agent --first-host
```

`<kit-org>` is the GitHub org that publishes the kit's releases; `<org>/<repo>` is your own repo, usually in another org. On the org's first Runner host keep `--first-host` (it creates the Gatekeeper App); on another host use `--another-host` instead. Left out, `kit setup` asks.

install.sh downloads from the kit's GitHub releases without signing in, so the kit's release repo must be public (from a private one, download kit.pyz with `gh release download` and run `sudo python3 kit.pyz setup --role host ...` instead). It checks its download against the sha256 it carries, installs the kit at `/usr/local/lib/kit/kit.pyz` with a `kit` command, then runs `kit setup`, which asks before each step:

1. `kit host setup --apply`: OS users, sudo rule, signing key, scheduled jobs (and `kit-agent` with `--with-agent`). On WSL2 it also writes a PowerShell script for the Windows side and prints the one line that runs it.
2. The Gatekeeper App. First host in the org (`--first-host`): `kit app create --org <org>`; after you click Create and Install, the kit finds the installation itself and fills this host's `github` row. Another host: `kit app add-key`; click **Generate a private key** on the page it names, and the kit moves the download to the gatekeeper user (mode 600) and deletes it.
3. `kit host join`: the host's key goes into each repo's `kit.lock` through a PR the Agent opens. Approve it on GitHub. When this host replaces another, `kit host switch <name>` afterwards.
4. `kit host check`.

With your own gh login (as the Owner), once per repo: `kit github protect --repo <org>/<repo> --app-id <id>` shows the ruleset changes (main needs quick-check, and the App may bypass), and `--apply` makes them. It protects the branch `main`, whatever the default branch is, and makes an existing `protect-main` ruleset cover `main` and turns it on if needed. If it cannot read a ruleset or its bypass list, or the name belongs to a ruleset that is not the repo's own, it changes nothing and says why. It never removes a rule, except the `quick-check` requirement in a project with `option quick-check runner`. Add `--release-tags` on the kit's own repo: only the App and admins can then make, move or delete a `release-*` tag, and it stops and names anyone else on that ruleset's bypass list. A ruleset that covers other branches or tags too is not changed, except to cover `main` or the release tags as well: it stops and says what to narrow first.

Peer review: `sudo kit reviewer setup codex --repo <org>/<repo>`.

## The Agent

As the agent OS user (`sudo -iu kit-agent`):

```sh
kit setup --role agent --repo <org>/<repo>
```

It runs `kit agent setup` (the token, saved mode 600 in `~/.config/kit/agent-token`: a token file another user owns or can read stops every kit command that needs it, it no longer falls back to the `gh` login; checked against the `role agent` row; the fork; one main clone per repo in `~/kit-repos/<repo>`, origin = fork, upstream = org repo; PR worktrees go beside it as `<repo>-pr-<branch>`), then `kit watch install --agent codex`. Install Codex and run `codex login` as the agent OS user before enabling the timer. On Linux that turns on linger for the user when it may, or stops and prints the one `sudo loginctl enable-linger` command.

## A new project

In a clone of the project: `kit setup --role project`. It runs `kit install`, which ends with a short tour of the optional features (peer review, the review loop limit, feature proofs, doors, iOS helpers, maintenance bots, auto-merge). Each feature gets one sentence and the kit's guess at whether it fits (agent wake is set up on the agent's machine by `kit setup --role agent`, not in the tour). Each yes becomes a `kit-settings` line in the install PR, which you approve. `kit setup features` repeats the tour any time.

In a repo that already has docs or dev-kit 1.x, run `kit install --dry-run` first: it lists every file it moves, writes, updates or removes, and the git hooks it replaces. Hand-written content is never overwritten: a hand-written `docs/CODE_OVERVIEW.md` becomes `docs/CODE_OVERVIEW_DETAILS.md`, tickets in `docs/backlog/<KIND>/` become one flat folder, the old backlog table is kept in `docs/backlog/archive/`, the 1.x settings files in `docs/archive/dev-kit-1/`, and `KIT_CHECKS` lines become `check` rows. The notes at the end name what still needs a person, such as scripts that call the old kit. New files are written and read back before old ones are removed. The old `kit/` folder is removed, and the settings files archived, only when git has a 0.x or 1.x `kit/VERSION` and dev-kit's own `kit/tools/kit.sh`; a product's own `kit/` folder or `kit.env` stays as it is. Commit first: install stops, changing nothing, when the old `kit/` folder has a git submodule or anything that is not in git, when a symlink or another file is in the way, or when a git-ignored file would be moved into git.

To use no GitHub Actions minutes, run `kit install --quick-check runner`. It adds `option quick-check runner` to `kit-settings` and leaves the GitHub workflow out (or removes it). The Runner's full check includes the quick check; a PR just gets no answer while the Runner host is asleep. Once that is on main, run `kit github protect --repo <org>/<repo> --app-id <id> --apply`: it stops requiring the `quick-check` job and makes sure that only the App and admins can update main; if anyone else is on the bypass list of `protect-main`, or the list cannot be read, it changes nothing and says so. `kit setup status` checks the same afterwards; run it on the Runner host, which knows the App's id. That rule is what keeps unchecked work out, because no GitHub check guards main any more: without it, anyone with write access can merge past the Runner.

## Automatic update prerequisites

For the first rollout and every addition, confirm with the Owner that all project and host names can appear in the public release request. All projects must use `main`, share the same Owner, Agent and Gatekeeper App, and have a reviewer. Register every project on every host. Only grant signing access where needed. An update host can verify another Runner's work without signing it.

## Add a project or host to automatic updates

Use this after the first [automatic release setup](doors-and-review.md#one-approval-for-enrolled-projects). Finish any rollout first.

### One decision for a new project

Use this path when all existing hosts have [enabled project enrollment](doors-and-review.md#enable-project-enrollment). The new project must already have Kit on main, the same approved pin, the shared identities and a working reviewer. Give the Gatekeeper App access first. The primary Runner's existing approved public key must be in the new project's lock file. Adding keys or machines still needs separate review.

1. As the Agent, preview from the release source clone with `kit setup enroll --repo org/new-project --primary thinkpad`. Check the public names. Repeat with `--request` to post the proposed projects and exact main commits to the release issue.
2. The named Runner checks all projects. The Owner reviews its proposal and posts the entire reply block in **one comment**. A second line, when present, acknowledges the displayed access risk for this enrollment and verified releases. Unexpected writers still block.
3. Kit opens one policy PR per project. Each needs its own passing checks and reviewer approval. The named Runner checks the new project. The others keep their current Runners. Each host registers the project after verifying the certified results. Wait for a registration report from **every host** in the issue. The next Kit release still needs its own approval.

Retrying reuses the same request and branches on unchanged inputs. If a project moves or a PR closes, inspect the existing PRs first. Do not reuse a reply for a different plan. Finish any partial enrollment with reviewed policy changes below before starting a new rollout.

### Prepare policy changes by hand

1. Set up the [project](#a-new-project) or [Runner host](#a-new-runner-host). Check the [prerequisites](#automatic-update-prerequisites) and use the same approved Kit version. Check `kit host join --dry-run` and obtain Owner approval for each signing key change.
2. In the Agent clone of the release source, preview one addition. Run either `kit setup enroll --repo org/new-project` or `kit setup enroll --host new-host`. Kit fetches main in each Agent clone. Use `--dir <folder>` if the other clones are outside `~/kit-repos`.
3. Review the printed lists. Repeat with `--prepare` to create a worktree per needed PR. Kit changes only the release options in `kit-settings`. Review each diff, commit that file, run `kit check` and `kit test-drive`, then use `kit pr` for normal Owner review. The same command reuses prepared worktrees. If a branch has advanced, inspect the existing PR before continuing.
4. After the PRs merge, preview again. All projects should match. The administrator must review and update the matching policy on every host and [enroll any new updater](doors-and-review.md#one-approval-for-enrolled-projects). Verify the next approved release on each host. A preview alone cannot confirm host health.

## A new kit release on a Runner host

For a Codex reviewer, confirm `kit peer-review --test codex --repo <org>/<repo>` has passed as Gatekeeper on the active Runner. For automatic updates, follow the [release issue and host confirmations](doors-and-review.md#one-approval-for-enrolled-projects).

For manual updates, wait for all pins to agree. Check `kit host check` and run `sudo kit host update-launcher`. The launcher comes from the poll's clone via Gatekeeper. The checksum detects copy errors and depends on a trusted pin. Preview job changes with `kit host setup`. An administrator applies them with `sudo kit host setup --apply` when needed.
