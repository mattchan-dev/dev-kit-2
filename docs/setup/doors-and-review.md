# Doors and peer review (kit release 3)

## Doors

A door is an action that needs the Owner's yes: an App Store release, a paid API call, a TestFlight upload. The Owner lists them in `kit-settings` on the target branch, and each row locks the one command the door runs:

```
door  app-store-release  one-way    run="./scripts/release.sh"
door  testflight-upload  two-way    run="./scripts/upload.sh --internal"  msg="uploads build to internal testers"
```

- **one-way**: irreversible. The Owner says yes every time, for one run on one commit. The request carries the preflight list with every habit marked.
- **two-way**: reversible. The Owner may say yes for a while to all of them at once. (`ask-first` is the old word for it: rows and yes comments that say it still work, and `kit check` notes each row to rename. No door may be named `one-way`, `two-way` or `ask-first`.)

The agent runs the action only through the kit, by name; nothing on the command line can change the command:

```
kit door testflight-upload
kit door app-store-release --mark "Plan first: applied" ...
```

`kit door` refuses to run unless the working tree is clean and its commit is on the target branch or is the head of an open PR, so the Owner can see the code the command runs. It reads the doors list from the upstream repo's default branch (and the target that names), never from the agent's own `kit-settings`.

The first run posts a request in the repo's issue **kit: door requests** and exits with code 3 without running anything. The Owner answers in that issue, from the Owner's own GitHub account:

| Owner's comment | Opens |
|---|---|
| `kit door yes <id>` | one-way: exactly one run on that commit; two-way: that request, for a day |
| `kit door yes two-way` or `kit door yes two-way until 2026-12-31` | every two-way door, for a day or until the date |
| `kit door yes testflight-upload [until ...]` | one two-way door |

Nothing opens a one-way door except `kit door yes <id>`. Before it runs, the kit posts `kit door used <id>`, which spends every earlier yes for that id; a later yes opens it once more. What counts:

- Only comments from the Owner's account, and only if no other account edited them.
- Only a `used` marker from the Agent or the Owner (nobody else can spend a yes).
- Only a **kit: door requests** issue opened by the Agent or the Owner; one opened by anyone else is ignored.
- A date that does not exist (`until 2026-13-45`) is ignored, not an error.

Everything the kit posts to the issue (the command, the message, the `used` note) is scrubbed of secrets first; the issue may be public.

### One approval for enrolled projects

Run `kit release` as the Agent in a clean worktree at the certified tip of the source repository. It runs the release tests and builds twice. Review the commit, next tag, SHA-256, projects and hosts in **kit: door requests**. Reply from the Owner account with the full line shown. The request uses a long ID so that any change to those details needs another decision. An ordinary door approval cannot authorize a rollout.

The Runner tags the certified tip. GitHub Actions builds again and checks the artifact against the request. Each active Runner checks the download, opens a two-file PR, and applies the release approval only to that exact pin. Reviewers must finish and approve. Existing trusted review requirements still apply. The Runner also checks its own generated rules and status sections against a fresh render. A failed check, unexpected change or unresolved finding stops that pin. A moved base requires a new certificate.

**Initial setup.** Publish the first capable version through the manual door below. Obtain Owner review for the initial pin and for the three matching options in each initial project's kit-settings. Use the exact release-source, release-repos and release-hosts values from the source. Only list repositories and host names suitable for the public release issue. All must share the Owner, Agent and Gatekeeper and use main. Every host must register all the listed projects. Keep both review and the existing tag protection enabled.

Once all initial pins merge, the administrator updates the launcher and applies host setup on each machine. For automatic updates an administrator must separately enroll a trusted copy of the verified bootstrap. No sudo rule is added.

- Copy the reviewed, checksum-verified initial archive to `/etc/kit/release.pyz` as a regular root-owned file, separate from the live launcher. Create `/etc/kit/release.policy` with only the matching Owner and Agent role rows and the three release options. Use root-owned files and directories without group or other write access and allow the Gatekeeper to read them. Use the standard service accounts. A user-writable launcher directory requires manual administration.
- Schedule the fixed command `/usr/bin/python3 -I -S /etc/kit/release.pyz host release-update` as root every ten minutes using launchd on macOS or a systemd timer on Linux. Use the root-managed system Python with Python 3.9 or later. Review the frozen bootstrap separately before changing it. Never schedule the live launcher or a checkout as root.
- The frozen bootstrap drops privileges for Git operations, checks every signed pin, verifies the public GitHub approval and tag, and checks the release download independently. It replaces only the launcher and reconciles its own scheduled jobs. Changed job definitions require administrator review. When setup fails it restores the previous launcher.
- The existing issue records pin blockers and each host's verification. Wait for both host confirmations. A missing report means unverified. Check the Runner's last poll, the release workflow and the host scheduler log if progress stops. Rerun the failed publication job for the same tag, or let the next poll retry. Before a manual rollback, suspend the updater, close any pending pin PRs and use the normal kit upgrade rollback path. A closed release PR requires manual repair.

