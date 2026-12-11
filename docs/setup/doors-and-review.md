# Doors and peer review (kit release 3)

## Doors

A door is an action that needs the Owner's yes: an App Store release, a paid API call, a TestFlight upload. The Owner lists them in `kit-settings` on the target branch:

```
door  app-store-release  one-way
door  testflight-upload  ask-first  msg="uploads build to internal testers"
```

- **one-way**: irreversible. The Owner says yes every time, for one run on one commit. The request carries the preflight list with every habit marked.
- **ask-first**: reversible. The Owner may say yes for a while to all of them at once.

The agent runs the action only through the kit:

```
kit door testflight-upload -- ./scripts/upload.sh
kit door app-store-release --mark "Plan first: applied" ... -- ./scripts/release.sh
```

The first run posts a request in the repo's issue **kit: door requests** and exits with code 3 without running anything. The Owner answers in that issue, from the Owner's own GitHub account:

| Owner's comment | Opens |
|---|---|
| `kit door yes <id>` | that one request (ask-first: for a day) |
| `kit door yes ask-first` or `kit door yes ask-first until 2026-12-31` | every ask-first door, for a day or until the date |
| `kit door yes testflight-upload [until ...]` | one ask-first door |

Nothing opens a one-way door except `kit door yes <id>`, and that id is spent once `kit door` runs it (the kit posts `kit door used <id>`). Comments from any other account do not count. The doors list is read from the target branch, so a branch cannot loosen it, and a change to `kit-settings` is an owner-only change.

Limit: doors cover actions that go through `kit door`. Add a `forbid` rule for direct calls (for example the upload tool outside `kit door`) so agents cannot skip it.

## Peer review

After a PR passes its full check, the Runner hands the diff, the hard rules, the preflight habits and the evidence (as files, scrubbed) to each reviewer tool, run as the **reviewer** OS user in a fresh session. The tool writes an implementation review and a design review and ends with `VERDICT: approve` or `VERDICT: changes`. It may accept a skipped habit with `ACCEPT-SKIP: <habit>`, which takes that line off the Owner's sign-off box. A waiver always stays with the Owner.

Reviewers are rows in `kit-settings`:

```
reviewer claude  run="claude -p --output-format json"  session=json:session_id  version="claude --version"  trusted=yes
reviewer codex   run="codex exec --json -"  session=json:thread_id  version="codex --version"  trusted=no
```

A review counts only when:

1. its row has `trusted=yes` (the Owner's call), and
2. `kit peer-review --test <name>` passed on the Runner host (it runs the tool as the reviewer user, reads a session id, checks `min-version`), and
3. its session is not the author's: the `session: <tool>:<id>` line `kit pr` writes in the PR body. A PR with no session line gets advice only.

Any other review is advice. While at least one row has `trusted=yes`, a merge needs an approving counting review on the PR's current head, and a PR that changes owner-only files needs two, from different tools (a second model).

Set up on the Runner host, as the Owner:

1. Sign in to each tool as the reviewer user: `sudo -u kit-reviewer -H claude` (or `codex login`, `agy`), then quit. Its logins stay in `/Users/kit-reviewer` (mode 700).
2. As the gatekeeper user: `kit peer-review --test claude --repo <org>/<repo>`. It prints PASS or what is wrong.
3. Set `trusted=yes` on the row in `kit-settings` (a PR, or an `owner-override` push).
4. `kit host check` confirms the runner user cannot read the reviewer's home.

Re-run a review: `kit peer-review --pr <n> --again`.
