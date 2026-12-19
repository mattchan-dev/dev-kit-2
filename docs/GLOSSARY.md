# Glossary

The users' own words for features, alphabetical. Feature proofs are named with these words.

- **agent wakes on To fix**: when a PR's To fix list gets new items (a new push's results or a new Owner comment, even on a commit already checked), an agent session starts on its own within minutes on the agent's always-on machine, in a worktree of the PR's branch, and says on the PR that it picked it up.
- **check cache**: `kit check` on an agent's machine skips a project check (like the test suite) that already passed on exactly the same code, so a re-run takes about a second instead of minutes; any edit to the tracked or untracked files runs it again (git-ignored files such as a virtualenv, and packages installed outside the repo such as `pip install --user`, are not watched, so a check that depends on them sets `cache=no`), and the Runner, CI and failures never use the cache.
- **dashboard open anywhere**: `kit dashboard` always prints its full address with the token, reads it with sudo when the background service owns it, prints only the address with `--print-url`, and opens another machine's dashboard from the Mac with `--remote` (ssh tunnel) or `--remote --via-tailscale`.
- **dashboard split layout**: the dashboard shows Open PRs and Logs side by side with a divider you can drag (30% to 75%, double-click for 60%), remembers where you left it, and stacks the two on narrow screens.
- **fix proof**: a test the PR changed fails on main and passes on the PR, which shows the correction is caught by a check.
- **kit pr posts evidence**: after the Agent's `kit test-drive`, `kit pr` puts that proof on the PR: the files on an evidence ref in the Agent's fork, and one comment showing each proof's result, pictures and the last lines of its logs and output.
- **merge gate**: the Runner holds the merge while the Owner's To fix items or a trusted reviewer's blocker are not ticked.
- **overview merges cleanly**: two open PRs that both change the code and its overview text both merge, one after the other, with no new push: `kit overview confirm` writes a per-branch note and the Runner writes the area's `fingerprint:` line at merge.
- **release-door**: the Agent asks for the next release with `kit door release-tag`; after the Owner's yes, the Gatekeeper tags `main` as `release-N` (once per yes), and kit.pyz is published from that tag.
- **review guide**: a project's own review checklist (`option review-guide <path>`); the Runner reads it from the target branch, never from the PR, and gives it to every reviewer with the change.
- **review loop**: every problem on a PR goes back to the agent through one To fix list until it is fixed, answered or ticked by the Owner.
- **reviewer agreement**: the agent settles each reviewer blocker by fixing it, or by deferring or declining it with a reason the reviewer accepts on a fresh look at the same head; when the review still blocks, the Owner can override it for that one head with a tick and a reason.
- **scripted marks**: the kit sets the preflight marks it can prove and writes them in the PR body; the agent marks only judgment habits.
- **two-way door**: a door whose action can be undone; the Owner may say yes to all of them for a while (`kit door yes two-way`). Its old name was ask-first. A one-way door cannot be undone and needs a yes for every run.