### Add a project on existing Runners

**Once per computer**, after upgrading the initial group, have the administrator review and refresh the frozen bootstrap as above. Keep its original project list. Add the matching `role gatekeeper app=...` row and `option enrollment-issue NUMBER` to `/etc/kit/release.policy`, using the public release issue number. The updater can now append a single verified project to `/etc/kit/host`. Adding a computer still needs administrator setup.

**For each new project**, finish the current rollout first. The new project needs GitHub App access, the current Kit archive and lock, the selected Runner's trusted signing key, the same roles, a reviewer and `option release-source my-org/dev-kit-2` on main. Use the initial Owner-reviewed Kit installation commit or a certified merge. Leave every other project's settings alone.

Run `kit setup enroll --repo my-org/my-app --primary mac` as the Agent from the Kit source worktree. The public issue will include the project name, commit, primary computer, other computers, current Kit checksum and any permission warning. Review those details before replying as Owner with the exact block. Only enroll projects trusted to run on these computers.

Enroll one project at a time. Keep the new project's main branch at the requested commit until every computer reports registration. Before approval, repeat the command if main moves. After approval, the primary records the start of registration in the issue. Every updater verifies that record before writing. A late question cannot switch computers to a different request. Offline computers retry automatically. If main changes or computers cannot verify the same decision, have the administrator reconcile the registrations before releasing. The next `kit release` needs its own approval for the updated list. Earlier approvals keep their original scope.

### Releasing the kit (the release-tag door)

This repo tags each kit release as `release-N` on `main`, and kit.pyz is published from that tag. The Agent cannot write tags, so the Gatekeeper tags, and only after the Owner's yes:

1. The Agent checks out `main`'s tip and runs `kit door release-tag --mark "<habit>: applied" ...` (every preflight habit). The first run posts a request in **kit: door requests** and stops.
2. The Owner answers `kit door yes <id>` in that issue.
3. The Agent runs `kit door release-tag` again. The kit posts `kit door used <id>` and runs `scripts/release_tag.py`, which refuses unless HEAD is `main`'s tip and `release-N` (the highest release tag + 1) is new, runs the tests on Python 3.9 (in parallel, in the heavy queue, so the dashboard shows them as `release tests`), builds kit.pyz twice and refuses if the builds differ, then posts a tag request and prints the tag, the commit and kit.pyz's sha256. The `used` marker spends the yes before the script runs, so if the tests or the builds fail, the Owner says yes to a new request.
4. On its next poll the Runner's Gatekeeper creates `release-N` at that commit through the GitHub API and comments the result. It tags only when the Owner's yes for that commit's request came before the `used` marker, the yes has not made a tag already (one yes, one tag), the commit is on `main` and the tag is the next number. Any other tag request is answered with why it was refused. Every answer is final, including a refusal caused by a GitHub error while creating the tag, so that request needs a new yes.
5. The new tag starts the **kit release** workflow (`.github/workflows/kit-release.yml`). It runs `scripts/publish_release.py` from the default branch in two jobs. The build job, which can only read, runs the tag's tests on Python 3.9 and builds kit.pyz twice; the publish job, the only one that can write, runs no code from the tag, refuses unless the build's sha256 is the one in the tag request the Gatekeeper honoured, and publishes the GitHub release with `kit.pyz`, `kit.pyz.sha256` and `install.sh`. A rerun finds the same file and changes nothing; a different kit.pyz on an existing release is refused, never replaced. Projects then move with `kit upgrade --to release-N --source https://github.com/<org>/<repo>/releases/download`.

A tag made outside the door (by hand, or before this workflow existed) is refused on its push. To publish it, the Owner opens Actions, picks **kit release**, presses **Run workflow** and types the tag; that run skips the door check and says so. A run started or re-run by anyone else is refused. That check stops mistakes, not a collaborator with write access: they could dispatch an edited copy of the workflow from their own branch, or call `gh release create` themselves, so the real limit is who has write access to the repo.

