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

### Releasing the kit (the release-tag door)

This repo tags each kit release as `release-N` on `main`, and kit.pyz is published from that tag. The Agent cannot write tags, so the Gatekeeper tags, and only after the Owner's yes:

1. The Agent checks out `main`'s tip and runs `kit door release-tag --mark "<habit>: applied" ...` (every preflight habit). The first run posts a request in **kit: door requests** and stops.
2. The Owner answers `kit door yes <id>` in that issue.
3. The Agent runs `kit door release-tag` again. The kit posts `kit door used <id>` and runs `scripts/release_tag.py`, which refuses unless HEAD is `main`'s tip and `release-N` (the highest release tag + 1) is new, runs the tests on Python 3.9, builds kit.pyz twice and refuses if the builds differ, then posts a tag request and prints the tag, the commit and kit.pyz's sha256. The `used` marker spends the yes before the script runs, so if the tests or the builds fail, the Owner says yes to a new request.
4. On its next poll the Runner's Gatekeeper creates `release-N` at that commit through the GitHub API and comments the result. It tags only when the Owner's yes for that commit's request came before the `used` marker, the yes has not made a tag already (one yes, one tag), the commit is on `main` and the tag is the next number. Any other tag request is answered with why it was refused. Every answer is final, including a refusal caused by a GitHub error while creating the tag, so that request needs a new yes.
5. The new tag starts the **kit release** workflow (`.github/workflows/kit-release.yml`). It runs `scripts/publish_release.py` from the default branch in two jobs. The build job, which can only read, runs the tag's tests on Python 3.9 and builds kit.pyz twice; the publish job, the only one that can write, runs no code from the tag, refuses unless the build's sha256 is the one in the tag request the Gatekeeper honoured, and publishes the GitHub release with `kit.pyz` and `kit.pyz.sha256`. A rerun finds the same file and changes nothing; a different kit.pyz on an existing release is refused, never replaced. Projects then move with `kit upgrade --to release-N --source https://github.com/<org>/<repo>/releases/download`.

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

A review counts only when:

1. its row has `trusted=yes` (the Owner's call), and
2. `kit peer-review --test <name>` passed on the Runner host for the row's current command and the tool's current version (it runs the tool as the reviewer user, reads a session id, checks `min-version`). Change the row or upgrade the tool, and the row is advice until you test it again, and
3. its session is not the author's: the `session: <tool>:<id>` line `kit pr` writes in the PR body. A PR with no session line gets advice only, and the review says to add the line, and
4. the tool ran as the separate reviewer user. With `runner mode=same-user` (development only) reviews are always advice.

Any other review is advice. Reviews are kept per PR head and target tip, so a moved target means a new review. While at least one row has `trusted=yes`, a merge needs an approving counting review on the PR's current head, and a PR that changes owner-only files needs approving counting reviews from `option owner-only-review-tools N` different tools: 1 by default, `2` for a second model. A value that is not a whole number of 1 or more fails the settings check and blocks merging owner-only changes.

Set up on the Runner host, as the Owner:

1. Sign in to each tool as the reviewer user: `sudo -u kit-reviewer -H claude` (or `codex login`, `agy`), then quit. Its logins stay in `/Users/kit-reviewer` (mode 700).
2. As the gatekeeper user: `kit peer-review --test claude --repo <org>/<repo>`. It prints PASS or what is wrong.
3. Set `trusted=yes` on the row in `kit-settings` (a PR, or an `owner-override` push).
4. `kit host check` checks both ways: the runner user cannot read the gatekeeper's keys or the reviewer's login files (each file, so a mode 711 home is caught too), and the reviewer user cannot read the gatekeeper's keys or state. A missing runner or reviewer user fails the check.

Re-run a review: `kit peer-review --pr <n> --again`. If the runner is working on that PR right now, it says so and stops; run it again afterwards.