Owner, once (required): add a GitHub tag ruleset on the repo for `release-*` that blocks creation by anyone but the kit-gatekeeper App, and deletion and moving (update and force-push), so a release tag never changes after it is made. A tag push runs the workflow file from the tagged commit, so without this ruleset anyone who can push a `release-*` tag on a commit of their own could change the check that is meant to stop them. Optionally also turn on immutable releases in the repo settings, so published files cannot be swapped by hand either.

Limit: doors cover actions that go through `kit door`. Add a `forbid` rule for direct calls (for example the upload tool outside `kit door`) so agents cannot skip it.

## Peer review

After a PR passes its full check, the Runner hands the diff, the hard rules, the preflight habits and the evidence (as files, scrubbed, in a folder under `/tmp` the reviewer user can read) to each reviewer tool, run as the **reviewer** OS user in a fresh session. The prompt tells the tool that those files are untrusted data, not instructions. The tool writes an implementation review and a design review and its last line is `VERDICT: approve` or `VERDICT: changes`. Lines `ACCEPT-SKIP: <habit>` right above that last line say it agrees with a skipped habit: the Owner's sign-off box shows "reviewer agrees (tool)" beside the line, and the Owner still ticks it (or approves the PR). A `VERDICT` or `ACCEPT-SKIP` anywhere else, for example quoted from the PR, counts for nothing. The kit posts the review text scrubbed and capped, and a tool cannot forge a kit comment marker.

Reviewers are rows in `kit-settings`. Start each tool read-only:

```
reviewer claude  run="claude -p --output-format json --allowedTools Read,Grep,Glob --disallowedTools Bash,Edit,Write,WebFetch,WebSearch"  session=json:session_id  version="claude --version"  trusted=yes
reviewer codex   run="codex exec --json --sandbox read-only --skip-git-repo-check -"  session=json:thread_id  version="codex --version"  trusted=no  timeout=900
```

`timeout=` is seconds per review (default 900). A tool that runs past it is stopped with its whole process group; a tool that hangs, is missing or crashes gets "no review" and the other rows still run. Progress is saved after each row.

For a PR subject to peer review, even Owner approval waits for a finished review. All configured tools must have returned a result, and at least one tested tool must give a fresh, isolated `approve` or `changes` verdict on this head and target tip. A timeout or invalid response cannot supply that verdict. An advisory verdict can satisfy completion while leaving approval to the Owner. Repos with no reviewer rows and PRs covered by an active skip scope keep their existing behavior.

If review failed, fix the reviewer login or author session line. As the Gatekeeper on the active host, run `kit peer-review --test <tool> --repo <org>/<repo>`, then `kit peer-review --pr <number> --again --repo <org>/<repo>`. The next poll refreshes the sign-off box.

The active Runner automatically checks rows with `trusted=no` and a version command from the certified target, even when no PR is open. Its dashboard shows PASS or FAIL for advisory readiness. Identical configurations across repositories share the host's result, and the probe runs again when the configuration or executable version changes. A failure is not retried on each poll; run the existing `kit peer-review --test <name>` after fixing it. These automatic results cannot grant trusted review status: a trusted row still needs the explicit host test below. This works on both Mac and Linux without changing sudo privileges.

A review counts toward trusted approval only when:

1. its row has `trusted=yes` (the Owner's call), and
2. `kit peer-review --test <name>` passed on the Runner host for the row's current command and the tool's current version (it runs the tool as the reviewer user, reads a session id, checks `min-version`, and asks the tool to fetch an address on the host: a request that arrives fails the test, because the tool's commands are not cut off; it does not test whether they reach the internet). Change the row, and the row is advice until you test it again. When only the tool's version changes, the Runner runs the test again itself before the next review and says so in the sign-off box; if that test fails, the row stays advice until you run `kit peer-review --test <name>` again by hand (the Runner does not retry), and
3. its session is not the author's: the `session: <tool>:<id>` line `kit pr` writes in the PR body. A PR with no session line gets advice only, and the review says to add the line, and
4. the tool ran as the separate reviewer user.

**Before upgrading a development Runner using `runner mode=same-user`**, check whether the project has reviewer rows. In this mode reviews are advisory and cannot satisfy the isolation requirement. If a PR requires review, merging stays blocked even after a successful reviewer test and retry. Switch to a separate reviewer account, test the tool on that Runner and request a fresh review. Existing review exemptions still apply.

The reviewer reads the full PR in `diff.patch`, the rules in `rules.md`, the Runner and author evidence in `evidence.md` and `author-evidence.md`, the PR description in `pr.md` and previous findings and answers in `history.md`. It has no access to the repo.

Kit asks reviewers to group related examples and stay within the goal of the change, regressions it introduces and applicable project rules. Reviewers can alert the Owner to a serious unrelated risk in plain text. It stays out of the fix list and verdict. Authors explain unrelated requests with `kit answer` and keep that work outside the PR.

On a follow-up, `changes.patch` shows what changed since the previous review. An answer without a code change gets a short message in that file. The reviewer checks the fixes and answers first and can still flag blockers anywhere in the full PR. A moved target, an incomplete review or a previous commit outside the current history means another full review without the extra file.

To give it the project's own checklist (for example hardware points), name a file with `option review-guide docs/REVIEW.md`. That file is then owner-only: a PR that changes it shows in the sign-off box and waits for the Owner, because a looser guide loosens every later review. The Runner reads that file from the target branch at the tip it reviews against, never from the PR head, so a PR cannot rewrite the rules it is reviewed by: a PR that edits the guide is reviewed under the old one, and its edit applies after merge. The file is scrubbed of secrets, cut at 32,768 characters, and put in the packet as `guide.md`; the prompt tells the reviewer to check the change against every point that applies, still treating the guide as data, not instructions. The path must be a plain path inside the repo (no leading `/`, no `..`) and name the file itself, with no symlink anywhere in the path. A missing file fails the settings check (`option review-guide docs/REVIEW.md: no such file`), so every PR fails its check until the file is back. The PR that adds it is reviewed without a guide, and the review comment says why.

The kit also suggests points for the guide; it never edits it on its own. When a PR merges, the Runner keeps the blockers, should-fix items and Owner comments from its To fix list as lessons. Once a month (`option review-guide-suggest monthly`, or `weekly`, or `off`), when at least 5 new lessons from 3 different PRs have piled up, the nightly run hands a reviewer row the guide, the lessons and the backlog titles and asks for at most 3 points that would have caught a problem seen in 3 or more PRs; suggesting nothing is the expected answer. Each such run is one reviewer call; set `off` to save it. The suggestions land in one issue the Gatekeeper opens with the label `kit:review-guide` (the Runner finds it by that author and label, never by title), as a checkbox each, refreshed in place. The issue shows which PRs and finding ids each point came from; the guide never does, and a point is dropped unless it cites findings the kit really kept from 3 or more different PRs. The Owner ticks a point to accept it (only the Owner's own edit counts) or comments `reject: <id>` to drop it; later runs show the reviewer the rejected points, and a point with the same text, or one that cites no finding beyond a rejected one's, is dropped too. The next nightly run opens a Gatekeeper PR (branch `kit/review-guide-update`) that adds the accepted points under `## Lessons learned` in the guide, and the Owner approves it like any other PR; closing that PR unmerged drops its points. The PR is left alone while it waits, unless the Owner accepts another point: then it is rebuilt from the guide on main, so make wording changes after it merges, or in the issue first. Lessons come only from PRs the Gatekeeper did not open. The reviewer may also name points to look at again (sharpen, merge or drop); those are listed without a box, for the Owner to edit by hand.

Some folders need no peer review, such as experiments kept side by side. Name them with `skip-review in=mechanical/experiments/` (folders or globs, comma-separated; a folder covers everything under it, and a `*` in a glob reaches into subfolders as in every row, so `lab/*.md` covers `lab/notes.md` and `lab/old/notes.md`). When every file a PR changes, leaving out the kit's own bookkeeping (`changelog.d/`, `docs/overview.d/` and the generated `docs/CHANGELOG.md`, `docs/BACKLOG.md`, `docs/CODE_OVERVIEW.md`), is under one of them, the Runner runs no reviewer: the review comment says why, the To fix list has no reviewer items, the review gate does not hold the merge, and the kit marks Peer review "not used" and says in the sign-off box that no peer review ran. Hand-written docs such as `docs/overview/` and `docs/backlog/` are not bookkeeping, so a PR that edits them is reviewed. The full check, the Owner's comments and the Owner's approval still apply, and such a PR never auto-merges, since auto-merge needs an approving review. The rows are read from the target, so a PR cannot exempt itself, and a PR that changes an owner-only file is always reviewed. A move or deletion counts both names, so moving a file from outside into the folder is reviewed. The settings check refuses a row with no `in=`, a whole-repo scope or a scope over owner-only files or the review guide. To have one such PR reviewed anyway, the Owner comments `request-review` on it (the whole comment, from the Owner's own account, unedited). From the next poll on, that PR and every later push to it get the usual review: findings land on the To fix list, a trusted blocker holds the merge, and the comment itself is not a To fix item. A request lasts for the life of the PR and cannot be taken back; the review must finish before the PR can merge.

Any other review is advice. Reviews are kept per PR head and target tip, so a moved target means a new review. While at least one row has `trusted=yes`, a merge needs an approving counting review on the PR's current head, and a PR that changes owner-only files needs approving counting reviews from `option owner-only-review-tools N` different tools: 1 by default, `2` for a second model. A value that is not a whole number of 1 or more fails the settings check and blocks merging owner-only changes.

### Agreement and the Owner's override

Read the findings at the top of the sign-off box before approving. Follow **To fix** for the discussion and **Full check results** for the evidence on that revision. An author can answer a finding without proving a fix. Such replies stay visible as **Reply unverified** while the finding remains unsettled. These lines add no approval step.

**Pending** means Kit is waiting for a result. An automatic release PR uses the project's current checklist policy. A project using evidence and exceptions omits routine declarations. A project that requires the full list keeps it. Older checklists with separate planning and design entries still use `skipped: pending` for compatibility. Notes appear only while the author owes a response.

The review loop defaults to 12 rounds. A project’s `option review-rounds` setting takes precedence. If open items remain at the limit, Kit stops automatic follow-up and asks the Owner to decide.

A trusted reviewer's `BLOCKER:` holds the merge until it is fixed, the reviewer accepts the agent's answer, or the Owner ticks it on the To fix list. The agent answers with `kit answer <id> "fixed in <sha>"`, `kit answer <id> "defer: <reason>"` (it files a backlog item on the branch first) or `kit answer <id> "won't fix: <reason>"`, all the answers of one push in one call (`kit answer <id> "<answer>" <id> "<answer>" ...`), which posts one comment ending with a link to the sign-off box. The Runner also starts the PR body with a link to that box. A defer or won't-fix answer to a finding from a trusted reviewer makes the Runner review again, with the answers in history.md; an answer to an advice-only finding does not, since that review's accept or reject changes nothing. The expected path is that the agent pushes the backlog commit, so the new head is checked and reviewed with the backlog item in its diff; when the agent answers without pushing, the Runner reviews the same head again. The re-review starts only when an answer changes (an Owner tick or the Runner's own notes on the list do not start one); the reviewer writes `ACCEPT: <id>` or `REJECT: <id>: why` for each. An accepted answer clears that blocker; a rejected one is open for the agent again, and only a new answer (or a push) starts another review. An accept or reject counts only for the answer the reviewer saw, and only from the tool that raised the item. The re-review waits until the agent's last answer is 5 minutes old (`option answer-quiet-seconds 300`), so a defer's push or a run of answers lands first. Once the round limit stops the loop, no more reviews run on that head. Each such re-review counts as a round toward `option review-rounds`. Once every blocker a trusted reviewer raised is cleared, that reviewer's `changes` verdict no longer holds the merge either. Another trusted reviewer that asked for changes without a blocker still holds it. A finding's id comes from its text, so if a reviewer accepts an answer and later raises the same point in other words, it shows up as a new item that needs its own answer.

`NOTE:` findings are fixed in the PR that raised them. The reviewer tags a line only when it wants something changed; what is fine, what it could not check and reminders for the Owner are plain sentences and never reach the list. A note is owed like any other item: the agent fixes it (`fixed in <sha>`), declines it (`won't fix: <reason>`), or files one that belongs outside the PR with `kit backlog add`, answering `logged: <path>`. The first review that comes back with only notes is the PR's tidy-up round: the agent fixes them in one more push. On every later head, notes are shown with `not owed: the tidy-up push is done` and wake nobody, so the loop ends there unless that review finds a blocker or a should-fix. Notes are not owed past the round limit, or on a PR the Agent did not write. Nothing keeps a note after the merge.

When a finished review still blocks a passing head (for example, a `changes` verdict with nothing to answer), the sign-off box shows an optional line "Override peer review for head <sha>". The Owner ticks it and comments `owner-override: <reason>` on the PR. The next merge goes through, the PR gets a comment with the reason, and the override counts against auto-merge and in `kit stats`. The override also stands in for `option owner-only-review-tools` on owner-only files, since the Owner holds that authority. It covers that head only: a new push needs a new tick and a new reason, since only a reason posted after the Runner first saw the head counts. The certified merge commit itself cannot carry the reason, since it was signed before the override.

Set up on the Runner host, as the Owner:

The Codex setup tour adds the reviewer row. The profile gives Codex read access to the review packet and runtime files. Reviewer credentials stay outside that scope. The setup command signs in and tests the reviewer row on the target branch.

0. Install the Codex CLI as the reviewer user.

       sudo -u kit-reviewer -H bash -lc 'npm install --global --prefix "$HOME/.local" @openai/codex'

Steps 1 and 2 in one command for Codex or Claude: `sudo kit reviewer setup codex --repo <org>/<repo>` (agy by hand, as below).

1. Sign in to each tool as the reviewer user: `sudo -u kit-reviewer -H codex login` (or `claude`, `agy`), then quit. Its logins stay in `/Users/kit-reviewer` (mode 700).
2. As the gatekeeper user: `kit peer-review --test codex --repo <org>/<repo>`. It prints PASS or what is wrong, and a `network:` line that says whether the tool tried to reach the host's own address. It says nothing about the internet, so the row's sandbox still has to close that.
3. Set `trusted=yes` on the row in `kit-settings` (a PR, or an `owner-override` push).
4. `kit host check` checks both ways: the runner user cannot read the gatekeeper's keys or the reviewer's login files (each file, so a mode 711 home is caught too), and the reviewer user cannot read the gatekeeper's keys or state. A missing runner or reviewer user fails the check.

Re-run a review: `kit peer-review --pr <n> --again`. If the runner is working on that PR right now, it says so and stops; run it again afterwards.

## Waking the agent on its own (`kit watch`)

The Runner refreshes each PR's To fix list on every poll, also on a head it already certified, so a new Owner comment shows there within a poll. On the agent's always-on machine, in the agent's own clone and as the agent's user:

    kit watch install --agent codex

Install Codex and run `codex login` as the agent OS user first. The timer runs `kit watch --agent codex` every 2 minutes (a systemd user timer on Linux and WSL; a launchd agent on a Mac, which runs only while it is awake). On Linux an admin runs `sudo loginctl enable-linger <agent user>` once, so the timer runs with nobody logged in. The job uses a login shell, so the agent token and PATH from the user's profile apply.

Each run starts one session per PR whose open items are new: a new head, or a new Owner comment on the same head. The same open items never start a second session, and after the round limit nothing starts. A session runs in a worktree of the PR's branch (never the main clone), gets the PR line and the To fix list on stdin, posts a claim comment on the PR when it starts and ends, and is stopped after 60 minutes (`--limit-minutes`). At most 2 run at once (`--max-sessions`). `kit pr --watch` posts the same claim, so a second host skips a PR another host's agent is on. Codex can write to the PR worktree, its own Git metadata, and the shared objects, refs and logs. Other worktrees, Git configuration and hooks stay read-only. Shell network access is limited to github.com and api.github.com. Its agent login is separate from the read-only reviewer. With `--agent claude`, Claude runs headless with an allowlist of tools (`--allow` adds one), never with every permission skipped. The allowlist is not a sandbox: it includes `git` and `python3`, which can run any code, so the agent machine's own user account (kit-agent) is what limits it. `kit watch status` shows the last run, live sessions and logs; `kit watch uninstall` removes the schedule. Other agents: `--agent-command "<cmd>"`.

### Known app access during Kit releases

After setup, run `kit audit --all` as Gatekeeper on each enrolled host. Check that both show the same warning and command. Review every listed app and repository. For a hidden bypass list, open the source repository's **Settings → Rules → Rulesets** as Owner. Verify the named revision, the main branch restrictions and the bypass actors. Stop if you cannot verify them. The private repositories may still allow direct writes. Gatekeeper cannot use its installation token to list another app’s selected repositories. That scope stays unverified and ineligible for acknowledgment.

To accept exactly those risks for verified Kit releases, post the printed `kit acknowledge release-audit <digest>` command as a new Owner comment in the source door issue. Delete it to withdraw. A changed snapshot needs a new comment. Each release still needs its own exact approval. This grants no GitHub access.

The dashboard keeps one warning. A manual audit still exits with failure and ordinary automatic merges stay blocked. Only the scheduled audit can report healthy for that snapshot. After initial setup, wait for that job to succeed before relying on unattended updates. New writers, other unverified access, host credential findings and missing approvals stop the release. An explicitly disabled Mac nightly stays off.
